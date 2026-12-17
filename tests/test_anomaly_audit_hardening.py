"""Regression tests for Branch 4 anomaly engine audit fixes (AUD-011..014, 036..038, 048)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import importlib.util
import logging
from pathlib import Path
import sys
from uuid import UUID

import numpy as np
import pytest

from anomaly_analysis import norms_job
from anomaly_analysis.v2 import (
    account_findings, context_recheck, mature_reference, norms, reach_findings, schedule, store as store_mod,
    tail_ledger, worker as worker_mod,
)
from anomaly_analysis.v2.detectors import (
    ABSOLUTE_DETECTORS, REPOST_DETECTORS, DetectorContext, SiblingActivity, burst_plateau, engagement_regime,
    joint_cliff, late_spike, linear_feed, synchronous_rise, view_burst_response, view_late_start,
)
from anomaly_analysis.v2.domain import Metric, PostSeries
from anomaly_analysis.v2.series import CollectionCadence, prepare
from anomaly_reference.mature_norms import synthetic_cases

ROOT = Path(__file__).resolve().parents[1]
CADENCE = CollectionCadence()
HOUR = 3600
DAY = 86400


def _load_alerts():
    script = ROOT / "operations" / "scripts" / "alerts.py"
    spec = importlib.util.spec_from_file_location("alerts_audit_check", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["alerts_audit_check"] = module
    spec.loader.exec_module(module)
    return module


# --- AUD-011: carried norm drift observability & alerts ---------------------

def test_norm_job_exports_carried_summary_and_alert_fires(monkeypatch):
    from anomaly_analysis.v2.reference import background

    monkeypatch.setattr("anomaly_analysis.v2.norms.DRIFT_MIN_CONFIDENCE", 0.0)
    organic = [item for platform in ("telegram", "vk", "max", "rutube")
               for items in background(platform).values() for item in items]

    class Store:
        def __init__(self, series, previous=None):
            self.series = {item.publication_id: item for item in series}
            self.previous = previous
            self.written = []

        def norm_candidates(self, since, until):
            return sorted(
                [{"publication_id": item.publication_id, "published_at": item.published_at,
                  "account_id": item.account_id, "platform": item.platform, "level": 0, "signals": []}
                 for item in self.series.values()],
                key=lambda row: (row["platform"], str(row["account_id"]), row["published_at"]),
            )

        def read_series(self, targets, kinds_for=None):
            return {t.publication_id: self.series[t.publication_id] for t in targets}

        def latest_accepted_norm_version(self):
            return None if self.previous is None else 1

        def read_norms(self, version, platform):
            return self.previous.get(platform) if self.previous else None

        def write_norm_version(self, model, status, norm_list, **kwargs):
            self.written.append({"status": status, "norms": {n.platform.platform: n for n in norm_list}})
            return len(self.written)

    shifted = [replace(item, values={m: tuple(None if v is None else v * (10 if m.value != "views" else 1) for v in col)
                                     for m, col in item.values.items()})
               if item.platform == "vk" else item for item in organic]
    prev_store = Store(shifted)
    now = datetime(2026, 4, 1, tzinfo=timezone.utc)
    norms_job.NormJob(prev_store, CADENCE, [], clock=lambda: now).run()

    cur_store = Store(organic, previous=prev_store.written[0]["norms"])
    job = norms_job.NormJob(cur_store, CADENCE, [], clock=lambda: now)
    job.run()
    assert job.carried == {"vk"}
    assert job.summary["vk"]["carried"] == 1.0
    assert job.summary["telegram"]["carried"] == 0.0

    rules_yml = (ROOT / "operations" / "observability" / "operations-alerts.yml").read_text(encoding="utf-8")
    assert "mranked_anomaly_norm_carried" in rules_yml

    alerts = _load_alerts()
    now_ts = 1_800_000_000.0
    host = alerts.Host(disk_free=20 * 10**9, disk_total=50 * 10**9, load5_series=[1.0] * 15,
                       cpu_series=[10.0] * 45, memory_used_share=0.5, swap_used_bytes=0,
                       failed=[], dump_mtime=now_ts - 60, bots_per_minute=[10] * 5)
    limits = {"backup_hours": 36, "disk_free_bytes": 6 * 10**9, "load15": 6.0, "ingest_minutes": 20,
              "ingest_lag_minutes": 10, "analysis_lag_seconds": 3 * 3600, "analysis_old_lag_seconds": 12 * 3600,
              "docker_bytes": 5 * 10**9, "human_5xx": 20, "bot_503_share": 0.5, "misses_per_second": 20,
              "hit_ratio": 0.3, "cpu_percent": 90, "cpu_minutes": 45, "page_p95_seconds": 3.0,
              "memory_percent": 90, "swap_bytes": 10**9, "disk_urgent_share": 0.07,
              "bots_per_minute": 150, "bot_minutes": 5, "bot_renders_per_minute": 20, "bot_render_minutes": 10}
    values = {"mranked_backup_last_success_unixtime": now_ts - 60,
              'mranked_anomaly_norm_carried{platform="vk"}': 1.0}
    fired = {r.key: r for r in alerts.evaluate(now_ts, alerts.empty_bucket(), values, host, None, limits) if r.firing}
    assert "analysis_norm_drift" in fired and "vk" in fired["analysis_norm_drift"].text


# --- AUD-012: VK video exclusion, ABSOLUTE_PATTERNS, audience_offset --------

def test_vk_video_is_excluded_from_erv_norms_and_detectors_and_findings():
    published = datetime(2026, 9, 10, 9, tzinfo=timezone.utc)
    at = tuple(published + timedelta(minutes=15 * i) for i in range(1, 300))
    views = tuple(100 + 2 * i for i in range(1, 300))
    reactions = tuple(min(500, 4 * i) for i in range(1, 300))

    def make(kind: str, pub_id: int) -> PostSeries:
        return PostSeries(UUID(int=pub_id), UUID(int=10), "vk", published, False, at,
                          {Metric.VIEWS: views, Metric.REACTIONS: reactions}, publication_type=kind)

    video = prepare(make("video", 1), at[-1], CADENCE)
    photo = prepare(make("photo", 2), at[-1], CADENCE)
    raw_video = norms.raw_account_norm("vk", UUID(int=10), [video], final_age=2 * DAY)
    raw_photo = norms.raw_account_norm("vk", UUID(int=10), [photo], final_age=2 * DAY)
    assert not any(metric == norms.ERV for metric, _ in raw_video.cells)
    assert any(metric == norms.ERV for metric, _ in raw_photo.cells)

    assert engagement_regime.episode_spans(video, DetectorContext("vk")) == []
    assert linear_feed._short_views(video, DetectorContext("vk", audience_offset=None)) is None
    assert late_spike._consistent(video, DetectorContext("vk"), Metric.REACTIONS, 25 * HOUR, 28 * HOUR) is False

    # account_findings skips VK video for ratio-based checks.
    ledger = tail_ledger.TailLedger(
        tail_ledger.Point(24 * HOUR, 300, 10), None, None,
        marks={"h2": tail_ledger.Point(2 * HOUR, 100, 80),
               "h24": tail_ledger.Point(24 * HOUR, 300, 81),
               "h72": tail_ledger.Point(72 * HOUR, 400, 200)},
        hours=(tuple([1] * 6 + [20] * 18), tuple([20] * 6 + [1] * 18)),
    )
    videos = [account_findings.LedgerPost(UUID(int=i + 1), UUID(int=55), "vk",
                                          published + timedelta(hours=6 * i), False, ledger,
                                          publication_type="video")
              for i in range(40)]
    assert account_findings._pack_stats(videos) is None
    assert account_findings._shift_stats(videos) is None
    assert account_findings._median_erv(videos) is None
    assert account_findings._night_stats(videos) is None

    # read_tail_ledgers SQL filters out VK videos.
    executed: list[str] = []

    class _Conn:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def execute(self, sql, params):
            executed.append(sql)
            return self
        def fetchall(self):
            return []

    st = store_mod.PostgresAnomalyStore("", connection_factory=_Conn)
    st.read_tail_ledgers(published, published + timedelta(days=1))
    assert "publication_type" in executed[0] and "'video'" in executed[0]


def test_norms_job_absolute_patterns_cover_all_detectors_and_respect_audience_offset():
    assert norms_job.ABSOLUTE_PATTERNS == frozenset(d.PATTERN for d in ABSOLUTE_DETECTORS)
    for pattern in range(14, 22):
        assert pattern in norms_job.ABSOLUTE_PATTERNS
        assert not norms_job.is_clean(1, [{"pattern": pattern}])

    # 01:00-11:00 MSK flat feed is night for MSK (offset=0 -> flagged), daytime for +6 (clean).
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)
    observed, views, likes = [], [], []
    v = r = 0.0
    for minute in range(5, 60 * 60 + 1, 5):
        hour = (minute - 1) // 60
        rate = 200 if hour < 6 else (30 if hour < 13 else (150 if hour < 23 else 75))
        v += rate * 5 / 60
        r += rate * 0.03 * 5 / 60
        observed.append(published + timedelta(minutes=minute))
        views.append(int(v))
        likes.append(int(r))
    series = PostSeries(UUID(int=91), UUID(int=92), "vk", published, False, tuple(observed),
                        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(likes)})
    prep = prepare(series, observed[-1], CADENCE)
    assert not norms_job.absolutely_clean(prep, audience_offset=0)
    assert norms_job.absolutely_clean(prep, audience_offset=6)


# --- AUD-014: _read_collected only for RuTube & single UNNEST query ---------

def test_store_reads_collected_only_for_rutube_and_in_one_unnest_query():
    queries: list[tuple[str, object]] = []
    now = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)

    def series_row(pub: UUID, acc: UUID, platform: str) -> dict:
        return {
            "id": pub, "primary_account_id": acc, "platform": platform, "published_at": now - timedelta(hours=2),
            "is_repost": False, "publication_type": None, "observed_at": now - timedelta(hours=1),
            "interval_uncertain": False, "views_count": 100, "views_quality": "exact",
            "reactions_count": 5, "reactions_quality": "exact", "comments_count": 0, "comments_quality": "exact",
            "shares_count": 0, "shares_quality": "exact", "reaction_breakdown": None,
        }

    rows_by_platform = [
        series_row(UUID(int=1), UUID(int=101), "telegram"),
        series_row(UUID(int=2), UUID(int=102), "vk"),
        series_row(UUID(int=3), UUID(int=103), "max"),
    ]

    class _Conn:
        def __init__(self, series_rows):
            self._series_rows = series_rows

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, sql, params):
            queries.append((sql, params))
            self._last = sql
            return self

        def fetchall(self):
            if self._last is store_mod.SERIES:
                return self._series_rows
            return []

        def __iter__(self):
            return iter([])

    st = store_mod.PostgresAnomalyStore("", connection_factory=lambda: _Conn(rows_by_platform))
    st.read_series([store_mod.SeriesTarget(UUID(int=i), now) for i in (1, 2, 3)])
    assert not any(sql is store_mod.COLLECTED for sql, _ in queries)

    queries.clear()
    st.read_activity([UUID(int=101), UUID(int=102)], now - timedelta(days=1), now, now - timedelta(days=5))
    assert not any(sql is store_mod.COLLECTED for sql, _ in queries)

    # 10 RuTube accounts cached at distinct microsecond timestamps -> still 1 COLLECTED query via UNNEST.
    queries.clear()
    rutube_accounts = [UUID(int=200 + i) for i in range(10)]
    for i, acc in enumerate(rutube_accounts):
        st._collected[acc] = ([], now - timedelta(minutes=10, microseconds=i + 1))
    rutube_rows = [series_row(UUID(int=300 + i), acc, "rutube") for i, acc in enumerate(rutube_accounts)]
    st._factory = lambda: _Conn(rutube_rows)
    st.read_series([store_mod.SeriesTarget(UUID(int=300 + i), now) for i in range(10)])
    collected_calls = [(sql, params) for sql, params in queries if sql is store_mod.COLLECTED]
    assert len(collected_calls) == 1
    assert len(collected_calls[0][1]["accounts"]) == 10
    assert len(collected_calls[0][1]["sinces"]) == 10
    assert "unnest(" in store_mod.COLLECTED.lower()


# --- AUD-036: active_account_counts + context_recheck -----------------------

def test_reference_active_account_counts_drops_to_zero_after_expiry():
    bundle = mature_reference.bundled_reference()
    inside = bundle.expires_at - timedelta(days=1)
    after = bundle.expires_at + timedelta(seconds=1)
    assert len(bundle.active_account_counts(inside)) > 0
    assert len(bundle.active_account_counts(after)) == 0

    class _EmptyStore:
        def read_runtime_policy(self, name): return None
        def seed_new(self, *args): return 0
        def latest_accepted_norm_version(self): return None
        def queue_state(self, *args): return store_mod.QueueState(0.0, 0, 0.0, 0)
        def claim_due(self, *args): return []

    worker = worker_mod.Worker(_EmptyStore(), schedule.ScheduleConfig(), CADENCE, clock=lambda: after)
    worker.run_once()
    samples = {name: value for name, _, _, value in worker.metrics.samples()}
    assert samples["reference_accounts"] > 0
    assert samples["reference_active_accounts"] == 0

    # Context recheck CANDIDATES skips already-checked identical analyzed_at rows.
    assert "post_anomaly_context_recheck" in context_recheck.CANDIDATES
    assert "IS DISTINCT FROM state.analyzed_at" in context_recheck.CANDIDATES


# --- AUD-037: ADR-018 clocks, _comments72, Moscow window, organized members, as_of ---

def test_joint_cliff_and_linear_feed_respect_audience_offset():
    from reported_cases import reported

    series = reported("05_joint_cliff")
    # Shift cliff into 01:00 MSK (night for MSK, 10:00 local for +9).
    shift = timedelta(hours=7)
    moved = replace(series, published_at=series.published_at + shift,
                    observed_at=tuple(at + shift for at in series.observed_at))
    prep = prepare(moved, moved.observed_at[-1], CADENCE)
    assert joint_cliff.detect(prep, DetectorContext("vk", audience_offset=0)) == ()
    assert joint_cliff.detect(prep, DetectorContext("vk", audience_offset=None)) == ()
    assert len(joint_cliff.detect(prep, DetectorContext("vk", audience_offset=9))) == 1


def test_promotion_night_limit_and_staircase_date_contiguity():
    # Unknown audience clock (quiet trough at 15-21 MSK -> offset=-12 -> clock_known=False) must NOT relax night limit.
    weird_hours = tuple(1 if 12 <= h < 16 else 100 for h in range(24))
    ledger = tail_ledger.TailLedger(None, None, None, hours=(weird_hours, (0,) * 24))
    posts = [account_findings.LedgerPost(UUID(int=i + 1), UUID(int=1), "vk",
                                         datetime(2026, 10, 5, 9, tzinfo=timezone.utc) + timedelta(hours=6 * i),
                                         False, ledger) for i in range(20)]
    assert reach_findings._promotion_night_limit(posts) == reach_findings.PROMOTION_NIGHT_SHARE

    # Non-consecutive dates must not match staircase.
    gapped = (("2026-10-10", 1000, 5, 80), ("2026-10-11", 700, 4, 50),
              ("2026-10-15", 500, 3, 40), ("2026-10-16", 350, 2, 30))
    contiguous = (("2026-10-10", 1000, 5, 80), ("2026-10-11", 700, 4, 50),
                  ("2026-10-12", 500, 3, 40), ("2026-10-13", 350, 2, 30))
    assert not reach_findings._staircase(gapped)
    assert reach_findings._staircase(contiguous)


def test_comments72_respects_maturity_quality_and_analyzed_at():
    published = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    fresh = PostSeries(
        UUID(int=1), UUID(int=2), "vk", published, False,
        (published + timedelta(minutes=10),),
        {Metric.VIEWS: (50,), Metric.REACTIONS: (5,), Metric.COMMENTS: (0,)},
    )
    assert tail_ledger.build_ledger(fresh, published + timedelta(minutes=10)).comments72 is None

    mature = PostSeries(
        UUID(int=1), UUID(int=2), "vk", published, False,
        (published + timedelta(hours=24), published + timedelta(hours=68), published + timedelta(hours=71),
         published + timedelta(hours=72)),
        {Metric.VIEWS: (100, 200, 210, 220), Metric.REACTIONS: (10, 20, 21, 22),
         Metric.COMMENTS: (2, 8, 99, 15)},
        qualities={Metric.VIEWS: ("exact",) * 4, Metric.REACTIONS: ("exact",) * 4,
                   Metric.COMMENTS: ("exact", "exact", "unknown", "exact")},
        interval_uncertain=(False, False, False, False),
    )
    # Analyzed at 69h: future reading at 72h must not leak, unknown reading at 71h ignored -> 8.
    assert tail_ledger.build_ledger(mature, published + timedelta(hours=69)).comments72 == 8
    # Analyzed at 75h: picks exact reading closest to 72h -> 15.
    assert tail_ledger.build_ledger(mature, published + timedelta(hours=75)).comments72 == 15


def test_account_findings_uses_moscow_date_and_populates_organized_members_without_comments():
    computed_for = date(2026, 10, 7)
    # 2026-09-06 22:30 UTC == 2026-09-07 01:30 MSK -> MUST be inside [2026-09-07, 2026-10-07)!
    boundary_ts = datetime(2026, 9, 6, 22, 30, tzinfo=timezone.utc)
    hours_profile = (tuple(100 if 6 <= h <= 20 else 5 for h in range(24)), (0,) * 24)
    marks_high = {"h72": tail_ledger.Point(72 * HOUR, 2000, 200)}
    marks_base = {"h72": tail_ledger.Point(72 * HOUR, 2000, 30)}

    own = [
        account_findings.LedgerPost(
            UUID(int=1000 + i), UUID(int=1), "vk",
            boundary_ts if i == 0 else boundary_ts + timedelta(hours=12 * i), False,
            tail_ledger.TailLedger(None, None, None, marks=marks_high, comments72=0,
                                   burst=("coupled", 2.0, 900, 1.0) if i < 5 else None,
                                   hours=hours_profile),
        )
        for i in range(35)
    ]
    cohort = [
        account_findings.LedgerPost(
            UUID(int=a * 1000 + i), UUID(int=a), "vk",
            boundary_ts + timedelta(hours=12 * i), False,
            tail_ledger.TailLedger(None, None, None, marks=marks_base, comments72=0, hours=hours_profile),
        )
        for a in range(2, 8) for i in range(35)
    ]
    waves = [
        account_findings.SynchronyEvent(UUID(int=1), "vk", UUID(int=1000 + p),
                                        datetime(2026, 9, 15 + d, 9, tzinfo=timezone.utc))
        for d in range(3) for p in range(12)
    ]
    found = account_findings.findings(own + cohort, computed_for, synchrony=waves)
    (org,) = [f for f in found if f.kind == "organized_response" and f.account_id == UUID(int=1)]
    assert org.metrics["posts"] == 35  # boundary post at 22:30 UTC included!
    assert len(org.members) >= 12      # populated from waves + bursts even with 0 comments!


def test_read_audience_offsets_uses_as_of_date():
    captured: list[tuple[str, tuple]] = []

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, sql, params):
            captured.append((sql, params))
            return self
        def fetchall(self):
            return [{"account_id": UUID(int=1), "rhythm": {"clockKnown": True, "offsetHours": 4}}]

    st = store_mod.PostgresAnomalyStore("", connection_factory=_Conn)
    as_of = datetime(2026, 9, 15, 22, 0, tzinfo=timezone.utc)  # 2026-09-16 01:00 MSK
    res = st.read_audience_offsets([UUID(int=1)], as_of=as_of)
    assert res == {UUID(int=1): 4}
    sql, params = captured[0]
    assert "current_date" not in sql
    assert params[1:] == (date(2026, 9, 13), date(2026, 9, 16))


def test_read_audience_offsets_sibling_fallback_and_veto():
    acc_known = UUID(int=1)
    acc_own_unknown = UUID(int=2)
    acc_absent = UUID(int=3)
    acc_tg_null_ok = UUID(int=4)
    acc_tg_null_veto = UUID(int=5)
    acc_tg_null_spread = UUID(int=6)
    acc_tg_all_null = UUID(int=7)

    sib_ok_a, sib_ok_b, sib_ok_null = UUID(int=101), UUID(int=102), UUID(int=103)
    sib_veto_a, sib_veto_b = UUID(int=201), UUID(int=202)
    sib_spread_a, sib_spread_b = UUID(int=301), UUID(int=302)
    sib_absent = UUID(int=401)

    captured: list[tuple[str, tuple]] = []

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, sql, params):
            captured.append((sql, params))
            self._sql = sql
            return self
        def fetchall(self):
            if "visible_platform_account" in self._sql:
                return [
                    {"sibling_id": sib_ok_a, "requested_id": acc_tg_null_ok},
                    {"sibling_id": sib_ok_b, "requested_id": acc_tg_null_ok},
                    {"sibling_id": sib_ok_null, "requested_id": acc_tg_null_ok},
                    {"sibling_id": sib_veto_a, "requested_id": acc_tg_null_veto},
                    {"sibling_id": sib_veto_b, "requested_id": acc_tg_null_veto},
                    {"sibling_id": sib_spread_a, "requested_id": acc_tg_null_spread},
                    {"sibling_id": sib_spread_b, "requested_id": acc_tg_null_spread},
                    {"sibling_id": sib_absent, "requested_id": acc_tg_all_null},
                ]
            tail_calls = sum(1 for s, _ in captured if "account_tail_profile" in s)
            if tail_calls == 1:
                return [
                    {"account_id": acc_known, "rhythm": {"clockKnown": True, "offsetHours": 1}},
                    {"account_id": acc_own_unknown, "rhythm": {"clockKnown": False, "offsetHours": 7}},
                    {"account_id": acc_tg_null_ok, "rhythm": None},
                    {"account_id": acc_tg_null_veto, "rhythm": None},
                    {"account_id": acc_tg_null_spread, "rhythm": None},
                    {"account_id": acc_tg_all_null, "rhythm": None},
                ]
            return [
                {"account_id": sib_ok_a, "rhythm": {"clockKnown": True, "offsetHours": 3}},
                {"account_id": sib_ok_b, "rhythm": {"clockKnown": True, "offsetHours": 5}},
                {"account_id": sib_ok_null, "rhythm": None},
                {"account_id": sib_veto_a, "rhythm": {"clockKnown": True, "offsetHours": 6}},
                {"account_id": sib_veto_b, "rhythm": {"clockKnown": False, "offsetHours": 7}},
                {"account_id": sib_spread_a, "rhythm": {"clockKnown": True, "offsetHours": 0}},
                {"account_id": sib_spread_b, "rhythm": {"clockKnown": True, "offsetHours": 3}},
            ]

    st = store_mod.PostgresAnomalyStore("", connection_factory=_Conn)
    as_of = datetime(2026, 9, 15, 22, 0, tzinfo=timezone.utc)  # 2026-09-16 01:00 MSK
    res = st.read_audience_offsets(
        [
            acc_known, acc_own_unknown, acc_absent,
            acc_tg_null_ok, acc_tg_null_veto, acc_tg_null_spread, acc_tg_all_null,
        ],
        as_of=as_of,
    )
    assert res == {
        acc_known: 1,
        acc_own_unknown: None,
        acc_tg_null_ok: 4,
        acc_tg_null_veto: None,
        acc_tg_null_spread: None,
        acc_tg_all_null: None,
    }
    assert acc_absent not in res

    assert len(captured) == 3
    q1_sql, q1_params = captured[0]
    q2_sql, q2_params = captured[1]
    q3_sql, q3_params = captured[2]
    assert "account_tail_profile" in q1_sql and "current_date" not in q1_sql
    assert q1_params[1:] == (date(2026, 9, 13), date(2026, 9, 16))
    assert "visible_platform_account" in q2_sql
    assert set(q2_params[0]) == {acc_tg_null_ok, acc_tg_null_veto, acc_tg_null_spread, acc_tg_all_null}
    assert acc_own_unknown not in q2_params[0]
    assert "account_tail_profile" in q3_sql and "current_date" not in q3_sql
    assert q3_params[1:] == (date(2026, 9, 13), date(2026, 9, 16))


def test_read_audience_offsets_skips_sibling_query_when_no_null_rhythm():
    captured: list[tuple[str, tuple]] = []

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, sql, params):
            captured.append((sql, params))
            return self
        def fetchall(self):
            return [
                {"account_id": UUID(int=1), "rhythm": {"clockKnown": True, "offsetHours": 2}},
                {"account_id": UUID(int=2), "rhythm": {"clockKnown": False, "offsetHours": 8}},
                {"account_id": UUID(int=3), "rhythm": {"clockKnown": True, "offsetHours": 0}},
            ]

    st = store_mod.PostgresAnomalyStore("", connection_factory=_Conn)
    res = st.read_audience_offsets([UUID(int=1), UUID(int=2), UUID(int=3)])
    assert res == {UUID(int=1): 2, UUID(int=2): None, UUID(int=3): 0}
    assert len(captured) == 1


def test_read_audience_offsets_skips_third_query_when_no_siblings():
    captured: list[tuple[str, tuple]] = []

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, sql, params):
            captured.append((sql, params))
            self._sql = sql
            return self
        def fetchall(self):
            if "visible_platform_account" in self._sql:
                return []
            return [{"account_id": UUID(int=1), "rhythm": None}]

    st = store_mod.PostgresAnomalyStore("", connection_factory=_Conn)
    res = st.read_audience_offsets([UUID(int=1)])
    assert res == {UUID(int=1): None}
    assert len(captured) == 2


# --- AUD-038: kinds milestone scheduling & burst_plateau cleanup ------------

def test_quiet_telegram_post_is_not_postponed_past_kinds_milestone():
    published = datetime(2026, 10, 7, 8, 0, tzinfo=timezone.utc)
    # Post has readings up to 2h40m, analyzed at 2h45m; no new points at 3h05m.
    at = (published + timedelta(minutes=10), published + timedelta(hours=2, minutes=40))
    subject = PostSeries(UUID(int=50), UUID(int=51), "telegram", published, False, at,
                         {Metric.VIEWS: (100, 200), Metric.REACTIONS: (10, 20)})
    now = published + timedelta(hours=3, minutes=5)
    row = store_mod.DueRow(subject.publication_id, published, now,
                           published + timedelta(hours=2, minutes=45), at[-1], None, 0, ())

    class _Store:
        def __init__(self):
            self.written, self.postponed, self.kinds_for = [], [], []
        def read_runtime_policy(self, name): return None
        def seed_new(self, *args): return 0
        def latest_accepted_norm_version(self): return None
        def queue_state(self, *args): return store_mod.QueueState(0.0, 1, 0.0, 1)
        def claim_due(self, *args): return [row]
        def read_progress(self, rows):
            return {r.publication_id: store_mod.Progress("telegram", 0, None, at[-1]) for r in rows}
        def read_series(self, targets, kinds_for=None):
            self.kinds_for.append(set(kinds_for or ()))
            return {subject.publication_id: subject}
        def read_activity(self, *args): return {}
        def read_audience_offsets(self, *args): return {}
        def read_subscribers(self, *args): return {}
        def write_states(self, writes):
            self.written.extend(writes)
            return 0
        def postpone(self, items):
            self.postponed.extend(items)

    st = _Store()
    worker_mod.Worker(st, schedule.ScheduleConfig(), CADENCE, clock=lambda: now).run_once()
    assert not st.postponed
    assert len(st.written) == 1
    assert st.written[0].reason == "kinds_checkpoint"
    assert subject.publication_id in st.kinds_for[0]

    # Before the 3h milestone (e.g. 2h55m), waiting post next_due_at is capped at 3h00m!
    before = published + timedelta(hours=2, minutes=55)
    decision = schedule.plan(
        schedule.ScheduleConfig(), platform="telegram", published_at=published, now=before,
        new_points=0, analyzed_before=True, next_kinds_at=worker_mod.next_kinds_milestone(published, before),
    )
    assert not decision.analyze
    assert decision.next_due_at == published + timedelta(hours=3)


# --- AUD-048: metrics, logging, sibling drops, caching, inf formula, reposts -

def test_worker_metrics_export_all_patterns_and_log_exceptions(caplog, monkeypatch):
    metrics = worker_mod.WorkerMetrics()
    exported_patterns = {int(labels["pattern"]) for name, _, labels, _ in metrics.samples() if name == "signals_total"}
    assert exported_patterns == {1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21}

    subject = synthetic_cases()["honest_organic_vk"].subject
    now = subject.observed_at[-1]
    row = store_mod.DueRow(subject.publication_id, subject.published_at, now, None, None, None, 0, ())

    class _Store:
        def __init__(self): self.written = []
        def read_runtime_policy(self, name): return None
        def seed_new(self, *args): return 0
        def latest_accepted_norm_version(self): return None
        def queue_state(self, *args): return store_mod.QueueState(0.0, 1, 0.0, 1)
        def claim_due(self, *args): return [row]
        def read_progress(self, rows): return {}
        def read_series(self, targets, kinds_for=None): return {subject.publication_id: subject}
        def read_activity(self, *args): return {}
        def read_audience_offsets(self, *args): return {}
        def read_subscribers(self, *args): return {}
        def write_states(self, writes): self.written.extend(writes); return 0
        def postpone(self, items): pass

    monkeypatch.setattr(worker_mod, "assess", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    st = _Store()
    with caplog.at_level(logging.ERROR, logger="anomaly_analysis.v2.worker"):
        worker_mod.Worker(st, schedule.ScheduleConfig(), CADENCE, clock=lambda: now).run_once()
    assert st.written[0].error_code == "analysis_failed"
    assert "RuntimeError: boom" in caplog.text


def test_sibling_activity_clamps_negative_drops_and_preserves_nans():
    published = datetime(2026, 10, 1, 0, tzinfo=timezone.utc)
    first = int(published.timestamp() // HOUR)
    rows = [
        {"publication_id": UUID(int=1), "published_at": published, "hour": first - 1, "reactions": 50, "views": 500},
        {"publication_id": UUID(int=1), "published_at": published, "hour": first, "reactions": 30, "views": 600},
        {"publication_id": UUID(int=1), "published_at": published, "hour": first + 2, "reactions": 40, "views": 650},
    ]
    act = SiblingActivity.from_hourly(rows, first, first + 3)
    assert act is not None
    assert act.reactions[0, 0] == 0.0        # negative drop -20 clamped to 0.0
    assert act.views[0, 0] == 100.0
    assert np.isnan(act.reactions[0, 1])     # missing hour stays NaN
    assert np.isnan(act.reactions[0, 2])


def test_synchronous_rise_caches_sibling_rises_across_candidate_hours(monkeypatch):
    published = datetime(2026, 10, 1, 0, tzinfo=timezone.utc)
    first = int(published.timestamp() // HOUR)
    hours = np.arange(first, first + 48, dtype=np.float64)
    subject_at = tuple(published + timedelta(hours=h) for h in range(48))
    # Trigger two separate candidate hours on subject (hours 20 and 30).
    reactions = []
    val = 0
    for h in range(48):
        if h in (20, 30):
            val += 40
        reactions.append(val)
    subject = PostSeries(UUID(int=1), UUID(int=9), "vk", published, False, subject_at,
                         {Metric.VIEWS: tuple(100 + 10 * h for h in range(48)),
                          Metric.REACTIONS: tuple(reactions)})
    sib_r = np.zeros((3, 48), dtype=np.float64)
    sib_r[:, 20] = 30.0
    sib_r[:, 30] = 30.0
    sib_v = np.full((3, 48), 50.0, dtype=np.float64)
    sib_ages = np.tile(np.arange(48, dtype=np.float64) * HOUR, (3, 1))
    siblings = SiblingActivity(hours, sib_r, sib_v, sib_ages, (UUID(int=2), UUID(int=3), UUID(int=4)))

    calls = 0
    real_rises = synchronous_rise._rises

    def counting_rises(hourly, minimum):
        nonlocal calls
        calls += 1
        return real_rises(hourly, minimum)

    monkeypatch.setattr(synchronous_rise, "_rises", counting_rises)
    prep = prepare(subject, subject_at[-1], CADENCE)
    signs = synchronous_rise.detect(prep, DetectorContext("vk", None, siblings))
    assert len(signs) == 2
    # 2 calls for subject + 2 calls per sibling (3 * 2 = 6) = 8 total (NOT 2 + 2 * 3 * 2 = 14).
    assert calls == 8


def test_view_burst_response_never_prints_inf_and_repost_includes_pattern_21(monkeypatch):
    published = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    subject = PostSeries(UUID(int=1), UUID(int=2), "vk", published, False,
                         (published + timedelta(hours=1), published + timedelta(hours=10)),
                         {Metric.VIEWS: (100, 2000), Metric.REACTIONS: (10, 10)})
    prep = prepare(subject, published + timedelta(hours=10), CADENCE)
    fake = view_burst_response.BurstResponse(2 * HOUR, 4 * HOUR, 1000.0, 0.0, 500.0, 100.0, 1500.0, 0.0, float("inf"))
    monkeypatch.setattr(view_burst_response, "burst_response", lambda *a, **kw: fake)
    (sign,) = view_burst_response.detect(prep, DetectorContext("vk"))
    assert "inf" not in sign.formula.lower()
    assert "999.0" in sign.formula and sign.render["surprise"] == 999.0
    assert view_late_start in REPOST_DETECTORS
