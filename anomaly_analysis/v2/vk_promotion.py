"""Постовой детектор продвижения и ленточной лесенки ВК (ADR-019).

Отделяет живое продвижение и рекомендации ленты ВК от механических аномалий:
* ``staircase`` — многодневная дневная лесенка просмотров (≥ 3 календарных дней
  в диапазоне дней 2–8 по поясу аудитории) с ночными паузами и живыми реакциями;
* ``late_start`` — поздний старт охвата (V6 < 5 % V72, V72 ≥ 2 000) при живых реакциях;
* ``live_burst`` — крупный всплеск просмотров со сцепленными живыми реакциями.

Модуль никогда не выпускает `Sign` и не повышает `Level` поста (Вариант А).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math
from typing import Any

import numpy as np

from .detectors.view_burst_response import MIN_SURPRISE, BurstResponse
from .domain import Metric
from .norms import DecayFit, Norm
from .series import DAY, HOUR, MetricSeries, PointFlag, PreparedSeries, age_band, views_ratio_unreliable

PROMOTION_PLATFORM = "vk"
MSK_OFFSET_HOURS = 3

MIN_DAY_VIEWS = 300
MIN_PLATFORM_EXCESS = 3.0
STOPPED_MIN_PLATFORM_EXCESS = 1.5
STOPPED_PEAK_PLATFORM_EXCESS = 2.0
MAX_QUIET_OVER_PEAK = 0.25
QUIET_WINDOW_HOURS = 4
QUIET_NIGHT_START_RANGE = range(0, 5)
PEAK_WINDOW_RANGE = range(0, 21)
DAY_RATIO_RANGE = (0.35, 1.05)
MIN_STAIR_DAYS = 3
MAX_STAIR_DAY_INDEX = 8
MIN_TOTAL_LATE_VIEWS = 3_000
MIN_RUN_REACTIONS_PER_K = 1.5
MIN_ERV_SHARE = 0.25
STOP_RATIO = 0.15
STOP_TRANSITION_RATIO = 0.5
STOP_EXPECTED_RATIO = 0.6

MIN_DAY_HOURS = 20
MIN_STOP_HOURS = 18
MIN_STOP_DAYTIME_HOURS = 8
MAX_INTERP_GAP = 2 * HOUR

LATE_START_AGE = 6 * HOUR
LATE_START_HORIZON = 72 * HOUR
LATE_START_SHARE = 0.05
LATE_START_MIN_VIEWS = 2_000
LATE_START_MAX_DISTANCE = 2 * HOUR
LATE_START_MIN_REACTIONS = 2

DEFAULT_VK_DECAY = DecayFit(1.6, 1.6, 3.0)
DEFAULT_VK_ERV = 0.015


@dataclass(frozen=True, slots=True)
class _LocalDay:
    date: date
    day_diff: int
    start_age: float
    end_age: float
    mid_age: float
    views: float
    reactions: float
    hourly_views: tuple[float, ...]
    hourly_valid: tuple[bool, ...]
    valid_hours: int


@dataclass(frozen=True, slots=True)
class _StaircaseResult:
    days: int
    late_views: int
    stopped: bool


def detect_promotion(
    prepared: PreparedSeries,
    *,
    platform_norm: Norm | None = None,
    audience_offset: int | None = None,
    burst: BurstResponse | None = None,
) -> dict[str, Any] | None:
    """Найти постовые признаки продвижения или ленты ВК; None — признаков нет или воздержание."""
    series = prepared.series
    if series.platform != PROMOTION_PLATFORM or series.is_repost or views_ratio_unreliable(series):
        return None
    views = prepared.metrics.get(Metric.VIEWS)
    reactions = prepared.metrics.get(Metric.REACTIONS)
    if views is None or reactions is None or views.source_counter:
        return None
    if burst is not None and burst.outcome == "decoupled" and burst.surprise >= MIN_SURPRISE:
        return None

    stair = _detect_staircase(prepared, views, reactions, platform_norm, audience_offset)
    late = _detect_late_start(views, reactions, platform_norm)
    live = False
    if burst is not None and burst.outcome == "coupled":
        burst_early_erv = _early_erv(
            views, reactions, platform_norm, min(float(DAY), max(0.0, burst.start_age)),
        )
        live = _has_live_reactions(burst.views, burst.reactions, burst_early_erv)

    reasons: list[str] = []
    if stair is not None:
        reasons.append("staircase")
    if late is not None:
        reasons.append("late_start")
    if live:
        reasons.append("live_burst")
    if not reasons:
        return None

    if stair is not None:
        kind = "staircase"
        days = stair.days
        late_views = stair.late_views
        stopped = stair.stopped
        summary = _staircase_summary(days, late_views, stopped)
    elif late is not None:
        kind = "late_start"
        days = 0
        late_views = late[0]
        stopped = False
        summary = _late_start_summary(late[1])
    else:
        assert burst is not None
        kind = "live_burst"
        days = 0
        late_views = max(0, round(burst.views))
        stopped = False
        summary = _live_burst_summary(late_views)

    return {
        "kind": kind,
        "summary": summary,
        "days": days,
        "lateViews": late_views,
        "stopped": stopped,
        "reasons": reasons,
    }


def _detect_staircase(
    prepared: PreparedSeries,
    views: MetricSeries,
    reactions: MetricSeries,
    platform_norm: Norm | None,
    audience_offset: int | None,
) -> _StaircaseResult | None:
    if audience_offset is None:
        return None
    days_by_date = _aggregate_local_days(prepared, views, reactions, audience_offset)
    if not days_by_date:
        return None

    v24 = _baseline_v24(views)
    if v24 is None:
        return None

    strict_runs = _valid_stair_runs(
        days_by_date, views, reactions, v24, platform_norm, min_excess=MIN_PLATFORM_EXCESS,
    )
    soft_runs = _valid_stair_runs(
        days_by_date, views, reactions, v24, platform_norm, min_excess=STOPPED_MIN_PLATFORM_EXCESS,
    )

    candidates: list[tuple[list[_LocalDay], bool]] = []
    for run in strict_runs:
        days = [day for day, _ in run]
        stopped = _run_stopped(days, days_by_date, v24, platform_norm, require_below_expected=False)
        candidates.append((days, stopped))
    for run in soft_runs:
        if max(excess for _, excess in run) < STOPPED_PEAK_PLATFORM_EXCESS:
            continue
        days = [day for day, _ in run]
        if _run_stopped(days, days_by_date, v24, platform_norm, require_below_expected=True):
            candidates.append((days, True))

    if not candidates:
        return None

    best, stopped = max(
        candidates,
        key=lambda item: (len(item[0]), item[1], sum(day.views for day in item[0])),
    )
    return _StaircaseResult(
        days=len(best),
        late_views=round(sum(item.views for item in best)),
        stopped=stopped,
    )


def _valid_stair_runs(
    days_by_date: dict[date, _LocalDay],
    views: MetricSeries,
    reactions: MetricSeries,
    v24: float,
    platform_norm: Norm | None,
    *,
    min_excess: float,
) -> list[list[tuple[_LocalDay, float]]]:
    eligible: list[tuple[_LocalDay, float]] = []
    for day in sorted(days_by_date.values(), key=lambda item: item.date):
        if not (1 <= day.day_diff <= MAX_STAIR_DAY_INDEX and day.mid_age >= DAY):
            continue
        if day.valid_hours < MIN_DAY_HOURS or day.views < MIN_DAY_VIEWS:
            continue
        expected = _expected_day_views(v24, platform_norm, max(0.0, day.start_age), day.end_age)
        if expected <= 0.0 or day.views < min_excess * expected:
            continue
        if not _has_night_trough(day):
            continue
        eligible.append((day, day.views / expected))

    if len(eligible) < MIN_STAIR_DAYS:
        return []

    runs: list[list[tuple[_LocalDay, float]]] = []
    current: list[tuple[_LocalDay, float]] = []
    for day, excess in eligible:
        if (
            current
            and (day.date - current[-1][0].date).days == 1
            and DAY_RATIO_RANGE[0] <= day.views / current[-1][0].views <= DAY_RATIO_RANGE[1]
        ):
            current.append((day, excess))
        else:
            if len(current) >= MIN_STAIR_DAYS:
                runs.append(current)
            current = [(day, excess)]
    if len(current) >= MIN_STAIR_DAYS:
        runs.append(current)

    return [
        run for run in runs
        if _run_valid(views, reactions, platform_norm, [day for day, _ in run])
    ]


def _day_stop_covered(day: _LocalDay | None) -> bool:
    return (
        day is not None
        and day.valid_hours >= MIN_STOP_HOURS
        and sum(day.hourly_valid[8:20]) >= MIN_STOP_DAYTIME_HOURS
    )


def _run_stopped(
    run: list[_LocalDay],
    days_by_date: dict[date, _LocalDay],
    v24: float,
    platform_norm: Norm | None,
    *,
    require_below_expected: bool,
) -> bool:
    last_day = run[-1]
    day1 = days_by_date.get(last_day.date + timedelta(days=1))
    stop_day: _LocalDay | None = None
    if _day_stop_covered(day1) and day1 is not None and day1.views <= STOP_RATIO * last_day.views:
        stop_day = day1
    elif _day_stop_covered(day1) and day1 is not None and day1.views <= STOP_TRANSITION_RATIO * last_day.views:
        day2 = days_by_date.get(last_day.date + timedelta(days=2))
        if _day_stop_covered(day2) and day2 is not None and day2.views <= STOP_RATIO * last_day.views:
            stop_day = day2
    if stop_day is None:
        return False
    if not require_below_expected:
        return True
    expected = _expected_day_views(v24, platform_norm, max(0.0, stop_day.start_age), stop_day.end_age)
    return expected > 0.0 and stop_day.views <= STOP_EXPECTED_RATIO * expected


def _aggregate_local_days(
    prepared: PreparedSeries,
    views: MetricSeries,
    reactions: MetricSeries,
    audience_offset: int,
) -> dict[date, _LocalDay]:
    v_grid = views.grids.get(timedelta(hours=1))
    if v_grid is None or v_grid.rates.size < MIN_DAY_HOURS or views.ages.size < 2 or reactions.ages.size < 2:
        return {}

    edges = v_grid.edges
    v_deltas = np.maximum(np.diff(v_grid.cumulative), 0.0)

    bad_flag = np.uint8(PointFlag.COUNTER_RESET | PointFlag.MISSING)
    seg_bad = (
        (np.diff(views.ages) > MAX_INTERP_GAP)
        | ((views.flags[1:] & bad_flag) != 0)
        | (np.diff(views.values) < 0)
    )
    last_seg = views.ages.size - 2
    seg_start = np.clip(np.searchsorted(views.ages, edges[:-1], side="right") - 1, 0, last_seg)
    seg_stop = np.clip(np.searchsorted(views.ages, edges[1:], side="left"), 1, last_seg + 1)
    prefix = np.concatenate(([0], np.cumsum(seg_bad)))
    v_covered = (edges[:-1] >= views.ages[0]) & (edges[1:] <= views.ages[-1])
    short_valid = v_covered & ((prefix[seg_stop] - prefix[seg_start]) == 0)
    quiet_valid = (
        np.isfinite(v_grid.quiet_upper) if v_grid.quiet_upper is not None
        else np.zeros(v_grid.rates.size, dtype=bool)
    )
    cell_valid = ~v_grid.negative & (v_grid.usable | quiet_valid | short_valid)

    r_cum = np.interp(edges, reactions.ages, reactions.values)
    r_deltas = np.maximum(np.diff(r_cum), 0.0)
    r_covered = (edges[:-1] >= reactions.ages[0]) & (edges[1:] <= reactions.ages[-1])
    r_bad = (reactions.flags[1:] & bad_flag) != 0
    r_last = reactions.ages.size - 2
    rs = np.clip(np.searchsorted(reactions.ages, edges[:-1], side="right") - 1, 0, r_last)
    re = np.clip(np.searchsorted(reactions.ages, edges[1:], side="left"), 1, r_last + 1)
    r_pref = np.concatenate(([0], np.cumsum(r_bad)))
    r_ok = r_covered & ((r_pref[re] - r_pref[rs]) == 0)
    r_deltas = np.where(r_ok, r_deltas, 0.0)

    published_ts = prepared.series.published_at.timestamp()
    local_shift = (MSK_OFFSET_HOURS + audience_offset) * HOUR
    pub_local_date = datetime.fromtimestamp(published_ts + local_shift, timezone.utc).date()

    buckets: dict[date, tuple[list[float], list[bool], float, float]] = {}
    for index in range(v_deltas.size):
        mid_age = 0.5 * (float(edges[index]) + float(edges[index + 1]))
        local_dt = datetime.fromtimestamp(published_ts + mid_age + local_shift, timezone.utc)
        local_date = local_dt.date()
        hour = local_dt.hour
        entry = buckets.get(local_date)
        if entry is None:
            entry = ([0.0] * 24, [False] * 24, 0.0, 0.0)
            buckets[local_date] = entry
        is_valid = bool(cell_valid[index])
        entry[1][hour] = is_valid
        if is_valid:
            dv = float(v_deltas[index])
            dr = float(r_deltas[index])
            entry[0][hour] = dv
            buckets[local_date] = (entry[0], entry[1], entry[2] + dv, entry[3] + dr)

    days: dict[date, _LocalDay] = {}
    for local_date, (h_views, h_valid, total_v, total_r) in buckets.items():
        day_start_utc = datetime(local_date.year, local_date.month, local_date.day, tzinfo=timezone.utc).timestamp() - local_shift
        start_age = day_start_utc - published_ts
        days[local_date] = _LocalDay(
            date=local_date,
            day_diff=(local_date - pub_local_date).days,
            start_age=start_age,
            end_age=start_age + DAY,
            mid_age=start_age + 12 * HOUR,
            views=total_v,
            reactions=total_r,
            hourly_views=tuple(h_views),
            hourly_valid=tuple(h_valid),
            valid_hours=sum(h_valid),
        )
    return days


def _has_night_trough(day: _LocalDay) -> bool:
    night_windows = [
        sum(day.hourly_views[start : start + QUIET_WINDOW_HOURS])
        for start in QUIET_NIGHT_START_RANGE
        if all(day.hourly_valid[start : start + QUIET_WINDOW_HOURS])
    ]
    peak_windows = [
        sum(day.hourly_views[start : start + QUIET_WINDOW_HOURS])
        for start in PEAK_WINDOW_RANGE
        if all(day.hourly_valid[start : start + QUIET_WINDOW_HOURS])
    ]
    if not night_windows or not peak_windows:
        return False
    peak = max(peak_windows)
    return peak > 0.0 and min(night_windows) <= MAX_QUIET_OVER_PEAK * peak


def _has_live_reactions(
    delta_views: float,
    delta_reactions: float,
    early_erv: float,
    *,
    min_reactions: int = LATE_START_MIN_REACTIONS,
) -> bool:
    if delta_views <= 0.0 or delta_reactions < min_reactions:
        return False
    erv = delta_reactions / max(delta_views, 1.0)
    return erv >= MIN_ERV_SHARE * early_erv or erv >= MIN_RUN_REACTIONS_PER_K / 1000.0


def _run_valid(
    views: MetricSeries,
    reactions: MetricSeries,
    platform_norm: Norm | None,
    run: list[_LocalDay],
) -> bool:
    total_views = sum(day.views for day in run)
    if total_views < MIN_TOTAL_LATE_VIEWS:
        return False
    total_reactions = sum(day.reactions for day in run)
    if total_reactions < LATE_START_MIN_REACTIONS:
        return False
    early_erv = _early_erv(views, reactions, platform_norm, min(float(DAY), max(0.0, run[0].start_age)))
    return _has_live_reactions(total_views, total_reactions, early_erv, min_reactions=LATE_START_MIN_REACTIONS)


def _early_erv(
    views: MetricSeries,
    reactions: MetricSeries,
    platform_norm: Norm | None,
    age: float,
) -> float:
    if age > 0 and views.ages[0] <= age <= views.ages[-1] and reactions.ages[0] <= age <= reactions.ages[-1]:
        v_early = _interp_clean(views, age)
        r_early = _interp_clean(reactions, age)
        if v_early is not None and r_early is not None and v_early >= 50.0 and r_early >= 3.0:
            return r_early / v_early
    return _platform_erv(platform_norm)


def _platform_erv(platform_norm: Norm | None) -> float:
    if platform_norm is not None and platform_norm.platform == PROMOTION_PLATFORM:
        for band in (0, 1):
            cell = platform_norm.cells.get(("erv", band))
            if cell is not None and cell.log_erv is not None:
                return math.exp(cell.log_erv.median)
    return DEFAULT_VK_ERV


def _baseline_v24(views: MetricSeries) -> float | None:
    if not views.ages.size:
        return None
    if views.ages[-1] < DAY:
        return None
    if views.ages[0] > DAY:
        return float(views.values[0])
    return _interp_clean(views, float(DAY))


def _expected_day_views(
    v24: float,
    platform_norm: Norm | None,
    start_age: float,
    end_age: float,
) -> float:
    start_h = max(0.0, start_age / HOUR)
    end_h = max(start_h, end_age / HOUR)
    if end_h <= start_h or v24 <= 0.0:
        return 0.0
    fit: DecayFit | None = None
    if platform_norm is not None and platform_norm.platform == PROMOTION_PLATFORM:
        fit = platform_norm.decay.get("views")
        if fit is None:
            mid_age = 0.5 * (start_age + end_age)
            band = int(age_band(np.array([mid_age]))[0])
            cell = platform_norm.cells.get(("views", band))
            if cell is not None and cell.log_rate is not None:
                return max(0.0, v24 * (end_h - start_h) * math.exp(cell.log_rate.median))
    if fit is None:
        fit = DEFAULT_VK_DECAY
    low = start_h + fit.c
    high = end_h + fit.c
    if abs(fit.b - 1.0) < 1e-9:
        frac = fit.a * (math.log(high) - math.log(low))
    else:
        frac = fit.a / (1.0 - fit.b) * (high ** (1.0 - fit.b) - low ** (1.0 - fit.b))
    return max(0.0, v24 * frac)


def _detect_late_start(
    views: MetricSeries,
    reactions: MetricSeries,
    platform_norm: Norm | None,
) -> tuple[int, int] | None:
    if views.ages[-1] < LATE_START_HORIZON or reactions.ages[-1] < LATE_START_HORIZON:
        return None
    if float(np.abs(views.ages - LATE_START_AGE).min()) > LATE_START_MAX_DISTANCE:
        return None
    v6 = _interp_clean(views, LATE_START_AGE)
    v72 = _interp_clean(views, LATE_START_HORIZON)
    r6 = _interp_clean(reactions, LATE_START_AGE)
    r72 = _interp_clean(reactions, LATE_START_HORIZON)
    if v6 is None or v72 is None or r6 is None or r72 is None:
        return None
    if v72 < LATE_START_MIN_VIEWS or v6 >= LATE_START_SHARE * v72:
        return None
    late_views = max(0.0, v72 - v6)
    late_reactions = max(0.0, r72 - r6)
    early_erv = _platform_erv(platform_norm)
    if v6 >= 50.0 and r6 >= 3.0:
        early_erv = r6 / v6
    if not _has_live_reactions(late_views, late_reactions, early_erv):
        return None
    return round(late_views), round(v72)


def _interp_clean(data: MetricSeries, age: float) -> float | None:
    if not data.ages.size or age < data.ages[0] or age > data.ages[-1]:
        return None
    right = int(np.searchsorted(data.ages, age))
    if right < data.ages.size and data.ages[right] == age:
        return float(data.values[right])
    if right == 0 or right >= data.ages.size:
        return None
    bad_flag = int(PointFlag.COUNTER_RESET | PointFlag.MISSING)
    if int(data.flags[right]) & bad_flag:
        return None
    return float(np.interp(age, data.ages[right - 1 : right + 1], data.values[right - 1 : right + 1]))


def _format_int(value: int) -> str:
    return f"{value:,}".replace(",", "\xa0")


def _staircase_summary(days: int, late_views: int, stopped: bool) -> str:
    views_text = _format_int(late_views)
    if stopped:
        return (
            f"Многодневный дневной рост просмотров {days} дн. с ночными паузами "
            f"и последующим выходом на плато (+{views_text} просм. после 1-х суток) при живых реакциях"
        )
    return (
        f"Многодневный дневной рост просмотров {days} дн. с ночными паузами "
        f"(+{views_text} просм. после 1-х суток) при живых реакциях"
    )


def _late_start_summary(v72: int) -> str:
    return (
        f"Поздний старт охвата (к 6 ч менее 5 % от {_format_int(v72)} просм. к 72 ч) "
        "при живых реакциях"
    )


def _live_burst_summary(burst_views: int) -> str:
    return f"Крупный всплеск просмотров (+{_format_int(burst_views)} просм.) со сцепленными живыми реакциями"
