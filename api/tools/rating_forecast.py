"""Ночной снимок прогноза М-Рейтинга по соцсетям.

Каждую ночь считает текущий месяц (бегущая оценка) и прошлый, если
официального за него ещё нет (итоговый прогноз), и помечает итоговыми снимки
месяцев, которые источник уже опубликовал. Ретроспектива (--retrospective)
считается разово при выкатке: по месяцу, со статусом retrospective.

Агрегаты читает пул чтения; баллы базового месяца и запись снимка — через
функции миграции 0084 под api_write_admin. Задание фоновое (CPUWeight=10):
агрегация месяца по 75 вузам на копии прода — меньше секунды.

Тем же прогоном пишутся «М-Рейтинг без накрутки» и «Наш рейтинг»
(api.tools.own_rating): своих таймеров у них нет, сбой любого не мешает прогнозу.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .. import rating_clean as rc, rating_forecast as rf
from . import own_rating
from ..config import Settings
from ..db import Database
from ..institution_profile import _students_by_institution
from ..sql import rating as sql

logger = logging.getLogger("rating-forecast")


def parse_retrospective(value: str) -> list[date]:
    first, _, last = value.partition("..")
    start, end = (date.fromisoformat(f"{item}-01") for item in (first, last or first))
    if end < start:
        raise ValueError("retrospective range is reversed")
    months, current = [], start
    while current <= end:
        months.append(current)
        current = (current + timedelta(days=32)).replace(day=1)
    return months


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


async def _published(database: Any) -> dict[date, str]:
    published: dict[date, str] = {}
    for row in await database.admin_fetch_all("SELECT period FROM rating.official_periods()"):
        try:
            published[rf.period_month(row["period"])] = row["period"]
        except ValueError:
            logger.warning("неизвестный период официального рейтинга: %r", row["period"])
    return published


async def _base(database: Any, period: str) -> rf.BaseMonth:
    rows = await database.admin_fetch_all(
        "SELECT code,name,social_score,max_score,vk_score,rutube_score,consolidated_score"
        " FROM rating.official_period_scores(%(period)s)", {"period": period})
    return rf.BaseMonth(period=period, names={row["code"]: row["name"] for row in rows}, scores={
        row["code"]: {"social": _number(row["social_score"]), "max": _number(row["max_score"]),
                      "vk": _number(row["vk_score"]), "rutube": _number(row["rutube_score"]),
                      "consolidated": _number(row["consolidated_score"])} for row in rows})


async def _institutions(database: Any, month: date, as_of: datetime) -> list[rf.InstitutionMonth]:
    start, end = rf.month_window(month)
    rows = await database.fetch_all(sql.PLATFORM_MONTH, {
        "window_start": start, "window_end": min(end, as_of),
        "mature_before": as_of - timedelta(days=rf.FORMULA_CURRENT["matureAfterDays"])})
    students = _students_by_institution()
    grouped: dict[str, dict[str, Any]] = defaultdict(lambda: {"platforms": {}})
    for row in rows:
        entry = grouped[row["institution_id"]]
        entry.update(code=row["code"], name=row["name"])
        if row["platform"] is None:
            continue
        # Зрелые посты — если они есть; иначе все (начало месяца).
        mature = row["mature_posts"] > 0
        entry["platforms"][row["platform"]] = rf.PlatformMonth(
            posts=row["posts"],
            viewed_posts=row["mature_posts"] if mature else row["viewed_posts"],
            views=int(row["mature_views"] if mature else row["views"]),
            interactions=int(row["mature_interactions"] if mature else row["interactions"]),
            covered=bool(row["covered"]),
            uploaded_posts=row.get("uploaded_posts"))
    return [rf.InstitutionMonth(institution_id=key, code=value["code"], name=value["name"],
                                students=(students.get(key) or {}).get("value"), platforms=value["platforms"])
            for key, value in sorted(grouped.items(), key=lambda item: item[1]["code"])]


async def _errors(database: Any, month: date, published: dict[date, str]) -> dict[str, float]:
    """Типичные ошибки — по последнему опубликованному месяцу, где есть снимок."""
    defaults = dict(rf.FORMULA_CURRENT["defaultErrors"])
    for candidate in sorted((item for item in published if item < month), reverse=True)[:3]:
        rows = await database.fetch_all(sql.PUBLISHED_SNAPSHOT_SCORES, {
            "formula_key": rf.FORMULA_KEY, "window_start": rf.month_window(candidate)[0],
            "period": published[candidate]})
        if not rows:
            continue
        predicted: dict[str, dict[str, float]] = defaultdict(dict)
        actual: dict[str, dict[str, float | None]] = defaultdict(dict)
        for row in rows:
            if row["predicted"] is not None:
                predicted[row["institution_id"]][row["category"]] = row["predicted"]
            actual[row["institution_id"]][row["category"]] = row["actual"]
        return rf.typical_errors(predicted, actual, defaults)
    return defaults


async def _forecast_month(database: Any, month: date, status: str, as_of: datetime,
                          published: dict[date, str], *,
                          base_cache: dict[str, rf.BaseMonth] | None = None,
                          inst_cache: dict[date, list[rf.InstitutionMonth]] | None = None) -> dict | None:
    earlier = sorted(item for item in published if item < month)
    if not earlier:
        logger.warning("нет опубликованного базового месяца для %s — пропуск", month.isoformat())
        return None
    base_month = earlier[-1]
    zero_rule = rf.FORMULA_CURRENT.get("sourceZeroRule")
    zero_need = int(zero_rule.get("minConsecutiveMonths", 2)) if isinstance(zero_rule, Mapping) else 2
    cal_cfg = rf.FORMULA_CURRENT.get("studentCalibration")
    has_carry = "residualCarry" in (rf.FORMULA_CURRENT.get("rutube") or {})
    cal_lookback = int((cal_cfg or {}).get("lookbackMonths", 2)) if (cal_cfg or has_carry) else 0
    need_months = max(2, zero_need, cal_lookback)
    recent_months = earlier[-need_months:]

    async def load_base(period_month_date: date) -> rf.BaseMonth:
        label = published[period_month_date]
        if base_cache is not None and label in base_cache:
            return base_cache[label]
        loaded = await _base(database, label)
        if base_cache is not None:
            base_cache[label] = loaded
        return loaded

    async def load_insts(target_month: date) -> list[rf.InstitutionMonth]:
        if inst_cache is not None and target_month in inst_cache:
            return inst_cache[target_month]
        loaded = await _institutions(database, target_month, as_of)
        if inst_cache is not None:
            inst_cache[target_month] = loaded
        return loaded

    bases = {item: await load_base(item) for item in recent_months}
    base_raw = bases[base_month]
    if not base_raw.scores:
        logger.warning("базовый месяц %s пуст — пропуск", base_raw.period)
        return None
    # Месяцы перед базовым (от новых к старым) — для правила нулей источника.
    earlier_bases = [bases[item] for item in reversed(recent_months[:-1])]
    prior = earlier_bases[0] if earlier_bases else None
    base = rf.BaseMonth(
        period=base_raw.period, scores=base_raw.scores, names=base_raw.names,
        prior=prior.scores if prior is not None else {},
        history=[item.scores for item in earlier_bases],
    )
    calibration_history: list[rf.HistoricalMonth] = []
    if cal_lookback > 0:
        for hist_month in earlier[-cal_lookback:]:
            if not bases[hist_month].scores:
                continue
            hist_insts = await load_insts(hist_month)
            calibration_history.append(rf.HistoricalMonth(
                period=published[hist_month],
                institutions={item.code: item for item in hist_insts},
                official=bases[hist_month].scores,
            ))
    scale, early = (1.0, False) if status == "retrospective" else rf.running_scale(month, as_of)
    institutions = await load_insts(month)
    errors = await _errors(database, month, published)
    results = rf.forecast(institutions, base, errors, scale=scale, formula=rf.FORMULA_CURRENT,
                          history=calibration_history)
    start, end = rf.month_window(month)
    window_end = min(end, as_of)
    parameters: dict[str, Any] = {
        "status": status, "basePeriod": base.period, "period": rf.period_label(month),
        "priorPeriod": prior.period if prior is not None else None,
        "errors": errors, "postsScale": round(scale, 4), "early": early,
        "formulaVersion": rf.FORMULA_CURRENT["version"],
    }
    if calibration_history:
        parameters["calibrationPeriods"] = [item.period for item in calibration_history]
    digest = hashlib.sha256(json.dumps({"month": month.isoformat(), "parameters": parameters,
                                        "results": results}, sort_keys=True, default=str).encode()).hexdigest()
    body = {"formulaKey": rf.FORMULA_KEY, "version": rf.FORMULA_CURRENT["version"],
            "windowStart": start.astimezone(timezone.utc).isoformat(),
            "windowEnd": window_end.astimezone(timezone.utc).isoformat(),
            "asOf": as_of.astimezone(timezone.utc).isoformat(),
            "startedAt": as_of.astimezone(timezone.utc).isoformat(),
            "inputHash": digest, "parameters": parameters, "results": results}
    row = await database.admin_fetch_one("SELECT ops_and_admin.record_rating_forecast(%(payload)s::jsonb) AS result",
                                         {"payload": json.dumps(body, ensure_ascii=False)})
    logger.info("снимок %s (%s): %d вузов, заменено %s", month.isoformat(), status, len(results),
                row["result"]["replaced"])
    if month not in published:
        # Месяц ещё не опубликован: основа «без накрутки» — этот прогноз.
        await _record_clean(database, month, status, as_of, institutions, scale,
                            rc.forecast_basis(results, base), base.names, "forecast", base.period)
    return row["result"]


async def _inflation(database: Any, month: date, as_of: datetime) -> dict[tuple[str, str], rc.Inflation]:
    """Замеренная накрутка VK и MAX наших вузов за месяц — с теми же зрелыми постами, что и прогноз."""
    start, end = rf.month_window(month)
    parameters = {"window_start": start, "window_end": min(end, as_of),
                  "mature_before": as_of - timedelta(days=rf.FORMULA_CURRENT["matureAfterDays"])}
    packs = {(row["code"], row["platform"]): row for row in await database.fetch_all(sql.PLATFORM_INFLATION, parameters)}
    smart: dict[tuple[str, str], rc.Smart] = {}
    for row in await database.fetch_all(sql.ACCOUNT_SMART, parameters):
        key = (row["code"], row["platform"])
        mature = (packs.get(key) or {}).get("mature_posts", 0) > 0
        found = rc.smart_account(row, row["platform"], row["mature_interactions"] if mature else row["interactions"])
        if found is None:
            continue
        previous = smart.get(key)
        smart[key] = found if previous is None else rc.Smart(
            evenness=min(previous.evenness or 0, found.evenness or 0), median_reactions=previous.median_reactions,
            tail_ratio=max(previous.tail_ratio or 0, found.tail_ratio or 0), tail_p90=previous.tail_p90,
            reactions=previous.reactions + found.reactions)
    result: dict[tuple[str, str], rc.Inflation] = {}
    for key in set(packs) | set(smart):
        row = packs.get(key) or {}
        mature = row.get("mature_posts", 0) > 0
        result[key] = rc.Inflation(views=int(row.get("mature_views" if mature else "views", 0)),
                                   reactions=int(row.get("mature_reactions" if mature else "reactions", 0)),
                                   smart=smart.get(key))
    return result


async def _record_clean(database: Any, month: date, status: str, as_of: datetime,
                        institutions: list[rf.InstitutionMonth], scale: float,
                        basis: dict[str, dict[str, float | None]], names: dict[str, str],
                        basis_kind: str, basis_period: str) -> dict | None:
    """Снимок «М-Рейтинг без накрутки». Сбой не мешает прогнозу."""
    try:
        inflation = await _inflation(database, month, as_of)
        window_start, window_end = rf.month_window(month)
        batches = {row["code"]: row for row in await database.fetch_all(
            sql.RUTUBE_BATCH, {"window_start": window_start, "window_end": min(window_end, as_of)})}
        results = rc.clean_month(institutions, inflation, basis, names, basis_kind=basis_kind, scale=scale,
                                 formula=rf.FORMULA_CURRENT, clean_formula=rc.FORMULA_CLEAN_CURRENT,
                                 rutube_batches=batches)
        start, end = rf.month_window(month)
        formula = rc.FORMULA_CLEAN_CURRENT
        parameters = {"status": status, "period": rf.period_label(month), "basis": basis_kind,
                      "basisPeriod": basis_period, "postsScale": round(scale, 4),
                      "formulaVersion": formula["version"], "baseFormulaVersion": rf.FORMULA_CURRENT["version"]}
        digest = hashlib.sha256(json.dumps({"month": month.isoformat(), "parameters": parameters,
                                            "results": results}, sort_keys=True, default=str).encode()).hexdigest()
        body = {"formulaKey": rc.CLEAN_KEY, "version": formula["version"],
                "windowStart": start.astimezone(timezone.utc).isoformat(),
                "windowEnd": min(end, as_of).astimezone(timezone.utc).isoformat(),
                "asOf": as_of.astimezone(timezone.utc).isoformat(),
                "startedAt": as_of.astimezone(timezone.utc).isoformat(),
                "inputHash": digest, "parameters": parameters, "results": results}
        row = await database.admin_fetch_one("SELECT ops_and_admin.record_rating_forecast(%(payload)s::jsonb) AS result",
                                             {"payload": json.dumps(body, ensure_ascii=False)})
        logger.info("без накрутки %s (%s, основа %s): %d вузов", month.isoformat(), status, basis_kind, len(results))
        return row["result"]
    except Exception as error:  # noqa: BLE001 — снимок без накрутки вторичен
        logger.error("снимок без накрутки %s не записан: %s", month.isoformat(), type(error).__name__)
        return None


async def _clean_published(database: Any, month: date, as_of: datetime, published: dict[date, str]) -> dict | None:
    """Опубликованный месяц без накрутки — от официальных баллов (ретроспектива)."""
    fact = await _base(database, published[month])
    if not fact.scores:
        return None
    institutions = await _institutions(database, month, as_of)
    basis = {code: {category: value.get(category) for category in rf.CATEGORIES} for code, value in fact.scores.items()}
    return await _record_clean(database, month, "retrospective", as_of, institutions, 1.0, basis, fact.names,
                               "fact", fact.period)


async def _emit(progress: Callable[[dict[str, Any]], Awaitable[None]] | None,
                stage: str, state: str, percent: int, detail: str) -> None:
    if progress is not None:
        await progress({"type": "step", "stage": stage, "state": state,
                        "percent": percent, "detail": detail})


async def run(database: Any, as_of: datetime, *, retrospective: list[date] | None = None,
              progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> list[dict]:
    published = await _published(database)
    targets = ([(month, "retrospective") for month in retrospective] if retrospective
               else rf.months_to_forecast(as_of, published))
    await _emit(progress, "forecast", "running", 56, "Пересчитываем текущие и итоговые месяцы")
    recorded = []
    base_cache: dict[str, rf.BaseMonth] = {}
    inst_cache: dict[date, list[rf.InstitutionMonth]] = {}
    for month, status in targets:
        result = await _forecast_month(database, month, status, as_of, published,
                                       base_cache=base_cache, inst_cache=inst_cache)
        if result is not None:
            recorded.append(result)
    if not retrospective:
        for month in sorted(published)[-2:]:
            await database.admin_fetch_one(
                "SELECT ops_and_admin.finalize_rating_forecast(%(formula_key)s, %(window_start)s) AS result",
                {"formula_key": rf.FORMULA_KEY, "window_start": rf.month_window(month)[0]})
    forecast_note = (f"Снимков: {len(recorded)}" if recorded else "Снимки актуальны")
    await _emit(progress, "forecast", "done", 70, forecast_note)
    # «Без накрутки» опубликованных месяцев считается от факта: последние два
    # каждую ночь (накопленные просмотры и состояния постов ещё меняются), месяцы
    # ретроспективы — по запросу.
    clean_months = ([month for month in retrospective if month in published] if retrospective
                    else sorted(published)[-2:])
    await _emit(progress, "clean", "running", 76, "Очищаем аномалии VK и MAX")
    cleaned = 0
    for month in clean_months:
        if await _clean_published(database, month, as_of, published) is not None:
            cleaned += 1
    clean_note = f"Пересчитано периодов: {cleaned}" if cleaned else "Данные актуальны"
    await _emit(progress, "clean", "done", 86, clean_note)
    # «Наш рейтинг» — тем же прогоном, без своего таймера; сбой не мешает прогнозу.
    await _emit(progress, "own", "running", 92, "Пересчитываем V₈₀%/√N и ERV")
    own_recorded = await own_rating.run(database, as_of, retrospective=retrospective)
    own_note = f"Снимков: {len(own_recorded)}" if own_recorded else "Снимок обновлён"
    await _emit(progress, "own", "done", 100, own_note)
    return recorded


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="rating_forecast")
    parser.add_argument("--retrospective", type=parse_retrospective, default=None)
    arguments = parser.parse_args(argv)
    database = Database(Settings())
    await database.open()
    try:
        await run(database, datetime.now(timezone.utc), retrospective=arguments.retrospective)
        return 0
    except Exception as error:
        logger.error("прогноз М-Рейтинга не посчитан: %s", type(error).__name__)
        return 1
    finally:
        await database.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return asyncio.run(_main(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
