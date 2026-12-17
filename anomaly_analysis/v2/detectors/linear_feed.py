"""Линейная подача: почти постоянная скорость там, где органика обязана затухать.

Кандидаты — участки, где скользящее окно из нескольких ячеек почти не меняет
скорость; границы уточняются PELT на корне из приростов (для пуассоновского
счётчика это выравнивает разброс). Признак — только если участок начался
ступенькой вверх от затухшего фона или днём оборвался: ровный органический
хвост (RuTube, крупный канал) ни того ни другого не имеет.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
import math

import numpy as np
from scipy.stats import binom

from ..audience_rhythm import QUIET_HOURS, REFERENCE_QUIET_START_MSK
from ..domain import Family, Metric, Sign
from ..series import HOUR, PointFlag, PreparedSeries, growth_bounds, minor_view_jitter, views_ratio_unreliable
from .base import DetectorContext, age_text, expected_step, make_sign, number, pelt, scale_text, strongest
from .view_burst_response import DECOUPLED, burst_response

ID = "linear_feed"
VERSION = "2.10.0"
PATTERN = 1
FAMILY = Family.VELOCITY
NEEDS_NORM = False
CONFIRMED_HOURLY_MODE = "confirmed_linear_feed_v1"
CONFIRMED_HOURLY_STRENGTH = 0.92

SCALES = (timedelta(hours=1), timedelta(hours=6))
METRICS = (Metric.VIEWS, Metric.REACTIONS)
# SMM-панели продают «плавную подачу» на часы и сутки; короче четырёх часов
# ровный участок не отличить от случайного затишья.
MIN_DURATION = 4 * HOUR
# Раньше шести часов органика сама падает круто — сравнивать не с чем.
MIN_ONSET_AGE = 6 * HOUR
# Разброс скорости на участке: пуассоновский шум при сотнях в час даёт
# CV около 0.05, органический хвост с суточным ритмом — 0.3 и больше.
MAX_CV = 0.25
# Скорость в конце и в начале участка отличается не больше чем в 1.4 раза —
# у органики за несколько часов после суток она падает заметнее.
MAX_DRIFT = 1.4
# Участок начинается ступенькой: скорость втрое выше фона шести часов до него.
STEP_UP = 3.0
BACKGROUND_WINDOW = 6 * HOUR
# Фон берётся только из дневных часов аудитории (ADR-018): ночью аудитория спит,
# и утреннее оживление поста — суточный ритм, а не ступенька подачи.
NIGHT_HOURS_AUDIENCE = range(0, 7)
BACKGROUND_LOOKBACK = 18 * HOUR
# Или участок кончается обрывом: средняя скорость двух ячеек сразу за ним
# (не дальше четырёх часов: соседние ячейки бывают на пробеле) ниже в пять раз.
STEP_DOWN = 5.0
# Обрыв засчитывается только днём аудитории (ADR-018): вечером и ночью приток
# падает и у живого поста (суточный ритм).
DAY_HOURS_AUDIENCE = range(8, 20)
ACTIVE_HOURS_AUDIENCE = range(8, 23)
# ВК через сутки убирает пост из ленты, и просмотры у любого поста падают
# с десятков в час до единиц (spb1724, ivgpu, theacademy и ещё шесть
# аккаунтов — ровно на 24-м часе): такой обрыв — граница ленты, не подачи.
FEED_LIMIT = {"vk": (22 * HOUR, 26 * HOUR)}
AFTER_CELLS = 2
AFTER_WINDOW = 4 * HOUR
MSK_OFFSET = 3 * HOUR
# Найденный участок показывается на весь эпизод: соседние часы с темпом в
# пределах ×1,5 от темпа участка — та же подача. Ровная подача МИСИС в
# Telegram (01.10) шла с 6-го по 40-й час, а признак закрывал 6–12 ч: дальше
# начиналась ночь, и обрыв там не засчитывается, а ступеньки у продолжения нет.
WIDEN_TOLERANCE = 1.5
# Подача МИСИС шла с паузами: 12-й, 28–29-й, 36-й часы — по 200–400 вместо
# 1 200, а на 19-м часу был пробел сбора. Пауза или пробел до двух часов, за
# которыми темп возвращается в полосу, — та же подача: участок уже доказан,
# расширение только показывает эпизод. Без этого эпизод 6–43 ч рвался на
# куски, а продолжения без ступеньки и обрыва не доказываются.
WIDEN_PAUSE = 2
# Фон коридора «1,2K» — худший случай по сплошному отрезку дневных часов: у
# каждого часа по отдельности погрешность ±2 деления (±200 при «1.9K»), это
# порядок самого фона. Берётся наименьший худший темп среди отрезков по три
# часа: медиана шести ячеек ниже X ровно тогда, когда ниже X хотя бы три.
BACKGROUND_RUN = 3
# Незначимый по объёму участок не признак: минимум 20 % значения на начало.
# Ступенька и обрыв по тихим промежуткам (Grid.quiet_upper): фон — верхняя
# граница темпа, у малых постов это и обычные часы. Подача тогда — не меньше
# 150 в час (как короткий пакет просмотров) и в 20 раз выше фона: у МИФИ,
# КБГУ и ГУУ 1 000–1 300 в час против 1,5–6, у суточного ритма малых постов —
# 23–74 в час против 2–24.
QUIET_STEP_UP = 20.0
QUIET_MIN_RATE = 150.0
MIN_SHARE = 0.2
MIN_DELTA = {Metric.VIEWS: 100, Metric.REACTIONS: 30}
NAMES = {Metric.VIEWS: "просмотры", Metric.REACTIONS: "реакции"}

# Короткая подача реакций: ровный темп на пятнадцатиминутках от часа, затем
# обрыв. Живой отклик в первые часы затухает — больше всего реакций в первые
# минуты. СКФУ в MAX: ~42 реакции в час каждую четверть часа (разброс 3–10 %)
# полтора часа, затем 1–3 в час. На 24 тыс. постах 12.09–05.10 — 150 постов
# MAX (102 СКФУ, 47 Губкинский, один другой) и 38 ВК (34 у пяти аккаунтов).
SHORT_SCALE = timedelta(minutes=15)
# От 75 минут: ровный час с пятикратным спадом после бывает и у живого поста.
SHORT_MIN_CELLS, SHORT_MAX_CELLS = 5, 16
SHORT_ONSET_UNTIL = 12 * HOUR
SHORT_MIN_TOTAL = 30.0
SHORT_KEEP = 0.7            # последняя треть участка — не ниже 70 % первой
SHORT_STOP = 5.0            # следующий час — впятеро медленнее
SHORT_CONFIRMED_STOP = 10.0 # для подтверждённой подачи — вдесятеро
SHORT_AFTER_CELLS = 4
# Разброс скорости по пятнадцатиминуткам: до 20 % — подтверждённая подача
# (уровень 3 сам по себе), до 35 % — выраженная. Разброс 40 % и темп 20–28 в
# час дают и синтетические живые посты ВК — это не признак.
SHORT_LEVELS = ((0.2, 0.95), (0.35, 0.75))
# Медленнее 30 в час ровный темп бывает и у живого поста (три поста Telegram
# разных аккаунтов на выборке, ~20/ч).
SHORT_MIN_RATE = 30.0
STEADY_STOP_MODE = "steady_feed_stop_v1"

# Постепенная линейная подача реакций (10–30/ч, 2–12 ч, начало в 0–12 ч):
# на 15-минутной сетке при 10–30/ч слишком велик пуассоновский разброс,
# а поздняя ветка начинает поиск только с 6 ч и от 4 ч.
GRADUAL_SCALES = (timedelta(minutes=30), timedelta(hours=1))
GRADUAL_MIN_DURATION = 2 * HOUR
GRADUAL_MAX_DURATION = 12 * HOUR
GRADUAL_ONSET_UNTIL = 12 * HOUR
GRADUAL_MIN_TOTAL = 40.0
GRADUAL_MIN_RATE = 10.0
GRADUAL_MAX_CV = 0.25
GRADUAL_DRIFT = (0.7, 1.4)
GRADUAL_AFTER_MIN = 2 * HOUR
GRADUAL_AFTER_MAX = 3 * HOUR
GRADUAL_CLIFF_L2 = 5.0
GRADUAL_CLIFF_L3 = 8.0
GRADUAL_STRENGTH_L2 = 0.75
GRADUAL_STRENGTH_L3 = 0.92
GRADUAL_MIN_VIEWS_DROP = 0.65
GRADUAL_MIN_ERV_RISE = 2.0
GRADUAL_MIN_ERV_SURPRISE = 5.0
GRADUAL_CLIFF_ERV_DROP = 3.0
GRADUAL_CLIFF_SURPRISE = 3.0

# Короткая подача просмотров с публикации: пакет, заказанный к выходу поста.
# Косыгин в ВК: ~400/ч 2–3 ч с публикации, ~1 000 и обрыв в 25 раз, 2 реакции
# на 1 000 просмотров против 9 у остального поста. Поздняя ветка (начало не
# раньше 6 ч, длительность от 4 ч) такой пакет не видит. Живой приток с первых
# минут затухает; ровный с обрывом бывает и у попадания в рекомендации, но
# тогда реакции идут как у остального поста — поэтому без низкого отклика
# признак не выше слабого сигнала.
VIEW_SHORT_SCALE = timedelta(minutes=15)
VIEW_SHORT_ONSET_UNTIL = 12 * HOUR
# 1,5–10 ч. Калибровка 01–21.09: у Косыгина в ВК часть пакетов длится 1 ч 45 мин;
# порог 1,5 ч добавил пять срабатываний, все в аккаунтах с пакетами, ни одного
# у других аккаунтов.
VIEW_SHORT_CELLS = (6, 40)
VIEW_SHORT_MIN_RATE = 150.0            # просмотров в час
VIEW_SHORT_BACKGROUND = 3.0            # темп не ниже трёх фонов
VIEW_SHORT_SPREAD = 2.0                # часовые темпы в пределах ×2
VIEW_SHORT_MAX_CV = 0.35
VIEW_SHORT_STOP = 5.0
VIEW_SHORT_HARD_STOP = 10.0
VIEW_SHORT_AFTER = 2 * HOUR
VIEW_SHORT_RESPONSE = 1 / 3            # реакций на просмотр в пакете ≤ трети остального поста
VIEW_SHORT_SILENT_PER_K = 1.0
VIEW_SHORT_MIN_REST_REACTIONS = 10
# Пробел опроса внутри участка — не больше четверти его ячеек: сумма участка
# известна по краям (Косыгин 22.09: полчаса без замеров внутри трёхчасового
# пакета). Начало участка и окно после обрыва должны быть покрыты целиком.
VIEW_SHORT_MAX_GAP_SHARE = 0.25
# Ячейка пригодна, если её покрывают замеры не дальше 45 минут друг от друга:
# сумма за час известна и при опросе раз в 20–30 минут (Косыгин в ВК), хотя
# «ожидаемый шаг» первых суток — 5 минут, и общая сетка такие ячейки отбрасывает.
VIEW_SHORT_MAX_SPACING = 45 * 60
VIEW_SHORT_EXPLICIT, VIEW_SHORT_PRONOUNCED = 0.95, 0.75

# ВК показывает пост в ленте днём, и ровный дневной участок — обычная форма
# ленты и рекомендаций: на копии 07.11 у 808 таких участков медиана ступеньки
# от фона самого поста — ×5, а у подачи МИФИ, МИСИС и Губкинского — десятки
# и сотни. Сравнение с самим постом, а не с темпом аккаунта: у аккаунта с
# регулярной подачей она уже вошла бы в его обычный темп. Участок остаётся
# признаком, если прошёл через тихое окно аудитории без провала, оборвался
# днём или поднялся над фоном не меньше чем в DAYTIME_STEP раз.
AUDIENCE_CLOCK_PLATFORMS = frozenset({"vk"})
DAYTIME_STEP = 30.0
DAYTIME_DECOUPLED_STEP = 15.0
FEED_LIMIT_BYPASS_STEP_UP = 10.0
FEED_LIMIT_BYPASS_STEP_DOWN = 10.0
QUIET_AUDIENCE_HOURS = frozenset(range(REFERENCE_QUIET_START_MSK, REFERENCE_QUIET_START_MSK + QUIET_HOURS))
# Половина тихого окна: участок, только задевший его краем, ночи не доказывает.
QUIET_MIN_HOURS = 2
# Темп в тихие часы не ниже половины темпа участка: иначе это обычный ночной провал.
QUIET_KEEP = 0.5
# Ночной расцеплённый путь: ровная подача просмотров через тихое окно аудитории
# без сопоставимого отклика, когда дневной фон перед ней не уступает втрое.
QUIET_FEED_MIN_RATE = 30.0
QUIET_FEED_MIN_UP = 1.2
QUIET_FEED_MIN_DOWN = 2.5
# Исключение локального пакета реакций при оценке расцепления:
# отсекает стартовый всплеск отклика внутри длинного ровного участка просмотров.
BURST_HOUR_MIN_REACTIONS = 5.0
BURST_HOUR_MIN_ERV = 0.05
BURST_HOUR_ERV_MULTIPLE = 3.0
BURST_RELAXED_MIN_REACTIONS = 20.0
BURST_RELAXED_MIN_VIEWS = 300.0
BURST_RELAXED_MAX_ERV = 0.005
BURST_RELAXED_OUT_MULTIPLE = 0.35
# Сцепленный всплеск — живой приток: не выше слабого сигнала. Расцепленный — выраженный признак.
COUPLED_STRENGTH, DECOUPLED_STRENGTH = 0.45, 0.75


def detect(prepared: PreparedSeries, context: DetectorContext) -> tuple[Sign, ...]:
    signs: list[Sign] = []
    for metric in METRICS:
        data = prepared.metrics.get(metric)
        # Просмотры Telegram с тысячи показаны «1,2K»: точных точек там нет,
        # ряд берётся с коридором показа, а условия — по худшему случаю.
        bounded = prepared.bounded_views if metric is Metric.VIEWS else None
        if bounded is not None:
            data = bounded.data
        if data is None or data.source_counter:
            continue
        for scale in SCALES:
            grid = data.grids.get(scale)
            if grid is not None and grid.rates.size:
                signs.extend(_scan(prepared, context, metric, data, grid, bounded))
    short = _short_reactions(prepared)
    if short is not None:
        signs.append(short)
    gradual = _gradual_reactions(prepared, context)
    if gradual is not None:
        signs.append(gradual)
    pack = _short_views(prepared, context)
    if pack is not None:
        signs.append(pack)
    return tuple(strongest(signs))


def _gradual_grids(data) -> list[tuple[timedelta, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    grids = []
    grid15 = data.grids.get(timedelta(minutes=15))
    if grid15 is not None and grid15.rates.size >= 4:
        align = 0 if round(grid15.edges[0] / (15 * 60)) % 2 == 0 else 1
        pairs = (grid15.rates.size - align) // 2
        if pairs >= 4:
            stop = align + 2 * pairs
            edges30 = grid15.edges[align : stop + 1 : 2]
            cum30 = grid15.cumulative[align : stop + 1 : 2]
            rates30 = np.diff(cum30) / (30 * 60)
            usable30 = grid15.usable[align:stop:2] & grid15.usable[align + 1 : stop : 2]
            neg30 = grid15.negative[align:stop:2] | grid15.negative[align + 1 : stop : 2]
            grids.append((timedelta(minutes=30), edges30, cum30, rates30, usable30, neg30))
    grid1 = data.grids.get(timedelta(hours=1))
    if grid1 is not None and grid1.rates.size >= 3:
        grids.append((timedelta(hours=1), grid1.edges, grid1.cumulative, grid1.rates, grid1.usable, grid1.negative))
    return grids


def _views_on_edges(prepared: PreparedSeries, edges: np.ndarray) -> tuple[np.ndarray | None, np.ndarray] | None:
    """View edge cumulative series (None when rounded — use growth_bounds) and cell validity."""
    if views_ratio_unreliable(prepared.series):
        return None
    bounded = prepared.bounded_views
    views = bounded.data if bounded is not None else prepared.metrics.get(Metric.VIEWS)
    if views is None or not views.ages.size:
        return None
    v_cum = None if bounded is not None else np.interp(edges, views.ages, views.values)
    cell_ok = (edges[:-1] >= views.ages[0]) & (edges[1:] <= views.ages[-1])
    for gap in views.gaps:
        cell_ok &= ~((edges[:-1] < gap.end_age) & (edges[1:] > gap.start_age))
    reset_ages = views.ages[(views.flags & np.uint8(PointFlag.COUNTER_RESET)) != 0]
    for age in reset_ages:
        cell_ok &= ~((edges[:-1] <= age) & (edges[1:] >= age))
    return v_cum, cell_ok


def _view_growth(edges: np.ndarray, bounded, v_cum: np.ndarray | None,
                 start: int, stop: int) -> tuple[float, float] | None:
    """Conservative view growth interval [low, high] over [edges[start], edges[stop]]."""
    if bounded is not None:
        return growth_bounds(bounded, float(edges[start]), float(edges[stop]))
    if v_cum is None:
        return None
    delta = max(0.0, float(v_cum[stop] - v_cum[start]))
    return delta, delta


def _cliff_explained_by_views(r_in: float, r_after: float, v_in: float, v_after: float) -> bool:
    """True when proportional view decay can account for the daytime reaction cliff."""
    erv_in = r_in / v_in
    erv_after = max(r_after, 0.5) / v_after
    p_cliff = float(binom.cdf(round(r_after), round(r_in + r_after), v_after / (v_in + v_after)))
    return (erv_in < GRADUAL_CLIFF_ERV_DROP * erv_after
            or -math.log10(max(p_cliff, 1e-300)) < GRADUAL_CLIFF_SURPRISE)


def _gradual_reactions(prepared: PreparedSeries, context: DetectorContext) -> Sign | None:
    data = prepared.metrics.get(Metric.REACTIONS)
    if data is None or data.source_counter:
        return None
    offset = context.audience_offset
    bounded = prepared.bounded_views
    published = prepared.series.published_at.timestamp()
    day_hours = np.fromiter(ACTIVE_HOURS_AUDIENCE, dtype=np.int64)
    quiet_hours = np.fromiter(QUIET_AUDIENCE_HOURS, dtype=np.int64)
    best = None
    for scale, edges, cum, rates_per_sec, usable, negative in _gradual_grids(data):
        width = scale.total_seconds()
        rates = rates_per_sec * HOUR
        starts = edges[:-1]
        valid = usable & ~negative & (expected_step(prepared, starts) <= width)
        min_cells = max(3, int(round(GRADUAL_MIN_DURATION / width)))
        max_cells = int(round(GRADUAL_MAX_DURATION / width))
        if rates.size < min_cells:
            continue
        total = np.concatenate(([0.0], np.cumsum(rates)))
        squares = np.concatenate(([0.0], np.cumsum(rates ** 2)))
        bad = np.concatenate(([0], np.cumsum(~valid)))
        onsets = np.flatnonzero((starts >= 0) & (starts <= GRADUAL_ONSET_UNTIL))
        if not onsets.size:
            continue
        views_info = _views_on_edges(prepared, edges)
        if views_info is not None:
            v_cum, v_cell_ok = views_info
            v_bad = np.concatenate(([0], np.cumsum(~v_cell_ok)))
        else:
            v_cum = v_bad = None
        if offset is not None:
            clocks = ((published + starts + MSK_OFFSET) // HOUR + offset).astype(np.int64) % 24
            active_after = valid & np.isin(clocks, day_hours)
            quiet_mask = valid & np.isin(clocks, quiet_hours)
        else:
            active_after = np.zeros(rates.size, dtype=bool)
            quiet_mask = np.zeros(rates.size, dtype=bool)
        after_min = max(1, int(round(GRADUAL_AFTER_MIN / width)))
        after_max = max(after_min, int(round(GRADUAL_AFTER_MAX / width)))
        quiet_needed = QUIET_MIN_HOURS * max(1, int(round(HOUR / width)))
        for cells in range(min_cells, max_cells + 1):
            begin = onsets[onsets + cells <= rates.size]
            if not begin.size:
                break
            end = begin + cells
            mean = (total[end] - total[begin]) / cells
            delta = (cum[end] - cum[begin])
            spread = np.sqrt(np.maximum((squares[end] - squares[begin]) / cells - mean ** 2, 0.0))
            third = max(1, cells // 3)
            first_rate = (total[begin + third] - total[begin]) / third
            last_rate = (total[end] - total[end - third]) / third
            with np.errstate(divide="ignore", invalid="ignore"):
                drift = last_rate / np.maximum(first_rate, 1e-9)
                cv = np.where(mean > 0, spread / np.maximum(mean, 1e-9), np.inf)
            ok = ((bad[end] == bad[begin]) & (delta >= GRADUAL_MIN_TOTAL) & (mean >= GRADUAL_MIN_RATE)
                  & (rates[begin] >= 0.5 * mean) & (rates[end - 1] >= 0.5 * mean)
                  & (cv <= GRADUAL_MAX_CV) & (drift >= GRADUAL_DRIFT[0]) & (drift <= GRADUAL_DRIFT[1]))
            for k in np.flatnonzero(ok):
                b, e = int(begin[k]), int(end[k])
                m = float(mean[k])
                c = float(cv[k])
                through_quiet = False
                if offset is not None:
                    q_rates = rates[b:e][quiet_mask[b:e]]
                    through_quiet = q_rates.size >= quiet_needed and float(q_rates.mean()) >= QUIET_KEEP * m
                after_rate = None
                cliff_ratio = 0.0
                if offset is not None and e + after_min <= rates.size and active_after[e:e + after_min].all():
                    a_end = e + after_min
                    stop_at = min(rates.size, e + after_max)
                    while a_end < stop_at and active_after[a_end]:
                        a_end += 1
                    after_rate = float(rates[e:a_end].mean())
                    cliff_ratio = m / max(after_rate, 1.0)
                    if cliff_ratio >= GRADUAL_CLIFF_L2 and v_bad is not None and v_bad[a_end] == v_bad[b]:
                        in_bounds = _view_growth(edges, bounded, v_cum, b, e)
                        after_bounds = _view_growth(edges, bounded, v_cum, e, a_end)
                        r_after = max(0.0, float(cum[a_end] - cum[e]))
                        if in_bounds is None or after_bounds is None:
                            if bounded is not None:
                                cliff_ratio = 0.0
                        else:
                            v_in = in_bounds[1]
                            v_after_low, v_after_high = after_bounds
                            if v_in > 0 and v_after_low >= 10:
                                if _cliff_explained_by_views(float(delta[k]), r_after, v_in, v_after_low):
                                    cliff_ratio = 0.0
                            elif bounded is not None and v_after_high >= 10:
                                # Rounding corridor straddles v_after >= 10 (e.g. a "1.2K" plateau):
                                # ERV drop across [b, e] vs [e, a_end] cannot be verified.
                                cliff_ratio = 0.0
                erv_rising = False
                if v_bad is not None and v_bad[e] == v_bad[b]:
                    first_bounds = _view_growth(edges, bounded, v_cum, b, b + third)
                    last_bounds = _view_growth(edges, bounded, v_cum, e - third, e)
                    r_first = float(cum[b + third] - cum[b])
                    r_last = float(cum[e] - cum[e - third])
                    if first_bounds is not None and last_bounds is not None:
                        v_first, v_last = first_bounds[0], last_bounds[1]
                        if (v_first > 0 and v_last > 0 and v_last <= GRADUAL_MIN_VIEWS_DROP * v_first
                                and r_first + r_last > 0
                                and (r_last / v_last) >= GRADUAL_MIN_ERV_RISE * (r_first / v_first)):
                            p_val = float(binom.sf(max(0, round(r_last) - 1), round(r_first + r_last),
                                                   v_last / (v_first + v_last)))
                            erv_rising = -math.log10(max(p_val, 1e-300)) >= GRADUAL_MIN_ERV_SURPRISE
                if cliff_ratio >= GRADUAL_CLIFF_L3 or (through_quiet and (cliff_ratio >= GRADUAL_CLIFF_L2 or erv_rising)):
                    strength, confirmed = GRADUAL_STRENGTH_L3, True
                elif cliff_ratio >= GRADUAL_CLIFF_L2 or erv_rising:
                    strength, confirmed = GRADUAL_STRENGTH_L2, False
                else:
                    continue
                start_age, end_age = float(edges[b]), float(edges[e])
                rank = (confirmed, strength, end_age - start_age, -c)
                if best is None or rank > best[0]:
                    best = (rank, scale, start_age, end_age, m, c, float(cum[b]), float(delta[k]),
                            after_rate, cliff_ratio, through_quiet, erv_rising, confirmed)
    if best is None:
        return None
    (rank, scale, start_age, end_age, mean, cv, intercept, delta, after_rate,
     cliff_ratio, through_quiet, erv_rising, confirmed) = best
    strength = rank[1]
    formula = (f"реакции: +{number(delta)} ровно за {age_text(end_age - start_age)} "
               f"(≈ {number(mean)}/ч, t ∈ [{age_text(start_age)}; {age_text(end_age)}], "
               f"разброс — {cv:.0%}, масштаб {scale_text(scale)})")
    if cliff_ratio >= GRADUAL_CLIFF_L2 and after_rate is not None:
        formula += f"; затем {number(after_rate)}/ч"
    elif through_quiet:
        formula += "; ровный темп через тихое ночное окно аудитории"
    elif erv_rising:
        formula += "; доля реакций на просмотр выросла на фоне затухания просмотров"
    render = {"kind": "linear", "slope": round(mean, 3), "intercept": round(intercept, 1),
              "cv": round(cv, 3), "afterRate": round(after_rate, 3) if after_rate is not None else None,
              "stepDown": cliff_ratio >= GRADUAL_CLIFF_L2, "mode": "gradual_reactions"}
    if confirmed:
        render["plateauEvidence"] = CONFIRMED_HOURLY_MODE
    return make_sign(PATTERN, FAMILY, prepared, Metric.REACTIONS, strength, start_age, end_age, scale,
                     formula, render, ("reaction_counter_batch_update", "recommendation_feed"))


def _short_reactions(prepared: PreparedSeries) -> Sign | None:
    data = prepared.metrics.get(Metric.REACTIONS)
    grid = None if data is None else data.grids.get(SHORT_SCALE)
    if grid is None or not grid.rates.size:
        return None
    width = SHORT_SCALE.total_seconds()
    rates = grid.rates * HOUR
    starts = grid.edges[:-1]
    valid = grid.usable & ~grid.negative & (expected_step(prepared, starts) <= width)
    # Все окна сразу на префиксных суммах: детектор укладывается в бюджет
    # анализа поста. Выбирается самое длинное окно, при равной длине — раннее.
    total = np.concatenate(([0.0], np.cumsum(rates)))
    squares = np.concatenate(([0.0], np.cumsum(rates ** 2)))
    usable = np.concatenate(([0], np.cumsum(~valid)))
    onsets = np.flatnonzero(starts <= SHORT_ONSET_UNTIL)
    best = None
    for cells in range(SHORT_MIN_CELLS, SHORT_MAX_CELLS + 1):
        begin = onsets[onsets + cells + SHORT_AFTER_CELLS <= rates.size]
        if not begin.size:
            break
        end = begin + cells
        mean = (total[end] - total[begin]) / cells
        spread = np.sqrt(np.maximum((squares[end] - squares[begin]) / cells - mean ** 2, 0.0))
        third = max(1, cells // 3)
        first = (total[begin + third] - total[begin]) / third
        last = (total[end] - total[end - third]) / third
        after = (total[end + SHORT_AFTER_CELLS] - total[end]) / SHORT_AFTER_CELLS
        with np.errstate(divide="ignore", invalid="ignore"):
            drift = last / np.maximum(first, 1e-9)
            cv = np.where(mean > 0, spread / np.maximum(mean, 1e-9), np.inf)
        ok = ((usable[end + SHORT_AFTER_CELLS] == usable[begin]) & (mean >= SHORT_MIN_RATE)
              & (mean * cells * width / HOUR >= SHORT_MIN_TOTAL) & (drift >= SHORT_KEEP) & (drift <= 1 / SHORT_KEEP)
              & (cv <= SHORT_LEVELS[-1][0]) & (after * SHORT_STOP <= mean))
        hit = np.flatnonzero(ok)
        if hit.size:
            k = int(hit[0])
            best = (int(begin[k]), cells, float(mean[k]), float(after[k]), float(cv[k]))
    if best is None:
        return None
    begin, cells, mean, after, cv = best
    end = begin + cells
    strength = next(value for limit, value in SHORT_LEVELS if cv <= limit)
    if after * SHORT_CONFIRMED_STOP > mean:
        strength = min(strength, SHORT_LEVELS[-1][1])
    start_age, end_age = float(grid.edges[begin]), float(grid.edges[end])
    formula = (f"реакции ≈ {number(mean)}/ч ровно {age_text(end_age - start_age)} "
               f"(t ∈ [{age_text(start_age)}; {age_text(end_age)}], разброс по 15 мин — {cv:.0%}); "
               f"затем {number(after)}/ч. Живой отклик в первые часы затухает, а не идёт ровно и не обрывается")
    render = {"kind": "linear", "slope": round(mean, 3), "intercept": round(float(grid.cumulative[begin]), 1),
              "cv": round(cv, 3), "afterRate": round(after, 3), "stepDown": True, "mode": "short_reactions"}
    if strength >= 0.9:
        render["plateauEvidence"] = STEADY_STOP_MODE
    return make_sign(PATTERN, FAMILY, prepared, Metric.REACTIONS, strength, start_age, end_age, SHORT_SCALE,
                     formula, render, ("reaction_counter_batch_update",))


def _short_views(prepared: PreparedSeries, context: DetectorContext | None = None) -> Sign | None:
    offset = 0 if context is None else context.audience_offset
    if offset is None:
        return None
    bounded = prepared.bounded_views
    data = bounded.data if bounded is not None else prepared.metrics.get(Metric.VIEWS)
    if data is None or data.source_counter:
        return None
    grid = data.grids.get(VIEW_SHORT_SCALE)
    width = VIEW_SHORT_SCALE.total_seconds()
    after_cells = int(VIEW_SHORT_AFTER / width)
    # Замеры реже VIEW_SHORT_MAX_SPACING (RuTube — раз в час): формы участка не видно.
    early = data.ages[data.ages <= VIEW_SHORT_ONSET_UNTIL + VIEW_SHORT_CELLS[1] * VIEW_SHORT_SCALE.total_seconds()]
    if early.size < 2 or float(np.median(np.diff(early))) > VIEW_SHORT_MAX_SPACING:
        return None
    # Первые часы поста не прочитаны — пакета с публикации не видно.
    if (grid is None or grid.rates.size < VIEW_SHORT_CELLS[0] + after_cells
            or grid.edges[0] > VIEW_SHORT_ONSET_UNTIL):
        return None
    # Пакет начинается не позже VIEW_SHORT_ONSET_UNTIL и длится не дольше
    # VIEW_SHORT_CELLS[1]: дальше первых суток сетку читать незачем.
    size = min(grid.rates.size, int((VIEW_SHORT_ONSET_UNTIL - grid.edges[0]) // width) + 1
               + VIEW_SHORT_CELLS[1] + after_cells)
    rates = grid.rates[:size] * HOUR
    # Быстрый отсев: ни одного отрезка в полтора часа со средним темпом пакета.
    shortest = VIEW_SHORT_CELLS[0]
    if size < shortest or (np.convolve(rates, np.ones(shortest), "valid") / shortest).max() < VIEW_SHORT_MIN_RATE:
        return None
    edges = grid.edges[:size + 1]
    starts = edges[:-1]
    effective_negative = grid.negative[:size] & ~minor_view_jitter(data, grid)[:size]
    valid = ~effective_negative & _spaced(data.ages, data.flags, edges)
    # Первый час ровного участка не медленнее половины среднего темпа (часовые
    # темпы в пределах ×2; у участка из 6–7 ячеек то же следует из разброса):
    # начала с первым часом медленнее VIEW_SHORT_MIN_RATE / 2 не перебираются.
    head = np.convolve(rates, np.ones(4), "valid") / 4
    begins = np.flatnonzero(starts[:head.size] <= VIEW_SHORT_ONSET_UNTIL)
    begins = begins[head[begins] >= VIEW_SHORT_MIN_RATE / VIEW_SHORT_SPREAD]
    if not begins.size:
        return None
    # Все пары (начало, длина) сразу на префиксных суммах: детектор укладывается
    # в бюджет анализа поста. Выбирается самое раннее начало, при нём — самый
    # длинный участок.
    lengths = np.arange(VIEW_SHORT_CELLS[0], VIEW_SHORT_CELLS[1] + 1)
    total = np.concatenate(([0.0], np.cumsum(rates)))
    squares = np.concatenate(([0.0], np.cumsum(rates ** 2)))
    bad = np.concatenate(([0], np.cumsum(~valid)))
    ends = begins[:, None] + lengths[None, :]
    inside = ends + after_cells <= size
    ends_at = np.minimum(ends, size - after_cells)
    first = begins[:, None]
    mean = (total[ends_at] - total[first]) / lengths
    spread = np.sqrt(np.maximum((squares[ends_at] - squares[first]) / lengths - mean ** 2, 0.0))
    after = (total[ends_at + after_cells] - total[ends_at]) / after_cells
    # Часовые темпы участка: суммы по четыре ячейки с шагом в час от начала.
    hours = lengths // 4
    block = np.concatenate((total[4:] - total[:-4], np.zeros(4)))
    picks = np.minimum(begins[:, None] + 4 * np.arange(hours.max())[None, :], block.size - 1)
    blocks = block[picks]
    low = np.minimum.accumulate(blocks, axis=1)[:, hours - 1]
    high = np.maximum.accumulate(blocks, axis=1)[:, hours - 1]
    end_ages = grid.edges[ends_at]
    published = prepared.series.published_at.timestamp()
    clock = ((published + end_ages + MSK_OFFSET) // HOUR + offset).astype(np.int64) % 24
    daytime = np.isin(clock, np.fromiter(DAY_HOURS_AUDIENCE, dtype=np.int64))
    feed_limit = FEED_LIMIT.get(prepared.series.platform)
    at_limit = (np.zeros_like(daytime) if feed_limit is None
                else (feed_limit[0] <= end_ages) & (end_ages <= feed_limit[1]))
    background = np.where(begins >= 4, (total[begins] - total[np.maximum(begins - 4, 0)]) / 4, np.nan)
    background = np.where(np.isnan(background)[:, None], after, background[:, None])
    gaps_inside = bad[ends_at] - bad[first]
    covered = ((gaps_inside <= np.floor(VIEW_SHORT_MAX_GAP_SHARE * lengths)) & valid[begins][:, None]
               & (bad[ends_at + after_cells] == bad[ends_at]))
    ok = (inside & covered & (mean >= VIEW_SHORT_MIN_RATE)
          & (spread <= VIEW_SHORT_MAX_CV * mean) & (low * VIEW_SHORT_SPREAD >= high)
          # Участок кончается там, где обрыв: первая ячейка за ним уже медленная.
          # Иначе хвост пакета попадает в окно «после», а конец — раньше
          # настоящего, и граница ленты ВК не узнаётся.
          & (rates[ends_at] * VIEW_SHORT_STOP <= mean) & (after * VIEW_SHORT_STOP <= mean)
          & daytime & ~at_limit & (mean >= VIEW_SHORT_BACKGROUND * np.maximum(background, 1.0)))
    rows = np.flatnonzero(ok.any(axis=1))
    if not rows.size:
        return None
    row = int(rows[0])
    column = int(np.flatnonzero(ok[row])[-1])
    begin, end = int(begins[row]), int(ends[row, column])
    return _pack_sign(prepared, grid, bounded, begin, end, float(mean[row, column]), float(after[row, column]),
                      float(data.values[-1]))


def _spaced(ages: np.ndarray, flags: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """Ячейки, которые покрывают замеры не дальше VIEW_SHORT_MAX_SPACING друг от друга.

    Сброс счётчика и пропуск метрики в замере делают отрезок непригодным.
    """
    if ages.size < 2:
        return np.zeros(edges.size - 1, dtype=bool)
    spacing = np.diff(ages)
    broken = (flags[1:] & np.uint8(PointFlag.COUNTER_RESET | PointFlag.MISSING)) != 0
    bad = (spacing > VIEW_SHORT_MAX_SPACING) | broken
    last = ages.size - 2
    first = np.clip(np.searchsorted(ages, edges[:-1], side="right") - 1, 0, last)
    stop = np.clip(np.searchsorted(ages, edges[1:], side="left"), 1, last + 1)
    prefix = np.concatenate(([0], np.cumsum(bad)))
    inside = (edges[:-1] >= ages[0]) & (edges[1:] <= ages[-1])
    return inside & (prefix[stop] - prefix[first] == 0)


def _reactions_at(data, age: float) -> float | None:
    """Реакции на возрасте: замер или интерполяция между замерами не дальше VIEW_SHORT_MAX_SPACING."""
    if data is None or not data.ages.size or not data.ages[0] <= age <= data.ages[-1]:
        return None
    right = int(np.searchsorted(data.ages, age))
    if data.ages[right] == age:
        return float(data.values[right])
    if data.ages[right] - data.ages[right - 1] > VIEW_SHORT_MAX_SPACING or data.flags[right] & np.uint8(
            PointFlag.COUNTER_RESET | PointFlag.MISSING):
        return None
    return float(np.interp(age, data.ages[right - 1:right + 1], data.values[right - 1:right + 1]))


def _pack_sign(prepared, grid, bounded, begin, end, mean, after, v_last) -> Sign | None:
    start_age, end_age = float(grid.edges[begin]), float(grid.edges[end])
    duration = end_age - start_age
    mode = None
    views = float(grid.cumulative[end] - grid.cumulative[begin])
    if bounded is not None:
        pack = growth_bounds(bounded, start_age, end_age)
        tail = growth_bounds(bounded, end_age, end_age + VIEW_SHORT_AFTER)
        if pack is None or tail is None:
            return None
        views = pack[0]
        mean, after = views / duration * HOUR, tail[1] / VIEW_SHORT_AFTER * HOUR
        if mean < VIEW_SHORT_MIN_RATE or after * VIEW_SHORT_STOP > mean:
            return None
        mode = "bounded_views"
    reactions = prepared.metrics.get(Metric.REACTIONS)
    last_age = float(reactions.ages[-1]) if reactions is not None and reactions.ages.size else end_age
    r_start, r_end, r_last = (_reactions_at(reactions, age) for age in (start_age, end_age, last_age))
    # Признак — только при проверенном низком отклике в участке. Ровный приток с
    # обрывом при обычном отклике (рекомендации) или без реакций для сравнения
    # свидетельством не считается: на карточках 22.09–07.10 такие слабые
    # сигналы в четырёх случаях из девяти ложились на живые посты.
    if None in (r_start, r_end, r_last):
        return None
    pack_reactions = max(0.0, r_end - r_start)
    rest_reactions = max(0.0, r_last - pack_reactions)
    pack_per_k = 1000 * pack_reactions / max(views, 1.0)
    rest_per_k = 1000 * rest_reactions / max(1.0, v_last - views)
    if rest_reactions < VIEW_SHORT_MIN_REST_REACTIONS or pack_per_k > VIEW_SHORT_RESPONSE * rest_per_k:
        return None
    strength = (VIEW_SHORT_EXPLICIT if after * VIEW_SHORT_HARD_STOP <= mean or pack_per_k <= VIEW_SHORT_SILENT_PER_K
                else VIEW_SHORT_PRONOUNCED)
    alternatives = ("paid_promotion", "site_embed", "mailing_link")
    formula = (f"просмотры: +{number(views)} за {age_text(duration)} ровным темпом ≈ {number(mean)}/ч "
               f"(t ∈ [{age_text(start_age)}; {age_text(end_age)}]), затем {number(after)}/ч")
    formula += (f"; реакций на 1 000 просмотров в участке — {pack_per_k:.1f}, "
                f"у остального поста — {rest_per_k:.1f}")
    formula += ". Живой приток в первые часы затухает, а не идёт ровно и не обрывается"
    render = {"kind": "linear", "mode": "short_views", "stepDown": True, "packViews": round(views),
              "slope": round(mean, 3), "intercept": round(float(grid.cumulative[begin]), 1),
              "afterRate": round(after, 3),
              "packReactionsPerK": round(pack_per_k, 2), "restReactionsPerK": round(rest_per_k, 2)}
    if mode:
        render["measurementMode"] = mode
    return make_sign(PATTERN, FAMILY, prepared, Metric.VIEWS, strength, start_age, end_age, VIEW_SHORT_SCALE,
                     formula, render, alternatives)


def _segment_stats(segment: np.ndarray) -> tuple[float, float, float]:
    mean = float(segment.mean())
    cv = float(segment.std() / mean) if mean > 0 else np.inf
    third = max(1, segment.size // 3)
    drift = float(segment[-third:].mean() / max(segment[:third].mean(), 1e-9))
    return mean, cv, drift


def _is_flat_segment(rates: np.ndarray, begin: int, end: int, min_cells: int) -> bool:
    if end - begin < min_cells:
        return False
    _, cv, _ = _segment_stats(rates[begin:end])
    return cv <= MAX_CV


def _scan(prepared, context, metric, data, grid, bounded=None):
    width = grid.scale.total_seconds()
    starts = grid.edges[:-1]
    steps = expected_step(prepared, starts)
    # Ячейка мельче шага сбора — интерполяция между двумя замерами, её
    # «ровность» ничего не говорит о подаче.
    effective_negative = (
        grid.negative & ~minor_view_jitter(data, grid)
        if metric is Metric.VIEWS
        else grid.negative
    )
    observed = grid.usable & ~effective_negative & (steps <= width)
    valid = observed & (grid.rates > 0)
    rates = grid.rates * HOUR
    window = max(3, int(np.ceil(MIN_DURATION / width)))
    if rates.size < window:
        return []
    views = np.lib.stride_tricks.sliding_window_view(rates, window)
    ok = np.lib.stride_tricks.sliding_window_view(valid, window).all(axis=1)
    means = views.mean(axis=1)
    cv = np.divide(views.std(axis=1), means, out=np.full(means.size, np.inf), where=means > 0)
    flat = ok & (cv <= MAX_CV)
    signs = []
    index = 0
    while index < flat.size:
        if not flat[index]:
            index += 1
            continue
        first, level = index, means[index]
        while index + 1 < flat.size and flat[index + 1] and abs(means[index + 1] / level - 1) <= 0.3:
            index += 1
        raw_end = index + window
        begin, end = _refine(rates, valid, first, raw_end)
        if not _is_flat_segment(rates, begin, end, window):
            begin, end = first, raw_end
        sign = _judge(prepared, context, metric, data, grid, rates, observed, begin, end, bounded)
        if sign is not None:
            signs.append(sign)
        index += 1
    return signs


def _refine(rates: np.ndarray, valid: np.ndarray, begin: int, end: int) -> tuple[int, int]:
    margin = end - begin
    low, high = max(0, begin - margin), min(rates.size, end + margin)
    segment = np.sqrt(np.maximum(rates[low:high], 0))
    if segment.size < 4 or not valid[low:high].all():
        return begin, end
    noise = np.median(np.abs(np.diff(segment))) / 0.6745 / np.sqrt(2)
    penalty = 3 * np.log(segment.size) * max(noise, 0.5) ** 2
    bounds = pelt(segment, penalty)
    best = max(zip(bounds, bounds[1:]),
               key=lambda item: min(item[1] + low, end) - max(item[0] + low, begin))
    left, right = best[0] + low, best[1] + low
    return (left, right) if right - left >= 2 else (begin, end)


def _daytime_background(prepared, grid, rates, valid, begin, offset: int | None = 0) -> np.ndarray:
    """Скорости дневных пригодных ячеек до участка: не больше шести часов, не дальше 18."""
    return np.asarray([float(rates[cell]) for cell in _daytime_cells(prepared, grid, valid, begin, offset)])


def _daytime_cells(prepared, grid, valid, begin, offset: int | None = 0) -> list[int]:
    """Номера ячеек фона: дневные пригодные до участка, не больше шести часов, не дальше 18."""
    if offset is None:
        return []
    width = grid.scale.total_seconds()
    wanted = max(1, int(BACKGROUND_WINDOW / width))
    earliest = max(0, begin - max(1, int(BACKGROUND_LOOKBACK / width)))
    published = prepared.series.published_at.timestamp()
    picked: list[int] = []
    for cell in range(begin - 1, earliest - 1, -1):
        clock = (int((published + grid.edges[cell] + MSK_OFFSET) // HOUR) + offset) % 24
        if valid[cell] and clock not in NIGHT_HOURS_AUDIENCE:
            picked.append(cell)
            if len(picked) >= wanted:
                break
    return picked


def _after(prepared, grid, rates, valid, end, offset: int | None = 0) -> np.ndarray:
    """Скорости первых пригодных дневных ячеек сразу за участком (не дальше AFTER_WINDOW)."""
    if offset is None:
        return np.zeros(0)
    width = grid.scale.total_seconds()
    published = prepared.series.published_at.timestamp()
    stop = min(rates.size, end + max(AFTER_CELLS, int(AFTER_WINDOW / width)))
    cells = []
    for cell in range(end, stop):
        clock = (int((published + grid.edges[cell] + MSK_OFFSET) // HOUR) + offset) % 24
        if not valid[cell]:
            continue
        if clock not in DAY_HOURS_AUDIENCE:
            return np.zeros(0)
        cells.append(float(rates[cell]))
    return np.asarray(cells[:AFTER_CELLS])


def _stop(prepared, grid, rates, valid, edge_rates, edge_valid, end, mean, at_feed_limit,
          offset: int | None = 0):
    """Обрыв за участком: по пригодным ячейкам, как раньше, или — для крупной
    подачи — по верхней границе тихих промежутков."""
    def dropped(after: np.ndarray) -> bool:
        return after.size >= AFTER_CELLS and not at_feed_limit and mean >= STEP_DOWN * max(float(after.mean()), 1.0)
    after = _after(prepared, grid, rates, valid, end, offset)
    if dropped(after) or mean < QUIET_MIN_RATE or edge_rates is rates:
        return after, dropped(after)
    quiet_after = _after(prepared, grid, edge_rates, edge_valid, end, offset)
    return (quiet_after, True) if dropped(quiet_after) else (after, False)


def _stop_with_bypass(
    prepared,
    grid,
    rates,
    valid,
    edge_rates,
    edge_valid,
    end: int,
    mean: float,
    at_feed_limit: bool,
    offset: int | None,
    *,
    decoupled: bool,
    bg_med: float | None,
) -> tuple[np.ndarray, bool]:
    """Обрыв за участком с обходом FEED_LIMIT при явном расцеплённом перепаде 10×/10×."""
    after, stepped_down = _stop(prepared, grid, rates, valid, edge_rates, edge_valid, end, mean, at_feed_limit, offset)
    if (
        not stepped_down
        and at_feed_limit
        and decoupled
        and bg_med is not None
        and mean >= FEED_LIMIT_BYPASS_STEP_UP * bg_med
    ):
        bypass_after, bypass_down = _stop(
            prepared, grid, rates, valid, edge_rates, edge_valid, end, mean, False, offset,
        )
        if (
            bypass_down
            and bypass_after.size >= AFTER_CELLS
            and mean >= FEED_LIMIT_BYPASS_STEP_DOWN * max(float(bypass_after.mean()), 1.0)
        ):
            return bypass_after, True
    return after, stepped_down


def _with_quiet(grid, rates: np.ndarray, valid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Темпы ячеек для фона и хвоста: пригодные — как есть, тихие — верхней границей."""
    if grid.quiet_upper is None:
        return rates, valid
    upper = grid.quiet_upper * HOUR
    quiet = ~grid.usable & np.isfinite(upper)
    if not quiet.any():
        return rates, valid
    return np.where(quiet, upper, rates), valid | quiet


def _widen(
    rates: np.ndarray,
    valid: np.ndarray,
    begin: int,
    end: int,
    mean: float,
    *,
    min_cell: int = 0,
) -> tuple[int, int]:
    """Расширить участок на соседние пригодные ячейки с темпом в пределах ×WIDEN_TOLERANCE.

    Пауза или пробел сбора не длиннее WIDEN_PAUSE ячеек входит в эпизод, если
    за ними темп возвращается в полосу.
    """
    low, high = mean / WIDEN_TOLERANCE, mean * WIDEN_TOLERANCE
    left = _stretch(rates, valid, begin - 1, -1, low, high, min_cell=min_cell)
    right = _stretch(rates, valid, end, 1, low, high, min_cell=min_cell)
    return (begin if left is None else left), (end if right is None else right + 1)


def _stretch(
    rates: np.ndarray,
    valid: np.ndarray,
    cell: int,
    step: int,
    low: float,
    high: float,
    *,
    min_cell: int = 0,
) -> int | None:
    """Дальняя ячейка в полосе, достижимая из `cell` с паузами не длиннее WIDEN_PAUSE."""
    reached, pause = None, 0
    while min_cell <= cell < rates.size:
        if valid[cell] and low <= rates[cell] <= high:
            reached, pause = cell, 0
        else:
            pause += 1
            if pause > WIDEN_PAUSE:
                break
        cell += step
    return reached


def _background_upper(bounded, cells: Sequence[float], width: float) -> float | None:
    """Наименьший худший темп фона в час по сплошным отрезкам из BACKGROUND_RUN дневных ячеек.

    Отрезок короче, если дневных ячеек подряд меньше (ночь их разрывает).
    None — по краям отрезков нет замеров.
    """
    starts = sorted(cells)
    if not starts:
        return None
    runs, current = [], [starts[0]]
    for start in starts[1:]:
        if start - current[-1] <= width + 1.0:
            current.append(start)
        else:
            runs.append(current)
            current = [start]
    runs.append(current)
    size = min(BACKGROUND_RUN, max(len(run) for run in runs))
    best = None
    for run in runs:
        for first in range(len(run) - size + 1):
            bounds = growth_bounds(bounded, run[first], run[first + size - 1] + width)
            if bounds is not None:
                rate = bounds[1] / (size * width) * HOUR
                best = rate if best is None else min(best, rate)
    return best


def _bounded_check(bounded, start_age, end_age, duration, width, stepped_up, stepped_down,
                   background_cells=()):
    """Ступенька и обрыв по худшему случаю внутри коридоров «1,2K».

    Прирост участка — наименьший возможный, фон и хвост — наибольшие. Фон —
    те же дневные ячейки перед участком, что и у точных счётчиков, по
    сплошным отрезкам (`_background_upper`). Среднее за шесть часов до участка
    захватывало крутой старт поста, а худший случай каждого часа отдельно
    раздувал фон округлением: на настоящем ряде МИСИС (01.10) — 415/ч против
    328/ч по отрезку, и подача с 6-го часа теряла признак. None — при любых
    значениях в коридорах ни ступеньки, ни обрыва нет.
    """
    growth = growth_bounds(bounded, start_age, end_age)
    if growth is None:
        return None
    delta = growth[0]
    mean = delta / duration * HOUR
    if stepped_down:
        tail = growth_bounds(bounded, end_age, end_age + AFTER_CELLS * width)
        stepped_down = tail is not None and mean >= STEP_DOWN * max(tail[1] / (AFTER_CELLS * width) * HOUR, 1.0)
    if stepped_up:
        upper = _background_upper(bounded, background_cells, width)
        stepped_up = upper is not None and mean >= STEP_UP * max(upper, 1.0)
    if not stepped_up and not stepped_down:
        return None
    return delta, stepped_up, stepped_down


def _through_quiet(prepared, offset, grid, rates, valid, begin, end, mean) -> bool:
    """Участок прошёл через тихое окно аудитории и не просел в нём; пояс неизвестен — не доказано."""
    if offset is None:
        return False
    published = prepared.series.published_at.timestamp()
    quiet = [float(rates[cell]) for cell in range(begin, end) for hour in range(int(grid.scale.total_seconds() // HOUR))
             if valid[cell] and (int((published + grid.edges[cell] + hour * HOUR + MSK_OFFSET) // HOUR) + offset) % 24
             in QUIET_AUDIENCE_HOURS]
    return len(quiet) >= QUIET_MIN_HOURS and sum(quiet) / len(quiet) >= QUIET_KEEP * mean


def _with_burst(
    prepared,
    strength: float,
    start_age: float,
    end_age: float,
    *,
    through_quiet: bool = False,
    decoupled: bool = False,
) -> float:
    """Сила участка с учётом всплеска просмотров внутри него."""
    response = burst_response(prepared)
    if response is None or response.end_age <= start_age or end_age <= response.start_age:
        return strength
    if response.outcome == "coupled":
        return strength if (through_quiet or decoupled) else min(strength, COUPLED_STRENGTH)
    return max(strength, DECOUPLED_STRENGTH) if response.outcome == "decoupled" else strength


def _strictly_decoupled(rate: float, has_out: bool, out_rate: float) -> bool:
    return rate <= (DECOUPLED * out_rate if has_out else 0.002)


def _contiguous_runs(mask: np.ndarray, min_length: int) -> list[tuple[int, int]]:
    padded = np.concatenate(([False], mask, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1]).reshape(-1, 2)
    return [(int(b), int(e)) for b, e in edges if int(e) - int(b) >= min_length]


def _burst_excluded_decoupled(
    reactions,
    grid,
    begin: int,
    end: int,
    bounded,
    v_in: float,
    has_out: bool,
    out_rate: float,
    *,
    br_non_decoupled: bool,
) -> bool:
    """Оценка расцепления после исключения 1..max(2, n//3) часов локального пакета реакций."""
    n = end - begin
    if grid is None or grid.scale != timedelta(hours=1) or n < 6:
        return False
    cell_edges = grid.edges[begin : end + 1]
    dr = np.maximum(0.0, np.diff(np.interp(cell_edges, reactions.ages, reactions.values)))
    dv = np.maximum(0.0, np.diff(grid.cumulative[begin : end + 1]))
    ref_rate = out_rate if has_out else 0.01
    erv_floor = max(BURST_HOUR_MIN_ERV, BURST_HOUR_ERV_MULTIPLE * ref_rate)
    burst = (dr >= BURST_HOUR_MIN_REACTIONS) & (dr / np.maximum(dv, 1.0) >= erv_floor)
    count = int(burst.sum())
    if not 1 <= count <= max(2, n // 3) or n - count < 4:
        return False
    if bounded is not None:
        runs = _contiguous_runs(~burst, 4)
        if not runs:
            return False
        max_len = max(e - b for b, e in runs)
        best: tuple[int, int, float] | None = None
        for run_b, run_e in runs:
            if run_e - run_b != max_len:
                continue
            run_growth = growth_bounds(bounded, float(grid.edges[begin + run_b]), float(grid.edges[begin + run_e]))
            if run_growth is not None and (best is None or run_growth[0] > best[2]):
                best = (run_b, run_e, run_growth[0])
        if best is None or best[2] < 100:
            return False
        run_b, run_e, v_rem = best
        r_rem = float(dr[run_b:run_e].sum())
    else:
        v_rem = float(dv[~burst].sum())
        if v_rem < 100 or v_rem < 0.5 * v_in:
            return False
        r_rem = float(dr[~burst].sum())
    rem_rate = r_rem / v_rem
    if _strictly_decoupled(rem_rate, has_out, out_rate):
        return True
    r_burst = float(dr[burst].sum())
    return (
        not br_non_decoupled
        and r_burst >= BURST_RELAXED_MIN_REACTIONS
        and v_rem >= BURST_RELAXED_MIN_VIEWS
        and rem_rate <= BURST_RELAXED_MAX_ERV
        and (not has_out or rem_rate <= BURST_RELAXED_OUT_MULTIPLE * out_rate)
    )


def _view_feed_decoupled(
    prepared: PreparedSeries,
    start_age: float,
    end_age: float,
    bounded=None,
    *,
    grid=None,
    begin: int | None = None,
    end: int | None = None,
) -> bool:
    if views_ratio_unreliable(prepared.series):
        return False
    br_non_decoupled = False
    if prepared.series.platform in AUDIENCE_CLOCK_PLATFORMS:
        response = burst_response(prepared)
        if response is not None and response.start_age < end_age and start_age < response.end_age:
            if response.outcome == "decoupled":
                return True
            br_non_decoupled = True
    reactions = prepared.metrics.get(Metric.REACTIONS)
    views = bounded.data if bounded is not None else prepared.metrics.get(Metric.VIEWS)
    if reactions is None or views is None or reactions.ages.size < 2 or not views.ages.size:
        return False
    if start_age < float(reactions.ages[0]) or end_age > float(reactions.ages[-1]):
        return False
    overlap = (reactions.ages[:-1] < end_age) & (reactions.ages[1:] > start_age)
    untrusted = np.uint8(PointFlag.COUNTER_RESET | PointFlag.MISSING | PointFlag.AFTER_GAP)
    if bool((overlap & ((reactions.flags[1:] & untrusted) != 0)).any()):
        return False
    if any(gap.start_age < end_age and gap.end_age > start_age for gap in reactions.gaps):
        return False
    r_in = max(0.0, float(np.interp(end_age, reactions.ages, reactions.values)
                          - np.interp(start_age, reactions.ages, reactions.values)))
    if bounded is not None:
        growth = growth_bounds(bounded, start_age, end_age)
        if growth is None or growth[0] <= 0:
            return False
        v_in = growth[0]
        v_out_low = max(0.0, float(bounded.low[-1]) - growth[1])
        v_out_high = max(0.0, float(bounded.high[-1]) - v_in)
    else:
        v_in = max(0.0, float(np.interp(end_age, views.ages, views.values)
                              - np.interp(start_age, views.ages, views.values)))
        if v_in <= 0:
            return False
        v_out_low = v_out_high = max(0.0, float(views.values[-1]) - v_in)
    r_out = max(0.0, float(reactions.values[-1]) - r_in)
    has_out = v_out_low >= 100 and r_out >= 5
    out_rate = (r_out + 0.5) / (v_out_high + 1.0) if has_out else 0.0
    if not br_non_decoupled and (r_in <= 0 or _strictly_decoupled(r_in / v_in, has_out, out_rate)):
        return True
    if begin is None or end is None:
        return False
    return _burst_excluded_decoupled(
        reactions, grid, begin, end, bounded, v_in, has_out, out_rate,
        br_non_decoupled=br_non_decoupled,
    )


def _judge(prepared, context, metric, data, grid, rates, valid, begin, end, bounded=None):
    width = grid.scale.total_seconds()
    start_age, end_age = float(grid.edges[begin]), float(grid.edges[end])
    duration = end_age - start_age
    if duration < MIN_DURATION or start_age < MIN_ONSET_AGE or not valid[begin:end].all():
        return None
    mean, cv, drift = _segment_stats(rates[begin:end])
    if cv > MAX_CV or not 1 / MAX_DRIFT <= drift <= MAX_DRIFT:
        return None
    # Фон и хвост — и по тихим промежуткам (Grid.quiet_upper): счётчик за них
    # почти не вырос, сборщик реже заходил, и ячейки там не «пригодны». Темп
    # берётся верхней границей — худший для ступеньки и обрыва случай. НИЯУ
    # МИФИ ВК №35481, 18.09: +2 просмотра за 6 ч, затем ~1 300/ч шесть часов
    # и +1 за следующие 6,5 ч — без тихих ячеек фона не было вовсе.
    edge_rates, edge_valid = _with_quiet(grid, rates, valid)
    offset = context.audience_offset
    background_cells = _daytime_cells(prepared, grid, valid, begin, offset)
    background = np.asarray([float(rates[cell]) for cell in background_cells])
    bg_med = max(float(np.median(background)), 1.0) if background.size else None
    stepped_up = bg_med is not None and bg_med * STEP_UP <= mean
    if not stepped_up and edge_rates is not rates and mean >= QUIET_MIN_RATE:
        # У малого поста и обычные часы по 2–5 просмотров «тихие»: вечерний
        # или утренний подъём до 30–70 в час от такого фона — суточный ритм
        # (БРУ, ИВГПУ, ВГЛТУ). От тихого фона ступенька берётся только крупная.
        quiet_cells = _daytime_cells(prepared, grid, edge_valid, begin, offset)
        quiet_background = np.asarray([float(edge_rates[cell]) for cell in quiet_cells])
        if quiet_background.size:
            quiet_bg_med = max(float(np.median(quiet_background)), 1.0)
            if quiet_bg_med * QUIET_STEP_UP <= mean:
                stepped_up = True
                background_cells, background, bg_med = quiet_cells, quiet_background, quiet_bg_med
    core = (begin, end)
    through_quiet = _through_quiet(prepared, offset, grid, rates, valid, begin, end, mean)
    decoupled = (
        metric is Metric.VIEWS
        and _view_feed_decoupled(prepared, start_age, end_age, bounded, grid=grid, begin=begin, end=end)
    )
    # Обрыв подачи: сразу за ровным участком скорость падает в пять раз и
    # больше. Органика затухает плавно; ровные 62 просмотра в час всю ночь и
    # затем +9 за два часа (Губкинский в MAX, 23–25.09) — нет. Начало такой
    # подачи ступенькой не выделяется: первые часы поста и так быстрые.
    feed_limit = FEED_LIMIT.get(prepared.series.platform)
    at_feed_limit = feed_limit is not None and feed_limit[0] <= end_age <= feed_limit[1]
    after, stepped_down = _stop_with_bypass(
        prepared, grid, rates, valid, edge_rates, edge_valid, end, mean,
        at_feed_limit, offset, decoupled=decoupled, bg_med=bg_med,
    )
    quiet_confirmed = (
        metric is Metric.VIEWS
        and grid.scale == timedelta(hours=1)
        and through_quiet
        and decoupled
        and mean >= QUIET_FEED_MIN_RATE
        and (
            bg_med is None
            or mean >= QUIET_FEED_MIN_UP * bg_med
            or (
                not at_feed_limit
                and after.size >= AFTER_CELLS
                and mean >= QUIET_FEED_MIN_DOWN * max(float(after.mean()), 1.0)
            )
        )
    )
    if not stepped_up and not stepped_down and not quiet_confirmed:
        return None
    start_value = float(grid.cumulative[begin])
    delta = float(grid.cumulative[end] - start_value)
    mode = None
    if bounded is not None:
        mode = "bounded_views"
        verdict = (
            _bounded_check(
                bounded, start_age, end_age, duration, width, stepped_up, stepped_down,
                [float(grid.edges[cell]) for cell in background_cells],
            )
            if (stepped_up or stepped_down)
            else None
        )
        if verdict is not None:
            delta, stepped_up, stepped_down = verdict
        elif quiet_confirmed:
            growth = growth_bounds(bounded, start_age, end_age)
            if growth is None or growth[0] / duration * HOUR < QUIET_FEED_MIN_RATE:
                return None
            delta = growth[0]
            stepped_up = stepped_down = False
        else:
            return None
    if delta < max(MIN_DELTA[metric], MIN_SHARE * start_value):
        return None
    # Участок доказан; показывается он на весь эпизод той же подачи.
    min_cell = int(np.searchsorted(grid.edges[:-1], MIN_ONSET_AGE, side="left"))
    begin, end = _widen(rates, valid, begin, end, mean, min_cell=min_cell)
    if (begin, end) != core:
        w_start_age, w_end_age = float(grid.edges[begin]), float(grid.edges[end])
        decoupled_w = (
            metric is Metric.VIEWS
            and _view_feed_decoupled(prepared, w_start_age, w_end_age, bounded, grid=grid, begin=begin, end=end)
        )
        through_quiet_w = _through_quiet(prepared, offset, grid, rates, valid, begin, end, mean)
        if quiet_confirmed and (not decoupled_w or not through_quiet_w):
            begin, end = core
        else:
            start_age, end_age = w_start_age, w_end_age
            decoupled = decoupled_w
            through_quiet = through_quiet_w
            duration = end_age - start_age
            start_value = float(grid.cumulative[begin])
            delta = float(grid.cumulative[end] - start_value)
            if bounded is not None:
                widened = growth_bounds(bounded, start_age, end_age)
                delta = widened[0] if widened is not None else delta
            if not stepped_down:
                at_feed_limit = feed_limit is not None and feed_limit[0] <= end_age <= feed_limit[1]
                after, stepped_down = _stop_with_bypass(
                    prepared, grid, rates, valid, edge_rates, edge_valid, end, mean,
                    at_feed_limit, offset, decoupled=decoupled, bg_med=bg_med,
                )
    audience_feed = metric is Metric.VIEWS and prepared.series.platform in AUDIENCE_CLOCK_PLATFORMS
    required_step = DAYTIME_DECOUPLED_STEP if decoupled else DAYTIME_STEP
    if (
        audience_feed
        and not stepped_down
        and not (bg_med is not None and mean >= required_step * bg_med)
        and not through_quiet
    ):
        return None
    hours = (grid.edges[begin:end + 1] - start_age) / HOUR
    slope, intercept = np.polyfit(hours, grid.cumulative[begin:end + 1], 1)
    fitted = slope * hours + intercept
    residual = float(np.sum((grid.cumulative[begin:end + 1] - fitted) ** 2))
    total = float(np.sum((grid.cumulative[begin:end + 1] - grid.cumulative[begin:end + 1].mean()) ** 2))
    r_squared = 1 - residual / total if total > 0 else 1.0
    strength = 0.4 + 0.3 * (1 - cv / MAX_CV) + 0.3 * min(1.0, duration / (12 * HOUR))
    if audience_feed:
        strength = _with_burst(
            prepared, strength, start_age, end_age,
            through_quiet=through_quiet, decoupled=decoupled,
        )
    confirmed = (
        grid.scale == timedelta(hours=1)
        and (stepped_down or through_quiet)
        and (metric is Metric.REACTIONS or decoupled)
    )
    if confirmed:
        strength = max(strength, CONFIRMED_HOURLY_STRENGTH)
    if stepped_down:
        suffix = f"; затем обрыв до {number(float(after.mean()))}/ч"
    elif quiet_confirmed and not stepped_up:
        suffix = "; ровный темп через тихое ночное окно аудитории без сопоставимого отклика"
    else:
        suffix = ""
    formula = (
        f"Δ{NAMES[metric]} ≈ {number(slope)}·t (t в часах), R² = {r_squared:.3f}, "
        f"t ∈ [{age_text(start_age)}; {age_text(end_age)}], масштаб {scale_text(grid.scale)}"
        f"{suffix}"
    )
    render = {
        "kind": "linear",
        "slope": round(float(slope), 3),
        "intercept": round(float(intercept), 1),
        "r2": round(r_squared, 4),
        "cv": round(cv, 3),
        "background": round(float(np.median(background)), 3) if background.size else None,
        "afterRate": round(float(after.mean()), 3) if after.size else None,
        "stepDown": bool(stepped_down),
        "throughQuiet": bool(through_quiet),
        "decoupled": bool(decoupled),
        **({"measurementMode": mode} if mode else {}),
    }
    if confirmed:
        render["plateauEvidence"] = CONFIRMED_HOURLY_MODE
    return make_sign(
        PATTERN, FAMILY, prepared, metric, strength, start_age, end_age, grid.scale,
        formula, render,
        ("recommendation_feed", "paid_promotion", "smoothed_large_audience") if audience_feed
        else ("recommendation_feed", "smoothed_large_audience"),
    )
