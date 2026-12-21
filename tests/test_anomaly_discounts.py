"""Unit tests for full-series post and account volume discount estimators (v3)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from anomaly_analysis.v2.account_findings import AccountFinding, LedgerPost
from anomaly_analysis.v2.discount import (
    _outside_erv, _outside_rate, account_reaction_discounts, estimate_post_discounts,
)
from anomaly_analysis.v2.domain import (
    DataQuality, Family, Interval, Level, Metric, PostSeries, Sign,
)
from anomaly_analysis.v2.levels import assess
from anomaly_analysis.v2.series import DAY, HOUR, CollectionCadence, prepare
from anomaly_analysis.v2.tail_ledger import Point, TailLedger

PUBLISHED = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)  # 12:00 MSK


def _tg_display(value: int) -> int:
    if value < 1000:
        return value
    unit = 100 if value < 10000 else 10 ** (len(str(value)) - 3)
    return value // unit * unit


def _build_series(
    minutes_total: int,
    step_minutes: int,
    view_rate_fn,
    reaction_rate_fn,
    *,
    platform: str = "vk",
    published: datetime = PUBLISHED,
    publication_type: str | None = None,
    rounded_tg_views: bool = False,
) -> PostSeries:
    observed, views, reactions, v_qualities = [], [], [], []
    v, r = 0.0, 0.0
    dt_h = step_minutes / 60.0
    for minute in range(step_minutes, minutes_total + 1, step_minutes):
        age_h = (minute - step_minutes / 2) / 60.0
        v += max(0.0, view_rate_fn(age_h)) * dt_h
        r += max(0.0, reaction_rate_fn(age_h)) * dt_h
        raw_v = int(round(v))
        raw_r = int(round(r))
        observed.append(published + timedelta(minutes=minute))
        if rounded_tg_views:
            views.append(_tg_display(raw_v))
            v_qualities.append("rounded" if raw_v >= 1000 else "exact")
        else:
            views.append(raw_v)
            v_qualities.append("exact")
        reactions.append(raw_r)
    qualities = (
        {Metric.VIEWS: tuple(v_qualities), Metric.REACTIONS: ("exact",) * len(observed)}
        if rounded_tg_views
        else None
    )
    return PostSeries(
        uuid4(), uuid4(), platform, published, False, tuple(observed),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)},
        qualities=qualities, publication_type=publication_type,
    )


def test_sums_multiple_non_overlapping_reaction_waves() -> None:
    def v_rate(age_h: float) -> float:
        return 400.0 * (1.0 + age_h / 2.0) ** -1.3 + 25.0

    def r_rate(age_h: float) -> float:
        base = 0.02 * v_rate(age_h)
        if 10.0 <= age_h < 11.0:
            return base + 60.0
        if 28.0 <= age_h < 29.0:
            return base + 90.0
        return base

    series = _build_series(48 * 60, 15, v_rate, r_rate, platform="vk")
    verdict = assess(series)
    assert verdict.level >= Level.PRONOUNCED_ANOMALY
    assert verdict.episode_reactions is not None
    # Both +60 and +90 packs are summed (~150), not just max(60, 90) == 90.
    assert 130 <= verdict.episode_reactions <= 165
    assert verdict.episode_views is None


def test_expands_burst_boundaries_to_capture_ramp_and_tail() -> None:
    def v_rate(age_h: float) -> float:
        return 500.0 * (1.0 + age_h / 2.0) ** -1.6 + 30.0

    def r_rate(age_h: float) -> float:
        base = 0.02 * v_rate(age_h)
        if 12.0 <= age_h < 14.0:
            return base + 15.0  # +30 ramp
        if 14.0 <= age_h < 14.5:
            return base + 100.0  # +50 sharp core burst
        if 14.5 <= age_h < 18.0:
            return base + 20.0  # +70 gradual tail
        return base

    series = _build_series(36 * 60, 15, v_rate, r_rate, platform="vk")
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    # Feed only the narrow +50 core burst sign to verify boundary expansion directly.
    core_sign = Sign(
        9, Family.SHAPE, Metric.REACTIONS, 0.9,
        Interval(PUBLISHED + timedelta(hours=14), PUBLISHED + timedelta(hours=14, minutes=30)),
        timedelta(minutes=15), "burst core", {"kind": "plateau"},
    )
    ep_r, ep_v = estimate_post_discounts(prepared, Level.ARTIFICIAL_ACTIVITY_SIGNS, [core_sign])
    assert ep_r is not None
    # Expands across [12h, 18h] to capture ~150 excess reactions while subtracting organic background.
    r_12 = series.values[Metric.REACTIONS][12 * 4 - 1]
    r_18 = series.values[Metric.REACTIONS][18 * 4 - 1]
    raw_12_18 = r_18 - r_12
    assert 120 <= ep_r < raw_12_18
    assert ep_v is None

    # Also verify full end-to-end assess() pipeline.
    verdict = assess(series)
    assert verdict.level >= Level.PRONOUNCED_ANOMALY
    assert verdict.episode_reactions is not None and 120 <= verdict.episode_reactions <= 165


def test_joint_cliff_discounts_both_views_and_reactions() -> None:
    # 22:00 UTC with Siberian audience_offset=+5 -> 06:00 local; cliff at age 4h -> 10:00 local daytime.
    published = datetime(2026, 10, 5, 22, 0, tzinfo=timezone.utc)
    series = _build_series(
        16 * 60, 15,
        view_rate_fn=lambda age_h: 90.0 if age_h < 4.0 else 3.0,
        reaction_rate_fn=lambda age_h: 18.0 if age_h < 4.0 else 0.5,
        platform="vk", published=published,
    )
    verdict = assess(series, audience_offset=5)
    assert verdict.level is Level.ARTIFICIAL_ACTIVITY_SIGNS
    assert any(sign.pattern == 16 for sign in verdict.signs)
    assert verdict.episode_reactions is not None and verdict.episode_reactions >= 50
    assert verdict.episode_views is not None and verdict.episode_views >= 250


def test_excludes_gap_write_off_erv_and_level1() -> None:
    series = _build_series(
        24 * 60, 15,
        view_rate_fn=lambda age_h: 100.0,
        reaction_rate_fn=lambda age_h: 5.0,
    )
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    interval = Interval(PUBLISHED + timedelta(hours=6), PUBLISHED + timedelta(hours=10))

    # Level 1 -> always (None, None) even if a sign had strength >= 0.7
    strong_reaction = Sign(9, Family.SHAPE, Metric.REACTIONS, 0.85, interval, timedelta(hours=1), "burst")
    assert estimate_post_discounts(prepared, Level.WEAK_SIGNAL, [strong_reaction]) == (None, None)

    # Excluded patterns: 4 (gap), 5 (catch_up), 10 (erv), 11, 12 (mature_ref), 15 (write_off), 21 (view_late_start)
    excluded = [
        Sign(4, Family.SHAPE, Metric.REACTIONS, 0.9, interval, timedelta(hours=1), "gap", {"kind": "gap"}),
        Sign(5, Family.CROSS_METRIC, Metric.REACTIONS, 0.8, interval, timedelta(hours=6), "catch up"),
        Sign(10, Family.CROSS_METRIC, Metric.REACTIONS, 0.8, interval, timedelta(hours=6), "erv", {"kind": "erv"}),
        Sign(11, Family.CROSS_METRIC, Metric.REACTIONS, 0.8, interval, timedelta(hours=24), "ref11"),
        Sign(12, Family.CROSS_METRIC, Metric.REACTIONS, 0.8, interval, timedelta(hours=24), "ref12"),
        Sign(15, Family.SHAPE, Metric.REACTIONS, 0.8, interval, timedelta(hours=1), "wo", {"kind": "write_off"}),
        Sign(21, Family.SHAPE, Metric.VIEWS, 0.8, interval, timedelta(hours=6), "late_start", {"kind": "late_start"}),
        # Explicit render.kind exclusion even on eligible pattern
        Sign(1, Family.VELOCITY, Metric.REACTIONS, 0.85, interval, timedelta(hours=1), "bad", {"kind": "gap"}),
        Sign(9, Family.SHAPE, Metric.REACTIONS, 0.85, interval, timedelta(hours=1), "bad", {"kind": "write_off"}),
        # Consistent late_spike (pattern 2) excluded
        Sign(2, Family.SHAPE, Metric.VIEWS, 0.8, interval, timedelta(hours=1), "wave", {"kind": "expected", "consistent": True}),
        # Below STRONG (0.70) excluded
        Sign(9, Family.SHAPE, Metric.REACTIONS, 0.55, interval, timedelta(hours=1), "weak"),
    ]
    assert estimate_post_discounts(prepared, Level.PRONOUNCED_ANOMALY, excluded) == (None, None)


def test_account_reaction_discounts_respects_organized_response_exemption() -> None:
    window_start = PUBLISHED.date()
    window_end = window_start + timedelta(days=30)

    def mk_post(acc_id: int, post_id: int, ledger: TailLedger, *, kind: str | None = None) -> LedgerPost:
        return LedgerPost(UUID(int=post_id), UUID(int=acc_id), "vk", PUBLISHED, False, ledger, publication_type=kind)

    # Account 1: status 2 early_pack -> excess = r1 - v1 * (r2 / v2) = 60 - 200 * (4/400) = 58
    p_early = mk_post(1, 101, TailLedger(
        Point(DAY, 600, 64), None, None,
        marks={"h2": Point(2 * HOUR, 200, 60), "h24": Point(DAY, 600, 64)},
    ))
    p_early_non_member = mk_post(1, 102, TailLedger(
        Point(DAY, 600, 12), None, None,
        marks={"h2": Point(2 * HOUR, 200, 4), "h24": Point(DAY, 600, 12)},
    ))
    f_early = AccountFinding(UUID(int=1), "vk", "early_pack", 2, window_start, window_end, {}, (p_early.publication_id,))

    # Account 2: status 2 late_engagement (near 4-14d + far 14-30d)
    # early_rate = (30 + 0.5) / (1000 + 1) = 0.0304695
    # near: 40 - 200 * early_rate * 0.2 = 38.78; far: 30 - 100 * early_rate * 0.15 = 29.54 -> ~68
    p_late = mk_post(2, 201, TailLedger(
        Point(DAY, 1000, 30), Point(4 * DAY, 1100, 31), Point(14 * DAY, 1300, 71),
        far_start=Point(14 * DAY, 1300, 71), far_end=Point(28 * DAY, 1400, 101),
    ))
    f_late = AccountFinding(UUID(int=2), "vk", "late_engagement", 2, window_start, window_end, {}, (p_late.publication_id,))
    tail_profiles = {
        UUID(int=2): {"cohort": {"median": 0.2}, "farTail": {"cohort": {"median": 0.15}}},
    }

    # Account 3: status 2 night_reactions (nightStartUtc=22 -> 22,23,0,1,2,3)
    # daytime_erv = 20 / 1000 = 0.02; night_views = 50 -> expected = 1; night_r = 45 -> excess = 44
    day_v = [50 if h not in (22, 23, 0, 1, 2, 3) else 0 for h in range(24)]
    day_v[22] = 50
    day_r = [1 if h not in (22, 23, 0, 1, 2, 3) else 0 for h in range(24)]  # 18? let's make exactly 20 daytime
    day_r[6] = 3
    day_r[22] = 45
    # Test counter capping on p_night_cap (final counter = 30, night_r = 45 -> capped at 30)
    p_night = mk_post(3, 301, TailLedger(
        Point(DAY, 500, 10), Point(4 * DAY, 600, 12), Point(14 * DAY, 1600, 77),
        hours=(tuple(day_v), tuple(day_r)),
    ))
    p_night_cap = mk_post(3, 302, TailLedger(
        Point(DAY, 500, 5), Point(4 * DAY, 600, 10), Point(14 * DAY, 1600, 30),
        hours=(tuple(day_v), tuple(day_r)),
    ))
    f_night = AccountFinding(
        UUID(int=3), "vk", "night_reactions", 2, window_start, window_end,
        {"nightStartUtc": 22}, (p_night.publication_id, p_night_cap.publication_id),
    )

    # Account 4: organized_response (status 1) + synchronous_waves (status 2) + early_response (status 2) -> EXEMPTED -> None
    p_org_sync = mk_post(4, 401, TailLedger(
        Point(DAY, 600, 40), None, None,
        marks={"first": Point(600, 50, 35), "h24": Point(DAY, 600, 40)},
    ))
    f_org = AccountFinding(UUID(int=4), "vk", "organized_response", 1, window_start, window_end, {}, (p_org_sync.publication_id,))
    f_sync = AccountFinding(UUID(int=4), "vk", "synchronous_waves", 2, window_start, window_end, {}, (p_org_sync.publication_id,))
    f_early_resp_exempt = AccountFinding(UUID(int=4), "vk", "early_response", 2, window_start, window_end, {}, (p_org_sync.publication_id,))

    # Account 5: early_response (status 2) WITHOUT organized_response -> NOT exempted -> > 0
    p_early_resp = mk_post(5, 501, TailLedger(
        Point(DAY, 550, 40), None, None,
        marks={"first": Point(600, 50, 35), "h24": Point(DAY, 550, 40)},
    ))
    f_early_resp = AccountFinding(UUID(int=5), "vk", "early_response", 2, window_start, window_end, {}, (p_early_resp.publication_id,))

    # Account 6: organized_response (status 2) + night_reactions (status 2) -> night_reactions NOT exempted
    p_org_bot = mk_post(6, 601, TailLedger(
        Point(DAY, 500, 10), Point(4 * DAY, 600, 12), Point(14 * DAY, 1600, 77),
        hours=(tuple(day_v), tuple(day_r)),
    ))
    f_org2 = AccountFinding(UUID(int=6), "vk", "organized_response", 2, window_start, window_end, {}, ())
    f_night2 = AccountFinding(UUID(int=6), "vk", "night_reactions", 2, window_start, window_end, {"nightStartUtc": 22}, (p_org_bot.publication_id,))

    # Account 7: status 1 only -> None
    p_stat1 = mk_post(7, 701, TailLedger(
        Point(DAY, 600, 64), None, None,
        marks={"h2": Point(2 * HOUR, 200, 60), "h24": Point(DAY, 600, 64)},
    ))
    f_stat1 = AccountFinding(UUID(int=7), "vk", "early_pack", 1, window_start, window_end, {}, (p_stat1.publication_id,))

    posts = [p_early, p_early_non_member, p_late, p_night, p_night_cap, p_org_sync, p_early_resp, p_org_bot, p_stat1]
    findings_list = [
        f_early, f_late, f_night, f_org, f_sync, f_early_resp_exempt, f_early_resp, f_org2, f_night2, f_stat1,
    ]
    discounts = account_reaction_discounts(posts, findings_list, tail_profiles)

    assert discounts[p_early.publication_id] == 58
    assert discounts[p_early_non_member.publication_id] is None
    assert 65 <= discounts[p_late.publication_id] <= 71
    assert discounts[p_night.publication_id] == 44
    assert discounts[p_night_cap.publication_id] == 30
    assert discounts[p_org_sync.publication_id] is None
    assert discounts[p_early_resp.publication_id] == 34 or discounts[p_early_resp.publication_id] == 35
    assert discounts[p_org_bot.publication_id] == 44
    assert discounts[p_stat1.publication_id] is None


def test_bounded_views_plateau_does_not_inflate_episode_views_or_collapse_erv() -> None:
    # Telegram post with exact early views 0..1050 then flat "1.2K" plateau (1180..1260 shown as 1200)
    # and a +90 reaction pack at 10h..12h.
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)
    observed, raw_views, reactions = [], [], []
    v, r = 0.0, 0.0
    for minute in range(15, 24 * 60 + 1, 15):
        age_h = (minute - 7.5) / 60.0
        if age_h < 2.0:
            v_rate, r_rate = 590.0, 29.5  # 1180 views, 59 reactions (ERV=0.05)
        elif 10.0 <= age_h < 12.0:
            v_rate, r_rate = 4.0, 45.0   # +90 reaction pack on flat "1.2K" view plateau
        else:
            v_rate, r_rate = 3.0, 0.2
        v += v_rate * 0.25
        r += r_rate * 0.25
        observed.append(published + timedelta(minutes=minute))
        raw_views.append(int(round(v)))
        reactions.append(int(round(r)))
    shown_views = tuple(_tg_display(val) for val in raw_views)
    qualities = {
        Metric.VIEWS: tuple("rounded" if val >= 1000 else "exact" for val in raw_views),
        Metric.REACTIONS: ("exact",) * len(observed),
    }
    series = PostSeries(
        uuid4(), uuid4(), "telegram", published, False, tuple(observed),
        {Metric.VIEWS: shown_views, Metric.REACTIONS: tuple(reactions)},
        qualities=qualities,
    )
    prepared = prepare(series, observed[-1], CollectionCadence())
    assert prepared.bounded_views is not None
    # Even if a view sign (e.g. pattern 19 or 1) landed on the rounded plateau, growth_bounds == 0 -> episode_views is None.
    view_sign = Sign(
        19, Family.CROSS_METRIC, Metric.VIEWS, 0.75,
        Interval(published + timedelta(hours=10), published + timedelta(hours=12)),
        timedelta(hours=1), "plateau burst", {"kind": "view_burst"},
    )
    react_sign = Sign(
        14, Family.CROSS_METRIC, Metric.REACTIONS, 0.92,
        Interval(published + timedelta(hours=10), published + timedelta(hours=12)),
        timedelta(hours=2), "reaction pack", {"kind": "regime"},
    )
    ep_r, ep_v = estimate_post_discounts(prepared, Level.ARTIFICIAL_ACTIVITY_SIGNS, [view_sign, react_sign])
    assert ep_v is None
    assert ep_r is not None and 80 <= ep_r <= 92


def test_vk_video_reaction_discount_ignores_unreliable_wall_views() -> None:
    published = datetime(2026, 10, 5, 16, 0, tzinfo=timezone.utc)  # 19:00 MSK
    # Night reaction stream at 00-06 MSK (age 5h..11h): +180 reactions while wall views also jump
    series = _build_series(
        24 * 60, 15,
        view_rate_fn=lambda age_h: 500.0 if 5.0 <= age_h < 11.0 else 40.0,
        reaction_rate_fn=lambda age_h: 30.0 if 5.0 <= age_h < 11.0 else 1.0,
        platform="vk", published=published, publication_type="video",
    )
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    sign = Sign(
        18, Family.VELOCITY, Metric.REACTIONS, 0.75,
        Interval(published + timedelta(hours=5), published + timedelta(hours=11)),
        timedelta(hours=1), "night stream", {"kind": "night_stream"},
    )
    ep_r, ep_v = estimate_post_discounts(prepared, Level.PRONOUNCED_ANOMALY, [sign])
    # Must NOT use unreliable wall views ERV (which would ignore or distort); uses reaction background rate (~1/h -> -6)
    assert ep_r is not None and 165 <= ep_r <= 180
    assert ep_v is None


def test_view_burst_expansion_stops_at_coupled_organic_wave() -> None:
    # Hours 10..12: decoupled view burst (+1000/h, 0 reactions)
    # Hours 12..14: organic coupled wave (+1000/h, 30 reactions/h matching outside ERV=0.03)
    # Outside: 100 views/h, 3 reactions/h (ERV = 0.03)
    def v_rate(age_h: float) -> float:
        if 10.0 <= age_h < 14.0:
            return 1000.0
        return 100.0

    def r_rate(age_h: float) -> float:
        if 10.0 <= age_h < 12.0:
            return 0.0
        if 12.0 <= age_h < 14.0:
            return 30.0
        return 3.0

    series = _build_series(24 * 60, 15, v_rate, r_rate, platform="vk")
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    sign = Sign(
        19, Family.CROSS_METRIC, Metric.VIEWS, 0.75,
        Interval(PUBLISHED + timedelta(hours=10), PUBLISHED + timedelta(hours=12)),
        timedelta(hours=1), "decoupled burst", {"kind": "view_burst", "outcome": "decoupled"},
    )
    ep_r, ep_v = estimate_post_discounts(prepared, Level.PRONOUNCED_ANOMALY, [sign])
    assert ep_r is None
    # Only the 2h decoupled burst (2000 - 2*100 = 1800), NOT the 2h coupled organic wave after it!
    assert ep_v is not None and 1700 <= ep_v <= 1900


def test_account_reaction_discounts_sums_early_plus_late_and_takes_max_overlapping() -> None:
    window_start = PUBLISHED.date()
    window_end = window_start + timedelta(days=30)
    # Same post in early_pack (excess ~58) + early_response (excess ~29, overlapping early!) + late_engagement (excess ~39)
    p = LedgerPost(
        UUID(int=901), UUID(int=9), "vk", PUBLISHED, False,
        TailLedger(
            Point(DAY, 1000, 64), Point(4 * DAY, 1100, 65), Point(14 * DAY, 1300, 105),
            marks={"first": Point(600, 50, 30), "h2": Point(2 * HOUR, 200, 60), "h24": Point(DAY, 600, 64)},
        ),
    )
    findings_list = [
        AccountFinding(UUID(int=9), "vk", "early_pack", 2, window_start, window_end, {}, (p.publication_id,)),
        AccountFinding(UUID(int=9), "vk", "early_response", 2, window_start, window_end, {}, (p.publication_id,)),
        AccountFinding(UUID(int=9), "vk", "late_engagement", 2, window_start, window_end, {}, (p.publication_id,)),
    ]
    discounts = account_reaction_discounts([p], findings_list, {UUID(int=9): {"cohort": {"median": 0.2}}})
    # max(58, ~29) + ~38 -> ~96 (NOT 58 + 29 + 38 = 125, and capped <= 105)
    assert discounts[p.publication_id] is not None and 90 <= discounts[p.publication_id] <= 102


def test_mixed_exact_then_rounded_telegram_reactions_not_zeroed_or_undercapped() -> None:
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)
    observed, views, raw_r, r_qual = [], [], [], []
    v, r = 0.0, 0.0
    for minute in range(15, 24 * 60 + 1, 15):
        age_h = (minute - 7.5) / 60.0
        if age_h < 2.0:
            v_rate, r_rate = 2000.0, 550.0  # exact <1K up to ~1.75h, then rounded "1.1K" by 2h
        elif 10.0 <= age_h < 11.0:
            v_rate, r_rate = 50.0, 1300.0  # +1300 reaction pack in rounded segment (1.1K -> 2.4K)
        else:
            v_rate, r_rate = 50.0, 1.0
        v += v_rate * 0.25
        r += r_rate * 0.25
        ri = int(round(r))
        observed.append(published + timedelta(minutes=minute))
        views.append(int(round(v)))
        if ri >= 1000:
            raw_r.append(_tg_display(ri))
            r_qual.append("rounded")
        else:
            raw_r.append(ri)
            r_qual.append("exact")
    series = PostSeries(
        uuid4(), uuid4(), "telegram", published, False, tuple(observed),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(raw_r)},
        qualities={Metric.VIEWS: ("exact",) * len(observed), Metric.REACTIONS: tuple(r_qual)},
        reaction_breakdowns=tuple({"👍": val} for val in raw_r),
    )
    prepared = prepare(series, observed[-1], CollectionCadence())
    sign = Sign(
        9, Family.SHAPE, Metric.REACTIONS, 0.9,
        Interval(published + timedelta(hours=10), published + timedelta(hours=11)),
        timedelta(hours=1), "rounded pack", {"kind": "bounded_burst", "measurementMode": "bounded_reaction_counts_v1"},
    )
    ep_r, ep_v = estimate_post_discounts(prepared, Level.PRONOUNCED_ANOMALY, [sign])
    assert ep_v is None
    # Exact segment ended by ~1.75h (<1K), yet rounded segment [10h, 11h] gained +1300 (1.1K -> 2.4K):
    # lower bound excess (~1100) exceeds last exact reading (~962) and is not zeroed or undercapped.
    assert ep_r is not None and 1000 <= ep_r <= 1350


def test_merged_initial_plateau_and_pattern14_keeps_episode_reactions() -> None:
    # First reading at 15m has 150 views and 100 reactions (R <= V so pattern 7 does not fire),
    # followed by 100 views/h, 1 reaction/h plateau for 24h: both Sign(9, mode="initial_plateau")
    # and Sign(14, [0, 15m]) fire and merge under ("reaction_episode",).
    series = _build_series(
        24 * 60, 15,
        view_rate_fn=lambda age_h: 600.0 if age_h < 0.25 else 100.0,
        reaction_rate_fn=lambda age_h: 400.0 if age_h < 0.25 else 1.0,
        platform="vk",
    )
    verdict = assess(series)
    assert verdict.level is Level.ARTIFICIAL_ACTIVITY_SIGNS
    merged = [s for s in verdict.signs if s.pattern == 9 and s.render.get("mode") == "initial_plateau"]
    assert merged and 14 in merged[0].render.get("sameEpisodePatterns", [])
    assert merged[0].interval.start == PUBLISHED
    assert verdict.episode_reactions is not None and 90 <= verdict.episode_reactions <= 100
    assert verdict.episode_views is None


def test_telegram_ending_at_power_of_10_reactions_and_views_not_zeroed_or_undercapped() -> None:
    # 1) Reactions burst [10h, 12h] brings exact 20 -> 980, then final reading lands at "1.0K"
    #    (where max_display_unit(1000) == 1000 gives raw low == 0).
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)
    obs, views_exact, react_vals, react_qual, breakdowns = [], [], [], [], []
    v = 0.0
    for minute in range(15, 13 * 60 + 1, 15):
        age_h = minute / 60.0
        obs.append(published + timedelta(minutes=minute))
        v += 50.0 * 0.25
        views_exact.append(int(round(v)))
        if age_h < 10.0:
            r_val = int(round(age_h * 2.0))
            react_vals.append(r_val)
            react_qual.append("exact")
            breakdowns.append({"👍": r_val} if r_val > 0 else {})
        elif age_h < 12.0:
            r_val = 20 + int(round((age_h - 10.0) * 480.0))  # reaches 980 at 12.0h (11.75h -> 860, 12.0h -> 980)
            react_vals.append(r_val)
            react_qual.append("exact")
            breakdowns.append({"👍": r_val})
        elif minute == 12 * 60:
            react_vals.append(980)
            react_qual.append("exact")
            breakdowns.append({"👍": 980})
        else:
            react_vals.append(1000)
            react_qual.append("rounded")
            breakdowns.append({"👍": 1000})
    r_series = PostSeries(
        uuid4(), uuid4(), "telegram", published, False, tuple(obs),
        {Metric.VIEWS: tuple(views_exact), Metric.REACTIONS: tuple(react_vals)},
        qualities={Metric.VIEWS: ("exact",) * len(obs), Metric.REACTIONS: tuple(react_qual)},
        reaction_breakdowns=tuple(breakdowns),
    )
    r_prep = prepare(r_series, obs[-1], CollectionCadence())
    r_sign = Sign(
        9, Family.SHAPE, Metric.REACTIONS, 0.9,
        Interval(published + timedelta(hours=10), published + timedelta(hours=12)),
        timedelta(hours=1), "pack", {"kind": "burst"},
    )
    assert react_vals[-1] == 1000
    ep_r, _ = estimate_post_discounts(r_prep, Level.ARTIFICIAL_ACTIVITY_SIGNS, [r_sign])
    assert ep_r is not None and 940 <= ep_r <= 980

    # 2) Views burst [10h, 12h] reaches 9.9K (low=9800) then ends at "10.0K" (raw low=0).
    obs_v, raw_v, qual_v, react_v = [], [], [], []
    v_acc, r_acc = 0.0, 0.0
    for minute in range(15, 24 * 60 + 1, 15):
        age_h = (minute - 7.5) / 60.0
        if age_h < 10.0:
            vr, rr = 50.0, 2.0
        elif age_h < 12.0:
            vr, rr = 4700.0, 0.0  # +9400 -> 9900 ("9.9K") at 12h
        else:
            vr, rr = 9.0, 0.25    # +108 -> 10008 ("10.0K", raw low=0) by 24h
        v_acc += vr * 0.25
        r_acc += rr * 0.25
        vi = int(round(v_acc))
        obs_v.append(published + timedelta(minutes=minute))
        shown_v = 10000 if vi >= 10000 else _tg_display(vi)
        raw_v.append(shown_v)
        qual_v.append("rounded" if vi >= 1000 else "exact")
        react_v.append(int(round(r_acc)))
    v_series = PostSeries(
        uuid4(), uuid4(), "telegram", published, False, tuple(obs_v),
        {Metric.VIEWS: tuple(raw_v), Metric.REACTIONS: tuple(react_v)},
        qualities={Metric.VIEWS: tuple(qual_v), Metric.REACTIONS: ("exact",) * len(obs_v)},
    )
    v_prep = prepare(v_series, obs_v[-1], CollectionCadence())
    assert raw_v[-1] == 10000
    assert v_prep.bounded_views is not None and v_prep.bounded_views.low[-1] == 0.0
    v_sign = Sign(
        19, Family.CROSS_METRIC, Metric.VIEWS, 0.85,
        Interval(published + timedelta(hours=10), published + timedelta(hours=12)),
        timedelta(hours=1), "view burst", {"kind": "view_burst", "outcome": "decoupled"},
    )
    _, ep_v = estimate_post_discounts(v_prep, Level.PRONOUNCED_ANOMALY, [v_sign])
    assert ep_v is not None and 9000 <= ep_v <= 9500

    # 3) Ending at "2.0K" (raw low=1000) after "1.9K" (low=1800) must not under-cap to 1000.
    obs_2k, v_2k, q_2k, r_2k = [], [], [], []
    va, ra = 0.0, 0.0
    for minute in range(15, 24 * 60 + 1, 15):
        age_h = (minute - 7.5) / 60.0
        if age_h < 10.0:
            vr, rr = 10.0, 0.5
        elif age_h < 12.0:
            vr, rr = 900.0, 0.0   # +1800 -> "1.9K" (low=1800) by 12h
        else:
            vr, rr = 9.0, 0.5     # reaches 2008 -> "2.0K" (raw low=1000) by 24h
        va += vr * 0.25
        ra += rr * 0.25
        vi = int(round(va))
        obs_2k.append(published + timedelta(minutes=minute))
        v_2k.append(2000 if 2000 <= vi < 2100 else _tg_display(vi))
        q_2k.append("rounded" if vi >= 1000 else "exact")
        r_2k.append(int(round(ra)))
    s_2k = PostSeries(
        uuid4(), uuid4(), "telegram", published, False, tuple(obs_2k),
        {Metric.VIEWS: tuple(v_2k), Metric.REACTIONS: tuple(r_2k)},
        qualities={Metric.VIEWS: tuple(q_2k), Metric.REACTIONS: ("exact",) * len(obs_2k)},
    )
    p_2k = prepare(s_2k, obs_2k[-1], CollectionCadence())
    assert v_2k[-1] == 2000
    assert p_2k.bounded_views is not None and p_2k.bounded_views.low[-1] == 1000.0
    sign_2k = Sign(
        19, Family.CROSS_METRIC, Metric.VIEWS, 0.85,
        Interval(published + timedelta(hours=10), published + timedelta(hours=12)),
        timedelta(hours=1), "view burst", {"kind": "view_burst", "outcome": "decoupled"},
    )
    _, ep_v_2k = estimate_post_discounts(p_2k, Level.PRONOUNCED_ANOMALY, [sign_2k])
    assert ep_v_2k is not None and 1600 <= ep_v_2k <= 1800


def _build_5min_poll_series(
    *,
    platform: str,
    published: datetime,
    total_hours: int,
    view_rate_at,
    reaction_rate_at,
    view_jitter_polls: dict[int, int] | None = None,
    reaction_jitter_polls: dict[int, int] | None = None,
    include_origin: bool = False,
) -> PostSeries:
    observed: list[datetime] = []
    views: list[int] = []
    reactions: list[int] = []
    v_acc = 0.0
    r_acc = 0.0
    view_jitter_polls = view_jitter_polls or {}
    reaction_jitter_polls = reaction_jitter_polls or {}
    if include_origin:
        observed.append(published)
        views.append(0)
        reactions.append(0)
    for poll in range(1, total_hours * 12 + 1):
        hour = (poll - 1) // 12
        v_acc += max(0.0, view_rate_at(hour)) / 12.0
        r_acc += max(0.0, reaction_rate_at(hour)) / 12.0
        if poll in view_jitter_polls:
            raw_v = max(0, views[-1] + view_jitter_polls[poll])
        else:
            raw_v = max(0, int(round(v_acc)))
        if poll in reaction_jitter_polls:
            raw_r = max(0, reactions[-1] + reaction_jitter_polls[poll])
        else:
            raw_r = max(0, int(round(r_acc)))
        observed.append(published + timedelta(minutes=poll * 5))
        views.append(raw_v)
        reactions.append(raw_r)
    return PostSeries(
        uuid4(), uuid4(), platform, published, False, tuple(observed),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)},
    )


def test_late_linear_feed_discount_does_not_expand_into_organic_launch() -> None:
    # MAX post at 16:00 MSK (13:00 UTC): organic 0-6h (+320 views), 6-7h (+35 views),
    # night linear feed 7-21h (+65/h, +910 views), quiet day-2 tail (6/h),
    # and minor -2 view wobbles in both 7-21h feed and 22-26h tail.
    published = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
    launch_rates = (105.0, 65.0, 50.0, 40.0, 35.0, 25.0)
    jitter_polls = {hour * 12 + 6: -2 for hour in (8, 12, 16, 20, 22, 23, 24, 25)}

    def v_rate(hour: int) -> float:
        if hour < 6:
            return launch_rates[hour]
        if hour == 6:
            return 35.0
        if hour < 21:
            return 65.0
        return 6.0

    def r_rate(hour: int) -> float:
        if hour == 0:
            return 3.0
        if hour < 4:
            return 1.0
        if hour < 21:
            return 0.0
        return 0.5

    series = _build_5min_poll_series(
        platform="max",
        published=published,
        total_hours=36,
        view_rate_at=v_rate,
        reaction_rate_at=r_rate,
        view_jitter_polls=jitter_polls,
        include_origin=True,
    )
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    sign = Sign(
        1, Family.VELOCITY, Metric.VIEWS, 0.92,
        Interval(published + timedelta(hours=7), published + timedelta(hours=21)),
        timedelta(hours=1), "night linear feed", {"kind": "linear"},
    )
    ep_r, ep_v = estimate_post_discounts(prepared, Level.ARTIFICIAL_ACTIVITY_SIGNS, [sign])
    assert ep_r is None
    assert ep_v is not None
    assert ep_v < 910
    assert 700 <= ep_v <= 880


def test_short_views_discount_preserves_origin_and_left_expansion() -> None:
    # 1) short_views seed [15m, 2h] with first observation at 5m (grid15.edges[0] = 15m)
    #    must keep allow_origin=True and include the [0, 15m] origin sliver.
    published = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
    series = _build_5min_poll_series(
        platform="vk",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 500.0 if h < 2 else 20.0,
        reaction_rate_at=lambda h: 0.0 if h < 2 else 1.0,
        include_origin=False,
    )
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    grid15 = prepared.metrics[Metric.VIEWS].grids[timedelta(minutes=15)]
    assert grid15.edges[0] == 15 * 60
    seed_early = Sign(
        1, Family.VELOCITY, Metric.VIEWS, 0.95,
        Interval(published + timedelta(minutes=15), published + timedelta(hours=2)),
        timedelta(minutes=15), "short pack", {"kind": "linear", "mode": "short_views"},
    )
    _, ep_v = estimate_post_discounts(prepared, Level.ARTIFICIAL_ACTIVITY_SIGNS, [seed_early])
    # [15m, 2h] alone is 875 raw views; including [0, 15m] adds +125 -> 1000 - 2*20 = 960.
    assert ep_v is not None and 940 <= ep_v <= 980

    # 2) short_views seed at 7-9h (6-12h window) and non-pattern-1 seed at 7-9h both keep min_start=0.0
    #    and expand left across a qualifying 5-7h ramp below 6h.
    late_pack = _build_5min_poll_series(
        platform="vk",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 20.0 if h < 5 else (300.0 if h < 9 else 20.0),
        reaction_rate_at=lambda h: 1.0 if h < 5 or h >= 9 else 0.0,
        include_origin=True,
    )
    prep_late = prepare(late_pack, late_pack.observed_at[-1], CollectionCadence())
    late_short_sign = Sign(
        1, Family.VELOCITY, Metric.VIEWS, 0.95,
        Interval(published + timedelta(hours=7), published + timedelta(hours=9)),
        timedelta(minutes=15), "late short pack", {"kind": "linear", "mode": "short_views"},
    )
    _, ep_late_short = estimate_post_discounts(prep_late, Level.ARTIFICIAL_ACTIVITY_SIGNS, [late_short_sign])
    # Expands across [5h, 9h]: 4 * (300 - 20) = 1120 (exceeds 2h-only 560 and [6h,9h] 840).
    assert ep_late_short is not None and 1050 <= ep_late_short <= 1160

    non_p1_sign = Sign(
        19, Family.CROSS_METRIC, Metric.VIEWS, 0.85,
        Interval(published + timedelta(hours=7), published + timedelta(hours=9)),
        timedelta(hours=1), "decoupled burst", {"kind": "view_burst", "outcome": "decoupled"},
    )
    _, ep_non_p1 = estimate_post_discounts(prep_late, Level.PRONOUNCED_ANOMALY, [non_p1_sign])
    assert ep_non_p1 is not None and 1050 <= ep_non_p1 <= 1160


def test_discount_does_not_mask_reaction_drops_as_view_jitter() -> None:
    published = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
    # Hour 8 has elevated reaction rate (100/h) AND a -1 drop inside (grid.negative[8] == True)
    # while net hourly rate is still positive (+99/h). Outside rate and ERV must still skip hour 8.
    series = _build_5min_poll_series(
        platform="max",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 100.0,
        reaction_rate_at=lambda h: 100.0 if h == 8 else 2.0,
        reaction_jitter_polls={8 * 12 + 6: -1},
        include_origin=True,
    )
    prepared = prepare(series, series.observed_at[-1], CollectionCadence())
    reactions_data = prepared.metrics[Metric.REACTIONS]
    r_grid = reactions_data.grids[timedelta(hours=1)]
    assert bool(r_grid.negative[8]) is True
    assert r_grid.rates[8] > 0

    bg_rate = _outside_rate(prepared, reactions_data, [(15 * HOUR, 18 * HOUR)], 15 * HOUR, 18 * HOUR)
    assert abs(bg_rate * HOUR - 2.0) <= 0.2

    # When hours 7, 8, 9 are outside, hour 8 (100/h reactions with -1 drop) must be skipped -> ERV stays 0.02.
    erv = _outside_erv(prepared, [(0.0, 7 * HOUR), (10 * HOUR, 24 * HOUR)], 15 * HOUR, 18 * HOUR)
    assert erv is not None and abs(erv - 0.02) <= 0.002

    # Consecutive -1 reaction wobbles on hours 11, 12 (net +99/h) must NOT be masked during reaction expansion.
    r_expand_series = _build_5min_poll_series(
        platform="max",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 100.0,
        reaction_rate_at=lambda h: 100.0 if 9 <= h < 13 else 2.0,
        reaction_jitter_polls={11 * 12 + 6: -1, 12 * 12 + 6: -1},
        include_origin=True,
    )
    prep_r = prepare(r_expand_series, r_expand_series.observed_at[-1], CollectionCadence())
    r_sign = Sign(
        9, Family.SHAPE, Metric.REACTIONS, 0.9,
        Interval(published + timedelta(hours=9), published + timedelta(hours=11)),
        timedelta(hours=1), "burst", {"kind": "plateau"},
    )
    ep_r, _ = estimate_post_discounts(prep_r, Level.ARTIFICIAL_ACTIVITY_SIGNS, [r_sign])
    assert ep_r is not None and 180 <= ep_r <= 205


def test_minor_view_jitter_tolerated_in_view_expansion_and_outside_rate() -> None:
    published = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
    # Consecutive -2 view wobbles in feed hours 15, 16 and tail hours 22..25 (net rates > 0).
    jitter_polls = {hour * 12 + 6: -2 for hour in (15, 16, 22, 23, 24, 25)}

    def make_case(extra_drop_polls: dict[int, int] | None = None):
        polls = dict(jitter_polls)
        if extra_drop_polls:
            polls.update(extra_drop_polls)
        series = _build_5min_poll_series(
            platform="max",
            published=published,
            total_hours=30,
            view_rate_at=lambda h: 120.0 if h == 0 else (20.0 if h < 7 else (65.0 if h < 21 else 6.0)),
            reaction_rate_at=lambda h: 2.0 if h == 0 else (0.5 if h < 7 or h >= 21 else 0.0),
            view_jitter_polls=polls,
            include_origin=True,
        )
        return prepare(series, series.observed_at[-1], CollectionCadence())

    prep_minor = make_case()
    # Narrow seed [9h, 15h] must expand left to 7h and right across consecutive -2 jitter hours 15..16 to 21h.
    narrow_seed = Sign(
        1, Family.VELOCITY, Metric.VIEWS, 0.92,
        Interval(published + timedelta(hours=9), published + timedelta(hours=15)),
        timedelta(hours=1), "feed core", {"kind": "linear"},
    )
    _, ep_minor = estimate_post_discounts(prep_minor, Level.ARTIFICIAL_ACTIVITY_SIGNS, [narrow_seed])
    assert ep_minor is not None and 800 <= ep_minor <= 850

    # _outside_rate and _outside_erv include the 22-25h tail cells with -2 wobbles.
    views_data = prep_minor.metrics[Metric.VIEWS]
    bg_rate = _outside_rate(prep_minor, views_data, [(0.0, 21 * HOUR), (26 * HOUR, 30 * HOUR)], 9 * HOUR, 15 * HOUR)
    assert abs(bg_rate * HOUR - 6.0) <= 0.5
    erv = _outside_erv(prep_minor, [(0.0, 21 * HOUR), (26 * HOUR, 30 * HOUR)], 9 * HOUR, 15 * HOUR)
    assert erv is not None and erv > 0

    # Major view drop (-25 at ~790 views, > max(10, 2%)) on hours 15, 16 is NOT masked and blocks expansion past 15h.
    prep_major = make_case({15 * 12 + 6: -25, 16 * 12 + 6: -25})
    _, ep_major = estimate_post_discounts(prep_major, Level.ARTIFICIAL_ACTIVITY_SIGNS, [narrow_seed])
    assert ep_major is not None and 400 <= ep_major <= 520
