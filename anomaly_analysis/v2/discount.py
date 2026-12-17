"""Full-series volume discount estimator for post episodes and account patterns (v3)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Mapping, Sequence
from uuid import UUID

import numpy as np

from .account_findings import (
    NIGHT_HOURS, PACK_MIN_EARLY_VIEWS, PACK_MIN_LATER_VIEWS, PACK_SPLITS, AccountFinding, LedgerPost,
    effective_mechanical_kinds,
)
from .detectors.bounded_reaction_burst import reaction_bounds
from .detectors.linear_feed import MIN_ONSET_AGE as LINEAR_FEED_MIN_ONSET_AGE
from .domain import Level, Metric, Sign
from .series import (
    COMPACT_PLATFORMS, HOUR, NOT_AUDIENCE_TYPES, Grid, MetricSeries, PreparedSeries,
    counter_bounds, counter_estimate_at, minor_view_jitter, views_belong_to_source, views_ratio_unreliable,
)
from .tail_ledger import Point, TailLedger

ELIGIBLE_PATTERNS: frozenset[int] = frozenset({1, 2, 6, 7, 8, 9, 13, 14, 16, 17, 18, 19, 20})
EXCLUDED_KINDS: frozenset[str] = frozenset({"gap", "write_off"})
STRONG = 0.7
DECOUPLED_VIEW_PATTERNS: frozenset[int] = frozenset({19, 20})

FINE_SCALE = timedelta(minutes=15)
COARSE_SCALE = timedelta(hours=1)
MAX_PAUSE_CELLS = 1
MAX_EXPAND_SPAN = 24.0 * HOUR
EXPAND_RATE_MULTIPLIER = 3.0
EXPAND_ERV_MULTIPLIER = 3.0
LOCAL_BG_WINDOW = 24.0 * HOUR
LOCAL_ERV_WINDOW = 48.0 * HOUR
COLLAR_WINDOW = 2.0 * HOUR
MIN_LOCAL_BG_CELLS = 6
MIN_LOCAL_ERV_VIEWS = 200.0
MIN_ERV_BUCKET_VIEWS = 50.0
MIN_AGGREGATE_OUTSIDE_VIEWS = 20.0
DECOUPLED_CELL_ERV_RATIO = 0.5
STEADY_VIEW_RANGE = (0.5, 2.0)
ORIGIN_WITHIN = 1.0 * HOUR
EARLY_LAUNCH_AGE = 2.0 * HOUR
MOSCOW_NIGHT_START_UTC = 22


@dataclass(frozen=True, slots=True)
class _TightBounds:
    """Monotonic forward-low / backward-high bounds split only on counter drops/resets."""

    ages: np.ndarray
    raw_low: np.ndarray
    raw_high: np.ndarray
    low: np.ndarray
    high: np.ndarray
    segments: np.ndarray


def estimate_post_discounts(
    prepared: PreparedSeries,
    level: Level,
    signs: Sequence[Sign],
) -> tuple[int | None, int | None]:
    """Estimate discounted (episode_reactions, episode_views) across all eligible episodes."""
    if level < Level.PRONOUNCED_ANOMALY or not signs:
        return None, None
    published = prepared.series.published_at
    max_age = _max_observed_age(prepared)
    if max_age is None or max_age <= 0:
        return None, None

    view_bounds = _series_bounds(prepared, Metric.VIEWS) if prepared.bounded_views is not None else None
    react_bounds = _series_bounds(prepared, Metric.REACTIONS)
    first_react_age = _first_metric_age(prepared, Metric.REACTIONS)

    raw_intervals: dict[Metric, list[tuple[float, float, Sign]]] = {
        Metric.REACTIONS: [],
        Metric.VIEWS: [],
    }
    for sign in signs:
        if sign.pattern not in ELIGIBLE_PATTERNS or sign.strength < STRONG:
            continue
        if sign.render.get("kind") in EXCLUDED_KINDS:
            continue
        if sign.pattern == 2 and sign.render.get("consistent") is True:
            continue
        start_age = max(0.0, (sign.interval.start - published).total_seconds())
        end_age = min(max_age, (sign.interval.end - published).total_seconds())
        if sign.render.get("mode") == "initial_plateau" and start_age <= ORIGIN_WITHIN:
            if start_age > 0.0:
                end_age = start_age
            elif first_react_age is not None and 0.0 < first_react_age <= max_age:
                end_age = first_react_age
            start_age = 0.0
        elif sign.pattern == 7 and start_age <= 30 * 60:
            first_age = _first_exact_age(prepared)
            if first_age is not None and first_age <= ORIGIN_WITHIN and start_age <= first_age + 1.0:
                start_age = 0.0
        if end_age <= start_age:
            continue
        metrics = (Metric.REACTIONS, Metric.VIEWS) if sign.pattern == 16 else (sign.metric,)
        for metric in metrics:
            if metric in raw_intervals:
                raw_intervals[metric].append((start_age, end_age, sign))

    view_intervals, episode_views, view_interval_excess = _estimate_views(
        prepared, raw_intervals[Metric.VIEWS], max_age, view_bounds=view_bounds,
    )
    episode_reactions = _estimate_reactions(
        prepared, raw_intervals[Metric.REACTIONS], max_age, view_intervals, view_interval_excess,
        view_bounds=view_bounds, react_bounds=react_bounds,
    )
    return episode_reactions, episode_views


def _estimate_views(
    prepared: PreparedSeries,
    seeds: Sequence[tuple[float, float, Sign]],
    max_age: float,
    *,
    view_bounds: _TightBounds | None = None,
) -> tuple[list[tuple[float, float]], int | None, list[float]]:
    if not seeds or views_belong_to_source(prepared.series):
        return [], None, []
    bounded = prepared.bounded_views
    if bounded is not None and view_bounds is None:
        view_bounds = _series_bounds(prepared, Metric.VIEWS)
    views_data = bounded.data if bounded is not None else prepared.metrics.get(Metric.VIEWS)
    if views_data is None or views_data.source_counter:
        return [], None, []

    merged_seeds = _merge_intervals([(s, e) for s, e, _ in seeds])
    expanded: list[tuple[float, float]] = []
    for s, e, sign in seeds:
        bg_rate = _outside_rate(prepared, views_data, merged_seeds, s, e, bounded=view_bounds)
        bg_erv = None if views_ratio_unreliable(prepared.series) else _outside_erv(
            prepared, merged_seeds, s, e, view_bounds=view_bounds,
        )
        ns, ne = _expand_view_interval(
            prepared, views_data, sign, s, e, bg_rate, bg_erv, max_age, view_bounds=view_bounds,
        )
        expanded.append((ns, ne))

    merged = _merge_intervals(expanded)
    per_interval_excess: list[float] = []
    total_excess = 0.0
    for a, b in merged:
        obs = _observed_delta(prepared, Metric.VIEWS, a, b, metric_bounds=view_bounds)
        if obs <= 0:
            per_interval_excess.append(0.0)
            continue
        bg_rate = _outside_rate(prepared, views_data, merged, a, b, bounded=view_bounds)
        expected_bg = min(obs, bg_rate * max(0.0, b - a))
        excess = max(0.0, obs - expected_bg)
        per_interval_excess.append(excess)
        total_excess += excess

    return merged, _cap_discount(prepared, Metric.VIEWS, total_excess, metric_bounds=view_bounds), per_interval_excess


def _estimate_reactions(
    prepared: PreparedSeries,
    seeds: Sequence[tuple[float, float, Sign]],
    max_age: float,
    view_intervals: Sequence[tuple[float, float]],
    view_interval_excess: Sequence[float],
    *,
    view_bounds: _TightBounds | None = None,
    react_bounds: _TightBounds | None = None,
) -> int | None:
    if not seeds:
        return None
    reactions_data = prepared.metrics.get(Metric.REACTIONS)
    if reactions_data is None and Metric.REACTIONS not in prepared.series.values:
        return None
    if prepared.bounded_views is not None and view_bounds is None:
        view_bounds = _series_bounds(prepared, Metric.VIEWS)
    if react_bounds is None:
        react_bounds = _series_bounds(prepared, Metric.REACTIONS)

    merged_seeds = _merge_intervals([(s, e) for s, e, _ in seeds])
    expanded: list[tuple[float, float]] = []
    for s, e, sign in seeds:
        bg_rate = (
            _outside_rate(prepared, reactions_data, merged_seeds, s, e)
            if reactions_data is not None else 0.0
        )
        bg_erv = None if views_ratio_unreliable(prepared.series) else _outside_erv(
            prepared, merged_seeds, s, e, view_bounds=view_bounds,
        )
        ns, ne = _expand_reaction_interval(
            prepared, reactions_data, sign, s, e, bg_rate, bg_erv, max_age, view_bounds=view_bounds,
        )
        expanded.append((ns, ne))

    merged = _merge_intervals(expanded)
    total_excess = 0.0
    ratio_unreliable = views_ratio_unreliable(prepared.series)
    for a, b in merged:
        obs = _observed_delta(prepared, Metric.REACTIONS, a, b, metric_bounds=react_bounds)
        if obs <= 0:
            continue
        bg_erv = None if ratio_unreliable else _outside_erv(prepared, merged, a, b, view_bounds=view_bounds)
        bg_rate = (
            _outside_rate(prepared, reactions_data, merged, a, b)
            if reactions_data is not None else 0.0
        )
        expected_bg: float | None = None
        if not ratio_unreliable and bg_erv is not None:
            v_delta = _observed_delta(prepared, Metric.VIEWS, a, b, metric_bounds=view_bounds)
            overlap_v = _overlapping_view_excess(a, b, view_intervals, view_interval_excess)
            clean_views = max(0.0, v_delta - overlap_v)
            if v_delta > 0 or prepared.bounded_views is None:
                expected_bg = min(clean_views * bg_erv, obs)
        if expected_bg is None:
            expected_bg = min(bg_rate * max(0.0, b - a), obs)
        total_excess += max(0.0, obs - expected_bg)

    return _cap_discount(prepared, Metric.REACTIONS, total_excess, metric_bounds=react_bounds)


def _cap_discount(
    prepared: PreparedSeries,
    metric: Metric,
    total_excess: float,
    *,
    metric_bounds: _TightBounds | None = None,
) -> int | None:
    final_counter = _final_counter(prepared, metric, metric_bounds=metric_bounds)
    if final_counter is None or final_counter <= 0:
        return None
    capped = min(int(round(total_excess)), final_counter)
    return capped if capped > 0 else None


def _overlapping_view_excess(
    a: float,
    b: float,
    view_intervals: Sequence[tuple[float, float]],
    view_excesses: Sequence[float],
) -> float:
    total = 0.0
    for (va, vb), excess in zip(view_intervals, view_excesses):
        if excess <= 0 or vb <= va:
            continue
        overlap = max(0.0, min(b, vb) - max(a, va))
        if overlap > 0:
            total += excess * (overlap / (vb - va))
    return total


def _expand_reaction_interval(
    prepared: PreparedSeries,
    reactions_data: MetricSeries | None,
    sign: Sign,
    start_age: float,
    end_age: float,
    bg_rate: float,
    bg_erv: float | None,
    max_age: float,
    *,
    view_bounds: _TightBounds | None = None,
) -> tuple[float, float]:
    if reactions_data is None or (
        sign.render.get("mode") == "initial_plateau" and not sign.render.get("sameEpisodePatterns")
    ):
        return start_age, end_age
    if end_age - start_age >= MAX_EXPAND_SPAN:
        return start_age, end_age

    views_ok = not views_ratio_unreliable(prepared.series)
    bounded = prepared.bounded_views
    if bounded is not None and view_bounds is None:
        view_bounds = _series_bounds(prepared, Metric.VIEWS)
    views_data = (bounded.data if bounded is not None else prepared.metrics.get(Metric.VIEWS)) if views_ok else None
    is_joint = sign.pattern == 16

    def qualifies(c0: float, c1: float, rate: float, usable: bool, neg: bool) -> bool:
        if not usable or neg:
            return False
        width = c1 - c0
        if width <= 0:
            return False
        delta = rate * width
        if delta < 2.0:
            return False
        erv_hit = False
        if views_ok and views_data is not None and bg_erv is not None and bg_erv > 0:
            cell_erv = _cell_erv(views_data, view_bounds, delta, c0, c1)
            if cell_erv is not None and cell_erv >= EXPAND_ERV_MULTIPLIER * bg_erv:
                erv_hit = True
        if erv_hit:
            return True
        if not is_joint and views_ok and bg_erv is not None and c1 <= EARLY_LAUNCH_AGE:
            return False
        return rate >= EXPAND_RATE_MULTIPLIER * max(bg_rate, 0.0)

    return _expand_two_scales(
        prepared, reactions_data, sign, start_age, end_age, MAX_EXPAND_SPAN, qualifies, max_age,
    )


def _expand_view_interval(
    prepared: PreparedSeries,
    views_data: MetricSeries,
    sign: Sign,
    start_age: float,
    end_age: float,
    bg_rate: float,
    bg_erv: float | None,
    max_age: float,
    *,
    view_bounds: _TightBounds | None = None,
) -> tuple[float, float]:
    if end_age - start_age >= MAX_EXPAND_SPAN:
        return start_age, end_age

    if prepared.bounded_views is not None and view_bounds is None:
        view_bounds = _series_bounds(prepared, Metric.VIEWS)
    core_duration = max(end_age - start_age, 1.0)
    core_delta = _observed_delta(prepared, Metric.VIEWS, start_age, end_age, metric_bounds=view_bounds)
    core_rate = core_delta / core_duration
    decoupled_only = sign.pattern in DECOUPLED_VIEW_PATTERNS
    reactions_data = (
        None if views_ratio_unreliable(prepared.series)
        else prepared.metrics.get(Metric.REACTIONS)
    )
    max_span = MAX_EXPAND_SPAN

    def cell_view_rate(c0: float, c1: float, raw_rate: float) -> float:
        if view_bounds is None:
            return raw_rate
        bounds = _tight_growth_bounds(view_bounds, c0, c1)
        return (bounds[0] / max(c1 - c0, 1.0)) if bounds is not None else 0.0

    def qualifies(c0: float, c1: float, raw_rate: float, usable: bool, neg: bool) -> bool:
        if not usable or neg:
            return False
        width = c1 - c0
        if width <= 0:
            return False
        v_rate = cell_view_rate(c0, c1, raw_rate)
        v_delta = v_rate * width
        if v_delta < 10.0 * (width / HOUR):
            return False
        if v_rate < EXPAND_RATE_MULTIPLIER * max(bg_rate, 0.0):
            return False
        decoupled = False
        if reactions_data is not None and reactions_data.ages.size:
            r_delta = _exact_interp_delta(reactions_data, c0, c1)
            if r_delta is not None:
                if r_delta <= 0:
                    decoupled = True
                elif bg_erv is not None and bg_erv > 0:
                    decoupled = (r_delta / max(v_delta, 1.0)) <= DECOUPLED_CELL_ERV_RATIO * bg_erv
        if decoupled_only:
            return decoupled or (reactions_data is None and core_rate > 0 and STEADY_VIEW_RANGE[0] * core_rate <= v_rate <= STEADY_VIEW_RANGE[1] * core_rate)
        steady = core_rate > 0 and STEADY_VIEW_RANGE[0] * core_rate <= v_rate <= STEADY_VIEW_RANGE[1] * core_rate
        return decoupled or steady

    min_start = (
        0.0
        if sign.render.get("mode") == "short_views"
        else (
            LINEAR_FEED_MIN_ONSET_AGE
            if sign.pattern == 1
            and sign.metric is Metric.VIEWS
            and start_age >= LINEAR_FEED_MIN_ONSET_AGE
            else 0.0
        )
    )
    return _expand_two_scales(
        prepared, views_data, sign, start_age, end_age, max_span, qualifies, max_age,
        bounded=view_bounds, min_start=min_start,
    )


def _expand_two_scales(
    prepared: PreparedSeries,
    data: MetricSeries,
    sign: Sign,
    start_age: float,
    end_age: float,
    max_span: float,
    qualifies: Callable[[float, float, float, bool, bool], bool],
    max_age: float,
    *,
    bounded: _TightBounds | None = None,
    min_start: float = 0.0,
) -> tuple[float, float]:
    cur_start, cur_end = start_age, end_age
    allow_origin = min_start <= 0.0
    if sign.scale < COARSE_SCALE:
        grid15 = data.grids.get(FINE_SCALE)
        if grid15 is not None and grid15.rates.size and _fine_usable_around(prepared, start_age, end_age):
            cur_start, cur_end = _expand_on_grid(
                grid15, cur_start, cur_end, max_span, qualifies,
                allow_origin=allow_origin, series=data, max_age=max_age, bounded=bounded,
                min_start=min_start,
            )

    grid1 = data.grids.get(COARSE_SCALE)
    if grid1 is not None and grid1.rates.size:
        cur_start, cur_end = _expand_on_grid(
            grid1, cur_start, cur_end, max_span, qualifies,
            allow_origin=allow_origin, series=data, max_age=max_age, bounded=bounded,
            strict_outside=sign.scale < COARSE_SCALE, min_start=min_start,
        )
    floor = min_start if start_age >= min_start else 0.0
    return max(floor, cur_start), min(max_age, cur_end)


def _expand_on_grid(
    grid: Grid,
    cur_start: float,
    cur_end: float,
    max_span: float,
    qualifies,
    *,
    allow_origin: bool,
    series: MetricSeries,
    max_age: float,
    bounded: _TightBounds | None = None,
    strict_outside: bool = False,
    min_start: float = 0.0,
) -> tuple[float, float]:
    edges = grid.edges
    n = grid.rates.size
    if n == 0:
        return cur_start, cur_end

    eff_neg = _effective_negative(series, grid)
    allow_origin = allow_origin and min_start <= 0.0
    floor = min_start if cur_start >= min_start else 0.0

    # Partial overlapping edges when cur_start / cur_end are not aligned to grid.
    if not strict_outside:
        idx_l = int(np.searchsorted(edges[1:], cur_start, side="right"))
        if 0 <= idx_l < n and edges[idx_l] < cur_start < edges[idx_l + 1]:
            c0, c1 = float(edges[idx_l]), float(edges[idx_l + 1])
            if (
                c0 >= min_start
                and cur_end - c0 <= max_span
                and qualifies(c0, c1, float(grid.rates[idx_l]), bool(grid.usable[idx_l]), bool(eff_neg[idx_l]))
            ):
                cur_start = c0
        idx_r = int(np.searchsorted(edges[:-1], cur_end, side="left")) - 1
        if 0 <= idx_r < n and edges[idx_r] < cur_end < edges[idx_r + 1]:
            c0, c1 = float(edges[idx_r]), float(edges[idx_r + 1])
            if (
                c1 - cur_start <= max_span
                and qualifies(c0, c1, float(grid.rates[idx_r]), bool(grid.usable[idx_r]), bool(eff_neg[idx_r]))
            ):
                cur_end = c1

    step = float(grid.scale.total_seconds())
    left_cell = int(np.searchsorted(edges[1:], cur_start, side="right")) - 1
    if left_cell >= 0:
        left_gap = cur_start - float(edges[left_cell + 1])
        if left_gap > MAX_PAUSE_CELLS * step:
            left_cell = -1
            pause_left = MAX_PAUSE_CELLS
        else:
            pause_left = 1 if (strict_outside and left_gap >= FINE_SCALE.total_seconds()) else 0
    else:
        pause_left = 0

    right_cell = int(np.searchsorted(edges[:-1], cur_end, side="left"))
    if right_cell < n:
        right_gap = float(edges[right_cell]) - cur_end
        if right_gap > MAX_PAUSE_CELLS * step:
            right_cell = n
            pause_right = MAX_PAUSE_CELLS
        else:
            pause_right = 1 if (strict_outside and right_gap >= FINE_SCALE.total_seconds()) else 0
    else:
        pause_right = 0

    while left_cell >= 0 or right_cell < n:
        progressed = False
        if left_cell >= 0:
            c0, c1 = float(edges[left_cell]), float(edges[left_cell + 1])
            if c0 < min_start:
                left_cell = -1
            elif cur_end - c0 <= max_span:
                if qualifies(c0, c1, float(grid.rates[left_cell]), bool(grid.usable[left_cell]), bool(eff_neg[left_cell])):
                    cur_start = min(cur_start, c0)
                    pause_left = 0
                    left_cell -= 1
                    progressed = True
                elif pause_left < MAX_PAUSE_CELLS:
                    pause_left += 1
                    left_cell -= 1
                    progressed = True
                else:
                    left_cell = -1
            else:
                left_cell = -1
        if right_cell < n:
            c0, c1 = float(edges[right_cell]), float(edges[right_cell + 1])
            if c1 - cur_start <= max_span:
                if qualifies(c0, c1, float(grid.rates[right_cell]), bool(grid.usable[right_cell]), bool(eff_neg[right_cell])):
                    cur_end = max(cur_end, c1)
                    pause_right = 0
                    right_cell += 1
                    progressed = True
                elif pause_right < MAX_PAUSE_CELLS:
                    pause_right += 1
                    right_cell += 1
                    progressed = True
                else:
                    right_cell = n
            else:
                right_cell = n
        if not progressed:
            break

    # Pre-grid origin sliver [0, edges[0]] when first reading arrived within 1h.
    if allow_origin and series.ages.size and 0.0 < series.ages[0] <= ORIGIN_WITHIN and cur_start <= edges[0] + 1.0:
        origin_end = float(edges[0])
        if cur_end <= max_span and origin_end > 0:
            if bounded is not None:
                idx = max(0, int(np.searchsorted(bounded.ages, origin_end, side="right")) - 1)
                origin_val = float(bounded.low[idx])
            elif origin_end >= float(series.ages[0]):
                origin_val = float(np.interp(origin_end, series.ages, series.values))
            else:
                origin_val = float(series.values[0])
            if origin_val > 0 and qualifies(0.0, origin_end, origin_val / origin_end, True, False):
                cur_start = 0.0
    return max(floor, cur_start), min(max_age, cur_end)


def _effective_negative(data: MetricSeries | None, grid: Grid) -> np.ndarray:
    """Keep all reaction/major drops masked while tolerating minor view replica jitter."""
    if data is not None and data.metric is Metric.VIEWS:
        return grid.negative & ~minor_view_jitter(data, grid)
    return grid.negative


def _fine_usable_around(prepared: PreparedSeries, start_age: float, end_age: float) -> bool:
    if not prepared.ages.size or not prepared.expected_steps.size:
        return False
    mid = (start_age + end_age) / 2.0
    idx = int(np.clip(np.searchsorted(prepared.ages, mid), 0, prepared.expected_steps.size - 1))
    return float(prepared.expected_steps[idx]) <= FINE_SCALE.total_seconds()


def _outside_rate(
    prepared: PreparedSeries,
    data: MetricSeries,
    intervals: Sequence[tuple[float, float]],
    target_start: float,
    target_end: float,
    *,
    bounded: _TightBounds | None = None,
) -> float:
    grid = data.grids.get(COARSE_SCALE)
    if grid is None or not grid.rates.size:
        return 0.0
    starts, ends = grid.edges[:-1], grid.edges[1:]
    valid = grid.usable & ~_effective_negative(data, grid)
    outside = valid.copy()
    for a, b in intervals:
        outside &= ~((starts < b) & (ends > a))
    if not outside.any():
        return 0.0

    # Prefer local window around the target episode so 30-day empty tails do not collapse day-1 rates.
    local = outside & (starts >= target_start - LOCAL_BG_WINDOW) & (ends <= target_end + LOCAL_BG_WINDOW)
    pool = local if int(local.sum()) >= MIN_LOCAL_BG_CELLS else outside

    # Exclude immediate ±2h collar around target when enough clean cells remain to avoid ramp contamination.
    far = pool & ~((starts < target_end + COLLAR_WINDOW) & (ends > target_start - COLLAR_WINDOW))
    if int(far.sum()) >= MIN_LOCAL_BG_CELLS:
        pool = far

    rates = _hourly_rates(grid, bounded)
    selected = rates[pool]
    if not selected.size:
        return 0.0
    med = float(np.median(selected))
    return med if med > 0.0 else float(np.mean(selected))


def _hourly_rates(grid: Grid, bounded: _TightBounds | None) -> np.ndarray:
    if bounded is None:
        return grid.rates
    out = np.zeros(grid.rates.size, dtype=np.float64)
    for i in range(grid.rates.size):
        bounds = _tight_growth_bounds(bounded, float(grid.edges[i]), float(grid.edges[i + 1]))
        if bounds is not None:
            out[i] = bounds[0] / max(float(grid.edges[i + 1] - grid.edges[i]), 1.0)
    return out


def _outside_erv(
    prepared: PreparedSeries,
    intervals: Sequence[tuple[float, float]],
    target_start: float,
    target_end: float,
    *,
    view_bounds: _TightBounds | None = None,
) -> float | None:
    if views_ratio_unreliable(prepared.series):
        return None
    reactions = prepared.metrics.get(Metric.REACTIONS)
    if reactions is None:
        return None
    bounded = prepared.bounded_views
    if bounded is not None and view_bounds is None:
        view_bounds = _series_bounds(prepared, Metric.VIEWS)
    views = bounded.data if bounded is not None else prepared.metrics.get(Metric.VIEWS)
    if views is None or views.source_counter:
        return None

    r_grid = reactions.grids.get(COARSE_SCALE)
    v_grid = views.grids.get(COARSE_SCALE)
    if r_grid is None or v_grid is None:
        return _outside_erv_fallback(prepared, reactions, views, view_bounds, intervals)

    edges, ri, vi = np.intersect1d(r_grid.edges, v_grid.edges, return_indices=True)
    if edges.size < 2:
        return _outside_erv_fallback(prepared, reactions, views, view_bounds, intervals)

    starts, ends = edges[:-1], edges[1:]
    r_cells, v_cells = ri[:-1], vi[:-1]
    usable = (
        r_grid.usable[r_cells] & v_grid.usable[v_cells]
        & ~r_grid.negative[r_cells] & ~_effective_negative(views, v_grid)[v_cells]
    )
    outside = usable.copy()
    for a, b in intervals:
        outside &= ~((starts < b) & (ends > a))
    if not outside.any():
        return None

    # Use local ±48h ERV when well-sampled so late campaigns do not distort day-1 ERV.
    local = outside & (starts >= target_start - LOCAL_ERV_WINDOW) & (ends <= target_end + LOCAL_ERV_WINDOW)
    local_erv = _bucket_erv(r_grid, v_grid, view_bounds, starts, ends, r_cells, v_cells, local, min_total_views=MIN_LOCAL_ERV_VIEWS)
    if local_erv is not None:
        return local_erv
    global_erv = _bucket_erv(r_grid, v_grid, view_bounds, starts, ends, r_cells, v_cells, outside, min_total_views=MIN_AGGREGATE_OUTSIDE_VIEWS)
    if global_erv is not None:
        return global_erv
    return _outside_erv_fallback(prepared, reactions, views, view_bounds, intervals)


def _bucket_erv(
    r_grid: Grid,
    v_grid: Grid,
    bounded: _TightBounds | None,
    starts: np.ndarray,
    ends: np.ndarray,
    r_cells: np.ndarray,
    v_cells: np.ndarray,
    mask: np.ndarray,
    *,
    min_total_views: float,
) -> float | None:
    if not mask.any():
        return None
    r_deltas = np.diff(r_grid.cumulative)[r_cells]
    v_deltas = np.diff(v_grid.cumulative)[v_cells]

    # Group contiguous masked cells into view-bounded buckets >= MIN_ERV_BUCKET_VIEWS
    # so zero-reaction tail hours or Telegram 100-step rounding jumps never collapse ERV.
    bucket_ervs: list[float] = []
    acc_r = 0.0
    acc_v = 0.0
    total_r = 0.0
    total_v = 0.0
    block_start: float | None = None
    last_end: float | None = None

    indices = np.flatnonzero(mask)
    for pos in range(indices.size):
        idx = int(indices[pos])
        c0, c1 = float(starts[idx]), float(ends[idx])
        dr = max(0.0, float(r_deltas[idx]))
        if bounded is None:
            dv = max(0.0, float(v_deltas[idx]))
            if block_start is None or (last_end is not None and abs(c0 - last_end) > 1.0):
                acc_r, acc_v = 0.0, 0.0
                block_start = c0
            acc_r += dr
            acc_v += dv
            total_r += dr
            total_v += dv
            last_end = c1
            if acc_v >= MIN_ERV_BUCKET_VIEWS:
                bucket_ervs.append(acc_r / acc_v)
                acc_r, acc_v = 0.0, 0.0
                block_start = None
        else:
            if block_start is None or (last_end is not None and abs(c0 - last_end) > 1.0):
                acc_r = 0.0
                block_start = c0
            acc_r += dr
            last_end = c1
            bounds = _tight_growth_bounds(bounded, block_start, c1)
            if bounds is not None and bounds[0] >= MIN_ERV_BUCKET_VIEWS:
                mid_v = (bounds[0] + bounds[1]) / 2.0
                bucket_ervs.append(acc_r / mid_v)
                total_r += acc_r
                total_v += mid_v
                acc_r = 0.0
                block_start = None

    if bounded is not None and block_start is not None and last_end is not None:
        bounds = _tight_growth_bounds(bounded, block_start, last_end)
        if bounds is not None and bounds[0] > 0:
            mid_v = (bounds[0] + bounds[1]) / 2.0
            total_r += acc_r
            total_v += mid_v

    if total_v < min_total_views:
        return None
    if bucket_ervs:
        return float(np.median(bucket_ervs))
    return total_r / total_v if total_v > 0 else None


def _outside_erv_fallback(
    prepared: PreparedSeries,
    reactions: MetricSeries,
    views: MetricSeries,
    bounded: _TightBounds | None,
    intervals: Sequence[tuple[float, float]],
) -> float | None:
    if not reactions.ages.size or not views.ages.size:
        return None
    first = max(float(reactions.ages[0]), float(views.ages[0]))
    last = min(float(reactions.ages[-1]), float(views.ages[-1]))
    if last <= first:
        return None
    segments: list[tuple[float, float]] = []
    cursor = first
    for a, b in sorted(intervals):
        if a > cursor:
            seg_end = min(a, last)
            if seg_end > cursor:
                segments.append((cursor, seg_end))
        cursor = max(cursor, b)
    if cursor < last:
        segments.append((cursor, last))

    total_r = 0.0
    total_v = 0.0
    for seg_start, seg_end in segments:
        r_seg = _exact_interp_delta(reactions, seg_start, seg_end) or 0.0
        if bounded is not None:
            vb = _tight_growth_bounds(bounded, seg_start, seg_end)
            v_seg = ((vb[0] + vb[1]) / 2.0) if vb is not None and vb[0] > 0 else 0.0
        else:
            v_seg = _exact_interp_delta(views, seg_start, seg_end) or 0.0
        if v_seg > 0:
            total_r += r_seg
            total_v += v_seg
    return (total_r / total_v) if total_v >= MIN_AGGREGATE_OUTSIDE_VIEWS else None


def _cell_erv(
    views_data: MetricSeries,
    bounded: _TightBounds | None,
    r_delta: float,
    c0: float,
    c1: float,
) -> float | None:
    if bounded is not None:
        bounds = _tight_growth_bounds(bounded, c0, c1)
        if bounds is None or bounds[1] <= 0:
            return None
        return r_delta / bounds[1]
    v_delta = _exact_interp_delta(views_data, c0, c1)
    if v_delta is None or v_delta <= 0:
        return None
    return r_delta / v_delta


def _exact_interp_delta(data: MetricSeries, a: float, b: float) -> float | None:
    if not data.ages.size or b <= a or a < data.ages[0] or b > data.ages[-1]:
        return None
    return max(0.0, float(np.interp(b, data.ages, data.values) - np.interp(a, data.ages, data.values)))


def _merge_intervals(intervals: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged: list[list[float]] = [[ordered[0][0], ordered[0][1]]]
    for a, b in ordered[1:]:
        if a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def _tighten_bounds(ages: np.ndarray, raw_low: np.ndarray, raw_high: np.ndarray) -> _TightBounds | None:
    if not ages.size:
        return None
    acc_low = np.maximum.accumulate(raw_low)
    if (raw_high >= acc_low).all():
        tight_high = np.minimum.accumulate(raw_high[::-1])[::-1]
        return _TightBounds(ages, raw_low, raw_high, acc_low, tight_high, np.zeros(ages.size, dtype=np.int64))

    n = ages.size
    tight_low = np.empty(n, dtype=np.float64)
    tight_high = np.empty(n, dtype=np.float64)
    segments = np.empty(n, dtype=np.int64)
    seg_starts: list[int] = [0]
    seg = 0
    cur_low = float(raw_low[0])
    for i in range(n):
        hi = float(raw_high[i])
        lo = float(raw_low[i])
        if hi < cur_low:
            seg += 1
            cur_low = lo
            seg_starts.append(i)
        else:
            cur_low = max(cur_low, lo)
        tight_low[i] = cur_low
        segments[i] = seg
    seg_starts.append(n)
    for start, stop in zip(seg_starts, seg_starts[1:]):
        cur_high = float(raw_high[stop - 1])
        for i in range(stop - 1, start - 1, -1):
            cur_high = min(cur_high, float(raw_high[i]))
            tight_high[i] = cur_high
    return _TightBounds(ages, raw_low, raw_high, tight_low, tight_high, segments)


def _tight_growth_bounds(tb: _TightBounds, start_age: float, end_age: float) -> tuple[float, float] | None:
    ages = tb.ages
    before_start = int(np.searchsorted(ages, start_age, side="right")) - 1
    after_start = int(np.searchsorted(ages, start_age, side="left"))
    before_end = int(np.searchsorted(ages, end_age, side="right")) - 1
    after_end = int(np.searchsorted(ages, end_age, side="left"))
    if before_start < 0 or before_end < 0 or after_start >= ages.size or after_end >= ages.size:
        return None
    if tb.segments[after_start] == tb.segments[before_end]:
        lowest = max(0.0, float(tb.low[before_end] - tb.high[after_start]))
    else:
        lowest = max(0.0, float(tb.raw_low[before_end] - tb.raw_high[after_start]))
    if tb.segments[before_start] == tb.segments[after_end]:
        highest = max(0.0, float(tb.high[after_end] - tb.low[before_start]))
    else:
        highest = max(0.0, float(tb.raw_high[after_end] - tb.raw_low[before_start]))
    return lowest, highest


def _series_bounds(prepared: PreparedSeries, metric: Metric) -> _TightBounds | None:
    if metric is Metric.VIEWS and prepared.bounded_views is not None:
        bounded = prepared.bounded_views
        return _tighten_bounds(bounded.data.ages, bounded.low, bounded.high)
    series = prepared.series
    column = series.values.get(metric)
    if column is None:
        return None
    published = series.published_at
    breakdowns = (
        series.reaction_breakdowns or (None,) * len(series.observed_at)
        if metric is Metric.REACTIONS else (None,) * len(series.observed_at)
    )
    view_qualities = (
        series.qualities.get(Metric.VIEWS) or ("unknown",) * len(series.observed_at)
        if metric is Metric.REACTIONS else ("unknown",) * len(series.observed_at)
    )
    ages_list: list[float] = []
    lows: list[float] = []
    highs: list[float] = []
    for at, value, quality, uncertain, breakdown, vq in zip(
        series.observed_at, column, series.qualities[metric],
        series.interval_uncertain, breakdowns, view_qualities,
    ):
        if at > prepared.analyzed_at or uncertain:
            continue
        bound = _point_bounds(series, metric, value, quality, uncertain, breakdown, view_quality=vq)
        if bound is not None:
            ages_list.append((at - published).total_seconds())
            lows.append(float(bound[0]))
            highs.append(float(bound[1]))
    if not ages_list:
        return None
    return _tighten_bounds(
        np.asarray(ages_list, dtype=np.float64),
        np.asarray(lows, dtype=np.float64),
        np.asarray(highs, dtype=np.float64),
    )


def _first_exact_age(prepared: PreparedSeries) -> float | None:
    ages = [float(series.ages[0]) for series in prepared.metrics.values() if series.ages.size]
    if not ages and prepared.ages.size:
        ages.append(float(prepared.ages[0]))
    return min(ages) if ages else None


def _first_metric_age(prepared: PreparedSeries, metric: Metric) -> float | None:
    ages: list[float] = []
    data = prepared.metrics.get(metric)
    if data is not None and data.ages.size:
        ages.append(float(data.ages[0]))
    column = prepared.series.values.get(metric)
    if column is not None:
        published = prepared.series.published_at
        breakdowns = (
            prepared.series.reaction_breakdowns or (None,) * len(prepared.series.observed_at)
            if metric is Metric.REACTIONS else (None,) * len(prepared.series.observed_at)
        )
        view_qualities = (
            prepared.series.qualities.get(Metric.VIEWS) or ("unknown",) * len(prepared.series.observed_at)
            if metric is Metric.REACTIONS else ("unknown",) * len(prepared.series.observed_at)
        )
        for at, value, quality, uncertain, breakdown, vq in zip(
            prepared.series.observed_at, column, prepared.series.qualities[metric],
            prepared.series.interval_uncertain, breakdowns, view_qualities,
        ):
            if at > prepared.analyzed_at:
                break
            if _point_bounds(prepared.series, metric, value, quality, uncertain, breakdown, view_quality=vq) is not None:
                ages.append(max(0.0, (at - published).total_seconds()))
                break
    return min(ages) if ages else None


def _max_observed_age(prepared: PreparedSeries) -> float | None:
    published = prepared.series.published_at
    for at in reversed(prepared.series.observed_at):
        if at <= prepared.analyzed_at:
            return max(0.0, (at - published).total_seconds())
    return None


def _observed_delta(
    prepared: PreparedSeries,
    metric: Metric,
    a: float,
    b: float,
    *,
    metric_bounds: _TightBounds | None = None,
) -> float:
    if b <= a:
        return 0.0
    if metric is Metric.VIEWS and prepared.bounded_views is not None:
        tb = metric_bounds or _series_bounds(prepared, Metric.VIEWS)
        if tb is None or not tb.ages.size:
            return 0.0
        end_clamped = min(b, float(tb.ages[-1]))
        if a <= 0.0 and tb.ages[0] <= ORIGIN_WITHIN and end_clamped >= tb.ages[0]:
            before_end = int(np.searchsorted(tb.ages, end_clamped, side="right")) - 1
            return max(0.0, float(tb.low[before_end])) if before_end >= 0 else 0.0
        bounds = _tight_growth_bounds(tb, max(a, float(tb.ages[0])), end_clamped)
        return bounds[0] if bounds is not None else 0.0

    max_age = _max_observed_age(prepared)
    first_age = _first_metric_age(prepared, metric)
    if max_age is None or first_age is None:
        return 0.0
    end_age = min(b, max_age)
    if end_age <= a:
        return 0.0
    finish = counter_estimate_at(prepared, metric, end_age)
    if finish is not None:
        if a <= 0.0 and first_age <= ORIGIN_WITHIN and end_age >= first_age:
            return max(0.0, finish.value)
        begin = counter_estimate_at(prepared, metric, max(a, first_age))
        if begin is not None:
            return max(0.0, finish.value - begin.value)
    data = prepared.metrics.get(metric)
    if data is not None and data.ages.size and end_age <= float(data.ages[-1]) and end_age > max(a, float(data.ages[0])):
        return max(0.0, float(np.interp(end_age, data.ages, data.values)
                              - np.interp(max(a, float(data.ages[0])), data.ages, data.values)))

    # Fallback for rounded Telegram reactions (e.g. 1.0K..3.9K or power-of-10 endpoints)
    if metric is Metric.REACTIONS:
        return _bounded_reaction_delta(prepared, a, end_age, react_bounds=metric_bounds)
    return 0.0


def _point_bounds(
    series,
    metric: Metric,
    value: int | None,
    quality: str,
    uncertain: bool,
    breakdown: Any,
    *,
    view_quality: str = "unknown",
) -> tuple[int, int] | None:
    if metric is Metric.REACTIONS and series.platform == "telegram":
        return reaction_bounds(value, quality, breakdown, allow_paid_unknown=view_quality in {"exact", "rounded"})
    return counter_bounds(value, quality, uncertain, compact_allowed=series.platform in COMPACT_PLATFORMS)


def _bounded_reaction_delta(
    prepared: PreparedSeries,
    a: float,
    b: float,
    *,
    react_bounds: _TightBounds | None = None,
) -> float:
    tb = react_bounds or _series_bounds(prepared, Metric.REACTIONS)
    if tb is None or not tb.ages.size:
        return 0.0
    end_age = min(b, float(tb.ages[-1]))
    before_end = int(np.searchsorted(tb.ages, end_age, side="right")) - 1
    if before_end < 0:
        return 0.0
    if a <= 0.0 and tb.ages[0] <= ORIGIN_WITHIN and end_age >= tb.ages[0]:
        return max(0.0, float(tb.low[before_end]))
    bounds = _tight_growth_bounds(tb, max(a, float(tb.ages[0])), end_age)
    return bounds[0] if bounds is not None else 0.0


def _final_counter(
    prepared: PreparedSeries,
    metric: Metric,
    *,
    metric_bounds: _TightBounds | None = None,
) -> int | None:
    tb = metric_bounds if metric_bounds is not None else _series_bounds(prepared, metric)
    if tb is not None and tb.low.size:
        return max(0, int(round(float(tb.low[-1]))))
    data = prepared.metrics.get(metric)
    if data is not None and data.values.size:
        return max(0, int(round(float(data.values[-1]))))
    return None


def account_reaction_discounts(
    posts: Sequence[LedgerPost],
    findings: Sequence[AccountFinding],
    tail_profiles: Mapping[UUID, Mapping[str, Any]],
) -> dict[UUID, int | None]:
    """Compute per-post account_discounted_reactions from status-2 mechanical findings."""
    by_account_findings: dict[UUID, list[AccountFinding]] = {}
    for finding in findings:
        by_account_findings.setdefault(finding.account_id, []).append(finding)

    active_by_account: dict[UUID, dict[str, AccountFinding]] = {}
    member_sets: dict[tuple[UUID, str], frozenset[UUID]] = {}
    for account_id, acc_findings in by_account_findings.items():
        has_organized = any(item.kind == "organized_response" and item.status >= 1 for item in acc_findings)
        status2_kinds = [item.kind for item in acc_findings if item.status == 2]
        active_kinds = effective_mechanical_kinds(status2_kinds, has_organized)
        if not active_kinds:
            continue
        selected: dict[str, AccountFinding] = {}
        for item in acc_findings:
            if item.status == 2 and item.kind in active_kinds:
                selected[item.kind] = item
                member_sets[(account_id, item.kind)] = frozenset(item.members)
        if selected:
            active_by_account[account_id] = selected

    result: dict[UUID, int | None] = {}
    for post in posts:
        acc_findings = active_by_account.get(post.account_id)
        if not acc_findings:
            result[post.publication_id] = None
            continue

        early_excess = 0.0
        for kind in ("early_pack", "early_response"):
            finding = acc_findings.get(kind)
            if finding is not None and post.publication_id in member_sets[(post.account_id, kind)]:
                early_excess = max(early_excess, _early_finding_excess(post, kind))

        late_excess = 0.0
        late_finding = acc_findings.get("late_engagement")
        if late_finding is not None and post.publication_id in member_sets[(post.account_id, "late_engagement")]:
            profile = tail_profiles.get(post.account_id) or late_finding.metrics
            late_excess = max(late_excess, _late_engagement_excess(post, profile))

        night_finding = acc_findings.get("night_reactions")
        if night_finding is not None and post.publication_id in member_sets[(post.account_id, "night_reactions")]:
            late_excess = max(late_excess, _night_reactions_excess(post, night_finding))

        total = early_excess + late_excess
        counter = _ledger_reaction_counter(post.ledger)
        if counter <= 0 or total <= 0:
            result[post.publication_id] = None
            continue
        capped = min(int(round(total)), counter)
        result[post.publication_id] = capped if capped > 0 else None
    return result


def _post_ratio_unreliable(post: LedgerPost) -> bool:
    return post.publication_type in NOT_AUDIENCE_TYPES.get(post.platform, ())


def _early_finding_excess(post: LedgerPost, kind: str) -> float:
    if _post_ratio_unreliable(post):
        return 0.0
    ledger = post.ledger
    day = ledger.marks.get("h24") or ledger.early or ledger.marks.get("h72")
    if day is None:
        return 0.0
    if kind == "early_response":
        early = ledger.marks.get("first")
        if early is None or early.views <= 0:
            return 0.0
        v2 = max(0, day.views - early.views)
        r2 = max(0, day.reactions - early.reactions)
        if v2 < PACK_MIN_LATER_VIEWS:
            return 0.0
        return max(0.0, early.reactions - early.views * (r2 / v2))

    best_ratio = 0.0
    best_excess = 0.0
    for key in PACK_SPLITS:
        early = ledger.marks.get(key)
        if early is None:
            continue
        r1, v1 = early.reactions, early.views
        r2, v2 = max(0, day.reactions - r1), max(0, day.views - v1)
        if v1 < PACK_MIN_EARLY_VIEWS or v2 < PACK_MIN_LATER_VIEWS:
            continue
        later_rate = r2 / v2
        ratio = (r1 / v1) / max(later_rate, 0.5 / v2)
        if ratio > best_ratio:
            best_ratio = ratio
            best_excess = max(0.0, r1 - v1 * later_rate)
    return best_excess


def _late_engagement_excess(post: LedgerPost, profile: Mapping[str, Any]) -> float:
    if post.is_repost or _post_ratio_unreliable(post):
        return 0.0
    ledger = post.ledger
    early = ledger.early
    if early is None or early.views <= 0:
        return 0.0
    early_rate = (early.reactions + 0.5) / (early.views + 1.0)

    near_cohort = (profile.get("cohort") or {}).get("median")
    near_median = float(near_cohort) if near_cohort is not None else 1.0
    far_cohort = ((profile.get("farTail") or {}).get("cohort") or {}).get("median")
    far_median = float(far_cohort) if far_cohort is not None else near_median

    excess = 0.0
    if ledger.late is not None:
        lv, lr = ledger.late
        if lr > 0:
            excess += max(0.0, lr - lv * early_rate * near_median)
    if ledger.far_late is not None:
        fv, fr = ledger.far_late
        if fr > 0:
            excess += max(0.0, fr - fv * early_rate * far_median)
    return excess


def _night_reactions_excess(post: LedgerPost, finding: AccountFinding) -> float:
    if post.is_repost or _post_ratio_unreliable(post):
        return 0.0
    hours = post.ledger.hours
    if hours is None:
        return 0.0
    night_start = finding.metrics.get("nightStartUtc")
    if night_start is None:
        night_start = MOSCOW_NIGHT_START_UTC
    night_hours = frozenset((int(night_start) + offset) % 24 for offset in range(NIGHT_HOURS))
    night_v = sum(hours[0][h] for h in night_hours)
    night_r = sum(hours[1][h] for h in night_hours)
    if night_r <= 0:
        return 0.0
    day_v = sum(hours[0][h] for h in range(24) if h not in night_hours)
    day_r = sum(hours[1][h] for h in range(24) if h not in night_hours)
    if day_v > 0:
        daytime_erv = day_r / day_v
    else:
        total_v = float(finding.metrics.get("views") or 0.0)
        total_r = float(finding.metrics.get("reactions") or 0.0)
        v_share = float(finding.metrics.get("viewShare") or 0.0)
        r_share = float(finding.metrics.get("reactionShare") or 0.0)
        acc_day_v = total_v * max(0.0, 1.0 - v_share)
        acc_day_r = total_r * max(0.0, 1.0 - r_share)
        daytime_erv = (acc_day_r / acc_day_v) if acc_day_v > 0 else 0.0
    return max(0.0, night_r - night_v * daytime_erv)


def _ledger_reaction_counter(ledger: TailLedger) -> int:
    points: list[Point] = [
        point for point in (ledger.early, ledger.start, ledger.end, ledger.far_start, ledger.far_end)
        if point is not None
    ]
    points.extend(ledger.marks.values())
    if points:
        latest = max(points, key=lambda point: point.age)
        if ledger.hours is not None and latest.age <= 24 * HOUR:
            return max(0, latest.reactions + sum(ledger.hours[1]))
        return max(0, latest.reactions)
    if ledger.hours is not None:
        return max(0, sum(ledger.hours[1]))
    return 0
