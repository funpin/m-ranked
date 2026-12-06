"""Ограниченный импорт пяти срезов официального М-Рейтинга."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from .errors import ApiProblem

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

BASE = "https://www.m-rating.ru/"
CATEGORIES = {"social": "social", "telegram": "tg", "vk": "vk", "max": "ok",
              "rutube": "rt"}
# Сводный балл в места категорий не входит; хранится в evidence справкой для
# прогноза (сводное место прошлого месяца на вкладке «Рейтинг»).
EVIDENCE_EXTRA = ("consolidated",)


async def _emit(progress: ProgressCallback | None, stage: str, state: str,
                percent: int, detail: str, **extra: Any) -> None:
    if progress is None:
        return
    event: dict[str, Any] = {"type": "step", "stage": stage, "state": state,
                             "percent": percent, "detail": detail}
    event.update(extra)
    await progress(event)


def _allow(url: str) -> bool:
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in {"m-rating.ru", "www.m-rating.ru"}
            and parsed.username is None and parsed.password is None and parsed.port in (None, 443))


async def _fetch(client: httpx.AsyncClient, url: str, maximum: int) -> tuple[bytes, str]:
    current = url
    for redirects in range(4):
        if not _allow(current):
            raise ValueError("official rating redirect is not allowed")
        async with client.stream("GET", current, follow_redirects=False) as response:
            if response.status_code == 200:
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > maximum:
                        raise ValueError("official rating response is too large")
                    chunks.append(chunk)
                return b"".join(chunks), str(response.url)
            if response.status_code in (301, 302, 303, 307, 308) and redirects < 3:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("official rating redirect has no location")
                current = urljoin(current, location)
                continue
            response.raise_for_status()
    raise ValueError("official rating redirect limit")


def _filled_months(source: bytes) -> list[dict[str, Any]]:
    """Месяцы, за которые источник уже опубликовал оценки, от старых к новым.

    Источник держит весь год одним файлом: двенадцать месяцев, у будущих
    оценки пустые. Прежде отсюда брался только последний заполненный, и в базе
    лежал ровно один период — сравнивать место в рейтинге было не с чем. Теперь
    берутся все заполненные: на сегодня это семь месяцев вместо одного.
    """
    payload = json.loads(source)
    months = payload.get("months")
    if not isinstance(months, list) or len(months) > 120:
        raise ValueError("invalid official rating months")
    filled = [month for month in months
              if isinstance(month, dict)
              and isinstance(month.get("items"), list)
              and len(month["items"]) <= 10000
              and any(any((item.get("scores") or {}).get(key) is not None
                          for key in CATEGORIES.values())
                      for item in month["items"] if isinstance(item, dict))]
    if not filled:
        raise ValueError("official social rating is absent")
    return filled


def _parse_month(config: str, selected: dict[str, Any], source: bytes,
                 source_url: str) -> dict[str, Any]:
    """Разбирает один месяц источника в готовый к записи период."""
    year_match = re.search(r"\byear\s*:\s*(\d{4})", config)
    if not year_match:
        raise ValueError("official rating year is missing")
    name = str(selected.get("name"))
    if len(name) > 200:
        raise ValueError("invalid official period")
    rankings: dict[str, dict[str, tuple[int, float]]] = {}
    for category, key in CATEGORIES.items():
        candidates: list[tuple[str, str, float]] = []
        for item in selected["items"]:
            score = (item.get("scores") or {}).get(key)
            if score is None:
                continue
            numeric = float(score)
            if not math.isfinite(numeric):
                raise ValueError("invalid official score")
            code, title = str(item.get("code") or "").strip(), str(item.get("name") or "")
            if len(code) > 200 or len(title) > 1000:
                raise ValueError("invalid official institution")
            candidates.append((code, title, numeric))
        candidates.sort(key=lambda item: (-item[2], item[1].casefold()))
        rankings[category] = {code: (index, score)
                              for index, (code, _, score) in enumerate(candidates, 1) if code}
    evidence = []
    for item in selected["items"]:
        scores = {key: float(item["scores"][key]) for key in (*EVIDENCE_EXTRA, *CATEGORIES.values())
                  if (item.get("scores") or {}).get(key) is not None}
        evidence.append({"code": str(item.get("code") or ""),
                         "name": str(item.get("name") or ""), "scores": scores})
    return {"period": f"{name} {int(year_match.group(1))}", "rankings": rankings,
            "sourceUrl": source_url, "sourceSha256": hashlib.sha256(source).hexdigest(),
            "fetchedAt": datetime.now(timezone.utc),
            "evidence": {"year": int(year_match.group(1)), "month": name, "items": evidence}}


async def refresh(request, actor: str, correlation: uuid.UUID, *,
                  update_coverage: bool = False,
                  progress: ProgressCallback | None = None,
                  summary: dict[str, Any] | None = None) -> bool | None:
    """Забирает официальный рейтинг и записывает все новые для базы периоды.

    Запускается только кнопкой панели: всё, что связано с М-Рейтингом,
    обновляется вручную. Возвращает, пересчитано ли покрытие (None — его не
    просили или это повтор уже выполненной команды).
    """
    enabled = os.environ.get("MRANKED_ADMIN_OFFICIAL_RATING_ENABLED", "true").lower()
    if enabled not in ("true", "1", "yes"):
        raise RuntimeError("official rating source is disabled")
    database = request.app.state.db
    previous = await database.admin_fetch_one(
        "SELECT ops_and_admin.previous_official_rating(%(actor)s,%(id)s) AS result",
        {"actor": actor, "id": correlation})
    if previous and previous["result"] is not None:
        if previous["result"].get("outcome") == "idempotency_conflict":
            raise ApiProblem(409, "Conflict", "Корреляционный идентификатор уже использован")
        return None
    try:
        await _emit(progress, "fetch", "running", 6, "Забираем config.js и файл m-rating.ru")
        async with httpx.AsyncClient(timeout=30, trust_env=False, headers={"User-Agent": "m-ranked-api/1"}) as client:
            config_bytes, _ = await _fetch(client, urljoin(BASE, "js/config.js"), 1_000_000)
            config = config_bytes.decode("utf-8")
            path_match = re.search(r"\bratingsJson\s*:\s*[\"\']([^\"\']+)[\"\']", config)
            if not path_match or len(path_match.group(1)) > 2048:
                raise ValueError("official rating path is missing")
            source, source_url = await _fetch(client, urljoin(BASE, path_match.group(1)), 8*1024*1024)
        parsed = [_parse_month(config, month, source, source_url)
                  for month in _filled_months(source)]
        reference_total = len(parsed[-1]["rankings"]["social"])
        latest_period = parsed[-1]["period"]
        await _emit(progress, "fetch", "done", 16, f"{len(parsed)} мес. · {reference_total} вузов")

        await _emit(progress, "match", "running", 22, "Сопоставляем названия вузов с каталогом")
        before_codes = await _existing_code_count(database)
        codes = await _institution_codes(database, parsed[-1]["evidence"]["items"])
        added_codes = max(0, len(codes) - before_codes) if before_codes is not None else 0
        match_note = f"{len(codes)} привязано" + (f" (+{added_codes})" if added_codes else "")
        await _emit(progress, "match", "done", 32, match_note)

        await _emit(progress, "import", "running", 38, "Дописываем периоды и обновляем покрытие")
        # Записанные периоды не переписываются, но дополняются вузами, у
        # которых за этот период ещё ничего нет: так новый или впервые
        # привязанный вуз получает всю опубликованную историю, а не только
        # следующий месяц. Обычно таких нет, и прогон проходит мимо.
        recorded: dict[str, set[str]] = {}
        for row in await database.admin_fetch_all(
                "SELECT DISTINCT period,institution_id::text AS institution_id"
                " FROM rating.official_institution_rating_observation"):
            recorded.setdefault(row["period"], set()).add(row["institution_id"])
        imported_periods = 0
        to_import = [
            (month, {institution: code for institution, code in codes.items()
                     if institution not in recorded.get(month["period"], set())})
            for month in parsed
        ]
        to_import = [(month, missing) for month, missing in to_import if missing]
        for index, (month, missing) in enumerate(to_import, 1):
            # Каждому периоду свой корреляционный идентификатор: импорт
            # отвергает повторное использование одного и того же.
            await _import_month(database, missing, month, actor,
                                uuid.uuid5(correlation, month["period"]))
            imported_periods += 1
            step_pct = 38 + int(8 * index / len(to_import))
            await _emit(progress, "import", "running", step_pct,
                        f"Записан период {month['period']} ({index}/{len(to_import)})")
        coverage_stats: dict[str, int] = {}
        recounted: bool | None = None
        if update_coverage:
            recounted = await _update_coverage(database, parsed[-1], actor, correlation, stats=coverage_stats)
        rated_now = coverage_stats.get("ratedInstitutions", len(codes))
        import_note = (f"+{imported_periods} пер. · покрытие {rated_now} / {reference_total}"
                       if imported_periods else f"Покрытие {rated_now} / {reference_total}")
        if summary is not None:
            summary.update(period=latest_period, months=len(parsed), importedPeriods=imported_periods,
                           linkedInstitutions=len(codes), addedLinks=added_codes,
                           ratedInstitutions=rated_now, referenceInstitutions=reference_total)
        await _emit(progress, "import", "done", 50, import_note)
        return recounted
    except ApiProblem:
        raise
    except Exception:
        await _report_failure(database, actor, correlation)
        raise


async def recount_forecast(database: Any, *, progress: ProgressCallback | None = None) -> bool:
    """Пересчитывает снимки прогноза сразу после загрузки кнопкой.

    Ночное задание (api.tools.rating_forecast, 01:47) ставилось после ночной
    загрузки официального рейтинга. С 16.10 рейтинг грузит только кнопка, и
    без этого пересчёта опубликованный месяц становился итоговым на вкладке
    «Рейтинг» лишь следующей ночью. Ошибка прогноза не отменяет загрузку:
    официальные данные уже записаны, ночной прогон досчитает.
    """
    from .tools import rating_forecast

    try:
        now = datetime.now(timezone.utc)
        if progress is None:
            await rating_forecast.run(database, now)
        else:
            await rating_forecast.run(database, now, progress=progress)
        return True
    except Exception as error:
        logger.error("прогноз М-Рейтинга после загрузки не пересчитан: %s", type(error).__name__)
        return False


async def _update_coverage(database: Any, parsed: dict[str, Any], actor: str,
                           correlation: uuid.UUID, *, stats: dict[str, int] | None = None) -> bool:
    """Обновляет снимок покрытия: вузы раздела «Социальные сети» и наши вузы с кодом.

    При ручном запуске кнопкой панели чекпоинт обновляется всегда: знаменатель
    (число вузов раздела «Социальные сети» в М-Рейтинге) и аудит фиксируют
    актуальное состояние без 14-дневной блокировки.
    """
    from .sql.site import RATED_INSTITUTIONS

    count = len(parsed["rankings"]["social"])
    if not 1 <= count <= 9999:
        raise ValueError("invalid official coverage count")
    async with database.admin() as connection:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(782194601)")
            rated = (await (await connection.execute(RATED_INSTITUTIONS)).fetchone())["rated_institutions"]
            if stats is not None:
                stats["institutions"] = count
                stats["ratedInstitutions"] = rated
            value = json.dumps({"institutions": count, "ratedInstitutions": rated,
                                "period": parsed["period"], "sourceUrl": parsed["sourceUrl"],
                                "updatedAt": parsed["fetchedAt"].isoformat()})
            await connection.execute("""
                INSERT INTO ops_and_admin.operational_checkpoint(
                  checkpoint_key,scope_type,value,source_observed_at,correlation_id)
                VALUES('admin.m_rating.coverage','system',%(value)s::jsonb,%(at)s,%(id)s)
                ON CONFLICT(checkpoint_key,scope_type,scope_id,platform) DO UPDATE SET
                  value=EXCLUDED.value,source_observed_at=EXCLUDED.source_observed_at,
                  updated_at=transaction_timestamp(),correlation_id=EXCLUDED.correlation_id
                """, {"value": value, "at": parsed["fetchedAt"], "id": correlation})
            await connection.execute("""
                INSERT INTO ops_and_admin.audit_log(subject,action,target_type,correlation_id,
                  after_state,outcome) VALUES(%(actor)s,'official_rating.coverage.refresh',
                  'official_rating_coverage',%(id)s,%(value)s::jsonb,'success')
                """, {"actor": actor, "id": correlation, "value": value})
    return True


async def _existing_code_count(database: Any) -> int | None:
    """Сколько видимых вузов уже имели код m-rating до автопривязки."""
    try:
        row = await database.admin_fetch_one(
            "SELECT count(*)::integer AS total"
            " FROM catalog.institution_external_id link"
            " JOIN catalog.visible_institution institution ON institution.id = link.institution_id"
            " WHERE link.namespace = 'm-rating' AND link.valid_to IS NULL")
        return int(row["total"]) if row and row.get("total") is not None else None
    except Exception:
        return None


async def _institution_codes(database: Any, items: list[dict[str, Any]]) -> dict[str, str]:
    """Коды вузов в М-Рейтинге, по идентификатору вуза.

    Код хранится у вуза (catalog.institution_external_id). Вуз без кода база
    привязывает сама, если его полное название совпадает с названием в
    источнике; вуз, которого в М-Рейтинге нет, так и остаётся без кода.
    """
    rows = await database.admin_fetch_all(
        "SELECT institution_id::text AS institution_id,code"
        " FROM ops_and_admin.official_rating_codes(%(items)s::jsonb)",
        {"items": json.dumps([{"code": item["code"], "name": item["name"]} for item in items],
                             ensure_ascii=False)})
    if len(rows) > 10000:
        raise ValueError("official rating institution limit")
    return {row["institution_id"]: row["code"] for row in rows}


async def _import_month(database: Any, codes: dict[str, str], parsed: dict[str, Any],
                        actor: str, correlation: uuid.UUID) -> None:
    """Записывает один период официального рейтинга для переданных вузов."""
    institutions = [{"institutionId": institution, "category": category,
                     "rank": rating[0] if rating else None,
                     "score": rating[1] if rating else None}
                    for institution, code in sorted(codes.items())
                    for category in CATEGORIES
                    for rating in (parsed["rankings"][category].get(code),)]
    import_payload = {"period": parsed["period"], "sourceUrl": parsed["sourceUrl"],
                      "sourceSha256": parsed["sourceSha256"],
                      "fetchedAt": parsed["fetchedAt"].isoformat(),
                      "evidence": parsed["evidence"],
                      "available": len(parsed["rankings"]["social"]),
                      "institutions": institutions, "accounts": []}
    async with database.admin() as connection:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(782194601)")
            result = await (await connection.execute(
                "SELECT ops_and_admin.import_official_rating(%(payload)s::jsonb,%(actor)s,%(id)s) AS result",
                {"payload": json.dumps(import_payload, ensure_ascii=False),
                 "actor": actor, "id": correlation})).fetchone()
            if result["result"].get("outcome") == "idempotency_conflict":
                raise ApiProblem(409, "Conflict", "Корреляционный идентификатор уже использован")


async def _report_failure(database: Any, actor: str, correlation: uuid.UUID) -> None:
    """Наружу не выдаём сетевую или провайдерскую диагностику, но оставляем
    фиксированный операционный код и append-only аудит, как Java-сервис."""
    async with database.admin() as connection:
        async with connection.transaction():
            await connection.execute("""
                INSERT INTO ops_and_admin.operational_checkpoint(
                  checkpoint_key,scope_type,value,correlation_id)
                VALUES('admin.m_rating','system',jsonb_build_object('period',NULL,
                  'updatedAt',NULL,'error','official_source_unavailable'),%(id)s)
                ON CONFLICT(checkpoint_key,scope_type,scope_id,platform) DO UPDATE SET
                  value=ops_and_admin.operational_checkpoint.value||
                    jsonb_build_object('error','official_source_unavailable'),
                  updated_at=transaction_timestamp(),correlation_id=%(id)s
                """, {"id": correlation})
            await connection.execute("""
                INSERT INTO ops_and_admin.audit_log(subject,action,target_type,correlation_id,
                  after_state,outcome) VALUES(%(actor)s,'official_rating.refresh',
                  'official_rating_import',%(id)s,
                  jsonb_build_object('errorCode','official_source_unavailable'),'failed')
                """, {"actor": actor, "id": correlation})
