"""Абсолютные детекторы v2 на синтетическом эталоне: паттерны 1, 6, 7, 8, 9."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import time
from uuid import UUID

import numpy as np
import pytest

from anomaly_analysis.v2.detectors import (
    ABSOLUTE_DETECTORS, DetectorContext, SiblingActivity, burst_plateau, joint_cliff, linear_feed,
    reactions_before_views, reactions_exceed_views, synchronous_rise,
)
from anomaly_analysis.v2.domain import Level, Metric, PostSeries
from anomaly_analysis.v2.levels import assess
from anomaly_analysis.v2.series import DAY, CollectionCadence, prepare
from anomaly_reference.mature_norms import synthetic_cases

CASES = synthetic_cases()
HONEST = ("honest_organic_telegram", "honest_organic_vk", "honest_organic_max", "honest_organic_rutube",
          "honest_second_wave_vk", "honest_daily_rhythm_telegram", "honest_forward_large_channel_telegram",
          "honest_forward_vk_reposts", "honest_gaps_telegram", "honest_truncated_start_vk")


def run(detector, name):
    case = CASES[name]
    subject = case.subject
    prepared = prepare(subject, subject.observed_at[-1], CollectionCadence())
    siblings = SiblingActivity.from_series(case.siblings, subject.observed_at[0].timestamp() - DAY,
                                           subject.observed_at[-1].timestamp()) if case.siblings else None
    return detector.detect(prepared, DetectorContext(subject.platform, None, siblings))


@pytest.mark.parametrize("detector,name", [
    (linear_feed, "p01_linear_feed_vk"),
    (linear_feed, "p01_linear_feed_rutube"),
    (linear_feed, "owner_vk_497246_linear_with_leading_likes"),
    (reactions_before_views, "p06_reactions_before_views_telegram"),
    (reactions_before_views, "owner_vk_497246_linear_with_leading_likes"),
    (reactions_before_views, "owner_vk_reaction_jumps_on_decayed_post"),
    (reactions_exceed_views, "p07_reactions_exceed_views_max"),
    (synchronous_rise, "p08_synchronous_rise_telegram"),
    (burst_plateau, "p09_burst_plateau_telegram"),
    (burst_plateau, "owner_vk_reaction_jumps_on_decayed_post"),
    (burst_plateau, "owner_vk_views_jump_second_day"),
])
def test_detector_finds_its_pattern_with_a_numeric_formula(detector, name):
    signs = run(detector, name)
    assert signs, name
    strongest = max(signs, key=lambda sign: sign.strength)
    assert strongest.pattern == detector.PATTERN and strongest.strength >= 0.7
    assert re.search(r"\d", strongest.formula) and strongest.render["kind"]
    assert not detector.NEEDS_NORM and strongest.norm_confidence is None


def test_linear_feed_formula_names_rate_fit_and_interval():
    (sign,) = [item for item in run(linear_feed, "owner_vk_497246_linear_with_leading_likes")
               if item.metric.value == "views"]
    # Просмотры растут с ~300 до ~26 000 за сутки после 1 д 21 ч.
    assert re.fullmatch(r"Δпросмотры ≈ 1 0\d\d·t \(t в часах\), R² = (0\.99\d|1\.000), t ∈ \[1д2[01]ч; 2д2[01]ч\], "
                        r"масштаб 1 ч(; затем обрыв до \d+/ч)?", sign.formula), sign.formula
    assert sign.render["slope"] == pytest.approx(1070, rel=0.03)


def test_owner_reaction_jumps_are_both_found():
    jumps = sorted(sign.render["reactionsDelta"] for sign in run(reactions_before_views,
                                                                 "owner_vk_reaction_jumps_on_decayed_post"))
    assert jumps == [pytest.approx(1450, rel=0.02), pytest.approx(3300, rel=0.02)]


@pytest.mark.parametrize("name", HONEST)
@pytest.mark.parametrize("detector", ABSOLUTE_DETECTORS, ids=lambda item: item.ID)
def test_detector_is_silent_on_honest_cases(detector, name):
    assert run(detector, name) == ()


def test_synchronous_rise_needs_the_other_posts():
    case = CASES["p08_synchronous_rise_telegram"]
    prepared = prepare(case.subject, case.subject.observed_at[-1], CollectionCadence())
    assert synchronous_rise.detect(prepared, DetectorContext("telegram")) == ()


@pytest.mark.benchmark
def test_five_absolute_detectors_on_1200_points_are_fast():
    subject = CASES["honest_organic_telegram"].subject
    assert len(subject.observed_at) >= 1200
    prepared = prepare(subject, subject.observed_at[-1], CollectionCadence())

    def once():
        context = DetectorContext(subject.platform)
        started = time.perf_counter()
        for detector in ABSOLUTE_DETECTORS:
            detector.detect(prepared, context)
        return time.perf_counter() - started

    once()
    # Бюджет — на порядок регрессий (векторизованный обрыв: 39 → 0,5 мс), а не
    # на миллисекунды: общие раннеры CI в 1,3–1,5 раза медленнее машины
    # разработчика, и 10 мс падали на main уже при 11,2 мс. Локально — ~9 мс;
    # 20 мс упали на main при 20,2 мс без изменений в детекторах (раннер ×2,2).
    assert np.min([once() for _ in range(15)]) < 0.030


def test_gradual_early_linear_reactions_0_to_6h_detected():
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)  # 12:00 MSK
    observed, views, reactions = [], [], []
    v = r = 0.0
    for minute in range(15, 24 * 60 + 1, 15):
        age_h = (minute - 1) / 60
        v_rate = 800.0 * (1 + age_h / 1.5) ** -1.8
        r_rate = 2.0 if age_h < 1.0 else (18.0 if age_h < 7.0 else 1.0)
        v += v_rate * 0.25
        r += r_rate * 0.25
        observed.append(published + timedelta(minutes=minute))
        views.append(int(round(v)))
        reactions.append(int(round(r)))
    series = PostSeries(UUID(int=101), UUID(int=201), "vk", published, False, tuple(observed),
                        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)})
    prepared = prepare(series, observed[-1], CollectionCadence())
    sign = linear_feed._gradual_reactions(prepared, DetectorContext("vk"))
    assert sign is not None and sign.pattern == 1 and sign.strength >= 0.9
    assert sign.render.get("plateauEvidence") == linear_feed.CONFIRMED_HOURLY_MODE
    verdict = assess(series)
    assert verdict.level is Level.ARTIFICIAL_ACTIVITY_SIGNS
    assert any(item.pattern == 1 for item in verdict.signs)

    # Without cliff, falling views + steady 18/h reactions -> rising reactions-per-view -> L2 (0.75).
    no_cliff_obs, no_cliff_v, no_cliff_r = [], [], []
    v = r = 0.0
    for minute in range(15, 16 * 60 + 1, 15):
        age_h = (minute - 1) / 60
        v_rate = 900.0 * (1 + age_h / 1.0) ** -1.8
        r_rate = 3.0 if age_h < 1.0 else (18.0 if age_h < 7.0 else 6.0)
        v += v_rate * 0.25
        r += r_rate * 0.25
        no_cliff_obs.append(published + timedelta(minutes=minute))
        no_cliff_v.append(int(round(v)))
        no_cliff_r.append(int(round(r)))
    no_cliff = PostSeries(UUID(int=111), UUID(int=211), "vk", published, False, tuple(no_cliff_obs),
                          {Metric.VIEWS: tuple(no_cliff_v), Metric.REACTIONS: tuple(no_cliff_r)})
    nc_prep = prepare(no_cliff, no_cliff_obs[-1], CollectionCadence())
    nc_sign = linear_feed._gradual_reactions(nc_prep, DetectorContext("vk", audience_offset=None))
    assert nc_sign is not None and nc_sign.pattern == 1 and 0.7 <= nc_sign.strength < 0.9

    # When views do not fall and only the daytime cliff proves the feed, audience_offset=None abstains cleanly.
    flat_v_obs, flat_v, flat_r = [], [], []
    v = r = 0.0
    for minute in range(15, 16 * 60 + 1, 15):
        age_h = (minute - 1) / 60
        r_rate = 2.0 if age_h < 1.0 else (18.0 if age_h < 7.0 else 1.0)
        v += 100.0 * 0.25
        r += r_rate * 0.25
        flat_v_obs.append(published + timedelta(minutes=minute))
        flat_v.append(int(round(v)))
        flat_r.append(int(round(r)))
    flat_v_series = PostSeries(UUID(int=112), UUID(int=212), "vk", published, False, tuple(flat_v_obs),
                               {Metric.VIEWS: tuple(flat_v), Metric.REACTIONS: tuple(flat_r)})
    fv_prep = prepare(flat_v_series, flat_v_obs[-1], CollectionCadence())
    assert linear_feed._gradual_reactions(fv_prep, DetectorContext("vk", audience_offset=0)) is not None
    assert linear_feed._gradual_reactions(fv_prep, DetectorContext("vk", audience_offset=None)) is None


def test_hourly_linear_feed_through_quiet_window_reaches_level3():
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)  # 12:00 MSK
    observed, views, reactions = [], [], []
    v = r = 0.0
    for minute in range(15, 36 * 60 + 1, 15):
        age_h = (minute - 1) / 60
        if age_h < 6.0:
            v_rate, r_rate = 300.0 * (1 + age_h / 2.0) ** -1.5, 6.0 * (1 + age_h / 2.0) ** -1.5
        elif age_h < 10.0:
            v_rate, r_rate = 20.0, 0.5
        elif age_h < 18.0:
            # 22:00-06:00 MSK = 02:00-10:00 Siberian (+4) -> crosses 03:00-07:00 quiet window.
            v_rate, r_rate = 250.0, 0.0
        else:
            v_rate, r_rate = 15.0, 0.5
        v += v_rate * 0.25
        r += r_rate * 0.25
        observed.append(published + timedelta(minutes=minute))
        views.append(int(round(v)))
        reactions.append(int(round(r)))
    series = PostSeries(UUID(int=102), UUID(int=202), "vk", published, False, tuple(observed),
                        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)})
    verdict = assess(series, audience_offset=4)
    assert verdict.level is Level.ARTIFICIAL_ACTIVITY_SIGNS
    assert any(sign.pattern == 1 and sign.render.get("plateauEvidence") == linear_feed.CONFIRMED_HOURLY_MODE
               for sign in verdict.signs)
    prepared = prepare(series, observed[-1], CollectionCadence())
    assert linear_feed.detect(prepared, DetectorContext("vk", audience_offset=None)) == ()


def test_joint_cliff_uses_audience_offset_and_emits_both_metrics():
    published = datetime(2026, 10, 5, 22, 0, tzinfo=timezone.utc)  # 01:00 MSK
    observed, views, reactions = [], [], []
    v = r = 0.0
    for minute in range(15, 16 * 60 + 1, 15):
        age_h = (minute - 1) / 60
        v_rate, r_rate = (85.0, 17.0) if age_h < 4.0 else (3.0, 0.5)
        v += v_rate * 0.25
        r += r_rate * 0.25
        observed.append(published + timedelta(minutes=minute))
        views.append(int(round(v)))
        reactions.append(int(round(r)))
    series = PostSeries(UUID(int=103), UUID(int=203), "vk", published, False, tuple(observed),
                        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)})
    prepared = prepare(series, observed[-1], CollectionCadence())
    assert joint_cliff.detect(prepared, DetectorContext("vk", audience_offset=None)) == ()
    assert joint_cliff.detect(prepared, DetectorContext("vk", audience_offset=0)) == ()
    (sign,) = joint_cliff.detect(prepared, DetectorContext("vk", audience_offset=5))
    assert sign.strength >= 0.9
    assert sign.render.get("plateauEvidence") == joint_cliff.CONFIRMED_CLIFF_MODE
    assert sign.render["episodeViews"] >= 200 and sign.render["episodeReactions"] >= 40
    assert "startAge" in sign.render and "endAge" in sign.render
    assert assess(series, audience_offset=5).level is Level.ARTIFICIAL_ACTIVITY_SIGNS

    # Below L3 volume thresholds (150 views, 35 reactions, ~9x drop) -> L2 (0.75) still emits episodeViews/Reactions.
    l2_obs, l2_v, l2_r = [], [], []
    v = r = 0.0
    for minute in range(15, 16 * 60 + 1, 15):
        age_h = (minute - 1) / 60
        v_rate, r_rate = (50.0, 12.0) if age_h < 4.0 else (5.0, 1.2)
        v += v_rate * 0.25
        r += r_rate * 0.25
        l2_obs.append(published + timedelta(minutes=minute))
        l2_v.append(int(round(v)))
        l2_r.append(int(round(r)))
    l2_series = PostSeries(UUID(int=113), UUID(int=213), "vk", published, False, tuple(l2_obs),
                           {Metric.VIEWS: tuple(l2_v), Metric.REACTIONS: tuple(l2_r)})
    l2_prep = prepare(l2_series, l2_obs[-1], CollectionCadence())
    (l2_sign,) = joint_cliff.detect(l2_prep, DetectorContext("vk", audience_offset=5))
    assert l2_sign.strength == joint_cliff.PRONOUNCED_STRENGTH
    assert "plateauEvidence" not in l2_sign.render
    assert l2_sign.render["episodeViews"] >= 100 and l2_sign.render["episodeReactions"] >= 30
    assert "startAge" in l2_sign.render and "endAge" in l2_sign.render


def test_joint_night_linear_feed_not_suppressed_by_coupled_reactions():
    published = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)  # 12:00 MSK
    observed, views, reactions = [], [], []
    v = r = 0.0
    for minute in range(5, 60 * 60 + 1, 5):
        hour = (minute - 1) // 60
        if hour < 6:
            rate = 150.0
        elif hour < 14:
            rate = 15.0
        elif hour < 18:
            # 02:00-06:00 MSK crosses 03:00-07:00 quiet window with proportional (3%) reactions.
            rate = 1500.0
        else:
            rate = 10.0
        v += rate * 5 / 60
        r += rate * 0.03 * 5 / 60
        observed.append(published + timedelta(minutes=minute))
        views.append(int(v))
        reactions.append(int(r))
    series = PostSeries(UUID(int=104), UUID(int=204), "vk", published, False, tuple(observed),
                        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reactions)})
    prepared = prepare(series, observed[-1], CollectionCadence())
    view_signs = [sign for sign in linear_feed.detect(prepared, DetectorContext("vk", audience_offset=0))
                  if sign.metric is Metric.VIEWS]
    assert view_signs and max(sign.strength for sign in view_signs) >= 0.7
