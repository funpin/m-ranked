"""«М-Рейтинг без накрутки» в базе: строка формулы и выбор снимка месяца.

Применить 0084, 0093 и 0094 к одноразовой базе «Находок»; без неё пропускается.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from api import rating_clean as rc
from api.sql import rating as sql
from test_findings_postgres import World, _connect, dsn  # noqa: F401 — фикстура dsn
from test_rating_forecast_postgres import END, SEPT, START, clean, coded, latest, payload, record  # noqa: F401 — фикстура clean


def test_clean_formula_matches_the_python_definition(dsn):
    with _connect(dsn) as connection:
        row = connection.execute("SELECT definition, status, source_hash FROM rating.formula_definition "
                                 "WHERE formula_key=%s AND version=1", (rc.CLEAN_KEY,)).fetchone()
    assert row["status"] == "published" and row["definition"] == rc.FORMULA_CLEAN_V1
    canonical = json.dumps(rc.FORMULA_CLEAN_V1, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert row["source_hash"] == hashlib.sha256(canonical.encode()).hexdigest()


def test_clean_formula_v2_matches_the_python_definition(dsn):
    with _connect(dsn) as connection:
        row = connection.execute("SELECT definition, status, source_hash FROM rating.formula_definition "
                                 "WHERE formula_key=%s AND version=2", (rc.CLEAN_KEY,)).fetchone()
    assert row is not None and row["status"] == "published" and row["definition"] == rc.FORMULA_CLEAN_V2
    canonical = json.dumps(rc.FORMULA_CLEAN_V2, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert row["source_hash"] == hashlib.sha256(canonical.encode()).hexdigest()


def clean_payload(institution, as_of, status):
    body = payload(institution, as_of, status)
    body.update(formulaKey=rc.CLEAN_KEY, version=1)
    body["parameters"].update(period="Октябрь 2026", basis="fact" if status == "retrospective" else "forecast",
                              basisPeriod="Октябрь 2026", formulaVersion=1, baseFormulaVersion=2)
    return body


def test_published_month_shows_the_fact_based_snapshot_and_forecast_page_ignores_it(dsn):
    institution = World(dsn, "vk").institution
    running = record(dsn, clean_payload(institution, END - timedelta(days=1), "running"))
    retro = record(dsn, clean_payload(institution, END + timedelta(days=20), "retrospective"))
    later = record(dsn, clean_payload(institution, END + timedelta(days=25), "running"))
    with _connect(dsn) as connection:
        run = connection.execute(sql.CLEAN_RUN, {"formula_key": rc.CLEAN_KEY, "window_start": START}).fetchone()
        forecast = connection.execute(sql.FORECAST_RUN, {"formula_key": "m-rating-social-forecast",
                                                         "window_start": START}).fetchone()
    assert running["runId"] != retro["runId"] != later["runId"]
    assert str(run["id"]) == str(retro["runId"])
    assert forecast is None


def test_packs_and_smart_signs_are_read_as_api_read(dsn):
    from psycopg.types.json import Jsonb

    world = World(dsn, "vk")
    code = f"c{world.legacy_id}"
    coded(dsn, world, code)
    day = datetime(2026, 9, 10, 9, tzinfo=timezone.utc)
    packed = world.post(day, {}, level=3)
    level2 = world.post(day.replace(hour=12), {}, level=2)
    rechecked = world.post(day.replace(hour=15), {}, level=2)
    latest(dsn, packed, 2000, 200, 10, 5)
    latest(dsn, level2, 1500, 150)
    latest(dsn, rechecked, 1000, 100)
    tail_metrics = {
        "ratio": 0.4, "earlyRate": 0.2, "earlyReactions": 1000, "lateReactions": 80, "lateViews": 500,
        "cohort": {"median": 0.3, "p90": 0.8},
        "farTail": {"ratio": 2.1, "lateReactions": 140, "lateViews": 400, "cohort": {"median": 0.2, "p90": 0.9}},
    }
    with _connect(dsn) as connection:
        connection.execute(
            "UPDATE analytics.post_anomaly_state SET discounted_reactions=120, discounted_views_full=300 WHERE publication_id=%s",
            (packed,),
        )
        connection.execute(
            "UPDATE analytics.post_anomaly_state SET discounted_reactions=50, discounted_views_full=200 WHERE publication_id=%s",
            (level2,),
        )
        connection.execute(
            "UPDATE analytics.post_anomaly_state "
            "SET analyzed_at=%s, discounted_views=40, discounted_views_full=400, "
            "    account_discounted_reactions=15, discounted_reactions=90 "
            "WHERE publication_id=%s",
            (day.replace(hour=16), rechecked),
        )
        connection.execute(
            "INSERT INTO analytics.post_anomaly_context_recheck "
            "(publication_id, source_analyzed_at, source_level, effective_level, method_version, reason, evidence) "
            "VALUES (%s, %s, 2, 1, 'recheck-v1', 'external_repost', '{}'::jsonb)",
            (rechecked, day.replace(hour=16)),
        )
        connection.execute(
            "INSERT INTO analytics.account_tail_profile (account_id, computed_for, platform, status, metrics, method_version) "
            "VALUES (%s, '2026-09-25', 'vk', 2, %s, 'account-tail-v1')",
            (world.account, Jsonb(tail_metrics)),
        )
        if not connection.execute("SELECT 1 FROM pg_roles WHERE rolname='api_read'").fetchone():
            pytest.skip("роль api_read не создана")
        connection.execute("SET ROLE api_read")
        parameters = {"window_start": SEPT[0], "window_end": SEPT[1], "mature_before": SEPT[1]}
        [row] = [row for row in connection.execute(sql.PLATFORM_INFLATION, parameters).fetchall() if row["code"] == code]
        [smart] = [row for row in connection.execute(sql.ACCOUNT_SMART, parameters).fetchall() if row["code"] == code]
    # packed: 120r/300v, level2: 50r/200v, rechecked: 15r/40v -> 185r / 540v.
    assert (row["mature_reactions"], row["mature_views"], row["mature_posts"]) == (185, 540, 3)
    assert smart["residuals"] == 3 and smart["interactions"] == 465
    assert smart["far_tail_ratio"] == pytest.approx(2.1) and smart["far_tail_p90"] == pytest.approx(0.9)
    assert smart["far_late_reactions"] == pytest.approx(140.0)
