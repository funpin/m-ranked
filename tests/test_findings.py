from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from api import dto
from api.errors import BadRequest, NotFound
from api.findings import (
    ANOMALOUS_SORTS, ANOMALOUS_SOURCES, FINDING_MIN_INDEX, FINDING_MIN_VIEWS,
    INTERACTION_NORM_FLOOR, MECHANICAL_ACCOUNT_FINDINGS, MIN_NORM_SAMPLE,
    ORGANIZED_EXEMPT_KINDS, VIEW_NORM_FLOOR, index, is_finding, is_view_finding,
    norm, strong_lift, type_bucket,
)
from api.routes.findings import findings_body
from api.params import encode_scoped_cursor, findings_query, scoped_cursor


def test_norm_is_median_of_known_values_with_sample_size() -> None:
    assert norm([1, 3, None, 5]) == (Decimal("3"), 3)
    assert norm([2, 4]) == (Decimal("3"), 2)
    assert norm([None, None]) == (None, 0)


def test_index_needs_min_sample_and_floors_the_norm() -> None:
    ten = MIN_NORM_SAMPLE
    assert index(20, Decimal("10"), ten, INTERACTION_NORM_FLOOR) == Decimal("2")
    # Норма 2 ниже ограничения 5: делим на 5, а не на 2.
    assert index(10, Decimal("2"), ten, INTERACTION_NORM_FLOOR) == Decimal("2")
    assert index(100, Decimal("20"), ten, VIEW_NORM_FLOOR) == Decimal("2")
    assert index(20, Decimal("10"), ten - 1, INTERACTION_NORM_FLOOR) is None
    assert index(None, Decimal("10"), ten, INTERACTION_NORM_FLOOR) is None
    assert index(0, Decimal("10"), ten, INTERACTION_NORM_FLOOR) == Decimal("0")


def test_finding_threshold_needs_index_and_absolute_interactions() -> None:
    assert is_finding(FINDING_MIN_INDEX, 10)
    assert not is_finding(Decimal("1.49"), 100)
    assert not is_finding(Decimal("9"), 9)
    assert not is_finding(None, 100)
    assert not is_finding(Decimal("2"), None)


def test_publication_types_fold_into_five_buckets() -> None:
    assert [type_bucket(value) for value in ("text", "photo", "album", "video")] == [
        "text", "photo", "album", "video"]
    assert type_bucket("poll") == "other"
    assert type_bucket("share") == "other"


def _query(**overrides):
    values = {"mode": None, "institution": None, "platform": None, "period": None,
              "types": None, "sort": None, "direction": None, "group": None,
              "q": None, "anomalies": None, "clean": None}
    values.update(overrides)
    return findings_query(**values)


def test_findings_query_defaults() -> None:
    query = _query()
    assert (query.mode, query.institution, query.platform, query.period) == ("all", None, "all", "7d")
    assert (query.types, query.sort, query.direction, query.group) == ((), "strong_lift", "desc", "none")
    assert (query.search, query.anomalies, query.promotion, query.source) == ("", "exclude", "all", "all")


def test_findings_query_normalizes_aliases_and_type_order() -> None:
    query = _query(platform="tg", types=["video", "photo", "video"], q="  мгу ")
    assert query.platform == "telegram"
    assert query.types == ("photo", "video")
    assert query.search == "мгу"


@pytest.mark.parametrize("overrides, message", [
    ({"period": "3h"}, "период"),
    ({"platform": "ok"}, "платформа"),
    ({"sort": "erv"}, "сортировка"),
    ({"direction": "up"}, "направление"),
    ({"types": ["gif"]}, "тип"),
    ({"mode": "institution"}, "вуз"),
    ({"mode": "institution", "institution": "0"}, "вуз"),
    ({"mode": "institution", "institution": "99999999999999999999"}, "вуз"),
    ({"mode": "institution", "institution": str(1 << 63)}, "вуз"),
    ({"mode": "institution", "institution": "12", "group": "institution"}, "группировка"),
    ({"group": "platform"}, "группировка"),
    ({"anomalies": "hide"}, "anomalies"),
    ({"clean": "yes"}, "clean"),
    ({"sort": "anomaly"}, "сортировка"),
    ({"q": "a" * 201}, "200"),
])
def test_findings_query_rejects_unknown_values(overrides, message) -> None:
    with pytest.raises(BadRequest) as error:
        _query(**overrides)
    assert message in (error.value.detail or "")


def test_findings_cursor_is_bound_to_every_dimension() -> None:
    query = _query(mode="institution", institution="12", types=["photo"])
    cursor = encode_scoped_cursor("00000000-0000-4000-8000-000000000001", 5, "findings:" + query.dimensions)
    assert scoped_cursor(cursor, 5, "findings:" + query.dimensions)
    changed = _query(mode="institution", institution="12", types=["video"])
    with pytest.raises(BadRequest):
        scoped_cursor(cursor, 5, "findings:" + changed.dimensions)


def _row(number: int, institution: int = 1, **overrides) -> dict:
    row = {
        "publication_id": f"00000000-0000-4000-8000-{number:012d}",
        "institution_id": f"00000000-0000-4000-9000-{institution:012d}",
        "institution_legacy_id": institution, "institution_short_name": f"В{institution}",
        "institution_canonical_name": f"Вуз {institution}",
        "account_id": "00000000-0000-4000-a000-000000000001", "platform": "vk",
        "publication_type": "photo", "external_id": f"-1_{number}", "public_url": None,
        "published_at": datetime(2026, 9, 26, tzinfo=timezone.utc), "age_hours": 24,
        "preliminary": False, "interaction_index": Decimal("2.5"), "view_index": Decimal("1.2"),
        "interaction_norm": 20.0, "view_norm": 1000.0, "norm_sample": 12, "interactions": 50,
        "reactions": 40, "comments": 10, "shares": None, "views": 1200, "erv": Decimal("4.1666"),
        "level": None, "rank": number, "institution_rank": number,
        "institution_finding_count": 3, "total": 3, "hidden_anomalous": 2, "hidden_by_findings": 1,
        "account_findings": [{"kind": "late_growth", "status": 2}], "persistent_findings": True,
    }
    row.update(overrides)
    return row


def test_finding_dto_keeps_unknown_distinct_from_zero() -> None:
    result = dto.finding(_row(1, interactions=0, interaction_index=Decimal("0"), level=1))
    assert result["interactions"] == 0 and result["interactionIndex"] == 0.0
    assert result["anomalyLevel"] == 1 and result["publicationType"] == "photo"
    assert result["capabilities"] == {"reactions": True, "comments": True, "shares": True}
    unknown = dto.finding(_row(1, interactions=None, interaction_index=None, age_hours=None))
    assert unknown["interactions"] is None and unknown["interactionIndex"] is None
    assert unknown["ageHours"] is None


def test_findings_body_pages_list_and_reports_summary() -> None:
    query = _query()
    rows = [_row(number) for number in (1, 2, 3)]
    body = findings_body(query, rows, [], 2, None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")
    assert [item["externalId"] for item in body["items"]] == ["-1_1", "-1_2"]
    assert body["hasMore"] is True and body["nextCursor"]
    assert (body["total"], body["hiddenAnomalous"], body["groups"]) == (3, 2, [])
    assert body["hiddenByFindings"] == 1 and body["clean"] is False
    assert body["items"][0]["accountFindings"] == [{"kind": "late_growth", "status": 2}]


def test_findings_body_groups_by_institution_in_rank_order() -> None:
    query = _query(group="institution")
    rows = [_row(1, 2), _row(2, 1), _row(3, 2, institution_rank=2)]
    body = findings_body(query, rows, [], 50, None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")
    assert [group["institutionLegacyId"] for group in body["groups"]] == [2, 1]
    assert [len(group["items"]) for group in body["groups"]] == [2, 1]
    assert body["items"] == [] and body["nextCursor"] is None


def test_findings_body_handles_summary_only_row() -> None:
    empty = {key: None for key in _row(1)} | {"hidden_anomalous": 4, "hidden_by_findings": 0}
    body = findings_body(_query(), [empty], [], 50, None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")
    assert body["items"] == [] and body["total"] == 0 and body["hiddenAnomalous"] == 4


def test_findings_unknown_institution_is_404() -> None:
    query = _query(mode="institution", institution="404")
    with pytest.raises(NotFound):
        findings_body(query, [], [{"legacy_id": 1, "short_name": None, "canonical_name": "Вуз"}], 50,
                      None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")


def test_norms_cache_loads_once_per_ttl_and_serializes_ids() -> None:
    import asyncio
    from uuid import UUID
    from api.findings_norms import NormsCache
    now = [100.0]
    calls = []

    async def load():
        calls.append(now[0])
        return [{"account_id": UUID(int=1), "hour_offset": 24, "interaction_norm": 2.5}]

    cache = NormsCache(ttl_seconds=600, clock=lambda: now[0])

    async def scenario():
        first, second = await asyncio.gather(cache.get(load), cache.get(load))
        assert first == second == [{"account_id": "00000000-0000-0000-0000-000000000001",
                                    "hour_offset": 24, "interaction_norm": 2.5}]
        now[0] += 599
        await cache.get(load)
        now[0] += 2
        await cache.get(load)

    asyncio.run(scenario())
    assert calls == [100.0, 701.0]


def test_norms_cache_does_not_keep_a_failed_load() -> None:
    import asyncio
    from api.findings_norms import NormsCache
    cache = NormsCache()

    async def broken():
        raise RuntimeError("db down")

    async def good():
        return []

    async def scenario():
        with pytest.raises(RuntimeError):
            await cache.get(broken)
        assert await cache.get(good) == []

    asyncio.run(scenario())


def test_findings_query_promotion_filter() -> None:
    assert _query().promotion == "all"
    assert _query(promotion="only").promotion == "only" and _query(promotion="hide").promotion == "hide"
    assert len({_query(promotion=value).dimensions for value in ("all", "only", "hide")}) == 3
    assert _query(promotion="all").dimensions == _query().dimensions
    with pytest.raises(BadRequest):
        _query(promotion="yes")


def test_findings_query_clean_and_anomalous_view() -> None:
    assert _query(clean="1").clean is True and _query(clean="0").clean is False
    assert _query(clean="1").dimensions != _query().dimensions
    anomalous = _query(view="anomalous")
    assert anomalous.sort == "anomaly" and anomalous.source == "all"
    assert anomalous.dimensions != _query().dimensions
    assert _query(view="anomalous", sort="discounted_reactions").sort == "discounted_reactions"
    assert _query(view="anomalous", sort="discounted_reactions_share").sort == "discounted_reactions_share"
    assert _query(view="anomalous", sort="discounted_views").sort == "discounted_views"
    with pytest.raises(BadRequest):
        _query(view="anomalous", sort="interaction_index")
    with pytest.raises(BadRequest):
        _query(view="anomalous", source="invalid")


def _anomalous_row(number: int, **overrides) -> dict:
    row = {key: value for key, value in _row(number).items() if key not in {
        "age_hours", "preliminary", "interaction_index", "view_index", "interaction_norm",
        "view_norm", "norm_sample", "interactions", "erv", "hidden_anomalous"}}
    row.update({"level": 3, "anomaly_share": 0.83333, "anomaly_growth": 1000.4, "anomaly_metric": "views",
                "anomaly_pattern": 1, "anomaly_signals": [
                    {"pattern": 1, "title": "Линейная подача", "metric": "views", "strength": Decimal("0.95")}]})
    row.update(overrides)
    return row


def test_anomalous_body_has_its_own_rows_and_no_norm_fields() -> None:
    query = _query(view="anomalous")
    body = findings_body(query, [_anomalous_row(1), _anomalous_row(2, anomaly_share=None, anomaly_growth=None)],
                         [], 50, None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")
    first, second = body["items"]
    assert first["anomalyLevel"] == 3 and first["anomalyShare"] == 0.8333 and first["anomalyGrowth"] == 1000
    assert first["signals"] == [{"pattern": 1, "title": "Линейная подача", "metric": "views", "strength": 0.95}]
    assert second["anomalyShare"] is None and second["anomalyGrowth"] is None
    assert "hiddenAnomalous" not in body and "anomalies" not in body and body["sort"] == "anomaly"


def test_level_join_reads_only_columns_of_the_covering_index() -> None:
    # На проде строка состояния анализа весит ~2 КБ (признаки, качество,
    # хвост), а таблица — 441 МБ: полный проход по ней занимал половину
    # холодного запроса «Находок». Нормы и выдача берут из неё пять узких
    # полей; пока все они в индексе 0085, чтение идёт только по индексу.
    import re
    from pathlib import Path

    from api.sql import findings as sql

    migration = Path(__file__).resolve().parents[1] / "db/migrations/0085_post_anomaly_state_level_index.sql"
    definition = re.search(r"ON analytics\.post_anomaly_state\s*\((\w+)\)\s*INCLUDE\s*\(([^)]*)\)",
                           migration.read_text())
    assert definition is not None
    covered = {definition[1], *(column.strip() for column in definition[2].split(","))}
    for query in (sql.NORMS, sql.FINDINGS, sql.ANOMALOUS):
        assert set(re.findall(r"\bstate\.(\w+)", query)) <= covered


def test_legacy_sort_params_normalized_without_400() -> None:
    for legacy in ("comment_index", "erv24"):
        normalized = _query(sort=legacy)
        assert normalized.sort == "strong_lift"
        assert normalized.dimensions == _query(sort="strong_lift").dimensions

    assert _query(view="anomalous", sort="anomaly_volume").sort == "discounted_reactions"
    assert _query(view="anomalous", sort="anomaly_volume").dimensions == _query(
        view="anomalous", sort="discounted_reactions").dimensions
    assert _query(view="anomalous", sort="anomaly_share").sort == "discounted_reactions_share"
    assert _query(view="anomalous", sort="anomaly_share").dimensions == _query(
        view="anomalous", sort="discounted_reactions_share").dimensions

    cursor = encode_scoped_cursor(
        "00000000-0000-4000-8000-000000000001", 7, "findings:" + _query(sort="comment_index").dimensions)
    assert scoped_cursor(cursor, 7, "findings:" + _query(sort="strong_lift").dimensions)


def test_anomalous_source_dimensions_and_body_echo() -> None:
    assert ANOMALOUS_SOURCES == ("all", "post", "account_pattern")
    assert set(ANOMALOUS_SORTS) == {
        "anomaly", "discounted_reactions", "discounted_reactions_share", "discounted_views", "published_at"}
    assert _query(view="anomalous", source="all").dimensions == _query(view="anomalous").dimensions
    assert len({_query(view="anomalous", source=value).dimensions for value in ANOMALOUS_SOURCES}) == 3
    body = findings_body(_query(view="anomalous", source="account_pattern"), [_anomalous_row(1)],
                         [], 50, None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")
    assert body["source"] == "account_pattern"
    above = findings_body(_query(), [_row(1)], [], 50, None, 9, datetime(2026, 9, 27, tzinfo=timezone.utc), "d")
    assert "source" not in above


def test_strong_lift_and_view_finding_reference_and_finding_constants() -> None:
    from anomaly_analysis.v2 import account_findings as af

    assert FINDING_MIN_VIEWS == 100
    assert frozenset(MECHANICAL_ACCOUNT_FINDINGS) == af.MECHANICAL_ACCOUNT_FINDINGS
    assert frozenset(ORGANIZED_EXEMPT_KINDS) == af.ORGANIZED_EXEMPT_KINDS

    tiny = strong_lift(30, Decimal("5"), Decimal("6.0"))
    high = strong_lift(600, Decimal("150"), Decimal("4.0"))
    assert tiny is not None and high is not None and high > tiny
    assert strong_lift(20, Decimal("30"), Decimal("0.67")) == 0.0
    assert strong_lift(30, Decimal("5"), None) is None
    assert is_view_finding(Decimal("1.5"), FINDING_MIN_VIEWS)
    assert not is_view_finding(Decimal("4.0"), FINDING_MIN_VIEWS - 1)
    assert not is_view_finding(Decimal("1.4"), 500)


def test_dto_exposes_v3_fields_and_keeps_backward_compatibility() -> None:
    row = _row(1, interaction_p95=45.5, view_p95=1800.0, account_pattern_kinds=["early_pack", "late_growth"])
    mapped = dto.finding(row)
    assert mapped["interactionP95"] == 45.5
    assert mapped["viewP95"] == 1800
    assert mapped["accountPatternKinds"] == ["early_pack", "late_growth"]

    legacy_mapped = dto.finding(_row(1))
    assert legacy_mapped["interactionP95"] is None
    assert legacy_mapped["viewP95"] is None
    assert legacy_mapped["accountPatternKinds"] == []

    anom = dto.anomalous_post(_anomalous_row(
        1, level=0, discounted_reactions=120, discounted_reactions_share=0.43219,
        discounted_views=2500, discounted_views_share=0.25, account_pattern_kinds=["early_pack"]))
    assert anom["anomalyLevel"] == 0
    assert anom["discountedReactions"] == 120
    assert anom["discountedReactionsShare"] == 0.4322
    assert anom["discountedViews"] == 2500
    assert anom["discountedViewsShare"] == 0.25
    assert anom["accountPatternKinds"] == ["early_pack"]

    anom_legacy = dto.anomalous_post(_anomalous_row(1, discounted_reactions=0, discounted_views=None))
    assert anom_legacy["discountedReactions"] == 0
    assert anom_legacy["discountedReactionsShare"] is None
    assert anom_legacy["discountedViews"] is None
    assert anom_legacy["discountedViewsShare"] is None
    assert anom_legacy["accountPatternKinds"] == []


def test_norms_cache_preserves_p95_fields() -> None:
    import asyncio
    from uuid import UUID
    from api.findings_norms import NormsCache

    async def load():
        return [{
            "account_id": UUID(int=2), "hour_offset": 24,
            "interaction_norm": 10.0, "interaction_p95": 42.5,
            "view_norm": 500.0, "view_p95": 1950.0,
        }]

    cache = NormsCache()
    loaded = asyncio.run(cache.get(load))
    assert loaded == [{
        "account_id": "00000000-0000-0000-0000-000000000002", "hour_offset": 24,
        "interaction_norm": 10.0, "interaction_p95": 42.5,
        "view_norm": 500.0, "view_p95": 1950.0,
    }]


def test_findings_cursor_pagination_across_sorts() -> None:
    rows = [_row(number) for number in (1, 2, 3, 4)]
    for sort in ("strong_lift", "view_index", "views24"):
        query = _query(sort=sort)
        dims = f"findings:{query.dimensions}:2"
        page1 = findings_body(query, rows, [], 2, None, 11, datetime(2026, 9, 27, tzinfo=timezone.utc), dims)
        assert [item["externalId"] for item in page1["items"]] == ["-1_1", "-1_2"]
        assert page1["hasMore"] is True and page1["nextCursor"] is not None
        after_id = scoped_cursor(page1["nextCursor"], 11, dims)
        page2 = findings_body(query, rows, [], 2, after_id, 11, datetime(2026, 9, 27, tzinfo=timezone.utc), dims)
        assert [item["externalId"] for item in page2["items"]] == ["-1_3", "-1_4"]
        assert page2["hasMore"] is False and page2["nextCursor"] is None

    anom_rows = [_anomalous_row(number) for number in (1, 2, 3)]
    for sort in ("anomaly", "discounted_reactions", "discounted_reactions_share", "discounted_views", "published_at"):
        query = _query(view="anomalous", sort=sort, source="account_pattern")
        dims = f"findings:{query.dimensions}:2"
        page1 = findings_body(query, anom_rows, [], 2, None, 11, datetime(2026, 9, 27, tzinfo=timezone.utc), dims)
        assert [item["externalId"] for item in page1["items"]] == ["-1_1", "-1_2"]
        assert page1["hasMore"] is True and page1["nextCursor"] is not None
        after_id = scoped_cursor(page1["nextCursor"], 11, dims)
        page2 = findings_body(query, anom_rows, [], 2, after_id, 11, datetime(2026, 9, 27, tzinfo=timezone.utc), dims)
        assert [item["externalId"] for item in page2["items"]] == ["-1_3"]
        assert page2["hasMore"] is False and page2["nextCursor"] is None


def test_findings_routes_normalize_legacy_sorts_pass_params_and_match_contract() -> None:
    import json
    import pathlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012
    import yaml

    from api.cache import ResponseCache
    from api.config import Settings
    from api.errors import ApiProblem, handle
    from api.routes import findings as findings_route
    from api.sql import findings as sql

    contract = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1]
                               / "contracts/openapi/m-ranked-v1.yaml").read_text(encoding="utf-8"))
    registry = Registry().with_resource(
        "urn:contract", Resource.from_contents(contract, default_specification=DRAFT202012))

    def validate(body: dict, schema_name: str) -> None:
        schema = {"$ref": f"urn:contract#/components/schemas/{schema_name}"}
        errors = list(Draft202012Validator(schema, registry=registry).iter_errors(body))
        assert not errors, [f"{list(error.path)}: {error.message}" for error in errors]

    seen_params: list[tuple[str, dict]] = []

    class FakeDb:
        async def fetch_one(self, _query, _params=None):
            return {"id": 42, "committed_at": datetime(2026, 9, 27, tzinfo=timezone.utc)}

        async def fetch_all_hash_joined(self, query, params=None):
            if query is sql.NORMS:
                return [{"account_id": "00000000-0000-4000-a000-000000000001", "hour_offset": 24,
                         "interaction_sample": 12, "interaction_norm": 20.0, "interaction_p95": 45.0,
                         "view_sample": 12, "view_norm": 1000.0, "view_p95": 2200.0,
                         "comment_sample": 12, "comment_norm": 5.0, "share_sample": 12, "share_norm": 2.0}]
            seen_params.append(("findings" if query is sql.FINDINGS else "anomalous", dict(params or {})))
            if query is sql.FINDINGS:
                return [_row(1, interaction_p95=45.0, view_p95=2200.0, account_pattern_kinds=["early_pack"],
                             promotion=True)]
            return [_anomalous_row(1, level=0, discounted_reactions=90, discounted_reactions_share=0.3,
                                   discounted_views=None, discounted_views_share=None,
                                   account_pattern_kinds=["early_pack"], promotion=False)]

        async def fetch_all(self, _query, _params=None):
            return [{"legacy_id": 1, "short_name": "В1", "canonical_name": "Вуз 1"}]

    app = FastAPI()
    app.add_exception_handler(ApiProblem, handle)
    app.include_router(findings_route.router)
    app.state.db = FakeDb()
    app.state.cache = ResponseCache(64, 600, 60, fresh_seconds=60, revision_hold_seconds=60)
    app.state.settings = Settings()

    with TestClient(app) as client:
        r_comment = client.get("/api/v1/findings?sort=comment_index")
        r_erv = client.get("/api/v1/findings?sort=erv24")
        r_strong = client.get("/api/v1/findings?sort=strong_lift")
        assert r_comment.status_code == 200 and r_erv.status_code == 200 and r_strong.status_code == 200
        assert r_comment.headers["etag"] == r_erv.headers["etag"] == r_strong.headers["etag"]
        body_f = r_comment.json()
        validate(body_f, "Findings")
        assert body_f["sort"] == "strong_lift"
        assert body_f["promotion"] == "all"
        assert body_f["items"][0]["interactionP95"] == 45
        assert body_f["items"][0]["accountPatternKinds"] == ["early_pack"]

        r_vol = client.get("/api/v1/findings/anomalous?sort=anomaly_volume&source=account_pattern")
        r_dr = client.get("/api/v1/findings/anomalous?sort=discounted_reactions&source=account_pattern")
        r_share = client.get("/api/v1/findings/anomalous?sort=anomaly_share")
        assert r_vol.status_code == 200 and r_dr.status_code == 200 and r_share.status_code == 200
        assert r_vol.headers["etag"] == r_dr.headers["etag"]
        body_a = r_vol.json()
        validate(body_a, "AnomalousFindings")
        assert body_a["sort"] == "discounted_reactions"
        assert body_a["source"] == "account_pattern"
        assert body_a["items"][0]["anomalyLevel"] == 0
        assert body_a["items"][0]["discountedReactions"] == 90
        assert body_a["items"][0]["accountPatternKinds"] == ["early_pack"]
        assert r_share.json()["sort"] == "discounted_reactions_share"
        assert r_share.json()["source"] == "all"

    findings_calls = [p for kind, p in seen_params if kind == "findings"]
    assert findings_calls and findings_calls[0]["min_views"] == FINDING_MIN_VIEWS
    assert findings_calls[0]["sort"] == "strong_lift" and findings_calls[0]["promotion"] == "all"
    anom_calls = [p for kind, p in seen_params if kind == "anomalous"]
    assert anom_calls[0]["source"] == "account_pattern" and anom_calls[0]["sort"] == "discounted_reactions"
    assert anom_calls[1]["source"] == "all" and anom_calls[1]["sort"] == "discounted_reactions_share"
