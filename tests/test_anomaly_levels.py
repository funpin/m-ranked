"""Сборка уровня v2 и глоссарий ADR-006 для всех текстов вывода."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from anomaly_analysis.v2.detectors import DetectorContext
from anomaly_analysis.v2.domain import Family, Interval, Level, Metric, Sign
from anomaly_analysis.v2 import levels
from anomaly_analysis.v2.levels import (
    ALTERNATIVES, DISCLAIMER, LEVEL_LABELS, MAX_SIGNS, QUALITY_TEXTS, SYMBOLS, TITLES, YOUNG_NORM_CAP,
    assess, compact, level_for, run_detectors, verdict,
)
from anomaly_analysis.v2.series import CollectionCadence, prepare
from anomaly_reference.mature_norms import norms_for, synthetic_cases

START = datetime(2026, 3, 2, 9, tzinfo=timezone.utc)
# Запрещённые без независимого доказательства формулировки ADR-006.
FORBIDDEN = ("накрут", "мошен", "фальсиф", "боты подтвержд", "нечестн", "доказанн", "виновн", "fraud")


def sign(pattern: int, family: Family, strength: float, *, hours=(30, 40), norm=None, start=START) -> Sign:
    return Sign(pattern, family, Metric.VIEWS, strength,
                Interval(start + timedelta(hours=hours[0]), start + timedelta(hours=hours[1])),
                timedelta(hours=1), "Δ = 1", norm_confidence=norm)


@pytest.mark.parametrize("signs,expected", [
    ((), Level.NONE),
    ((sign(10, Family.CROSS_METRIC, 0.3),), Level.NONE),
    ((sign(10, Family.CROSS_METRIC, 0.3), sign(2, Family.SHAPE, 0.25)), Level.WEAK_SIGNAL),
    ((sign(10, Family.CROSS_METRIC, 0.5),), Level.WEAK_SIGNAL),
    ((sign(1, Family.VELOCITY, 0.8),), Level.PRONOUNCED_ANOMALY),
    ((sign(2, Family.SHAPE, 0.8), sign(9, Family.SHAPE, 0.9)), Level.PRONOUNCED_ANOMALY),
    ((sign(1, Family.VELOCITY, 0.8), sign(6, Family.CROSS_METRIC, 0.75)), Level.ARTIFICIAL_ACTIVITY_SIGNS),
])
def test_levels_come_from_agreement_of_families(signs, expected):
    assert level_for(signs) is expected


def _prepared(name="honest_organic_telegram"):
    case = synthetic_cases()[name]
    return prepare(case.subject, case.subject.observed_at[-1], CollectionCadence())


def test_young_norm_caps_signs_that_depend_on_it():
    prepared = _prepared()
    context = DetectorContext("telegram")
    young = verdict(prepared, context, [sign(2, Family.SHAPE, 0.95, norm=0.2)], {})
    assert young.level is Level.WEAK_SIGNAL and young.signs[0].strength == YOUNG_NORM_CAP
    mature = verdict(prepared, context, [sign(2, Family.SHAPE, 0.95, norm=0.9)], {})
    assert mature.level is Level.PRONOUNCED_ANOMALY
    absolute = verdict(prepared, context, [sign(1, Family.VELOCITY, 0.95)], {})
    assert absolute.level is Level.PRONOUNCED_ANOMALY


def test_signs_on_unanalyzable_intervals_are_dropped_except_the_gap_pattern():
    prepared = _prepared("honest_gaps_telegram")
    context = DetectorContext("telegram")
    inside, published = (31, 37), prepared.series.published_at
    dropped = verdict(prepared, context, [sign(1, Family.VELOCITY, 0.9, hours=inside, start=published)], {})
    assert dropped.level is Level.NONE and dropped.quality.unanalyzable
    kept = verdict(prepared, context, [sign(4, Family.SHAPE, 0.9, hours=inside, norm=0.9, start=published)], {})
    assert kept.level is Level.PRONOUNCED_ANOMALY


def test_erv_compares_interval_ends_and_survives_gaps_inside():
    # ERV на конце интервала закрывает пробелы коридором счётчиков: пробел
    # внутри суток его не отменяет, как и у других сравнений по концам.
    prepared = _prepared("honest_gaps_telegram")
    context = DetectorContext("telegram")
    inside, published = (31, 37), prepared.series.published_at
    erv = replace(sign(10, Family.CROSS_METRIC, 0.5, hours=inside, norm=0.9, start=published),
                  metric=Metric.REACTIONS, render={"kind": "erv", "z": 4.5})
    assert verdict(prepared, context, [erv], {}).level is Level.WEAK_SIGNAL
    other = replace(erv, render={"kind": "erv_growth"})
    assert verdict(prepared, context, [other], {}).level is Level.NONE


def test_reposts_compare_with_themselves_but_skip_norms_and_late_engagement():
    prepared = _prepared("honest_repost_of_foreign_telegram")
    _, versions = run_detectors(prepared, DetectorContext("telegram"))
    assert set(versions) == {"preparation", "aggregation", "linear_feed", "burst_plateau", "bounded_reaction_burst",
                             "reactions_before_views", "reactions_exceed_views", "engagement_regime",
                             "reaction_write_off", "joint_cliff", "reaction_stream", "view_burst_response",
                             "view_packet", "view_late_start"}
    # Просмотры репоста — собственные: оговорки о чужом счётчике нет.
    assert "repost_source_counter" not in assess(prepared.series).quality.codes


def test_compact_output_is_bounded_sorted_and_worded():
    prepared = _prepared()
    signs = [sign(pattern, Family.SHAPE, 0.3 + 0.05 * index)
             for index, pattern in enumerate((1, 2, 4, 5, 6, 7, 8, 9, 10))]
    payload = compact(verdict(prepared, DetectorContext("telegram"), signs, {"x": "1"}))
    strengths = [item["strength"] for item in payload["signals"]]
    assert len(strengths) == MAX_SIGNS and strengths == sorted(strengths, reverse=True)
    assert payload["levelLabel"] == LEVEL_LABELS[payload["level"]]
    assert all(item["symbol"] == SYMBOLS[item["pattern"]] for item in payload["signals"])
    assert isinstance(payload["quality"]["summary"], str) and payload["disclaimer"] == DISCLAIMER


def test_duplicate_detectors_do_not_turn_one_weak_event_into_two():
    event = sign(9, Family.SHAPE, .3)
    result = verdict(_prepared(), DetectorContext("telegram"), [event, event], {})
    assert result.level is Level.NONE


def test_visible_signs_preserve_the_families_that_produced_the_level():
    signs = [sign(9, Family.SHAPE, .9, hours=(30+i*2,31+i*2)) for i in range(7)]
    signs.append(sign(1, Family.VELOCITY, .75))
    result = verdict(_prepared(), DetectorContext("telegram"), signs, {})
    assert len(result.signs) == MAX_SIGNS
    assert result.level is Level.ARTIFICIAL_ACTIVITY_SIGNS
    assert level_for(result.signs) is result.level


def test_every_alternative_code_used_by_a_detector_has_a_text():
    for case in synthetic_cases().values():
        result = assess(case.subject, case.siblings, norms=norms_for(case), subscribers=case.subscribers)
        for item in compact(result)["signals"]:
            assert item["alternatives"] and all(alternative["text"] for alternative in item["alternatives"])


def test_glossary_of_adr_006_holds_for_every_text_and_formula():
    texts = [*ALTERNATIVES.values(), *TITLES.values(), *LEVEL_LABELS.values(), *QUALITY_TEXTS.values(),
             DISCLAIMER]
    for case in synthetic_cases().values():
        result = assess(case.subject, case.siblings, norms=norms_for(case), subscribers=case.subscribers)
        texts.extend(sign.formula for sign in result.signs)
        texts.append(compact(result)["quality"]["summary"])
    for text in texts:
        lowered = text.lower()
        assert not any(word in lowered for word in FORBIDDEN), text


def test_all_symbols_from_the_plan_are_distinct():
    assert len(set(SYMBOLS.values())) == len(SYMBOLS) == 20
    assert np.all([pattern in TITLES for pattern in SYMBOLS])
    assert levels.STRONG > YOUNG_NORM_CAP >= levels.MEDIUM


def test_one_reaction_pack_seen_by_two_detectors_counts_once():
    # ГУАП ВК №149108: рывок доказан на двух соседних пятиминутках, пакет —
    # по доле реакций на просмотр. Это одно событие, а не два семейства.
    def reactions(pattern, family, strength, minutes):
        return Sign(pattern, family, Metric.REACTIONS, strength,
                    Interval(START + timedelta(minutes=minutes[0]), START + timedelta(minutes=minutes[1])),
                    timedelta(minutes=5), "Δ = 1")
    signs = [reactions(9, Family.SHAPE, .8, (1, 6)), reactions(9, Family.SHAPE, .75, (6, 11)),
             reactions(14, Family.CROSS_METRIC, .75, (1, 21))]
    result = verdict(_prepared(), DetectorContext("telegram"), signs, {})
    (only,) = result.signs
    assert result.level is Level.PRONOUNCED_ANOMALY
    assert (only.interval.start, only.interval.end) == (START + timedelta(minutes=1), START + timedelta(minutes=21))
    assert only.render["sameEpisode"] == ["Пакет реакций с остановкой"]
    # Отдельное событие через час остаётся отдельным признаком.
    later = verdict(_prepared(), DetectorContext("telegram"), [*signs, reactions(9, Family.SHAPE, .8, (90, 95))], {})
    assert len(later.signs) == 2


def _clip(kind):
    from uuid import UUID
    from anomaly_analysis.v2.domain import PostSeries
    start = datetime(2026, 9, 6, 9, tzinfo=timezone.utc)
    at = tuple(start + timedelta(minutes=5 * i) for i in range(1, 300))
    views = tuple(100 + 3 * i for i in range(1, 300))           # стена: ~1 000 просмотров
    reactions = tuple(min(850, 6 * i) for i in range(1, 300))   # клип: 850 реакций
    return PostSeries(UUID(int=1), UUID(int=2), "vk", start, False, at,
                      {Metric.VIEWS: views, Metric.REACTIONS: reactions}, publication_type=kind)


def test_vk_video_with_reactions_above_views_is_not_judged_by_view_ratios():
    from anomaly_analysis.v2.levels import assess, compact
    payload = compact(assess(_clip("video")))
    assert "vk_video_views" in payload["quality"]["codes"]
    assert not any(signal["pattern"] in (5, 6, 7, 10, 13, 14) for signal in payload["signals"])


def test_the_same_photo_post_still_gets_view_ratio_signs():
    from anomaly_analysis.v2.levels import assess, compact
    payload = compact(assess(_clip("photo")))
    assert any(signal["pattern"] in (5, 6, 7, 10, 13, 14) for signal in payload["signals"])


def _reactions_without_wall_views(kind):
    from uuid import UUID
    from anomaly_analysis.v2.domain import PostSeries
    start = datetime(2026, 9, 6, 9, tzinfo=timezone.utc)
    at = tuple(start + timedelta(minutes=5 * i) for i in range(1, 200))
    views = tuple(400 + i for i in range(1, 200))
    # Реакции разом +60 за 15 минут на 10-м часу при почти стоящих просмотрах стены.
    reactions = tuple(5 + (60 if i >= 120 else 0) + (i - 120) // 3 * (i >= 123) for i in range(1, 200))
    return PostSeries(UUID(int=1), UUID(int=2), "vk", start, False, at,
                      {Metric.VIEWS: views, Metric.REACTIONS: reactions}, publication_type=kind)


def test_vk_video_reactions_ahead_of_wall_views_are_not_sign_six():
    from anomaly_analysis.v2.detectors import DetectorContext, reactions_before_views
    def six(kind):
        series = _reactions_without_wall_views(kind)
        return reactions_before_views.detect(prepare(series, series.observed_at[-1], CollectionCadence()),
                                             DetectorContext("vk"))
    assert six("photo")
    assert six("video") == ()


def test_confirmed_plateau_supports_new_l3_modes_and_version():
    from anomaly_analysis.v2.detectors import joint_cliff, linear_feed, reaction_stream
    assert levels.AGGREGATION_VERSION == "2.8.0"
    for pat, fam, mode in (
        (1, Family.VELOCITY, linear_feed.CONFIRMED_HOURLY_MODE),
        (16, Family.VELOCITY, joint_cliff.CONFIRMED_CLIFF_MODE),
        (17, Family.COMPOSITION, reaction_stream.CONFIRMED_STREAM_MODE),
    ):
        confirmed = replace(sign(pat, fam, 0.92), render={"plateauEvidence": mode})
        assert level_for([confirmed]) is Level.ARTIFICIAL_ACTIVITY_SIGNS
        weak_evidence = replace(sign(pat, fam, 0.92), render={"plateauEvidence": "other"})
        assert level_for([weak_evidence]) is Level.PRONOUNCED_ANOMALY
