"""Regression tests for linear_feed v2.10 hardening."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

import numpy as np
import pytest

from anomaly_analysis.v2.detectors import DetectorContext, linear_feed
from anomaly_analysis.v2.detectors.view_burst_response import BurstResponse
from anomaly_analysis.v2.domain import Metric, PostSeries
from anomaly_analysis.v2.series import HOUR, CollectionCadence, prepare

CADENCE = CollectionCadence()


def _tg_display(value: int) -> tuple[int, str]:
    """Telegram display precision: exact below 1 000, three significant digits above."""
    if value < 1000:
        return value, "exact"
    step = 10 if value < 10_000 else 100 if value < 100_000 else 1000
    return (value // step) * step, "rounded"


def _build_5min_series(
    *,
    platform: str,
    published: datetime,
    total_hours: int,
    view_rate_at,
    reaction_step_at,
    jitter_polls: dict[int, int] | None = None,
    reaction_jitter_polls: dict[int, int] | None = None,
    rounded_tg: bool = False,
    pub_id: int = 9001,
) -> PostSeries:
    """Deterministic 5-minute observation series from hourly rates and per-poll deltas."""
    observed: list[datetime] = [published]
    views: list[int] = [0]
    reactions: list[int] = [0]
    v_qualities: list[str] = ["exact"]
    v_acc = 0.0
    r_acc = 0.0
    jitter_polls = jitter_polls or {}
    reaction_jitter_polls = reaction_jitter_polls or {}

    total_polls = total_hours * 12
    for poll in range(1, total_polls + 1):
        age_min = poll * 5
        hour = (age_min - 1) // 60
        v_acc += view_rate_at(hour) / 12.0
        r_acc += reaction_step_at(hour, poll - 1 - hour * 12)
        if poll in jitter_polls:
            raw_v = max(0, views[-1] + jitter_polls[poll])
        else:
            raw_v = max(0, int(round(v_acc)))
        if poll in reaction_jitter_polls:
            raw_r = max(0, reactions[-1] + reaction_jitter_polls[poll])
        else:
            raw_r = max(0, int(round(r_acc)))
        if rounded_tg:
            shown_v, v_qual = _tg_display(raw_v)
            if views and shown_v < views[-1]:
                shown_v = views[-1]
        else:
            shown_v, v_qual = raw_v, "exact"
        observed.append(published + timedelta(minutes=age_min))
        views.append(shown_v)
        reactions.append(raw_r)
        v_qualities.append(v_qual)

    return PostSeries(
        UUID(int=pub_id),
        UUID(int=pub_id + 1000),
        platform,
        published,
        False,
        tuple(observed),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)},
        qualities={
            Metric.VIEWS: tuple(v_qualities),
            Metric.REACTIONS: ("exact",) * len(observed),
        },
    )


def _view_signs(series: PostSeries, *, offset: int | None = 0):
    prepared = prepare(series, series.observed_at[-1], CADENCE)
    context = DetectorContext(series.platform, audience_offset=offset)
    return [s for s in linear_feed.detect(prepared, context) if s.metric is Metric.VIEWS]


def test_max_minor_view_jitter_does_not_fragment_linear_feed() -> None:
    # 16:00 MSK = 13:00 UTC -> 23:00 MSK is age 7 h, 13:00 MSK is age 21 h.
    published = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
    jitter_polls = {}
    # Single-poll -1..-5 drops inside 6 of the 14 feed hours (7..20) and cliff hours (21..22).
    for idx, hour in enumerate((7, 9, 12, 14, 17, 19, 21, 22)):
        jitter_polls[hour * 12 + 6] = -(1 + (idx % 5))

    def view_rate(hour: int) -> float:
        if hour == 0:
            return 120.0
        if hour < 7:
            return 30.0
        if hour < 21:
            return 65.0
        return 15.0

    def reaction_step(hour: int, sub: int) -> float:
        if hour == 0:
            return 1.0
        if hour < 7:
            return 1.0 / 12.0
        if hour == 7:
            return 45.0 / 12.0
        if hour < 21:
            return 0.0
        return 0.5 / 12.0

    series = _build_5min_series(
        platform="max",
        published=published,
        total_hours=30,
        view_rate_at=view_rate,
        reaction_step_at=reaction_step,
        jitter_polls=jitter_polls,
        pub_id=9101,
    )
    signs = _view_signs(series, offset=0)
    assert len(signs) == 1
    sign = signs[0]
    assert sign.strength >= 0.9
    assert sign.render.get("plateauEvidence") == linear_feed.CONFIRMED_HOURLY_MODE
    assert sign.render.get("throughQuiet") is True
    assert sign.render.get("decoupled") is True
    assert (sign.interval.start - published) >= timedelta(hours=6)

    # ADR-018: unknown clock or +6 shift moving the night interval to daytime must abstain.
    assert _view_signs(series, offset=None) == []
    assert _view_signs(series, offset=6) == []


def test_refine_fallback_keeps_flat_window_when_pelt_exceeds_max_cv() -> None:
    # 18:00 MSK = 15:00 UTC -> age 6..12h is 00:00..06:00 MSK (through quiet window).
    # Core 6..12h oscillates 47/73 (cv = 0.217 <= 0.25); trailing hour 12 is 35/h.
    # PELT absorbs hour 12 into the segment, raising cv > 0.25; fallback must retain core.
    published = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)

    def view_rate(hour: int) -> float:
        if hour == 0:
            return 180.0
        if hour < 6:
            return 9.0 if hour % 2 == 1 else 11.0
        if hour < 12:
            return 47.0 if hour % 2 == 0 else 73.0
        if hour == 12:
            return 35.0
        return 4.0 if hour % 2 == 1 else 6.0

    series = _build_5min_series(
        platform="max",
        published=published,
        total_hours=20,
        view_rate_at=view_rate,
        reaction_step_at=lambda hour, sub: 0.5 / 12.0 if hour < 6 or hour >= 13 else 0.0,
        pub_id=9102,
    )
    prepared = prepare(series, series.observed_at[-1], CADENCE)
    data = prepared.metrics[Metric.VIEWS]
    grid = data.grids[timedelta(hours=1)]
    rates = grid.rates * HOUR
    observed = grid.usable & ~grid.negative
    valid = observed & (grid.rates > 0)

    # Verify the synthetic shape triggers PELT to exceed MAX_CV before fallback rescues it.
    refined_begin, refined_end = linear_feed._refine(rates, valid, 6, 12)
    assert (refined_begin, refined_end) == (6, 13)
    refined_seg = rates[refined_begin:refined_end]
    assert refined_seg.std() / refined_seg.mean() > linear_feed.MAX_CV

    signs = linear_feed._scan(prepared, DetectorContext("max", audience_offset=0), Metric.VIEWS, data, grid)
    assert len(signs) == 1
    assert signs[0].strength >= 0.9


def test_widen_clamps_to_min_onset_age_and_rolls_back_when_decoupling_flips() -> None:
    # Subcase A: 16:00 MSK; hours 1..5 have 70/h and 25/h pauses matching 65/h widen band.
    # Left widening must stop at MIN_ONSET_AGE (6h) and never pull start into hours 1..5.
    published_a = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
    early_rates = [140.0, 70.0, 25.0, 25.0, 70.0, 70.0, 25.0]

    def view_rate_a(hour: int) -> float:
        if hour < 7:
            return early_rates[hour]
        if hour < 20:
            return 65.0
        return 15.0

    series_a = _build_5min_series(
        platform="max",
        published=published_a,
        total_hours=28,
        view_rate_at=view_rate_a,
        reaction_step_at=lambda hour, sub: (2.0 / 12.0 if hour < 7 else (0.5 / 12.0 if hour >= 20 else 0.0)),
        pub_id=9103,
    )
    signs_a = _view_signs(series_a, offset=0)
    assert len(signs_a) == 1
    assert (signs_a[0].interval.start - published_a) >= timedelta(hours=6)

    # Subcase B: 18:00 MSK -> 03:00-08:00 MSK is age 9..14h (5h quiet core at 65/h, 0 reactions).
    # Age 14..15h is a 20/h pause; age 15..19h is 60/h with 15 reactions/h (4 burst hours > max(2, 10//3)).
    # Widening flips decoupled to False, so _judge must roll back to core (9..14h).
    published_b = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)

    def view_rate_b(hour: int) -> float:
        if hour == 0:
            return 150.0
        if hour < 9:
            return 30.0
        if hour < 14:
            return 65.0
        if hour == 14:
            return 20.0
        if hour < 19:
            return 60.0
        return 12.0

    def reaction_step_b(hour: int, sub: int) -> float:
        if hour < 9:
            return 1.0 / 12.0
        if hour < 15:
            return 0.0
        if hour < 19:
            return 15.0 / 12.0
        return 0.5 / 12.0

    series_b = _build_5min_series(
        platform="max",
        published=published_b,
        total_hours=26,
        view_rate_at=view_rate_b,
        reaction_step_at=reaction_step_b,
        pub_id=9104,
    )
    signs_b = _view_signs(series_b, offset=0)
    assert len(signs_b) == 1
    sign_b = signs_b[0]
    assert sign_b.render.get("decoupled") is True
    assert sign_b.strength >= 0.9
    assert (sign_b.interval.start - published_b) == timedelta(hours=9)
    assert (sign_b.interval.end - published_b) == timedelta(hours=14)


def test_burst_robust_decoupled_handles_high_rate_vk_and_multi_hour_max_burst() -> None:
    # 1) High-rate daytime VK shape (bg ~55/h, 8h feed = 1530/h, +87 reactions in hour 1,
    #    0 in hours 2..8, then 27/h inside FEED_LIMIT=(22h, 26h) during daytime after-window).
    def vk_series(
        feed_rate: float,
        after_rate: float,
        *,
        published: datetime,
        feed_start: int = 18,
        feed_end: int = 26,
        coupled: bool = False,
        pub_id: int = 9105,
    ) -> PostSeries:
        def view_rate(hour: int) -> float:
            if hour < 4:
                return 200.0
            if hour < feed_start:
                return 55.0
            if hour < feed_end:
                return 1540.0 if (hour == feed_start and feed_rate == 1530.0) else feed_rate
            return after_rate

        def reaction_step(hour: int, sub: int) -> float:
            if hour < 4:
                return (200.0 * 0.008) / 12.0 if not coupled else (200.0 * 0.03) / 12.0
            if hour < feed_start:
                return (55.0 * 0.008) / 12.0 if not coupled else (55.0 * 0.03) / 12.0
            if hour < feed_end:
                if coupled:
                    return (feed_rate * 0.03) / 12.0
                return 87.0 / 12.0 if hour == feed_start else 0.0
            return (after_rate * 0.01) / 12.0 if not coupled else (after_rate * 0.03) / 12.0

        return _build_5min_series(
            platform="vk",
            published=published,
            total_hours=34,
            view_rate_at=view_rate,
            reaction_step_at=reaction_step,
            pub_id=pub_id,
        )

    # 15:15 MSK with 17..25h (25h inside FEED_LIMIT=(22h, 26h)) and 14:15 MSK with 18..26h (26h boundary):
    published_1515 = datetime(2026, 12, 10, 12, 15, tzinfo=timezone.utc)
    published_1415 = datetime(2026, 12, 10, 11, 15, tzinfo=timezone.utc)
    for pub_dt, f_start, f_end, pid in (
        (published_1515, 17, 25, 9105),
        (published_1415, 18, 26, 9123),
    ):
        mifi_signs = _view_signs(
            vk_series(1530.0, 27.0, published=pub_dt, feed_start=f_start, feed_end=f_end, pub_id=pid),
            offset=0,
        )
        assert len(mifi_signs) == 1
        assert mifi_signs[0].render.get("decoupled") is True
        assert mifi_signs[0].render.get("stepDown") is True
        assert mifi_signs[0].strength >= 0.9

    # 1000/h (~18x bg) without cliff: detected when decoupled, rejected when coupled (3% throughout).
    decoupled_1000 = _view_signs(
        vk_series(1000.0, 500.0, published=published_1515, coupled=False, pub_id=9106),
        offset=0,
    )
    assert len(decoupled_1000) == 1
    assert decoupled_1000[0].render.get("decoupled") is True
    assert _view_signs(
        vk_series(1000.0, 500.0, published=published_1515, coupled=True, pub_id=9107),
        offset=0,
    ) == []

    # 2) Multi-hour MAX burst: 14h night feed at 70/h (7..21h), 4h with +40 reactions/h,
    #    then 10h with 2 reactions total -> rem_rate ~0.00286 (between 0.20*out and 0.35*out, <= 0.005).
    published_max = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)  # 16:00 MSK

    def max_burst_series(burst_hours: int, pub_id: int) -> PostSeries:
        def view_rate(hour: int) -> float:
            if hour == 0:
                return 160.0
            if hour < 7:
                return 30.0
            if hour < 21:
                return 70.0
            return 20.0

        def reaction_step(hour: int, sub: int) -> float:
            if hour == 0:
                return 2.0 / 12.0
            if hour < 7:
                return 0.4 / 12.0
            if hour < 21:
                offset_h = hour - 7
                if offset_h < burst_hours:
                    return 40.0 / 12.0
                return 1.0 / 12.0 if offset_h in (burst_hours, burst_hours + 2) else 0.0
            return 0.4 / 12.0

        return _build_5min_series(
            platform="max",
            published=published_max,
            total_hours=30,
            view_rate_at=view_rate,
            reaction_step_at=reaction_step,
            pub_id=pub_id,
        )

    max_4h = max_burst_series(4, pub_id=9108)
    max_signs = _view_signs(max_4h, offset=0)
    assert len(max_signs) == 1
    assert max_signs[0].render.get("decoupled") is True
    assert max_signs[0].strength >= 0.9

    # 3) Too many burst hours (> max(2, n // 3)): 5 of 10 hours with reactions -> False.
    published_10h = datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)
    too_many = _build_5min_series(
        platform="max",
        published=published_10h,
        total_hours=24,
        view_rate_at=lambda h: 150.0 if h == 0 else (30.0 if h < 7 else (70.0 if h < 17 else 20.0)),
        reaction_step_at=lambda h, sub: (
            2.0 / 12.0 if h == 0 else (0.5 / 12.0 if h < 7 or h >= 17 else (40.0 / 12.0 if h - 7 < 5 else 0.0))
        ),
        pub_id=9109,
    )
    prep_many = prepare(too_many, too_many.observed_at[-1], CADENCE)
    grid_many = prep_many.metrics[Metric.VIEWS].grids[timedelta(hours=1)]
    assert linear_feed._view_feed_decoupled(
        prep_many, 7 * HOUR, 17 * HOUR, grid=grid_many, begin=7, end=17,
    ) is False


@pytest.mark.parametrize("outcome,share", [("coupled", 0.65), ("intermediate", 0.35)])
def test_vk_burst_response_coupled_or_intermediate_blocks_relaxed_branch(
    monkeypatch, outcome: str, share: float,
) -> None:
    published = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    def make_vk(hour_reactions: dict[int, float], pub_id: int) -> PostSeries:
        return _build_5min_series(
            platform="vk",
            published=published,
            total_hours=24,
            view_rate_at=lambda h: 100.0 if h < 8 else (500.0 if h < 16 else 40.0),
            reaction_step_at=lambda h, sub: (
                hour_reactions.get(h, 0.0) / 12.0
                if 8 <= h < 16
                else ((100.0 if h < 8 else 40.0) * 0.015 / 12.0)
            ),
            pub_id=pub_id,
        )

    fake_burst = BurstResponse(
        start_age=8 * HOUR,
        end_age=16 * HOUR,
        views=4000.0,
        reactions=30.0,
        outside_views=1120.0,
        outside_reactions=17.0,
        reference_views=5120.0,
        share=share,
        surprise=0.2,
    )
    assert fake_burst.outcome == outcome
    monkeypatch.setattr(linear_feed, "burst_response", lambda prepared: fake_burst)

    # 1) Whole-segment low reactions (0 reactions inside, no burst hour) -> blocked when br_non_decoupled.
    whole_seg = make_vk({}, pub_id=9110)
    prep_whole = prepare(whole_seg, whole_seg.observed_at[-1], CADENCE)
    grid_whole = prep_whole.metrics[Metric.VIEWS].grids[timedelta(hours=1)]
    assert linear_feed._view_feed_decoupled(
        prep_whole, 8 * HOUR, 16 * HOUR, grid=grid_whole, begin=8, end=16,
    ) is False

    # 2) Relaxed 0.35 * out_rate branch (hour 8 has +30 burst reactions, hours 9..15 have 2/h -> 0.004):
    #    out_rate ~= 0.015 -> 0.20*out = 0.003 < 0.004 <= 0.35*out = 0.00525 -> blocked by br_non_decoupled!
    relaxed_map = {8: 30.0, **{h: 2.0 for h in range(9, 16)}}
    relaxed_seg = make_vk(relaxed_map, pub_id=9111)
    prep_relaxed = prepare(relaxed_seg, relaxed_seg.observed_at[-1], CADENCE)
    grid_relaxed = prep_relaxed.metrics[Metric.VIEWS].grids[timedelta(hours=1)]
    assert linear_feed._view_feed_decoupled(
        prep_relaxed, 8 * HOUR, 16 * HOUR, grid=grid_relaxed, begin=8, end=16,
    ) is False

    # 3) Strict DECOUPLED = 0.20 after burst-hour exclusion (hour 8 has +30 burst reactions, hours 9..15 have 0):
    strict_seg = make_vk({8: 30.0}, pub_id=9112)
    prep_strict = prepare(strict_seg, strict_seg.observed_at[-1], CADENCE)
    grid_strict = prep_strict.metrics[Metric.VIEWS].grids[timedelta(hours=1)]
    assert linear_feed._view_feed_decoupled(
        prep_strict, 8 * HOUR, 16 * HOUR, grid=grid_strict, begin=8, end=16,
    ) is True


def test_bounded_views_telegram_quiet_feed_and_split_non_burst_run() -> None:
    # 18:00 MSK = 15:00 UTC -> 00:00..10:00 MSK is age 6..16h (crosses 03:00..07:00 MSK).
    published = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)

    # 1) Rounded 1.2K..1.9K across quiet window with >= 30/h lower-bound growth and 1 burst hour
    #    (leaving >= 4h contiguous non-burst run with growth_bounds >= 100) -> detected.
    detected_series = _build_5min_series(
        platform="telegram",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 1000.0 if h == 0 else (40.0 if h < 6 else (75.0 if h < 16 else 25.0)),
        reaction_step_at=lambda h, sub: (
            2.0 / 12.0 if h < 6 or h >= 16 else (25.0 / 12.0 if h == 7 else 0.0)
        ),
        rounded_tg=True,
        pub_id=9113,
    )
    signs = _view_signs(detected_series, offset=0)
    assert len(signs) == 1
    assert signs[0].render.get("measurementMode") == "bounded_views"
    assert signs[0].render.get("throughQuiet") is True
    assert signs[0].render.get("decoupled") is True
    assert signs[0].strength >= 0.9

    # 2) Split run leaving only <= 2h contiguous chunks (7h window 6..13h, burst at hours 8 and 11) -> False.
    split_series = _build_5min_series(
        platform="telegram",
        published=published,
        total_hours=20,
        view_rate_at=lambda h: 1000.0 if h == 0 else (40.0 if h < 6 else (100.0 if h < 13 else 25.0)),
        reaction_step_at=lambda h, sub: (
            2.0 / 12.0 if h < 6 or h >= 13 else (25.0 / 12.0 if h in (8, 11) else 0.0)
        ),
        rounded_tg=True,
        pub_id=9114,
    )
    prep_split = prepare(split_series, split_series.observed_at[-1], CADENCE)
    assert prep_split.bounded_views is not None
    grid_split = prep_split.bounded_views.data.grids[timedelta(hours=1)]
    assert linear_feed._view_feed_decoupled(
        prep_split, 6 * HOUR, 13 * HOUR, prep_split.bounded_views, grid=grid_split, begin=6, end=13,
    ) is False

    # 3) Rounded Telegram feed with midpoint rate ~45/h across 6..17h (11h) where lower-bound
    #    growth_bounds[0] / 11h < 30/h (1.1K..1.6K -> low 1500 - high 1200 = 300 -> 27.3/h) -> None / ().
    low_bound_series = _build_5min_series(
        platform="telegram",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 950.0 if h == 0 else (30.0 if h < 6 else (500.0 / 11.0 if h < 17 else 20.0)),
        reaction_step_at=lambda h, sub: 1.0 / 12.0 if h < 6 or h >= 17 else 0.0,
        rounded_tg=True,
        pub_id=9115,
    )
    assert _view_signs(low_bound_series, offset=0) == []


def test_quiet_feed_rejects_low_rate_and_decaying_federal_or_eastern_nights() -> None:
    published_max = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)  # 16:00 MSK

    # 1) 25/h (< 30/h) night feed with 0 reactions -> ().
    slow_night = _build_5min_series(
        platform="max",
        published=published_max,
        total_hours=28,
        view_rate_at=lambda h: 80.0 if h == 0 else (15.0 if h < 7 else (25.0 if h < 21 else 10.0)),
        reaction_step_at=lambda h, sub: 0.5 / 12.0 if h < 7 or h >= 21 else 0.0,
        pub_id=9116,
    )
    assert _view_signs(slow_night, offset=0) == []

    # 2) 35/h night feed with daytime background 90/h (up=0.39 < 1.2) and after=20/h (dn=1.75 < 2.5) -> ().
    decaying_federal = _build_5min_series(
        platform="max",
        published=published_max,
        total_hours=28,
        view_rate_at=lambda h: 180.0 if h == 0 else (90.0 if h < 7 else (35.0 if h < 21 else 20.0)),
        reaction_step_at=lambda h, sub: 1.0 / 12.0 if h < 7 or h >= 21 else 0.0,
        pub_id=9117,
    )
    assert _view_signs(decaying_federal, offset=0) == []

    # 3) 60/h VK organic exit at 24h (up=1.5, dn=6.0, inside FEED_LIMIT=(22h, 26h)) -> ().
    published_vk = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)  # 12:00 MSK -> 24h is 12:00 MSK
    vk_organic_exit = _build_5min_series(
        platform="vk",
        published=published_vk,
        total_hours=32,
        view_rate_at=lambda h: 200.0 if h < 4 else (40.0 if h < 12 else (60.0 if h < 24 else 10.0)),
        reaction_step_at=lambda h, sub: (
            (200.0 if h < 4 else (40.0 if h < 12 else (60.0 if h < 24 else 10.0))) * 0.03 / 12.0
        ),
        pub_id=9118,
    )
    assert _view_signs(vk_organic_exit, offset=0) == []


def test_major_view_drop_and_reaction_wobble_are_not_masked() -> None:
    published = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # 18:00 MSK

    # 1) View drop > max(10, 2%) (here -15 at ~500 views) splits a 7h night feed (9..16h) into 3h + 3h -> ().
    #    Control with -4 minor jitter at the same poll is detected.
    major_drop = _build_5min_series(
        platform="max",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 200.0 if h == 0 else (20.0 if h < 9 else (65.0 if h < 16 else 10.0)),
        reaction_step_at=lambda h, sub: 0.5 / 12.0 if h < 9 or h >= 16 else 0.0,
        jitter_polls={12 * 12 + 6: -15},
        pub_id=9119,
    )
    assert _view_signs(major_drop, offset=0) == []

    minor_jitter_control = _build_5min_series(
        platform="max",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 200.0 if h == 0 else (20.0 if h < 9 else (65.0 if h < 16 else 10.0)),
        reaction_step_at=lambda h, sub: 0.5 / 12.0 if h < 9 or h >= 16 else 0.0,
        jitter_polls={12 * 12 + 6: -4},
        pub_id=9121,
    )
    assert len(_view_signs(minor_jitter_control, offset=0)) == 1

    # 2) Minor reaction wobble (-1) is NOT masked by minor_view_jitter and splits a 7h reaction feed (9..16h).
    #    Control without the -1 drop is detected.
    reaction_clean = _build_5min_series(
        platform="max",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 200.0 if h == 0 else (20.0 if h < 9 else 15.0),
        reaction_step_at=lambda h, sub: 2.0 / 12.0 if h < 9 else (24.0 / 12.0 if h < 16 else 1.0 / 12.0),
        pub_id=9122,
    )
    prep_rc = prepare(reaction_clean, reaction_clean.observed_at[-1], CADENCE)
    assert any(
        s.metric is Metric.REACTIONS
        for s in linear_feed.detect(prep_rc, DetectorContext("max", audience_offset=0))
    )

    reaction_wobble = _build_5min_series(
        platform="max",
        published=published,
        total_hours=24,
        view_rate_at=lambda h: 200.0 if h == 0 else (20.0 if h < 9 else 15.0),
        reaction_step_at=lambda h, sub: 2.0 / 12.0 if h < 9 else (24.0 / 12.0 if h < 16 else 1.0 / 12.0),
        reaction_jitter_polls={12 * 12 + 6: -1},
        pub_id=9120,
    )
    prep_rw = prepare(reaction_wobble, reaction_wobble.observed_at[-1], CADENCE)
    r_signs = [
        s for s in linear_feed.detect(prep_rw, DetectorContext("max", audience_offset=0))
        if s.metric is Metric.REACTIONS
    ]
    assert r_signs == []


@pytest.mark.parametrize("platform", ["max", "vk"])
def test_widen_rolls_back_to_core_when_quiet_pause_drops_through_quiet(platform: str) -> None:
    # 17:00 MSK = 14:00 UTC -> 01:00..05:00 MSK is age 8..12h (core, mean=65/h, 03..05 MSK at 55/h).
    # Age 12..14h (05..07 MSK) has 2/h pause cells inside QUIET_AUDIENCE_HOURS, bridged by _widen
    # to age 14..15h (65/h). That lowers quiet-hour mean to 28.5/h < 0.5*65, flipping through_quiet
    # to False while decoupled stays True -> must roll back to core (8..12h).
    published = datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)
    core_rates = {8: 75.0, 9: 75.0, 10: 55.0, 11: 55.0}

    def view_rate(hour: int) -> float:
        if hour == 0:
            return 150.0
        if hour < 7:
            return 30.0
        if hour == 7:
            return 10.0
        if hour in core_rates:
            return core_rates[hour]
        if hour < 14:
            return 2.0
        if hour == 14:
            return 65.0
        return 15.0

    def reaction_step(hour: int, sub: int) -> float:
        if hour == 0:
            return 3.0 / 12.0
        if hour < 7:
            return 1.0 / 12.0
        if hour < 15:
            return 0.0
        return 0.5 / 12.0

    series = _build_5min_series(
        platform=platform,
        published=published,
        total_hours=24,
        view_rate_at=view_rate,
        reaction_step_at=reaction_step,
        pub_id=9124 if platform == "max" else 9125,
    )
    prepared = prepare(series, series.observed_at[-1], CADENCE)
    grid = prepared.metrics[Metric.VIEWS].grids[timedelta(hours=1)]
    rates = grid.rates * HOUR
    valid = grid.usable & ~grid.negative
    assert linear_feed._widen(rates, valid, 8, 12, 65.0, min_cell=6) == (8, 15)

    signs = [
        s for s in linear_feed.detect(prepared, DetectorContext(platform, audience_offset=0))
        if s.metric is Metric.VIEWS
    ]
    assert len(signs) == 1
    sign = signs[0]
    assert (sign.interval.start - published) == timedelta(hours=8)
    assert (sign.interval.end - published) == timedelta(hours=12)
    assert sign.render.get("throughQuiet") is True
    assert sign.render.get("decoupled") is True
    assert sign.render.get("plateauEvidence") == linear_feed.CONFIRMED_HOURLY_MODE
    assert sign.strength >= 0.9
