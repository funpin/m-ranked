"""Постовой детектор продвижения и дневной лесенки ВК (vk_promotion.py)."""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from uuid import UUID

from anomaly_analysis.v2.detectors.view_burst_response import BurstResponse, burst_response
from anomaly_analysis.v2.domain import Level, Metric, PostSeries
from anomaly_analysis.v2.levels import assess
from anomaly_analysis.v2.norms import DecayFit, Norm, NormSet
from anomaly_analysis.v2.schedule import ScheduleConfig
from anomaly_analysis.v2.series import HOUR, CollectionCadence, prepare
from anomaly_analysis.v2.vk_promotion import detect_promotion
from anomaly_analysis.v2.worker import Worker
from anomaly_analysis.v2.store import DueRow

CADENCE = CollectionCadence()
FORBIDDEN_ADR006 = ("накрут", "мошен", "фальсиф", "бот", "нечестн", "доказанн", "виновн", "fraud")


def _vk_norm() -> NormSet:
    platform = Norm(
        "vk",
        None,
        "platform",
        400,
        1.0,
        {"views": DecayFit(1.6, 1.6, 3.0)},
        {},
    )
    return NormSet(platform, {})


def _staircase_series(
    *,
    published: datetime = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc) - timedelta(hours=3),  # 00:00 MSK
    audience_offset: int = 0,
    stair_days: tuple[int, ...] = (2, 3, 4, 5, 6),
    day_totals: tuple[int, ...] = (4200, 3600, 3000, 3000, 2400),
    stop_day: int | None = 7,
    stop_views: int = 80,
    reaction_per_k: float = 5.0,
    early_views: int = 1200,
    early_reactions: int = 20,
    platform: str = "vk",
    is_repost: bool = False,
    publication_type: str = "photo",
    step_minutes: int = 30,
    start_minutes: int = 20,
    total_days: int = 7,
) -> PostSeries:
    """Синтетический ряд поста ВК с дневными волнами, ночными плато и опциональной остановкой."""
    rng = random.Random(33249)
    local_shift = timedelta(hours=3 + audience_offset)
    pub_local_date = (published + local_shift).date()
    day_map = dict(zip(stair_days, day_totals))

    # Нормируем дневной суточный профиль: ночное плато 02–06 и плавная дневная волна 07–23.
    hourly_weights = []
    for hour in range(24):
        if 2 <= hour < 6:
            hourly_weights.append(0.02)
        elif 6 <= hour < 23:
            phase = (hour - 6) / 17.0
            hourly_weights.append(0.15 + math.sin(math.pi * phase) ** 1.4)
        else:
            hourly_weights.append(0.05)
    weight_sum = sum(hourly_weights)
    hourly_shares = [item / weight_sum for item in hourly_weights]

    early_weights = [1.0 / (h + 0.5 + 3.0) ** 1.6 for h in range(24)]
    early_sum = sum(early_weights)

    at: list[datetime] = []
    views_col: list[int] = []
    reacts_col: list[int] = []
    cur_v = 0.0
    cur_r = 0

    t = 0
    end_seconds = total_days * 24 * 3600
    while t < end_seconds:
        step_sec = 5 * 60 if t < 24 * 3600 else (15 * 60 if t < 3 * 24 * 3600 else step_minutes * 60)
        t += step_sec
        moment = published + timedelta(seconds=t)
        mid_age_h = (t - step_sec / 2) / 3600.0
        mid_local = moment - timedelta(seconds=step_sec / 2) + local_shift
        day_num = (mid_local.date() - pub_local_date).days + 1
        local_hour = mid_local.hour
        dt_hours = step_sec / 3600.0

        if t <= 24 * 3600:
            age_idx = min(23, int(mid_age_h))
            dv = (early_views * early_weights[age_idx] / early_sum) * dt_hours
            p_react = early_reactions / max(early_views, 1)
        elif day_num in day_map:
            total_day = day_map[day_num]
            dv = (total_day * hourly_shares[local_hour]) * dt_hours
            p_react = reaction_per_k / 1000.0
        elif stop_day is not None and day_num >= stop_day:
            dv = (stop_views / 24.0) * dt_hours
            p_react = reaction_per_k / 1000.0
        else:
            dv = 2.0 * dt_hours
            p_react = 0.01

        cur_v += dv
        new_v = max(views_col[-1] if views_col else 0, round(cur_v))
        delta_v = new_v - (views_col[-1] if views_col else 0)
        if p_react > 0.0 and delta_v > 0:
            cur_r += sum(1 for _ in range(delta_v) if rng.random() < p_react)
        if t >= start_minutes * 60:
            at.append(moment)
            views_col.append(new_v)
            reacts_col.append(cur_r)

    return PostSeries(
        UUID(int=33249),
        UUID(int=7001),
        platform,
        published,
        is_repost,
        tuple(at),
        {Metric.VIEWS: tuple(views_col), Metric.REACTIONS: tuple(reacts_col)},
        publication_type=publication_type,
    )


def test_bgtu_style_5day_staircase_detected_with_level_zero() -> None:
    norms = _vk_norm()
    series = _staircase_series(
        stair_days=(2, 3, 4, 5, 6),
        day_totals=(4200, 3600, 3000, 3000, 2400),  # дни 4->5 ровные (1.0)
        stop_day=7,
        stop_views=60,
        reaction_per_k=5.0,
        total_days=7,
    )
    prepared = prepare(series, series.observed_at[-1], CADENCE)
    burst = burst_response(prepared)

    promo = detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=burst,
    )
    assert promo is not None
    assert promo["kind"] == "staircase"
    assert promo["days"] == 5
    assert promo["lateViews"] >= 15_000
    assert promo["stopped"] is True
    assert "staircase" in promo["reasons"]
    lowered = promo["summary"].lower()
    assert not any(word in lowered for word in FORBIDDEN_ADR006), promo["summary"]

    verdict = assess(series, norms=norms, audience_offset=0)
    assert verdict.level is Level.NONE
    assert verdict.signs == ()
    assert verdict.promotion is not None
    assert verdict.promotion["kind"] == "staircase"
    assert verdict.promotion["stopped"] is True


def test_decoupled_bot_burst_never_marked_as_promotion() -> None:
    norms = _vk_norm()
    # Та же многодневная кривая просмотров, но 0 реакций -> продвижением не помечается.
    zero_react_series = _staircase_series(reaction_per_k=0.0)
    prepared_zero = prepare(zero_react_series, zero_react_series.observed_at[-1], CADENCE)
    assert detect_promotion(
        prepared_zero,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=burst_response(prepared_zero),
    ) is None
    assert assess(zero_react_series, norms=norms, audience_offset=0).promotion is None

    # Явно расцепленный ботовый всплеск (decoupled, surprise >= 4.0) -> всегда None.
    live_series = _staircase_series(reaction_per_k=5.0)
    prepared_live = prepare(live_series, live_series.observed_at[-1], CADENCE)
    decoupled = BurstResponse(
        start_age=26 * HOUR,
        end_age=30 * HOUR,
        views=3000.0,
        reactions=0.0,
        outside_views=1200.0,
        outside_reactions=20.0,
        reference_views=4200.0,
        share=0.0,
        surprise=15.0,
    )
    assert decoupled.outcome == "decoupled"
    assert detect_promotion(
        prepared_live,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=decoupled,
    ) is None


def test_staircase_uses_audience_offset_and_abstains_when_none() -> None:
    norms = _vk_norm()
    # Сибирь: +4 к МСК (UTC+7). Пост вышел в 00:00 местного времени (17:00 UTC).
    published_siberia = datetime(2026, 10, 1, 17, 0, tzinfo=timezone.utc)
    series = _staircase_series(
        published=published_siberia,
        audience_offset=4,
        stair_days=(2, 3, 4, 5, 6),
        day_totals=(4200, 3600, 3000, 3000, 2400),
        stop_day=7,
        stop_views=60,
        reaction_per_k=5.0,
        total_days=7,
    )
    prepared = prepare(series, series.observed_at[-1], CADENCE)

    # При audience_offset=+4 лесенка с ночными плато 02–06 местного времени находится.
    promo = detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=4,
        burst=burst_response(prepared),
    )
    assert promo is not None
    assert promo["kind"] == "staircase"
    assert promo["days"] == 5
    assert promo["stopped"] is True

    # При audience_offset=None ночное условие воздерживается (ADR-018) без ошибок.
    assert detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=None,
        burst=burst_response(prepared),
    ) is None
    assert assess(series, norms=norms, audience_offset=None).promotion is None


def test_vk_video_and_repost_and_non_vk_return_none() -> None:
    norms = _vk_norm()
    for kwargs in (
        {"publication_type": "video"},
        {"is_repost": True},
        {"platform": "telegram"},
        {"platform": "max"},
        {"platform": "rutube"},
    ):
        series = _staircase_series(**kwargs)
        prepared = prepare(series, series.observed_at[-1], CADENCE)
        assert detect_promotion(
            prepared,
            platform_norm=norms.platform,
            audience_offset=0,
            burst=burst_response(prepared),
        ) is None
        assert assess(series, norms=norms, audience_offset=0).promotion is None


def test_late_start_and_live_burst_detected_without_raising_level() -> None:
    norms = _vk_norm()
    published = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)
    # Поздний старт с живыми реакциями: к 6 ч < 5 % от 72 ч (80 из 4 000), живой отклик 6 / 1000.
    at = []
    views = []
    reacts = []
    for hour in range(1, 75):
        at.append(published + timedelta(hours=hour))
        if hour <= 6:
            v = 13 * hour
        elif hour <= 30:
            v = 78 + (hour - 6) * 160
        else:
            v = 78 + 24 * 160 + (hour - 30) * 3
        views.append(v)
        reacts.append(max(1, round(v * 0.006)))
    late_series = PostSeries(
        UUID(int=33250),
        UUID(int=7002),
        "vk",
        published,
        False,
        tuple(at),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reacts)},
        publication_type="photo",
    )
    prepared_late = prepare(late_series, late_series.observed_at[-1], CADENCE)
    promo_late = detect_promotion(
        prepared_late,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=None,
    )
    assert promo_late is not None
    assert promo_late["kind"] == "late_start"
    assert "late_start" in promo_late["reasons"]
    late_verdict = assess(late_series, norms=norms, audience_offset=0)
    assert late_verdict.level is Level.NONE
    assert late_verdict.promotion is not None
    assert late_verdict.promotion["kind"] == "late_start"

    # Сцепленный всплеск (live_burst): burst.outcome == "coupled".
    coupled_burst = BurstResponse(
        start_age=10 * HOUR,
        end_age=14 * HOUR,
        views=2500.0,
        reactions=25.0,
        outside_views=1000.0,
        outside_reactions=12.0,
        reference_views=3500.0,
        share=0.83,
        surprise=0.2,
    )
    assert coupled_burst.outcome == "coupled"
    # Ряд без late_start и без staircase: нормальный быстрый старт.
    normal_at = tuple(published + timedelta(minutes=15 * i) for i in range(1, 100))
    normal_views = tuple(400 + 20 * i for i in range(1, 100))
    normal_reacts = tuple(4 + i // 4 for i in range(1, 100))
    burst_series = PostSeries(
        UUID(int=33251),
        UUID(int=7003),
        "vk",
        published,
        False,
        normal_at,
        {Metric.VIEWS: normal_views, Metric.REACTIONS: normal_reacts},
        publication_type="photo",
    )
    prepared_burst = prepare(burst_series, burst_series.observed_at[-1], CADENCE)
    promo_burst = detect_promotion(
        prepared_burst,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=coupled_burst,
    )
    assert promo_burst is not None
    assert promo_burst["kind"] == "live_burst"
    assert promo_burst["reasons"] == ["live_burst"]


def test_coupled_burst_with_single_stray_reaction_returns_none() -> None:
    norms = _vk_norm()
    published = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)
    # 1 600 просмотров с 0 реакций в первые 2 часа (outside_reactions == 0), затем всплеск +1 000
    # просмотров на 3–5 ч с единственной случайной реакцией -> burst_response даёт outcome == "coupled",
    # но живых реакций недостаточно (1 < 2, ERV = 1 / 1000).
    at = []
    views = []
    reacts = []
    for step in range(1, 75 * 4):  # шаг 15 мин для ровной почасовой сетки
        age_sec = step * 15 * 60
        at.append(published + timedelta(seconds=age_sec))
        if age_sec <= 2 * 3600:
            v = round(1600 * (age_sec / (2 * 3600)))
            r = 0
        elif age_sec <= 3 * 3600:
            v = 1600 + round(1000 * ((age_sec - 2 * 3600) / 3600))
            r = 1 if age_sec >= int(2.5 * 3600) else 0
        else:
            v = 2600
            r = 1
        views.append(v)
        reacts.append(r)
    stray_series = PostSeries(
        UUID(int=33252),
        UUID(int=7004),
        "vk",
        published,
        False,
        tuple(at),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(reacts)},
        publication_type="photo",
    )
    prepared = prepare(stray_series, stray_series.observed_at[-1], CADENCE)
    burst = burst_response(prepared)
    assert burst is not None
    assert burst.outside_reactions == 0.0
    assert burst.reactions == 1.0
    assert burst.outcome == "coupled"
    assert detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=burst,
    ) is None

    # То же для порога по ERV: 2 реакции на всплеск 2 500 просм. (0.8 / 1000 < 1.5 / 1000) при outside_reactions == 0 -> None.
    two_reacts_burst = BurstResponse(
        start_age=2 * HOUR,
        end_age=4 * HOUR,
        views=2500.0,
        reactions=2.0,
        outside_views=1600.0,
        outside_reactions=0.0,
        reference_views=4100.0,
        share=(2.0 / 2500.0) / (0.5 / 1601.0),
        surprise=0.0,
    )
    assert two_reacts_burst.outcome == "coupled"
    assert detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=two_reacts_burst,
    ) is None

    # Поздний старт (< 5 % к 6 ч: 100 из 5 000) с outcome == "coupled", но всего 1 реакцией -> None.
    late_at = tuple(published + timedelta(minutes=15 * i) for i in range(1, 75 * 4))
    late_v = []
    late_r = []
    for i in range(1, 75 * 4):
        age_sec = i * 15 * 60
        if age_sec <= 6 * 3600:
            v = round(100 * (age_sec / (6 * 3600)))
            r = 0
        elif age_sec <= 9 * 3600:
            v = 100 + round(3000 * ((age_sec - 6 * 3600) / (3 * 3600)))
            r = 1 if age_sec >= 8 * 3600 else 0
        else:
            v = 3100 + round(1900 * min(1.0, (age_sec - 9 * 3600) / (63 * 3600)))
            r = 1
        late_v.append(v)
        late_r.append(r)
    late_stray = PostSeries(
        UUID(int=33253),
        UUID(int=7005),
        "vk",
        published,
        False,
        late_at,
        {Metric.VIEWS: tuple(late_v), Metric.REACTIONS: tuple(late_r)},
        publication_type="photo",
    )
    prepared_late = prepare(late_stray, late_stray.observed_at[-1], CADENCE)
    late_burst = burst_response(prepared_late)
    assert late_burst is not None
    assert late_burst.outside_reactions == 0.0
    assert late_burst.reactions == 1.0
    assert late_burst.outcome == "coupled"
    assert detect_promotion(
        prepared_late,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=late_burst,
    ) is None


def test_organic_high_v24_decay_and_worker_promotion_persistence() -> None:
    norms = _vk_norm()
    # Органический крупный пост с V24 = 20 000 и нормальным затуханием (ниже 3× нормы) — не лесенка.
    organic = _staircase_series(
        early_views=20_000,
        early_reactions=400,
        day_totals=(2500, 1200, 700, 450, 320),
        stop_day=7,
        stop_views=250,
    )
    prepared = prepare(organic, organic.observed_at[-1], CADENCE)
    assert detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=burst_response(prepared),
    ) is None

    # Проверка прохождения через Worker с передачей platform_norm и audience_offset.
    series = _staircase_series(reaction_per_k=5.0)
    now = series.observed_at[-1]

    class _PromoStore:
        def __init__(self) -> None:
            self.written = []
            self.postponed = []

        def read_runtime_policy(self, name): return None
        def seed_new(self, *args): return 0
        def latest_accepted_norm_version(self): return 1
        def read_norms(self, version, platform): return norms if platform == "vk" else None
        def norm_recheck_floor(self, accepted_after): return 1
        def schedule_norm_recheck(self, *args): return 0
        def queue_state(self, *args):
            from anomaly_analysis.v2.store import QueueState
            return QueueState(0.0, 1, 0.0, 1)
        def claim_due(self, *args):
            return [DueRow(series.publication_id, series.published_at, now, None, None, None, 0, ())]
        def read_progress(self, rows): return {}
        def read_series(self, targets, kinds_for=None): return {series.publication_id: series}
        def read_activity(self, *args): return {}
        def read_audience_offsets(self, accounts): return {series.account_id: 0}
        def read_subscribers(self, *args): return {}
        def write_states(self, writes):
            self.written.extend(writes)
            return 0
        def postpone(self, items): self.postponed.extend(items)

    store = _PromoStore()
    worker = Worker(store, ScheduleConfig(), CADENCE, clock=lambda: now)
    assert worker.run_once() == 1
    assert len(store.written) == 1
    verdict = store.written[0].verdict
    assert verdict.level is Level.NONE
    assert verdict.promotion is not None
    assert verdict.promotion["kind"] == "staircase"
    assert verdict.promotion["stopped"] is True


def test_early_boosted_staircase_with_two_day_stop_detected_like_bgtu_33249() -> None:
    norms = NormSet(
        Norm("vk", None, "platform", 400, 1.0, {"views": DecayFit(0.598, 1.059, 3.782)}, {}),
        {},
    )
    # Пост БГТУ #33249: первые сутки завышены, дни k=2..5 (stair_days 3..6) дают ×1.51..×2.23 к норме площадки,
    # день k=6 (7) — переходный спад (<= 50 %), день k=7 (8) — жёсткий выход на плато (<= 15 % и < 0.6× ожидания).
    series = _staircase_series(
        early_views=13_366,
        early_reactions=112,
        stair_days=(2, 3, 4, 5, 6, 7),
        day_totals=(6223, 4290, 3184, 2639, 2563, 849),
        stop_day=8,
        stop_views=104,
        reaction_per_k=4.0,
        total_days=9,
    )
    prepared = prepare(series, series.observed_at[-1], CADENCE)
    promo = detect_promotion(
        prepared,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=burst_response(prepared),
    )
    assert promo is not None
    assert promo["kind"] == "staircase"
    assert promo["days"] == 5
    assert promo["lateViews"] >= 18_000
    assert promo["stopped"] is True
    assert assess(series, norms=norms, audience_offset=0).level is Level.NONE

    # Без резкого выхода на плато умеренное превышение ×1.5..×2.2 не помечается как лесенка.
    unstopped = _staircase_series(
        early_views=13_366,
        early_reactions=112,
        stair_days=(2, 3, 4, 5, 6, 7),
        day_totals=(6223, 4290, 3184, 2639, 2563, 1800),
        stop_day=8,
        stop_views=1200,
        reaction_per_k=4.0,
        total_days=9,
    )
    prepared_unstopped = prepare(unstopped, unstopped.observed_at[-1], CADENCE)
    assert detect_promotion(
        prepared_unstopped,
        platform_norm=norms.platform,
        audience_offset=0,
        burst=burst_response(prepared_unstopped),
    ) is None


def test_staircase_with_single_stray_reaction_returns_none() -> None:
    from anomaly_analysis.v2.vk_promotion import _aggregate_local_days, _run_valid

    norms = _vk_norm()
    # Крошечный ранний ERV (1 / 20 000 = 0.00005) и ровно 1 случайная реакция в лесенке:
    # _run_valid обязан требовать >= LATE_START_MIN_REACTIONS (2), а не пропускать 1 реакцию.
    series = _staircase_series(
        early_views=20_000,
        early_reactions=1,
        stair_days=(2, 3, 4),
        day_totals=(4200, 3600, 3000),
        stop_day=5,
        stop_views=60,
        reaction_per_k=0.0,
        total_days=6,
    )
    prepared = prepare(series, series.observed_at[-1], CADENCE)
    views = prepared.metrics[Metric.VIEWS]
    reactions = prepared.metrics[Metric.REACTIONS]
    days = _aggregate_local_days(prepared, views, reactions, 0)
    ordered = sorted(days.values(), key=lambda d: d.date)
    # Подставляем 1 случайную реакцию в один из дней серии.
    from dataclasses import replace
    one_react_run = [replace(day, reactions=1.0 if idx == 0 else 0.0) for idx, day in enumerate(ordered[1:4])]
    assert sum(day.views for day in one_react_run) >= 3_000
    assert sum(day.reactions for day in one_react_run) == 1.0
    assert _run_valid(views, reactions, norms.platform, one_react_run) is False
