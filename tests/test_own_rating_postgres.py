"""«Наш рейтинг» в базе: строка формулы, агрегат аккаунтов, выбор снимка месяца.

Применить 0084, 0093, 0094 и 0095 к одноразовой базе «Находок»; без неё пропускается.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from api import own_rating as own
from api.sql import own_rating as sql
from test_findings_postgres import World, _connect, dsn  # noqa: F401 — фикстура dsn
from test_rating_forecast_postgres import clean, latest, payload, record  # noqa: F401 — фикстура clean

NOV = (datetime(2026, 10, 31, 21, tzinfo=timezone.utc), datetime(2026, 11, 30, 21, tzinfo=timezone.utc))


def test_own_formula_matches_the_python_definition(dsn):
    with _connect(dsn) as connection:
        row = connection.execute("SELECT definition, status, source_hash FROM rating.formula_definition "
                                 "WHERE formula_key=%s AND version=1", (own.FORMULA_KEY,)).fetchone()
    assert row["status"] == "published" and row["definition"] == own.FORMULA_V1
    canonical = json.dumps(own.FORMULA_V1, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert row["source_hash"] == hashlib.sha256(canonical.encode()).hexdigest()


def test_own_formula_v2_matches_the_python_definition(dsn):
    with _connect(dsn) as connection:
        row = connection.execute("SELECT definition, status, source_hash FROM rating.formula_definition "
                                 "WHERE formula_key=%s AND version=2", (own.FORMULA_KEY,)).fetchone()
    assert row is not None and row["status"] == "published" and row["definition"] == own.FORMULA_V2
    canonical = json.dumps(own.FORMULA_V2, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert row["source_hash"] == hashlib.sha256(canonical.encode()).hexdigest()


def accounts(dsn, window_end=NOV[1], mature_before=NOV[1], role="api_read"):
    with _connect(dsn) as connection:
        if role:
            if not connection.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                pytest.skip(f"роль {role} не создана")
            connection.execute(f"SET ROLE {role}")
        return connection.execute(sql.OWN_ACCOUNTS, {"window_start": NOV[0], "window_end": window_end,
                                                     "mature_before": mature_before}).fetchall()


def mine(rows, world):
    return [row for row in rows if row["account_id"] == str(world.account)]


def test_accounts_count_days_packs_and_coverage_as_api_read(dsn):
    world = World(dsn, "telegram")
    with _connect(dsn) as connection:
        connection.execute("UPDATE catalog.platform_account SET created_at='2026-10-01' WHERE id=%s", (world.account,))
    day = datetime(2026, 11, 3, 9, tzinfo=timezone.utc)
    packed = world.post(day, {}, level=3)
    level2 = world.post(day + timedelta(hours=2), {}, level=2)
    rechecked = world.post(day + timedelta(days=2), {}, level=2)
    dismissed = world.post(day + timedelta(days=3), {}, level=3)
    world.post(datetime(2026, 10, 31, 20, 59, tzinfo=timezone.utc), {})  # 31 октября МСК
    latest(dsn, packed, 2000, 200)
    latest(dsn, level2, 1500, 150)
    latest(dsn, rechecked, 1000, 100)
    latest(dsn, dismissed, 1200, 120)
    with _connect(dsn) as connection:
        connection.execute(
            "UPDATE analytics.post_anomaly_state SET discounted_reactions=120, discounted_views_full=300 WHERE publication_id=%s",
            (packed,),
        )
        connection.execute(
            "UPDATE analytics.post_anomaly_state SET discounted_reactions=80, discounted_views_full=500 WHERE publication_id=%s",
            (level2,),
        )
        # Пост уровня 2, пониженный context_recheck до 1: постовые episode_* не списываются,
        # остаются только аккаунтные discounted_views=100 и account_discounted_reactions=20.
        connection.execute(
            "UPDATE analytics.post_anomaly_state "
            "SET analyzed_at=%s, discounted_views=100, discounted_views_full=500, "
            "    account_discounted_reactions=20, discounted_reactions=80 "
            "WHERE publication_id=%s",
            (day + timedelta(days=2, hours=1), rechecked),
        )
        connection.execute(
            "INSERT INTO analytics.post_anomaly_context_recheck "
            "(publication_id, source_analyzed_at, source_level, effective_level, method_version, reason, evidence) "
            "VALUES (%s, %s, 2, 1, 'recheck-v1', 'external_repost', '{}'::jsonb)",
            (rechecked, day + timedelta(days=2, hours=1)),
        )
        connection.execute(
            "UPDATE analytics.post_anomaly_state SET review_status='dismissed', "
            "discounted_reactions=120, discounted_views_full=1200 WHERE publication_id=%s",
            (dismissed,),
        )
    [row] = mine(accounts(dsn), world)
    assert (row["platform"], row["posts"], row["active_days"]) == ("telegram", 4, 3)
    assert row["covered_days"] == pytest.approx(30.0)
    assert (row["mature_posts"], row["mature_views"], row["mature_interactions"]) == (4, 5700, 570)
    # packed: 120r/300v, level2: 80r/500v, rechecked: 20r/100v, dismissed: 0 -> 220r / 900v.
    assert (row["mature_pack_reactions"], row["mature_pack_views"]) == (220, 900)
    assert row["has_organized_response"] is False


def test_accounts_v2_trimmed_views_fartail_and_organized_response_as_api_read(dsn):
    from psycopg.types.json import Jsonb

    world = World(dsn, "vk")
    small = World(dsn, "max")
    with _connect(dsn) as connection:
        connection.execute("UPDATE catalog.platform_account SET created_at='2026-10-01' WHERE id IN (%s, %s)",
                           (world.account, small.account))
    base = datetime(2026, 11, 2, 9, tzinfo=timezone.utc)
    # 10 постов: крайний минимум 100 и выброс 100 000 должны отброситься 10%-усечением (остаются 1000..1700).
    view_values = [100, 1000, 1100, 1200, 1300, 1400, 1500, 1600, 1700, 100_000]
    for idx, v in enumerate(view_values):
        pid = world.post(base + timedelta(days=idx), {})
        latest(dsn, pid, v, 30)
    # Малый аккаунт с 2 постами: floor(0.1 * 2) = 0 -> оба поста участвуют.
    for idx, v in enumerate((500, 1500)):
        pid = small.post(base + timedelta(days=idx), {})
        latest(dsn, pid, v, 10)
    tail_metrics = {
        "earlyReactions": 1000, "lateReactions": 300, "lateViews": 500, "earlyRate": 0.2,
        "cohort": {"median": 0.5, "p90": 1.0},
        "farTail": {"lateReactions": 200, "lateViews": 500, "cohort": {"median": 0.2, "p90": 0.8}},
    }
    with _connect(dsn) as connection:
        connection.execute(
            "INSERT INTO analytics.account_tail_profile (account_id, computed_for, platform, status, metrics, method_version) "
            "VALUES (%s, '2026-11-15', 'vk', 2, %s, 'account-tail-v1')",
            (world.account, Jsonb(tail_metrics)),
        )
        connection.execute(
            "INSERT INTO analytics.account_anomaly_finding "
            "(account_id, kind, platform, status, window_start, window_end, members, metrics, method_version) "
            "VALUES (%s, 'organized_response', 'vk', 1, '2026-11-01', '2026-11-15', '{}', '{}'::jsonb, 'findings-v1')",
            (world.account,),
        )
    all_rows = accounts(dsn)
    [vk_row] = mine(all_rows, world)
    [max_row] = mine(all_rows, small)
    assert vk_row["mature_trimmed_views"] == pytest.approx(sum(range(1000, 1800, 100)) / 8)
    assert vk_row["mature_raw_trimmed_views"] == pytest.approx(sum(range(1000, 1800, 100)) / 8)
    assert max_row["mature_trimmed_views"] == pytest.approx(1000.0)
    # near excess = 300 - 500*0.2*0.5 = 250; far excess = 200 - 500*0.2*0.2 = 180; denom = 1500 -> 430/1500.
    assert vk_row["late_share"] == pytest.approx(430.0 / 1500.0)
    assert vk_row["has_organized_response"] is True
    assert max_row["has_organized_response"] is False


def test_accounts_added_mid_month_are_covered_from_the_date_added(dsn):
    world = World(dsn, "max")
    with _connect(dsn) as connection:
        connection.execute("UPDATE catalog.platform_account SET created_at='2026-11-16T09:00:00+03:00' WHERE id=%s",
                           (world.account,))
    [row] = mine(accounts(dsn, role=None), world)
    assert row["covered_days"] == pytest.approx(14.625) and row["posts"] == 0
    # История, догруженная до начала месяца, делает месяц покрытым.
    world.post(datetime(2026, 9, 1, 9, tzinfo=timezone.utc), {})
    [row] = mine(accounts(dsn, role=None), world)
    assert row["covered_days"] == pytest.approx(30.0)


def test_rutube_counts_videos_by_upload_date(dsn):
    world = World(dsn, "rutube")
    with _connect(dsn) as connection:
        connection.execute("UPDATE catalog.platform_account SET created_at='2026-10-01' WHERE id=%s", (world.account,))
    october = world.post(datetime(2026, 11, 2, 9, tzinfo=timezone.utc), {})     # загружено в октябре
    december = world.post(datetime(2026, 12, 3, 9, tzinfo=timezone.utc), {})    # загружено в ноябре
    world.post(datetime(2026, 11, 10, 9, tzinfo=timezone.utc), {})              # без даты загрузки
    with _connect(dsn) as connection:
        connection.execute("UPDATE ingest.publication SET uploaded_at='2026-10-28T09:00:00Z' WHERE id=%s", (october,))
        connection.execute("UPDATE ingest.publication SET uploaded_at='2026-11-20T09:00:00Z' WHERE id=%s", (december,))
    [row] = mine(accounts(dsn, role=None), world)
    assert (row["posts"], row["active_days"]) == (2, 2)


def test_month_snapshot_prefers_real_runs_and_rows_join_names(dsn):
    world = World(dsn, "vk")
    as_of = NOV[0] + timedelta(days=5)
    body = payload(world.institution, as_of, "running", window_start=NOV[0], window_end=as_of)
    body.update(formulaKey=own.FORMULA_KEY, version=1)
    body["parameters"].update(period="Ноябрь 2026", institutions=1, ranked=1)
    record(dsn, body)
    later = (NOV[0] + timedelta(days=9)).isoformat()
    retro = {**body, "asOf": later, "startedAt": later, "windowEnd": later,
             "parameters": {**body["parameters"], "status": "retrospective"}}
    record(dsn, retro)
    with _connect(dsn) as connection:
        months = connection.execute(sql.OWN_MONTHS, {"formula_key": own.FORMULA_KEY}).fetchall()
        run = connection.execute(sql.OWN_RUN, {"formula_key": own.FORMULA_KEY, "window_start": NOV[0]}).fetchone()
        connection.execute("SET ROLE api_read")
        rows = connection.execute(sql.OWN_ROWS, {"run_id": run["id"]}).fetchall()
    assert [(item["month"], item["status"]) for item in months] == [("2026-11", "running")]
    assert run["definition"] == own.FORMULA_V1
    assert (rows[0]["legacy_id"], rows[0]["rank"]) == (world.legacy_id, 8)
