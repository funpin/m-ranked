"""Публичные запросы: ревизия, обзор, сущности, история."""
from __future__ import annotations

import json
import os
import uuid
import zlib
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse, Response

from .. import params as normalize
from ..cached import published_revision, serve
from ..db import Database
from .. import dto
from ..dto import overview_account, overview_row
from ..errors import ApiProblem, BadRequest, NotFound
from ..params import encode_cursor
from ..providers import public_representation_version, status as provider_status, warning as provider_warning
from ..sql.overview import ACTIVITY, ACTIVITY_WAVES, OVERVIEW
from ..sql import details

router = APIRouter(prefix="/api/v1", tags=["Query"])

NO_STORE = {"Cache-Control": "no-store"}

# Счётчики замечаний также меняются после анализа и контекстной перепроверки.
OVERVIEW_TAGS = frozenset({"publications", "overview", "analysis"})
DETAIL_TAGS = frozenset({"publications", "catalog"})
COLLECTOR_INTERVAL_SECONDS = {"telegram": 300, "vk": 300, "max": 300, "rutube": 3600}
# Поздних замеров архивного месяца — единицы на пост; предел только страховка.


_UINT64 = 1 << 64


def snapshot_cursor(snapshot_id: int) -> str:
    """Id снимка (64 бита со знаком) — в UUID курсора истории.

    Отрицательные id (синтетические и перенесённые точки) идут дополнением до
    двух, а положительные дают прежний текст: выданные курсоры не ломаются.
    """
    return str(uuid.UUID(int=snapshot_id % _UINT64))


def snapshot_from_cursor(text: str) -> int | None:
    """Обратное к snapshot_cursor; None — курсор не из этой истории."""
    value = uuid.UUID(text).int
    if value == 0 or value >= _UINT64:
        return None
    return value - _UINT64 if value >= 1 << 63 else value


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _as_utc_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    raise TypeError(f"unsupported timestamp value: {type(value).__name__}")


def _coverage_bounds(
    coverage_from: Any,
    publication_row: dict[str, Any],
    committed_at: Any,
) -> tuple[datetime, datetime]:
    """Ограничивает верхнюю границу проверки покрытия сбора окном слежения поста.

    Без верхней границы старые публикации, чьё 30-суточное слежение давно
    закончилось, сканировали бы месяцы строк collection_account_result до
    текущего committed_at.
    """
    from_dt = _as_utc_datetime(coverage_from)
    published_dt = _as_utc_datetime(publication_row["published_at"])
    observed_raw = publication_row.get("observed_at")
    observed_dt = _as_utc_datetime(observed_raw) if observed_raw is not None else published_dt
    committed_dt = _as_utc_datetime(committed_at)
    tracking_end = max(published_dt + timedelta(days=31), observed_dt + timedelta(days=1))
    coverage_through = max(from_dt, min(committed_dt, tracking_end))
    return from_dt, coverage_through


def _legacy_type(value: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise BadRequest(f"legacyType должен быть одним из {', '.join(allowed)}")
    return value


def _entity_params(value: str, legacy_type: str) -> dict[str, Any]:
    entity_uuid, legacy_id = normalize.entity_id(value)
    return {"entity_uuid": entity_uuid, "legacy_id": legacy_id, "legacy_type": legacy_type}


@router.get("/revision")
async def revision(request: Request) -> JSONResponse:
    """Опубликованная ревизия — та же, по которой собираются ответы кэша.

    Next ключует свои ответы этим числом. Пока оно читалось из базы и
    менялось каждые полторы секунды, ключ фронтенда не повторялся, и каждый
    просмотр заново спрашивал у API и ревизию, и данные. Окно удержания
    делает его устойчивым; сам ответ по-прежнему не кэшируется у клиента.
    """
    revision, committed_at = await published_revision(
        request.app.state.db, request.app.state.cache,
    )
    return JSONResponse(
        {
            "datasetRevision": revision,
            "asOf": _iso(committed_at) if committed_at else None,
            "representationVersion": public_representation_version(),
        },
        headers=NO_STORE,
    )


@router.get("/overview")
async def overview(
    request: Request,
    platform: str = Query("all"),
    period: str = Query("1d"),
    q: str = Query(""),
    sort: str = Query("anomalies"),
    direction: str | None = Query(None),
    limit: int = Query(50),
    cursor: str | None = Query(None),
) -> Response:
    query = normalize.overview_query(platform, period, q, sort, direction)
    page_size = normalize.limit(limit)
    after_id = normalize.cursor(cursor)

    # Статус развёртывания — часть представления: он меняется без новой
    # ревизии базы, поэтому входит и в ключ кэша, и в валидатор.
    integration_status = provider_status(query.platform) if query.platform != "all" else "unknown"
    integration_warning = provider_warning(query.platform) if query.platform != "all" else None

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        rows = await db.fetch_all(OVERVIEW, {
            "as_of": committed_at,
            "period": query.period,
            "platform": query.platform,
            "sort": query.sort,
            "direction": query.direction,
            "search": query.search,
            "after_id": after_id,
            # На одну карточку больше, чтобы узнать, есть ли следующая страница.
            "fetch_limit": page_size + 1,
        })

        cards: list[dict[str, Any]] = []
        accounts: dict[Any, list[dict[str, Any]]] = {}
        for row in rows:
            entity = row["entity_id"]
            if entity not in accounts:
                accounts[entity] = []
                cards.append(row)
            if row["account_id"] is not None:
                accounts[entity].append(overview_account(row))

        has_more = len(cards) > page_size
        visible = cards[:page_size]
        next_cursor = encode_cursor(str(visible[-1]["entity_id"])) if has_more and visible else None

        return {
            "items": [overview_row(card, accounts[card["entity_id"]], revision) for card in visible],
            "nextCursor": next_cursor,
            "datasetRevision": revision,
            "asOf": _iso(committed_at),
            "integrationStatus": integration_status,
            "integrationWarning": integration_warning,
        }

    return await serve(request, "overview", {
        "platform": query.platform, "period": query.period, "q": query.search,
        "sort": query.sort, "direction": query.direction, "limit": page_size,
        "cursor": after_id or "", "integrationStatus": integration_status,
        "integrationWarning": integration_warning or "",
    }, OVERVIEW_TAGS, build)


def activity_body(period: str, revision: int, rows: list[dict[str, Any]],
                  waves: list[dict[str, Any]]) -> dict[str, Any]:
    institutions = {}
    stats = []
    estimates = {(r["institution_id"], r["platform"]): r["waves"] for r in waves}
    for row in rows:
        iid = row["id"]
        institutions[iid] = {
            "institutionId": str(iid), "legacyId": row["legacy_id"],
            "name": row["canonical_name"], "shortName": row["short_name"],
        }
        platform = row["platform"]
        if platform is None:
            continue
        total = row["views"]
        adjusted = None if total is None else max(0, total - estimates.get((iid, platform), 0))
        stats.append({
            "institutionId": str(iid), "platform": platform, "posts": row["posts"],
            "viewsTotal": total, "viewsAdjusted": adjusted, "reactionsTotal": row["reactions"],
            "previousViewsTotal": row["previous_views"], "previousReactionsTotal": row["previous_reactions"],
        })
    return {"period": period, "datasetRevision": revision, "asOf": rows[0]["finish"].isoformat(),
            "institutions": list(institutions.values()), "stats": stats}


@router.get("/overview/activity")
async def overview_activity(request: Request, period: str = Query("7d")) -> Response:
    if period not in ("7d", "30d"):
        raise BadRequest("period должен быть 7d или 30d")
    days = 7 if period == "7d" else 30
    show_waves = os.environ.get("ANOMALY_REPORT_VISIBLE", "true").strip().lower() != "false"

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        rows = await db.fetch_all(ACTIVITY, {"period": period, "days": days})
        if not rows or rows[0]["finish"] is None:
            raise ApiProblem(503, "Service Unavailable", "Сводка обзора ещё не рассчитана")
        waves = await db.fetch_all(ACTIVITY_WAVES, {
            "finish": rows[0]["finish"], "days": days,
        }) if show_waves else []
        return activity_body(period, revision, rows, waves)

    return await serve(request, "overview-activity", {"period": period, "waves": show_waves},
                       OVERVIEW_TAGS | {"catalog"}, build)


@router.get("/institutions/{legacyId}")
async def institution(
    legacyId: str,
    request: Request,
    platform: str = Query("all"),
    period: str = Query("1d"),
) -> Response:
    resolved_platform = normalize.platform(platform)
    resolved_period = normalize.period(period)
    entity_uuid, legacy_id = normalize.entity_id(legacyId)
    if entity_uuid is not None:
        raise BadRequest("для учреждения требуется положительный legacy id")

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        row = await request.app.state.db.fetch_one(details.INSTITUTION, {
            "legacy_id": legacy_id, "platform": resolved_platform,
            "period": resolved_period, "revision": revision, "as_of": committed_at,
        })
        if row is None:
            raise NotFound(f"учреждение {legacy_id} не найдено")
        return dto.institution(row, resolved_platform, resolved_period, revision)

    return await serve(request, "institution", {
        "legacyId": legacy_id, "platform": resolved_platform, "period": resolved_period,
    }, DETAIL_TAGS, build)


def _pinned_revision(value: int | None, cursor: str | None = None) -> int | None:
    """Снимок, по которому собирать ответ, если его придётся собирать.

    Продолжение списка по курсору обязано собираться по ревизии курсора,
    иначе он будет отвергнут как устаревший. Явная ревизия нужна, чтобы
    соседние запросы страницы собирались по одному снимку; готовый ответ
    кэша при этом отдаётся и по другой ревизии — расхождение в минуту экран
    не меняет.
    """
    from_cursor = normalize.cursor_revision(cursor)
    if from_cursor is not None:
        return from_cursor
    if value is None:
        return None
    if value < 1:
        raise BadRequest("ревизия набора данных должна быть положительной")
    return value


@router.get("/accounts/{legacyId}")
async def account(
    legacyId: str,
    request: Request,
    legacyType: str = Query("platform_accounts"),
    revision: int | None = Query(None),
) -> Response:
    resolved_type = _legacy_type(legacyType, ("channels", "platform_accounts"))
    identity = _entity_params(legacyId, resolved_type)

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        row = await db.fetch_one(details.ACCOUNT, {**identity, "as_of": committed_at})
        if row is None:
            raise NotFound(f"аккаунт {legacyId} не найден")
        stats_row = await db.fetch_one(details.ACCOUNT_STATS, {
            "account_id": row["account_id"], "institution_id": row["institution_id"],
            "platform": row["platform"], "days": request.app.state.settings.retention_days,
            "as_of": committed_at,
        })
        daily = await db.fetch_all(details.ACCOUNT_DAILY, {
            "account_id": row["account_id"], "as_of": committed_at, "span": WEEK_SPAN,
        }) if stats_row else []
        stats = dto.account_stats(stats_row, revision, committed_at,
                                  dto.account_daily(list(daily))) if stats_row else None
        return dto.account(row, revision, stats)

    return await serve(request, "account", {
        "id": legacyId.lower(), "legacyType": resolved_type,
    }, DETAIL_TAGS, build, _pinned_revision(revision), aliases=_account_aliases)


# Неделя — семь полных дней и сегодняшние сутки; месяц — тридцать и сегодня.
WEEK_SPAN = 7
DAILY_SPANS = (7, 30)


@router.get("/accounts/{accountId}/daily-series")
async def account_daily_series(
    accountId: str,
    request: Request,
    days: int = Query(30),
) -> Response:
    """Дни аккаунта для переключателя «7 д / 30 д»; неделя приходит и в карточке аккаунта."""
    if days not in DAILY_SPANS:
        raise BadRequest("days должен быть 7 или 30")
    try:
        account_id = uuid.UUID(accountId)
    except ValueError as error:
        raise BadRequest("accountId должен быть UUID") from error

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        rows = await db.fetch_all(details.ACCOUNT_DAILY, {
            "account_id": account_id, "as_of": committed_at, "span": days,
        })
        return {"accountId": str(account_id), "days": days, "datasetRevision": revision,
                "points": dto.account_daily(list(rows))}

    return await serve(request, "account-daily-series", {"id": str(account_id), "days": str(days)},
                       DETAIL_TAGS, build)


def _account_aliases(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Все запросы, на которые годится эта карточка.

    Тело каноническое и не зависит от того, по какому идентификатору её
    спросили. Страница аккаунта спрашивает по UUID, страница поста — по legacy
    id; без псевдонимов карточку, самую дорогую из ответов, собирали дважды.
    """
    aliases = [{"id": str(body["accountId"]).lower(), "legacyType": "platform_accounts"}]
    if body.get("platformAccountLegacyId") is not None:
        aliases.append({"id": str(body["platformAccountLegacyId"]),
                        "legacyType": "platform_accounts"})
    if body.get("channelLegacyId") is not None:
        aliases.append({"id": str(body["channelLegacyId"]), "legacyType": "channels"})
    return aliases


@router.get("/publications/{legacyId}")
async def publication(
    legacyId: str,
    request: Request,
    legacyType: str = Query("posts"),
    revision: int | None = Query(None),
) -> Response:
    resolved_type = _legacy_type(legacyType, ("posts", "platform_posts"))
    identity = _entity_params(legacyId, resolved_type)

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        row = await request.app.state.db.fetch_one(
            details.PUBLICATION, {**identity, "as_of": committed_at})
        if row is None:
            raise NotFound(f"публикация {legacyId} не найдена")
        return dto.publication(row, revision)

    return await serve(request, "publication", {
        "id": legacyId.lower(), "legacyType": resolved_type,
    }, DETAIL_TAGS, build, _pinned_revision(revision))


@router.get("/institutions/{legacyId}/accounts")
async def institution_accounts(
    legacyId: str,
    request: Request,
    platform: str = Query("all"),
    limit: int = Query(50),
    cursor: str | None = Query(None),
    revision: int | None = Query(None),
) -> Response:
    resolved_platform = normalize.platform(platform)
    page_size = normalize.limit(limit)
    entity_uuid, legacy_id = normalize.entity_id(legacyId)
    if entity_uuid is not None:
        raise BadRequest("для учреждения требуется положительный legacy id")
    dimensions = f"institution-accounts:{legacy_id}:{resolved_platform}"

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        exists = await db.fetch_one(details.INSTITUTION, {
            "legacy_id": legacy_id, "platform": resolved_platform, "period": "1d",
            "revision": revision, "as_of": committed_at,
        })
        if exists is None:
            raise NotFound(f"учреждение {legacy_id} не найдено")
        after_id = normalize.scoped_cursor(cursor, revision, dimensions)
        sql_params = {
            "legacy_id": legacy_id, "platform": resolved_platform,
            "after_id": after_id, "fetch_limit": page_size + 1, "as_of": committed_at,
        }
        rows = await db.fetch_all(details.INSTITUTION_ACCOUNTS, sql_params)
        total = await db.fetch_value(details.INSTITUTION_ACCOUNT_COUNT, sql_params)
        has_more = len(rows) > page_size
        visible = rows[:page_size]
        next_cursor = normalize.encode_scoped_cursor(
            str(visible[-1]["id"]) if has_more and visible else None, revision, dimensions)
        return {
            "items": [dto.account(row, revision) for row in visible],
            "nextCursor": next_cursor, "legacyTotalAccountCount": total or 0,
            "datasetRevision": revision, "asOf": _iso(committed_at),
        }

    return await serve(request, "institution-accounts", {
        "legacyId": legacy_id, "platform": resolved_platform,
        "limit": page_size, "cursor": cursor or "",
    }, DETAIL_TAGS, build, _pinned_revision(revision, cursor))


@router.get("/accounts/{legacyId}/publications")
async def account_publications(
    legacyId: str,
    request: Request,
    legacyType: str = Query("platform_accounts"),
    limit: int = Query(50),
    cursor: str | None = Query(None),
    revision: int | None = Query(None),
    day: date | None = Query(None),
) -> Response:
    resolved_type = _legacy_type(legacyType, ("channels", "platform_accounts"))
    page_size = normalize.limit(limit)
    identity = _entity_params(legacyId, resolved_type)

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        account_row = await db.fetch_one(details.ACCOUNT, {**identity, "as_of": committed_at})
        if account_row is None:
            raise NotFound(f"аккаунт {legacyId} не найден")
        today = committed_at.astimezone(ZoneInfo("Europe/Moscow")).date()
        # День выбирают на графике аккаунта: неделя или месяц и сегодняшние сутки.
        if day is not None and not today - timedelta(days=max(DAILY_SPANS)) <= day <= today:
            raise BadRequest("day должен входить в последние 30 московских суток или сегодняшние")
        dimensions = f"account-publications:{account_row['account_id']}:{day.isoformat() if day else '-'}"
        after_id = normalize.scoped_cursor(cursor, revision, dimensions)
        publication_type = "posts" if account_row["platform"] == "telegram" else "platform_posts"
        rows = await db.fetch_all(details.ACCOUNT_PUBLICATIONS, {
            "account_id": account_row["account_id"], "publication_legacy_type": publication_type,
            "after_id": after_id, "fetch_limit": page_size + 1, "as_of": committed_at,
            "growth_day": day,
        })
        has_more = len(rows) > page_size
        visible = rows[:page_size]
        next_cursor = normalize.encode_scoped_cursor(
            str(visible[-1]["publication_id"]) if has_more and visible else None,
            revision, dimensions)
        return {"items": [dto.publication_list_item(row) for row in visible],
                "nextCursor": next_cursor, "datasetRevision": revision,
                "asOf": _iso(committed_at)}

    return await serve(request, "account-publications", {
        "id": legacyId.lower(), "legacyType": resolved_type,
        "limit": page_size, "cursor": cursor or "", "day": day.isoformat() if day else "",
    }, DETAIL_TAGS, build, _pinned_revision(revision, cursor))


@router.get("/publications/{legacyId}/history")
async def publication_history(
    legacyId: str,
    request: Request,
    legacyType: str = Query("posts"),
    limit: int = Query(200),
    cursor: str | None = Query(None),
) -> Response:
    resolved_type = _legacy_type(legacyType, ("posts", "platform_posts"))
    requested_size = normalize.limit(limit, default=200, maximum=3000)
    # Схема ответа ограничивает items двумя тысячами, хотя параметр исторически
    # допускает 3000. Больший запрос остаётся валидным и получает продолжение.
    page_size = min(requested_size, 2000)
    identity = _entity_params(legacyId, resolved_type)

    async def build(revision: int, committed_at: Any) -> dict[str, Any]:
        db: Database = request.app.state.db
        publication_row = await db.fetch_one(
            details.PUBLICATION, {**identity, "as_of": committed_at})
        if publication_row is None:
            raise NotFound(f"публикация {legacyId} не найдена")
        publication_id = publication_row["publication_id"]
        canonical_type = publication_row["entity_type"]
        dimensions = f"publication-history:{publication_id}"
        cursor_id = normalize.scoped_cursor(cursor, revision, dimensions)
        after_snapshot_id = None
        if cursor_id is not None:
            after_snapshot_id = snapshot_from_cursor(cursor_id)
            if after_snapshot_id is None:
                raise BadRequest("курсор истории повреждён")
        published_month = publication_row["published_at"].date().replace(day=1)
        # Первая страница поста с законченным сбором — из готовой выдачи
        # (миграция 0043), если снимки с тех пор не менялись: живой расчёт
        # стоит около секунды базы, а роботы открывают каждый пост по разу.
        stored = None if cursor_id is not None else await db.fetch_one(details.STORED_HISTORY, {
            "publication_id": publication_id, "published_month": published_month,
        })
        if stored is not None:
            ready = json.loads(zlib.decompress(stored["payload"]))
            has_more = len(ready) > page_size
            items = ready[:page_size]
            coverage_from = items[-1]["observedAt"] if items else publication_row["published_at"]
            last_snapshot = int(items[-1]["snapshotId"]) if has_more and items else None
        else:
            rows = await db.fetch_all(details.HISTORY, {
                "publication_id": publication_id, "published_month": published_month,
                "as_of": committed_at, "after_snapshot_id": after_snapshot_id,
                "fetch_limit": page_size + 1,
            })
            has_more = len(rows) > page_size
            visible = rows[:page_size]
            items = [dto.history_snapshot(row) for row in visible]
            coverage_from = visible[-1]["observed_at"] if visible else publication_row["published_at"]
            last_snapshot = int(visible[-1]["snapshot_id"]) if has_more and visible else None
        coverage_from_dt, coverage_through_dt = _coverage_bounds(
            coverage_from, publication_row, committed_at,
        )
        coverage_row = await db.fetch_one(details.COLLECTOR_COVERAGE, {
            "publication_id": publication_id,
            "from_at": coverage_from_dt,
            "as_of": coverage_through_dt,
            "expected_interval_seconds": COLLECTOR_INTERVAL_SECONDS[publication_row["platform"]],
        })
        cursor_uuid = snapshot_cursor(last_snapshot) if last_snapshot is not None else None
        neighbours = await db.fetch_one(details.NEIGHBOURS, {
            "publication_id": publication_id, "legacy_type": canonical_type,
        })
        return {
            "publication": dto.publication(publication_row, revision),
            "items": items,
            "collectorCoverage": dto.collector_coverage(coverage_row),
            "previousLegacyId": neighbours["previous"] if neighbours else None,
            "nextLegacyId": neighbours["next"] if neighbours else None,
            "archivedText": None,
            "nextCursor": normalize.encode_scoped_cursor(cursor_uuid, revision, dimensions),
            "datasetRevision": revision, "asOf": _iso(committed_at),
        }

    return await serve(request, "publication-history", {
        "id": legacyId.lower(), "legacyType": resolved_type,
        "limit": page_size, "cursor": cursor or "",
    }, DETAIL_TAGS, build, _pinned_revision(None, cursor))
