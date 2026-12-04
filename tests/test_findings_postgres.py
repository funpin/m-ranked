# tests/test_findings_postgres.py
"""SQL «Находок» на одноразовой базе со всеми миграциями; без неё пропускается.

База создаётся по шагам из плана (mranked_findings_it). Каждый тест строит
свой вуз и аккаунт, поэтому тесты независимы и не чистят за собой.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from uuid import uuid4

import pytest

from api.findings import (
    ANOMALOUS_MIN_LEVEL, COMMENT_NORM_FLOOR, FINDING_MIN_COMMENTS, FINDING_MIN_INDEX, FINDING_MIN_INTERACTIONS,
    FINDING_MIN_SHARES, FINDING_MIN_VIEWS, FINDINGS_PERIOD_DAYS, INTERACTION_NORM_FLOOR, MIN_NORM_SAMPLE,
    NORM_WINDOW_DAYS, PAGE_CAP, SHARE_NORM_FLOOR, TOP_REACTIONS, VIEW_NORM_FLOOR, index, norm,
)
from api.findings_norms import serializable
from api.routes.statistics import _like_pattern
from api.sql import findings as sql

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

AS_OF = datetime(2026, 9, 27, 12, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def dsn() -> str:
    value = os.environ.get("MRANKED_FINDINGS_TEST_DSN", "")
    if not value:
        pytest.skip("MRANKED_FINDINGS_TEST_DSN is required")
    if "findings_it" not in value or not any(host in value for host in ("127.0.0.1", "localhost")):
        raise AssertionError("findings integration test requires the disposable local findings_it database")
    return value


def _connect(dsn: str):
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


class World:
    """Вуз с одним аккаунтом и постами, у которых заданы точки по часам."""

    def __init__(self, dsn: str, platform: str = "vk", name: str | None = None) -> None:
        self.dsn, self.platform = dsn, platform
        self.institution, self.account = uuid4(), uuid4()
        with _connect(dsn) as connection:
            self.legacy_id = connection.execute(
                "SELECT coalesce(max(legacy_id),0)+1 AS id FROM catalog.legacy_entity_alias "
                "WHERE entity_type='institutions'").fetchone()["id"]
            connection.execute("INSERT INTO catalog.institution(id,canonical_name,short_name) VALUES (%s,%s,%s)",
                               (self.institution, name or f"Вуз {self.legacy_id}", f"В{self.legacy_id}"))
            connection.execute("INSERT INTO catalog.legacy_entity_alias(entity_type,legacy_id,target_uuid) "
                               "VALUES ('institutions',%s,%s)", (self.legacy_id, self.institution))
            connection.execute("""
                INSERT INTO catalog.platform_account(id,institution_id,platform,canonical_external_id,access_mode)
                VALUES (%s,%s,%s,%s,'public_web')""",
                (self.account, self.institution, platform, f"findings-{self.account}"))

    def post(self, published_at: datetime, points: dict[int, tuple[int | None, ...]],
             *, level: int | None = None, recheck_to: int | None = None,
             publication_type: str = "photo", external_id: str | None = None,
             signals: list[dict] | None = None,
             episode_reactions: int | None = None, episode_views: int | None = None,
             account_discounted_reactions: int | None = None, discounted_views: int | None = None,
             promotion_kind: str | None = None, promotion_meta: dict | None = None):
        """points: час -> (просмотры, реакции[, комментарии[, репосты]])."""
        publication = uuid4()
        with _connect(self.dsn) as connection:
            connection.execute("""
                INSERT INTO ingest.publication(id,primary_account_id,published_at,discovered_at,publication_type,history_completeness)
                VALUES (%s,%s,%s,%s,%s,'complete')""",
                (publication, self.account, published_at, published_at, publication_type))
            if external_id:
                connection.execute("""
                    INSERT INTO ingest.publication_identity(publication_id,platform_account_id,role,external_id,public_url)
                    VALUES (%s,%s,'primary',%s,%s)""", (publication, self.account, external_id, f"https://vk.com/wall{external_id}"))
            for hour, values in points.items():
                views, reactions, comments, shares = (tuple(values) + (None, None))[:4]
                connection.execute("""
                    INSERT INTO analytics.publication_checkpoint(
                      publication_id,hour_offset,observed_at,views_count,reactions_count,comments_count,shares_count)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (publication, hour, published_at + timedelta(hours=hour), views, reactions, comments, shares))
            has_state = (level is not None or episode_reactions is not None or episode_views is not None
                         or account_discounted_reactions is not None or discounted_views is not None
                         or promotion_kind is not None)
            if has_state:
                effective = 0 if level is None else level
                analyzed = published_at + timedelta(hours=30)
                discounted_reactions = max(episode_reactions or 0, account_discounted_reactions or 0) or None
                discounted_views_full = max(episode_views or 0, discounted_views or 0) or None
                connection.execute("""
                    INSERT INTO analytics.post_anomaly_state(
                      publication_id,published_at,level,analyzed_at,next_due_at,signals,
                      episode_reactions,episode_views,account_discounted_reactions,discounted_views,
                      discounted_reactions,discounted_views_full,promotion_kind,promotion_meta)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (publication, published_at, effective, analyzed, analyzed, Jsonb(signals or []),
                     episode_reactions, episode_views, account_discounted_reactions, discounted_views,
                     discounted_reactions, discounted_views_full,
                     promotion_kind, Jsonb(promotion_meta) if promotion_meta is not None else None))
                if recheck_to is not None:
                    connection.execute("""
                        INSERT INTO analytics.post_anomaly_context_recheck(
                          publication_id,source_analyzed_at,source_level,effective_level,method_version,reason,evidence)
                        VALUES (%s,%s,%s,%s,'test','fixture','{}')""", (publication, analyzed, effective, recheck_to))
        return publication

    def latest_snapshot(self, publication, published_at: datetime, *,
                        views: int | None = None, reactions: int | None = None,
                        comments: int | None = None, shares: int | None = None) -> None:
        """Снимок поста со счётчиками; publication_latest заполняет триггер."""
        observed = published_at + timedelta(hours=30)
        month = published_at.astimezone(timezone.utc).date().replace(day=1)
        with _connect(self.dsn) as connection:
            if connection.execute("SELECT max(id) AS id FROM analytics.dataset_revision").fetchone()["id"] is None:
                connection.execute("INSERT INTO analytics.dataset_revision(cause,correlation_id) "
                                   "VALUES ('ingestion',gen_random_uuid())")
            run_id = uuid4()
            connection.execute("""
                INSERT INTO ingest.collection_run(id,platform,partition_key,collector_version,started_at,status,correlation_id)
                VALUES (%s,%s,'findings','integration',%s,'succeeded',gen_random_uuid())""",
                (run_id, self.platform, observed - timedelta(minutes=1)))
            connection.execute("SELECT ops_and_admin.ensure_publication_metric_partition(%s)", (month,))
            connection.execute("""
                INSERT INTO ingest.publication_metric_snapshot(
                  published_month,publication_id,collection_run_id,observed_at,age_seconds,sampling_bucket,
                  views_count,reactions_count,comments_count,shares_count,quality,source_fingerprint,collected_at,
                  views_quality,reactions_quality,comments_quality,shares_quality)
                VALUES (%s,%s,%s,%s,%s,0,%s,%s,%s,%s,'exact',%s,%s,%s,%s,%s,%s)""",
                (month, publication, run_id, observed, 30 * 3600,
                 views, reactions, comments, shares, uuid4().hex, observed,
                 "exact" if views is not None else None,
                 "exact" if reactions is not None else None,
                 "exact" if comments is not None else None,
                 "exact" if shares is not None else None))

    def reaction_breakdown(self, publication, published_at: datetime, breakdown: dict[str, int]) -> None:
        """Снимок поста с разбивкой реакций; publication_latest заполняет триггер."""
        observed = published_at + timedelta(hours=30)
        month = published_at.astimezone(timezone.utc).date().replace(day=1)
        with _connect(self.dsn) as connection:
            if connection.execute("SELECT max(id) AS id FROM analytics.dataset_revision").fetchone()["id"] is None:
                connection.execute("INSERT INTO analytics.dataset_revision(cause,correlation_id) "
                                   "VALUES ('ingestion',gen_random_uuid())")
            run_id = uuid4()
            connection.execute("""
                INSERT INTO ingest.collection_run(id,platform,partition_key,collector_version,started_at,status,correlation_id)
                VALUES (%s,%s,'findings','integration',%s,'succeeded',gen_random_uuid())""",
                (run_id, self.platform, observed - timedelta(minutes=1)))
            connection.execute("SELECT ops_and_admin.ensure_publication_metric_partition(%s)", (month,))
            # Разбивка принимается только вместе со своим снимком: одна транзакция.
            with connection.transaction():
                snapshot = connection.execute("""
                    INSERT INTO ingest.publication_metric_snapshot(
                      published_month,publication_id,collection_run_id,observed_at,age_seconds,sampling_bucket,
                      views_count,reactions_count,quality,source_fingerprint,collected_at,views_quality,reactions_quality)
                    VALUES (%s,%s,%s,%s,%s,0,1000,%s,'exact',%s,%s,'exact','exact') RETURNING id""",
                    (month, publication, run_id, observed, 30 * 3600, sum(breakdown.values()),
                     uuid4().hex, observed)).fetchone()["id"]
                for key, count in breakdown.items():
                    connection.execute("""
                        INSERT INTO ingest.reaction_breakdown(snapshot_published_month,snapshot_id,reaction_key,reaction_count)
                        VALUES (%s,%s,%s,%s)""", (month, snapshot, key, count))

    def finding(self, kind: str = "late_growth", status: int = 2, members=()) -> None:
        """Аккаунтная находка аккаунта этого вуза."""
        with _connect(self.dsn) as connection:
            connection.execute("""
                INSERT INTO analytics.account_anomaly_finding(
                  account_id,kind,platform,status,window_start,window_end,metrics,members,method_version)
                VALUES (%s,%s,%s,%s,'2026-08-28','2026-09-27','{}',%s::uuid[],'test')""",
                (self.account, kind, self.platform, status, list(members)))

    def baseline(self, count: int = MIN_NORM_SAMPLE, views: int = 1000, reactions: int = 20,
                 days_ago: int = 20) -> None:
        for number in range(count):
            self.post(AS_OF - timedelta(days=days_ago, minutes=number), {24: (views, reactions)})


def run(dsn: str, world: World | None = None, **overrides) -> list[dict]:
    params = {
        "as_of": AS_OF, "period_days": 7,
        "platform": "all", "institution_legacy_id": world.legacy_id if world else None,
        "types": [], "q": "", "search_pattern": "%", "username_pattern": "%",
        "min_sample": MIN_NORM_SAMPLE, "interaction_floor": INTERACTION_NORM_FLOOR,
        "view_floor": VIEW_NORM_FLOOR, "mode": "institution" if world else "all",
        "min_index": FINDING_MIN_INDEX, "min_interactions": FINDING_MIN_INTERACTIONS,
        "min_views": FINDING_MIN_VIEWS,
        "sort": "strong_lift", "direction": "desc", "exclude_anomalies": True,
        "group": "none", "cap": PAGE_CAP, "comment_floor": COMMENT_NORM_FLOOR,
        "share_floor": SHARE_NORM_FLOOR, "min_comments": FINDING_MIN_COMMENTS,
        "min_shares": FINDING_MIN_SHARES, "top_reactions": TOP_REACTIONS, "clean": False, "promotion": "all",
    }
    params.update(overrides)
    with _connect(dsn) as connection:
        # Как в маршруте: нормы — отдельным запросом, в FINDINGS — параметром.
        norms = serializable(connection.execute(sql.NORMS, {
            "as_of": params["as_of"], "norm_days": NORM_WINDOW_DAYS}).fetchall())
        return connection.execute(sql.FINDINGS, params | {"norms": Jsonb(norms)}).fetchall()


def posts(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["publication_id"] is not None]


def test_index_matches_reference_on_24h_point(dsn) -> None:
    world = World(dsn)
    world.baseline(views=1000, reactions=20)
    target = world.post(AS_OF - timedelta(days=2), {24: (3000, 90)}, external_id="-1_7")
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    interaction_norm, sample = norm([20] * MIN_NORM_SAMPLE + [90])
    assert row["age_hours"] == 24 and row["preliminary"] is False
    assert row["interactions"] == 90 and row["views"] == 3000
    assert Decimal(str(row["interaction_norm"])) == interaction_norm
    assert row["interaction_index"] == index(90, interaction_norm, sample, INTERACTION_NORM_FLOOR)
    assert row["erv"] == Decimal(90) * 100 / Decimal(3000)
    assert row["external_id"] == "-1_7"


def test_young_post_uses_latest_point_and_is_preliminary(dsn) -> None:
    world = World(dsn)
    for number in range(MIN_NORM_SAMPLE):
        world.post(AS_OF - timedelta(days=10, minutes=number), {6: (400, 10), 24: (900, 20)})
    young = world.post(AS_OF - timedelta(hours=7), {1: (50, 1), 6: (800, 30)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == young)
    assert row["age_hours"] == 6 and row["preliminary"] is True
    assert row["interaction_index"] == Decimal(30) / Decimal(10)


def test_gap_at_24h_falls_back_without_preliminary(dsn) -> None:
    world = World(dsn)
    for number in range(MIN_NORM_SAMPLE):
        world.post(AS_OF - timedelta(days=10, minutes=number), {12: (500, 10), 24: (900, 20)})
    gapped = world.post(AS_OF - timedelta(days=3), {12: (700, 25), 24: (None, None)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == gapped)
    assert row["age_hours"] == 12 and row["preliminary"] is False


def test_norm_excludes_level_two_and_three_but_recheck_restores(dsn) -> None:
    world = World(dsn)
    world.baseline(reactions=20)
    for number in range(MIN_NORM_SAMPLE + 2):  # more level-3 posts than baseline: inclusion would shift the median
        world.post(AS_OF - timedelta(days=15, minutes=number), {24: (1000, 900)}, level=3)
    restored = world.post(AS_OF - timedelta(days=1), {24: (1000, 60)}, level=2, recheck_to=1)
    hidden = world.post(AS_OF - timedelta(days=1, hours=1), {24: (1000, 80)}, level=2)
    rows = run(dsn, world, mode="all")
    mine = posts(rows)
    assert {row["publication_id"] for row in mine} == {restored}
    assert Decimal(str(mine[0]["interaction_norm"])) == Decimal(20)
    assert mine[0]["norm_sample"] == MIN_NORM_SAMPLE + 1  # baseline + restored; level 2/3 excluded
    assert rows[0]["hidden_anomalous"] == 1
    included = posts(run(dsn, world, exclude_anomalies=False))
    assert hidden in {row["publication_id"] for row in included}
    assert included[0]["hidden_anomalous"] == 0


def test_small_history_has_no_index_and_sorts_last(dsn) -> None:
    world = World(dsn)
    world.baseline(count=MIN_NORM_SAMPLE - 2)
    world.post(AS_OF - timedelta(days=1), {24: (1000, 500)})
    rows = posts(run(dsn, world))
    assert rows and all(row["interaction_index"] is None for row in rows[-1:])
    assert not posts(run(dsn, world, mode="all", institution_legacy_id=None, platform="vk",
                         q=f"В{world.legacy_id}", search_pattern=f"%в{world.legacy_id}%",
                         username_pattern=f"%в{world.legacy_id}%"))


def test_floors_prevent_noise_on_tiny_norms(dsn) -> None:
    world = World(dsn)
    world.baseline(views=10, reactions=1)
    target = world.post(AS_OF - timedelta(days=1), {24: (100, 10)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert row["interaction_index"] == Decimal(10) / Decimal(INTERACTION_NORM_FLOOR)
    assert row["view_index"] == Decimal(100) / Decimal(VIEW_NORM_FLOOR)


def test_max_counts_only_reactions(dsn) -> None:
    world = World(dsn, platform="max")
    world.baseline(reactions=10)
    target = world.post(AS_OF - timedelta(days=1), {24: (1000, 40)})
    with _connect(dsn) as connection:
        connection.execute("UPDATE analytics.publication_checkpoint SET comments_count=500, shares_count=500 "
                           "WHERE publication_id=%s", (target,))
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert row["interactions"] == 40


def test_type_filter_folds_rare_types_into_other(dsn) -> None:
    world = World(dsn)
    world.baseline()
    poll = world.post(AS_OF - timedelta(days=1), {24: (1000, 30)}, publication_type="poll")
    video = world.post(AS_OF - timedelta(days=1), {24: (1000, 30)}, publication_type="video")
    assert {row["publication_id"] for row in posts(run(dsn, world, types=["other"]))} == {poll}
    assert {row["publication_id"] for row in posts(run(dsn, world, types=["video"]))} == {video}


def test_search_treats_wildcards_literally(dsn) -> None:
    world = World(dsn, name="Институт 50%_проверки")
    world.baseline()
    world.post(AS_OF - timedelta(days=1), {24: (1000, 60)})
    pattern = _like_pattern("50%_")
    found = posts(run(dsn, world, q="50%_", search_pattern=pattern, username_pattern=pattern))
    assert found
    other = _like_pattern("50xx")
    assert not posts(run(dsn, world, q="50xx", search_pattern=other, username_pattern=other))


def test_group_mode_returns_top_three_per_institution(dsn) -> None:
    world = World(dsn)
    world.baseline()
    for reactions in (40, 50, 60, 70):
        world.post(AS_OF - timedelta(days=1, minutes=reactions), {24: (1000, reactions)})
    rows = [row for row in posts(run(dsn, None, group="institution"))
            if row["institution_legacy_id"] == world.legacy_id]
    assert [row["interactions"] for row in rows] == [70, 60, 50]
    assert {row["institution_finding_count"] for row in rows} == {4}


def test_empty_result_still_returns_summary_row(dsn) -> None:
    world = World(dsn)
    rows = run(dsn, world, period_days=1)
    assert len(rows) == 1 and rows[0]["publication_id"] is None
    assert rows[0]["hidden_anomalous"] == 0


def test_institutions_list_has_legacy_ids(dsn) -> None:
    world = World(dsn)
    with _connect(dsn) as connection:
        rows = connection.execute(sql.INSTITUTIONS).fetchall()
    assert any(row["legacy_id"] == world.legacy_id for row in rows)


def test_checkpoint_after_as_of_is_ignored(dsn) -> None:
    world = World(dsn)
    for number in range(MIN_NORM_SAMPLE):
        world.post(AS_OF - timedelta(days=10, minutes=number), {6: (400, 10), 24: (900, 20)})
    # Пост восьмичасовой на момент as_of: точка 24-го часа ещё не наступила.
    young = world.post(AS_OF - timedelta(hours=8), {6: (800, 30), 24: (5000, 400)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == young)
    assert row["age_hours"] == 6 and row["interactions"] == 30 and row["preliminary"] is True


def test_norm_sample_counts_interaction_norm_posts(dsn) -> None:
    world = World(dsn)
    world.baseline(reactions=20)
    # Без просмотров: в норму взаимодействий пост входит, в норму просмотров — нет.
    for number in range(3):
        world.post(AS_OF - timedelta(days=12, minutes=number), {24: (None, 20)})
    target = world.post(AS_OF - timedelta(days=1), {24: (1000, 60)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert row["norm_sample"] == MIN_NORM_SAMPLE + 3 + 1


def test_comment_and_share_indexes_drive_their_own_feed(dsn) -> None:
    world = World(dsn, platform="vk")
    for number in range(MIN_NORM_SAMPLE):
        world.post(AS_OF - timedelta(days=12, minutes=number), {24: (1000, 20, 4, 3)})
    discussed = world.post(AS_OF - timedelta(days=1), {24: (1000, 20, 12, 3)})
    shared = world.post(AS_OF - timedelta(days=1, hours=2), {24: (1000, 20, 4, 15)})
    rows = {row["publication_id"]: row for row in posts(run(dsn, world))}
    assert rows[discussed]["comment_index"] == Decimal(12) / Decimal(4)
    assert rows[shared]["share_index"] == Decimal(15) / Decimal(3)
    feed = lambda sort: {row["publication_id"] for row in posts(run(
        dsn, None, sort=sort, q=f"В{world.legacy_id}", search_pattern=f"%в{world.legacy_id}%",
        username_pattern=f"%в{world.legacy_id}%"))}
    # Лайков у обоих как обычно: в ленту взаимодействий не попадают,
    # а по репостам — попадают.
    assert feed("interaction_index") == set()
    assert feed("share_index") == {shared}


def test_comment_index_ignores_platforms_without_comments(dsn) -> None:
    world = World(dsn, platform="max")
    for number in range(MIN_NORM_SAMPLE):
        world.post(AS_OF - timedelta(days=12, minutes=number), {24: (1000, 20, 4, 3)})
    target = world.post(AS_OF - timedelta(days=1), {24: (1000, 20, 40, 30)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert row["comment_index"] is None and row["share_index"] is None
    assert row["comments"] is None and row["shares"] is None


def test_curve_has_post_and_norm_values_by_hour(dsn) -> None:
    world = World(dsn)
    for number in range(MIN_NORM_SAMPLE):
        world.post(AS_OF - timedelta(days=12, minutes=number), {1: (100, 2), 6: (400, 8), 24: (900, 20)})
    target = world.post(AS_OF - timedelta(days=1, hours=2), {1: (300, 10), 6: (900, 30), 24: (2000, 60)})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert row["post_curve"] == {"1": 10, "6": 30, "24": 60}
    assert {hour: float(value) for hour, value in row["norm_curve"].items()} == {"1": 2.0, "6": 8.0, "24": 20.0}


def test_top_reactions_come_from_latest_snapshot(dsn) -> None:
    world = World(dsn, platform="telegram")
    world.baseline()
    published = AS_OF - timedelta(days=1, hours=3)
    target = world.post(published, {24: (1000, 60)})
    other = world.post(AS_OF - timedelta(days=2), {24: (1000, 60)})
    world.reaction_breakdown(target, published, {"👍": 5, "🔥": 30, "custom:5064709487953183440": 12, "❤": 20})
    row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert row["top_reactions"] == [
        {"reaction": "🔥", "count": 30}, {"reaction": "❤", "count": 20},
        {"reaction": "custom:5064709487953183440", "count": 12}][:TOP_REACTIONS]
    plain = next(row for row in posts(run(dsn, world)) if row["publication_id"] == other)
    assert plain["top_reactions"] is None


def anomalous(dsn: str, world: World | None = None, **overrides) -> list[dict]:
    params = {
        "as_of": AS_OF, "period_days": 7, "platform": "all",
        "institution_legacy_id": world.legacy_id if world else None,
        "types": [], "q": "", "search_pattern": "%", "username_pattern": "%",
        "min_level": ANOMALOUS_MIN_LEVEL, "sort": "anomaly", "direction": "desc",
        "group": "none", "cap": PAGE_CAP, "clean": False, "promotion": "all", "source": "all",
    } | overrides
    with _connect(dsn) as connection:
        return connection.execute(sql.ANOMALOUS, params).fetchall()


def _signal(share: float | None, growth: float, pattern: int = 9, metric: str = "reactions",
            strength: float = 0.8) -> dict:
    render = {} if share is None else {"episodeShare": share, "episodeGrowth": growth}
    return {"pattern": pattern, "title": "Рывок", "metric": metric, "strength": strength, "render": render}


def test_findings_carry_account_findings_and_clean_hides_persistent(dsn) -> None:
    flagged, plain = World(dsn), World(dsn)
    flagged.finding("late_growth", 2)
    flagged.finding("early_pack", 1)
    for world in (flagged, plain):
        world.baseline()
        world.post(AS_OF - timedelta(days=1), {24: (1000, 90)})
    rows = {row["institution_legacy_id"]: row for row in posts(run(dsn, None))
            if row["institution_legacy_id"] in (flagged.legacy_id, plain.legacy_id)}
    assert rows[flagged.legacy_id]["persistent_findings"] is True
    assert [item["kind"] for item in rows[flagged.legacy_id]["account_findings"]] == ["late_growth", "early_pack"]
    assert rows[plain.legacy_id]["account_findings"] is None and rows[plain.legacy_id]["persistent_findings"] is False
    clean = run(dsn, None, clean=True)
    kept = {row["institution_legacy_id"] for row in posts(clean)}
    assert flagged.legacy_id not in kept and plain.legacy_id in kept
    assert clean[0]["hidden_by_findings"] >= 1
    assert run(dsn, flagged)[0]["hidden_by_findings"] == 1


def test_promotion_marks_posts_filters_them_and_stays_off_the_account_flag(dsn) -> None:
    world = World(dsn)
    world.baseline()
    promoted = world.post(AS_OF - timedelta(days=1), {24: (1000, 90)})
    plain = world.post(AS_OF - timedelta(days=2), {24: (1000, 90)})
    level = world.post(AS_OF - timedelta(days=1, hours=1), {24: (1000, 20)}, level=2, signals=[_signal(0.4, 50)])
    world.finding("promotion", 1, members=[promoted, level])
    rows = {row["publication_id"]: row for row in posts(run(dsn, world))}
    assert rows[promoted]["promotion"] is True and rows[plain]["promotion"] is False
    # «Похоже на продвижение» — пометка поста, не находка аккаунта.
    assert rows[promoted]["account_findings"] is None and rows[promoted]["persistent_findings"] is False
    assert {row["publication_id"] for row in posts(run(dsn, world, promotion="only"))} == {promoted}
    assert promoted not in {row["publication_id"] for row in posts(run(dsn, world, promotion="hide"))}
    ranked = {row["publication_id"]: row for row in posts(anomalous(dsn, world))}
    assert ranked[level]["promotion"] is True
    assert {row["publication_id"] for row in posts(anomalous(dsn, world, promotion="hide"))}.isdisjoint({level})


def test_status_one_finding_is_not_hidden(dsn) -> None:
    world = World(dsn)
    world.finding("early_pack", 1)
    world.baseline()
    target = world.post(AS_OF - timedelta(days=1), {24: (1000, 90)})
    assert target in {row["publication_id"] for row in posts(run(dsn, world, clean=True))}


def test_anomalous_ranks_by_level_then_share(dsn) -> None:
    world = World(dsn)
    small = world.post(AS_OF - timedelta(days=1), {24: (1000, 20)}, level=3, signals=[_signal(0.2, 50)])
    big = world.post(AS_OF - timedelta(days=2), {24: (1000, 20)}, level=2,
                     signals=[_signal(0.9, 80), _signal(0.1, 5, pattern=2, metric="views")])
    large = world.post(AS_OF - timedelta(days=3), {24: (1000, 20)}, level=3, signals=[_signal(0.7, 500)])
    unscored = world.post(AS_OF - timedelta(days=3, hours=1), {24: (1000, 20)}, level=3, signals=[_signal(None, 0)])
    world.post(AS_OF - timedelta(days=1), {24: (1000, 20)}, level=1, signals=[_signal(0.99, 900)])
    rows = posts(anomalous(dsn, world))
    assert [row["publication_id"] for row in rows] == [large, small, unscored, big]
    top = rows[-1]
    assert top["anomaly_share"] == 0.9 and top["anomaly_metric"] == "reactions" and top["anomaly_pattern"] == 9
    assert len(top["anomaly_signals"]) == 2
    by_date = posts(anomalous(dsn, world, sort="published_at"))
    assert [row["publication_id"] for row in by_date] == [small, big, large, unscored]


def test_anomalous_respects_recheck_and_clean(dsn) -> None:
    world = World(dsn)
    lowered = world.post(AS_OF - timedelta(days=1), {24: (1000, 20)}, level=2, recheck_to=1, signals=[_signal(0.5, 10)])
    kept = world.post(AS_OF - timedelta(days=1, hours=2), {24: (1000, 20)}, level=2, signals=[_signal(0.5, 10)])
    assert [row["publication_id"] for row in posts(anomalous(dsn, world))] == [kept]
    world.finding("view_waves", 2)
    rows = anomalous(dsn, world, clean=True)
    assert not posts(rows) and rows[0]["hidden_by_findings"] == 1
    assert lowered not in {row["publication_id"] for row in posts(anomalous(dsn, world))}


def test_norms_returns_p95_for_interactions_and_views(dsn) -> None:
    world = World(dsn, platform="vk")
    # 21 пост: значения 1..21 для реакций и 100..2100 для просмотров; L2 исключается из нормы.
    for value in range(1, 22):
        world.post(AS_OF - timedelta(days=10, minutes=value), {24: (value * 100, value)})
    world.post(AS_OF - timedelta(days=9), {24: (999_999, 99_999)}, level=2)

    with _connect(dsn) as connection:
        norm_rows = connection.execute(sql.NORMS, {
            "as_of": AS_OF, "norm_days": NORM_WINDOW_DAYS,
        }).fetchall()
    mine = next(row for row in norm_rows if row["account_id"] == world.account and row["hour_offset"] == 24)
    # 21 элемент [1..21]: p95 индекс 0.95 * 20 = 19 -> значение 20; для [100..2100] -> 2000.
    assert mine["interaction_sample"] == 21
    assert mine["interaction_norm"] == pytest.approx(11.0)
    assert mine["interaction_p95"] == pytest.approx(20.0)
    assert mine["view_norm"] == pytest.approx(1100.0)
    assert mine["view_p95"] == pytest.approx(2000.0)

    target = world.post(AS_OF - timedelta(days=1), {24: (4000, 40)})
    finding_row = next(row for row in posts(run(dsn, world)) if row["publication_id"] == target)
    assert finding_row["interaction_p95"] is not None and finding_row["view_p95"] is not None

    # Обратная совместимость: кэш норм без interaction_p95 / view_p95 не падает и даёт NULL.
    legacy_norms = [{
        "account_id": str(world.account), "hour_offset": 24,
        "interaction_sample": 21, "interaction_norm": 11.0,
        "view_sample": 21, "view_norm": 1100.0,
        "comment_sample": 0, "comment_norm": None,
        "share_sample": 0, "share_norm": None,
    }]
    with _connect(dsn) as connection:
        compat_rows = connection.execute(sql.FINDINGS, {
            "as_of": AS_OF, "period_days": 7, "norms": Jsonb(legacy_norms),
            "platform": "all", "institution_legacy_id": world.legacy_id, "types": [], "q": "",
            "search_pattern": "%", "username_pattern": "%",
            "min_sample": MIN_NORM_SAMPLE, "interaction_floor": INTERACTION_NORM_FLOOR,
            "view_floor": VIEW_NORM_FLOOR, "mode": "institution",
            "min_index": FINDING_MIN_INDEX, "min_interactions": FINDING_MIN_INTERACTIONS,
            "min_views": FINDING_MIN_VIEWS, "sort": "strong_lift", "direction": "desc",
            "exclude_anomalies": True, "group": "none", "cap": PAGE_CAP,
            "comment_floor": COMMENT_NORM_FLOOR, "share_floor": SHARE_NORM_FLOOR,
            "min_comments": FINDING_MIN_COMMENTS, "min_shares": FINDING_MIN_SHARES,
            "top_reactions": TOP_REACTIONS, "clean": False, "promotion": "all",
        }).fetchall()
    compat = next(row for row in posts(compat_rows) if row["publication_id"] == target)
    assert compat["interaction_p95"] is None and compat["view_p95"] is None


def test_strong_lift_ranks_high_volume_university_above_tiny_baseline(dsn) -> None:
    tag = f"sl-{uuid4().hex[:8]}"
    tiny = World(dsn, name=f"Малый {tag}")
    big = World(dsn, name=f"Большой {tag}")
    tiny.baseline(views=100, reactions=5)
    big.baseline(views=5000, reactions=150)

    tiny_post = tiny.post(AS_OF - timedelta(days=1), {24: (200, 30)})
    big_post = big.post(AS_OF - timedelta(days=1, minutes=5), {24: (10000, 600)})

    pattern = _like_pattern(tag)
    by_lift = posts(run(dsn, None, sort="strong_lift", q=tag, search_pattern=pattern, username_pattern=pattern))
    assert [row["publication_id"] for row in by_lift] == [big_post, tiny_post]

    by_index = posts(run(dsn, None, sort="interaction_index", q=tag, search_pattern=pattern, username_pattern=pattern))
    assert [row["publication_id"] for row in by_index] == [tiny_post, big_post]


def test_view_index_sort_uses_views_eligibility_not_interactions(dsn) -> None:
    tag = f"vi-{uuid4().hex[:8]}"
    world = World(dsn, name=f"Охват {tag}")
    world.baseline(views=100, reactions=20)
    # interaction_index = 24/20 = 1.2 (< 1.5), зато view_index = 400/100 = 4.0 и views = 400 >= 100.
    views_hit = world.post(AS_OF - timedelta(days=1), {24: (400, 24)})

    low_views_world = World(dsn, name=f"Шум {tag}")
    low_views_world.baseline(views=10, reactions=20)
    # view_index = 80/50 = 1.6 >= 1.5, но views = 80 < FINDING_MIN_VIEWS (100) — не должен попадать.
    too_small_views = low_views_world.post(AS_OF - timedelta(days=1, minutes=5), {24: (80, 20)})

    pattern = _like_pattern(tag)
    query = lambda sort: {row["publication_id"] for row in posts(run(
        dsn, None, sort=sort, q=tag, search_pattern=pattern, username_pattern=pattern))}
    assert query("strong_lift") == set()
    assert query("view_index") == {views_hit}
    assert query("views24") == {views_hit}
    assert too_small_views not in query("view_index")


def test_anomalous_sorts_by_discounted_reactions_and_views_full_with_fallback(dsn) -> None:
    world = World(dsn, platform="vk")
    p_high_r = world.post(AS_OF - timedelta(days=1), {24: (10000, 600)}, level=3,
                          episode_reactions=300, episode_views=500, signals=[_signal(0.3, 100)])
    world.latest_snapshot(p_high_r, AS_OF - timedelta(days=1), views=10000, reactions=600)

    p_high_share_v = world.post(AS_OF - timedelta(days=1, hours=1), {24: (4000, 100)}, level=3,
                                episode_reactions=100, episode_views=2000, signals=[_signal(0.5, 50)])
    world.latest_snapshot(p_high_share_v, AS_OF - timedelta(days=1, hours=1), views=4000, reactions=100)

    p_acct_only = world.post(AS_OF - timedelta(days=1, hours=2), {24: (1000, 0)}, level=2,
                             account_discounted_reactions=150, signals=[_signal(0.2, 20)])
    world.latest_snapshot(p_acct_only, AS_OF - timedelta(days=1, hours=2), views=0, reactions=0)

    p_unbackfilled = world.post(AS_OF - timedelta(days=1, hours=3), {24: (500, 80)}, level=3,
                                signals=[_signal(0.4, 80, metric="reactions")])
    world.latest_snapshot(p_unbackfilled, AS_OF - timedelta(days=1, hours=3), views=0, reactions=0)

    by_dr = {row["publication_id"]: row for row in posts(anomalous(dsn, world, sort="discounted_reactions"))}
    assert [row["publication_id"] for row in posts(anomalous(dsn, world, sort="discounted_reactions"))] == [
        p_high_r, p_acct_only, p_high_share_v, p_unbackfilled]
    # Нулевой знаменатель даёт NULL share без ошибки деления на ноль; непосчитанный пост фоллбэчит anomaly_growth.
    assert by_dr[p_acct_only]["discounted_reactions"] == 150
    assert by_dr[p_acct_only]["discounted_reactions_share"] is None
    assert by_dr[p_unbackfilled]["discounted_reactions"] is None
    assert by_dr[p_unbackfilled]["discounted_views"] is None
    assert by_dr[p_unbackfilled]["discounted_reactions_share"] is None
    assert by_dr[p_unbackfilled]["anomaly_growth"] == 80

    by_share = [row["publication_id"] for row in posts(anomalous(dsn, world, sort="discounted_reactions_share"))]
    assert by_share[:2] == [p_high_share_v, p_high_r]

    by_views = [row["publication_id"] for row in posts(anomalous(dsn, world, sort="discounted_views"))]
    assert by_views[:2] == [p_high_share_v, p_high_r]


def test_anomalous_source_account_pattern_includes_level0_members_and_respects_organized_response(dsn) -> None:
    tag = f"src-{uuid4().hex[:8]}"
    org_world = World(dsn, platform="vk", name=f"Орг {tag}")
    plain_world = World(dsn, platform="vk", name=f"Мех {tag}")

    p_early = org_world.post(AS_OF - timedelta(days=1), {24: (1000, 60)}, level=0, account_discounted_reactions=40)
    org_world.latest_snapshot(p_early, AS_OF - timedelta(days=1), views=1000, reactions=60)
    p_sync_exempt = org_world.post(AS_OF - timedelta(days=1, hours=1), {24: (1000, 60)}, level=0)
    p_early_resp_exempt = org_world.post(AS_OF - timedelta(days=1, hours=2), {24: (1000, 60)}, level=0)
    p_status1 = org_world.post(AS_OF - timedelta(days=1, hours=3), {24: (1000, 60)}, level=0)
    p_level2 = org_world.post(AS_OF - timedelta(days=1, hours=4), {24: (1000, 80)}, level=2,
                              episode_reactions=50, signals=[_signal(0.6, 50)])
    org_world.latest_snapshot(p_level2, AS_OF - timedelta(days=1, hours=4), views=1000, reactions=80)

    org_world.finding("organized_response", 1, members=[p_sync_exempt, p_early_resp_exempt])
    org_world.finding("early_pack", 2, members=[p_early])
    org_world.finding("synchronous_waves", 2, members=[p_sync_exempt])
    org_world.finding("early_response", 2, members=[p_early_resp_exempt])
    org_world.finding("late_growth", 1, members=[p_status1])

    p_sync_active = plain_world.post(AS_OF - timedelta(days=1, hours=5), {24: (1000, 50)}, level=0,
                                     account_discounted_reactions=30)
    plain_world.latest_snapshot(p_sync_active, AS_OF - timedelta(days=1, hours=5), views=1000, reactions=50)
    plain_world.finding("synchronous_waves", 2, members=[p_sync_active])

    pattern = _like_pattern(tag)
    fetch = lambda source: posts(anomalous(
        dsn, None, source=source, q=tag, search_pattern=pattern, username_pattern=pattern))

    only_pattern = {row["publication_id"]: row for row in fetch("account_pattern")}
    assert set(only_pattern) == {p_early, p_sync_active}
    assert only_pattern[p_early]["account_pattern_kinds"] == ["early_pack"]
    assert only_pattern[p_sync_active]["account_pattern_kinds"] == ["synchronous_waves"]

    only_post = {row["publication_id"] for row in fetch("post")}
    assert only_post == {p_level2}

    all_rows = fetch("all")
    assert {row["publication_id"] for row in all_rows} == {p_level2, p_early, p_sync_active}
    # По умолчанию (sort=anomaly): L2 пост выше L0 постов по схеме аккаунта.
    assert all_rows[0]["publication_id"] == p_level2

    # В FINDINGS (above_norm) account_pattern_kinds тоже уважает правило organized_response.
    org_world.baseline(views=1000, reactions=20)
    plain_world.baseline(views=1000, reactions=20)
    findings_rows = {row["publication_id"]: row for row in posts(run(
        dsn, None, q=tag, search_pattern=pattern, username_pattern=pattern))}
    assert findings_rows[p_early]["account_pattern_kinds"] == ["early_pack"]
    assert findings_rows[p_sync_exempt]["account_pattern_kinds"] == []
    assert findings_rows[p_sync_active]["account_pattern_kinds"] == ["synchronous_waves"]


def test_findings_combines_post_level_and_account_level_promotion_with_default_all(dsn) -> None:
    world = World(dsn, platform="vk")
    world.baseline(views=1000, reactions=20)
    acct_promo = world.post(AS_OF - timedelta(days=1), {24: (1000, 80)})
    post_promo = world.post(AS_OF - timedelta(days=1, hours=1), {24: (1000, 80)}, level=0,
                            promotion_kind="staircase", promotion_meta={"summary": "5 дн."})
    plain = world.post(AS_OF - timedelta(days=1, hours=2), {24: (1000, 80)}, level=0)
    world.finding("promotion", 1, members=[acct_promo])

    default_rows = {row["publication_id"]: row for row in posts(run(dsn, world))}
    assert set(default_rows) == {acct_promo, post_promo, plain}
    assert default_rows[acct_promo]["promotion"] is True
    assert default_rows[post_promo]["promotion"] is True
    assert default_rows[plain]["promotion"] is False

    assert {row["publication_id"] for row in posts(run(dsn, world, promotion="only"))} == {acct_promo, post_promo}
    assert {row["publication_id"] for row in posts(run(dsn, world, promotion="hide"))} == {plain}

    anom_promo = world.post(AS_OF - timedelta(days=1, hours=3), {24: (5000, 200)}, level=2,
                            promotion_kind="live_burst", promotion_meta={"summary": "Всплеск"},
                            signals=[_signal(0.4, 100)])
    anom_rows = {row["publication_id"]: row for row in posts(anomalous(dsn, world))}
    assert anom_rows[anom_promo]["promotion"] is True
    assert anom_promo in {row["publication_id"] for row in posts(anomalous(dsn, world, promotion="only"))}
    assert anom_promo not in {row["publication_id"] for row in posts(anomalous(dsn, world, promotion="hide"))}
