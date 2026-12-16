"""Прогноз места вуза в официальном М-Рейтинге по соцсетям.

Модуль считает без базы: на входе метрики площадок наших вузов за месяц и
баллы последнего опубликованного месяца, на выходе — баллы и места.
Версия 1 подобрана 15.10.2026 на сентябре (спек
docs/superpowers/specs/2026-10-16-rating-forecast-design.md): балл площадки —
среднее трёх лог-шкал, соцсети — взвешенная сумма баллов площадок. Версия 2
подобрана 18.11.2026 на сентябре и октябре (research/m-rating-forecast/README.md):
те же три показателя на степенной шкале, Rutube — по дате загрузки видео. Места
считаются по сумме баллов, а не по местам на площадках: поэтому ровно сильный
вуз бывает в топ-10 соцсетей, не входя в топ-10 ни одной площадки (СКФУ в
сентябре — 8-й при 27/38/13).
"""
from __future__ import annotations

import calendar
import math
import statistics
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

FORMULA_KEY = "m-rating-social-forecast"
PLATFORMS = ("max", "vk", "rutube")
CATEGORIES = ("social", "max", "vk", "rutube")

# Совпадает с definition строки rating.formula_definition версии 1 (миграция
# 0084); тест сверяет их. Правка порогов — новая версия, а не правка этой.
FORMULA_V1: dict[str, Any] = {
    "formulaKey": FORMULA_KEY,
    "version": 1,
    "timezone": "Europe/Moscow",
    "weights": {"max": 0.4, "vk": 0.3, "rutube": 0.3},
    "posts": {"low": 20, "high": 100},
    "viewsPerStudent": {"vk": {"low": 0.1, "high": 3}, "max": {"low": 0.03, "high": 0.5}},
    "erv": {"vk": {"low": 0.005, "high": 0.04}, "max": {"low": 0.005, "high": 0.10}},
    "rutube": {"minVideos": 5, "logCoefficient": 12, "officialBlend": 0.5},
    "matureAfterDays": 3,
    "earlyBeforeDay": 7,
    "defaultErrors": {"social": 7, "max": 10, "vk": 9, "rutube": 8},
}

# Версия 2 (миграция 0093): подбалл 100·(x^0.7 − низ^0.7)/(верх^0.7 − низ^0.7). На
# отложенном месяце (сентябрь → октябрь) ошибка балла VK 3.60 → 2.67, MAX 3.46 → 2.57.
# Rutube: видео по дате загрузки (так считает источник), над порогом — подбаллы
# видео и просмотров на студента плюс средний вклад «глубины просмотров», которую мы
# не собираем. Правила «источник не учитывает канал» нет: в октябре 2026 нули
# Орловского ГАУ и БГТУ им. Шухова в MAX закончились, а правило дало бы 0.
FORMULA_V2: dict[str, Any] = {
    "formulaKey": FORMULA_KEY,
    "version": 2,
    "timezone": "Europe/Moscow",
    "weights": {"max": 0.4, "vk": 0.3, "rutube": 0.3},
    "scale": {"kind": "power", "exponent": 0.7},
    "posts": {"low": 15, "high": 90},
    "viewsPerStudent": {"vk": {"low": 0, "high": 1.7}, "max": {"low": 0, "high": 0.33}},
    "erv": {"vk": {"low": 0, "high": 0.035}, "max": {"low": 0, "high": 0.08}},
    "rutube": {"minVideos": 5, "countBy": "uploaded", "videos": {"low": 20, "high": 150},
               "viewsPerStudent": {"low": 0.01, "high": 5}, "depthConstant": 25, "officialBlend": 0.5},
    "sourceZeroRule": False,
    "matureAfterDays": 3,
    "earlyBeforeDay": 7,
    "defaultErrors": {"social": 5, "max": 5, "vk": 5, "rutube": 8},
}

# Версия 3 (миграция 0101, подбор 16.12.2026 на сентябре–ноябре):
# - базовые степенные шкалы VK/MAX (0.7) и пороги V2 сохранены (на разностях
#   месяц-к-месяцу r=0.936 в MAX и 0.884 в VK, веса подбаллов ровно по 1/3);
# - каузальная калибровка эффективного контингента S_eff = k_i · S_ours на вуз
#   по прошлым покрытым месяцам (совместно VK+MAX, сжатие 0.85, ±0.8 в лог-шкале);
# - Rutube: перенос остатка глубины просмотров (0.7 · (факт − own) прошлых
#   покрытых месяцев) вместо смеси 0.5/0.5 (смесь остаётся фоллбеком без истории);
# - узкое правило нулей источника: только MAX при серии ≥ 3 нулевых месяцев подряд
#   (эмпирически 93 % остаются 0 по всем 233 вузам в 2026).
FORMULA_V3: dict[str, Any] = {
    "formulaKey": FORMULA_KEY,
    "version": 3,
    "timezone": "Europe/Moscow",
    "weights": {"max": 0.4, "vk": 0.3, "rutube": 0.3},
    "scale": {"kind": "power", "exponent": 0.7},
    "posts": {"low": 15, "high": 90},
    "viewsPerStudent": {"vk": {"low": 0, "high": 1.7}, "max": {"low": 0, "high": 0.33}},
    "erv": {"vk": {"low": 0, "high": 0.035}, "max": {"low": 0, "high": 0.08}},
    "rutube": {
        "minVideos": 5, "countBy": "uploaded",
        "videos": {"low": 20, "high": 150},
        "viewsPerStudent": {"low": 0.01, "high": 5},
        "depthConstant": 25, "officialBlend": 0.5,
        "residualCarry": 0.7, "residualCap": 30,
    },
    "studentCalibration": {
        "platforms": ["vk", "max"],
        "minPosts": 5,
        "lookbackMonths": 2,
        "shrinkage": 0.85,
        "l2Prior": 0.15,
        "maxLogShift": 0.8,
    },
    "sourceZeroRule": {"platforms": ["max"], "minConsecutiveMonths": 3},
    "matureAfterDays": 3,
    "earlyBeforeDay": 7,
    "defaultErrors": {"social": 2, "max": 2, "vk": 2, "rutube": 5},
}

# Версия, которой ночное задание пишет новые снимки.
FORMULA_CURRENT = FORMULA_V3


@dataclass(frozen=True)
class PlatformMonth:
    """Площадка вуза за месяц: сумма по всем его аккаунтам на ней."""
    posts: int
    viewed_posts: int
    views: int
    interactions: int
    covered: bool
    # Rutube: видео, загруженные в месяце (дата публикации, если загрузка неизвестна).
    uploaded_posts: int | None = None


@dataclass(frozen=True)
class InstitutionMonth:
    institution_id: str
    code: str
    name: str
    students: int | None
    platforms: Mapping[str, PlatformMonth]


@dataclass(frozen=True)
class BaseMonth:
    """Последний опубликованный месяц: баллы всех вузов официального рейтинга.

    prior — баллы месяца перед ним (для совместимости с V1);
    history — более ранние опубликованные месяцы от новых к старым (t−2, t−3, ...),
    чтобы проверять серии нулей источника любой длины (в V3: MAX ≥ 3 месяца).
    """
    period: str
    scores: Mapping[str, Mapping[str, float | None]]
    names: Mapping[str, str]
    prior: Mapping[str, Mapping[str, float | None]] = field(default_factory=dict)
    history: Sequence[Mapping[str, Mapping[str, float | None]]] = ()


@dataclass(frozen=True)
class HistoricalMonth:
    """Прошлый опубликованный месяц: наши метрики и официальные баллы (для V3)."""
    period: str
    institutions: Mapping[str, InstitutionMonth]
    official: Mapping[str, Mapping[str, float | None]]


@dataclass(frozen=True)
class PlatformScore:
    score: float
    source: str
    subscores: dict[str, float]
    metrics: dict[str, Any]


def subscore(value: float | None, low: float, high: float) -> float:
    if value is None or value <= 0:
        return 0.0
    return min(100.0, max(0.0, 100.0 * math.log(value / low) / math.log(high / low)))


def power_subscore(value: float | None, low: float, high: float, exponent: float) -> float:
    if value is None or value <= 0:
        return 0.0
    return min(100.0, max(0.0, 100.0 * (value ** exponent - low ** exponent) / (high ** exponent - low ** exponent)))


def _scaled(formula: Mapping[str, Any]):
    scale = formula.get("scale")
    if scale and scale.get("kind") == "power":
        exponent = scale["exponent"]
        return lambda value, rule: power_subscore(value, rule["low"], rule["high"], exponent)
    return lambda value, rule: subscore(value, rule["low"], rule["high"])


def _rutube_v2(month: PlatformMonth, per_student: float | None, official: float | None, scale: float,
               metrics: dict[str, Any], rule: Mapping[str, Any],
               residual: float | None = None) -> PlatformScore:
    videos = (month.uploaded_posts if month.uploaded_posts is not None else month.posts) * scale
    metrics = {**metrics, "posts": month.uploaded_posts if month.uploaded_posts is not None else month.posts,
               "publishedPosts": month.posts, "postsExtrapolated": round(videos, 1)}
    if videos < rule["minVideos"]:
        return PlatformScore(0.0, "formula", {"videos": 0.0, "views": 0.0, "own": 0.0}, metrics)
    subscores = {"videos": subscore(videos, rule["videos"]["low"], rule["videos"]["high"]),
                 "views": subscore(per_student, rule["viewsPerStudent"]["low"], rule["viewsPerStudent"]["high"])}
    own = min(100.0, (subscores["videos"] + subscores["views"]) / 3 + rule["depthConstant"])
    if residual is not None and "residualCarry" in rule:
        score = min(100.0, max(0.0, own + rule["residualCarry"] * residual))
        return PlatformScore(score, "formula", {**subscores, "own": own, "residual": round(residual, 2)}, metrics)
    blend = rule["officialBlend"]
    score = blend * official + (1 - blend) * own if official is not None and official > 0 else own
    return PlatformScore(score, "formula", {**subscores, "own": own}, metrics)


def platform_score(platform: str, month: PlatformMonth | None, students: int | None,
                   official: float | None, *, scale: float = 1.0,
                   formula: Mapping[str, Any] = FORMULA_V1,
                   student_scale: float = 1.0,
                   rutube_residual: float | None = None) -> PlatformScore:
    if month is None:
        return PlatformScore(0.0, "no_account", {}, {})
    if not month.covered:
        # Истории за месяц у нас нет целиком — берём официальный балл
        # базового месяца, а не ноль (Нижневартовский ГУ, август 2026).
        return PlatformScore(float(official or 0.0), "fallback", {}, {"posts": month.posts})
    posts = month.posts * scale
    average = month.views / month.viewed_posts if month.viewed_posts else None
    erv = month.interactions / month.views if month.views else None
    metrics: dict[str, Any] = {"posts": month.posts, "postsExtrapolated": round(posts, 1),
                               "avgViews": round(average, 1) if average is not None else None,
                               "students": students, "erv": round(erv, 5) if erv is not None else None}
    if student_scale != 1.0:
        metrics["studentScale"] = round(student_scale, 3)
    effective_students = students * student_scale if students else None
    if platform == "rutube" and formula["rutube"].get("countBy") == "uploaded":
        per_student = average / effective_students if average is not None and effective_students else None
        return _rutube_v2(month, per_student, official, scale, metrics, formula["rutube"],
                          residual=rutube_residual)
    if platform == "rutube":
        rule = formula["rutube"]
        if posts < rule["minVideos"]:
            return PlatformScore(0.0, "formula", {"videos": 0.0}, metrics)
        own = min(100.0, rule["logCoefficient"] * math.log(posts))
        blend = rule["officialBlend"]
        score = blend * own + (1 - blend) * official if official is not None and official > 0 else own
        return PlatformScore(score, "formula", {"videos": own}, metrics)
    views_rule, erv_rule = formula["viewsPerStudent"][platform], formula["erv"][platform]
    per_student = average / effective_students if average is not None and effective_students else None
    sub = _scaled(formula)
    subscores = {"posts": sub(posts, formula["posts"]),
                 "views": sub(per_student, views_rule),
                 "erv": sub(erv, erv_rule)}
    return PlatformScore(sum(subscores.values()) / 3, "formula", subscores, metrics)


def calibrate_student_scales(history: Sequence[HistoricalMonth],
                             formula: Mapping[str, Any] = FORMULA_V3) -> dict[str, float]:
    """Каузальная оценка множителя контингента k_i = S_eff / S_ours по прошлым месяцам.

    Единый множитель на вуз подбирается совместно по VK и MAX (единственная общая
    переменная двух площадок — контингент студентов) с L2-регуляризацией к 1.0,
    сжатием и ограничением диапазона. Возвращает пустой словарь, если в формуле
    нет блока studentCalibration.
    """
    cfg = formula.get("studentCalibration")
    if not cfg or not history:
        return {}
    recent = list(history)[-int(cfg["lookbackMonths"]):]
    platforms = tuple(cfg["platforms"])
    min_posts = int(cfg["minPosts"])
    shrinkage = float(cfg["shrinkage"])
    l2_prior = float(cfg["l2Prior"])
    max_log_shift = float(cfg["maxLogShift"])
    # Собираем по каждому коду вуза все пригодные наблюдения (площадка, месяц, факт).
    observations: dict[str, list[tuple[str, PlatformMonth, int, float]]] = {}
    for item in recent:
        for code, inst in item.institutions.items():
            if not inst.students:
                continue
            off = item.official.get(code, {})
            for platform in platforms:
                pm = inst.platforms.get(platform)
                actual = off.get(platform)
                if (pm is None or not pm.covered or pm.posts < min_posts or pm.viewed_posts <= 0
                        or actual is None or actual <= 0):
                    continue
                observations.setdefault(code, []).append((platform, pm, inst.students, float(actual)))
    grid = [step * 0.02 for step in range(-45, 46)]
    scales: dict[str, float] = {}
    for code, obs in observations.items():
        best_lk, best_loss = 0.0, float("inf")
        for lk in grid:
            k = math.exp(lk)
            loss = (sum(abs(platform_score(platform, pm, stu, None, formula=formula,
                                           student_scale=k).score - actual)
                        for platform, pm, stu, actual in obs) / len(obs)
                    + l2_prior * lk * lk)
            if loss < best_loss:
                best_loss, best_lk = loss, lk
        clamped = max(-max_log_shift, min(max_log_shift, shrinkage * best_lk))
        scales[code] = round(math.exp(clamped), 4)
    return scales


def calibrate_rutube_residuals(history: Sequence[HistoricalMonth],
                               student_scales: Mapping[str, float],
                               formula: Mapping[str, Any] = FORMULA_V3) -> dict[str, float]:
    """Средний остаток Rutube (факт − own) по прошлым покрытым месяцам — оценка
    ненаблюдаемой глубины просмотров вуза."""
    rule = formula.get("rutube") or {}
    if "residualCarry" not in rule or not history:
        return {}
    lookback = int((formula.get("studentCalibration") or {}).get("lookbackMonths", 2))
    recent = list(history)[-lookback:]
    min_videos = int(rule["minVideos"])
    cap = float(rule.get("residualCap", 30.0))
    grouped: dict[str, list[float]] = {}
    for item in recent:
        for code, inst in item.institutions.items():
            if not inst.students:
                continue
            pm = inst.platforms.get("rutube")
            actual = item.official.get(code, {}).get("rutube")
            if pm is None or not pm.covered or actual is None or actual <= 0:
                continue
            videos = pm.uploaded_posts if pm.uploaded_posts is not None else pm.posts
            if videos < min_videos:
                continue
            own = platform_score("rutube", pm, inst.students, None, formula=formula,
                                 student_scale=student_scales.get(code, 1.0)).score
            grouped.setdefault(code, []).append(float(actual) - own)
    return {code: round(max(-cap, min(cap, statistics.fmean(vals))), 2)
            for code, vals in grouped.items()}


def ignored_by_source(platform: str, code: str, base: BaseMonth, score: PlatformScore,
                      formula: Mapping[str, Any] = FORMULA_V1) -> bool:
    """Источник несколько опубликованных месяцев подряд ставит площадке 0 при
    живом канале у нас. В V1: VK и MAX при 2 нулях подряд; в V2 отключено;
    в V3: только MAX при ≥ 3 нулях подряд (эмпирически 93 % остаются 0)."""
    rule = formula.get("sourceZeroRule", True)
    if not rule:
        return False
    if rule is True:
        platforms: Collection[str] = ("max", "vk")
        min_months = 2
    else:
        platforms = tuple(rule.get("platforms", ()))
        min_months = int(rule.get("minConsecutiveMonths", 2))
    if platform not in platforms:
        return False
    if score.source != "formula" or score.score <= 0 or not score.metrics.get("posts"):
        return False
    earlier = list(base.history) if base.history else ([base.prior] if base.prior else [])
    series = [base.scores, *earlier]
    if len(series) < min_months:
        return False
    return all(month_scores.get(code, {}).get(platform) == 0 for month_scores in series[:min_months])


def rank_in_pool(pool: Mapping[str, float], names: Mapping[str, str]) -> dict[str, int]:
    order = sorted(pool, key=lambda code: (-pool[code], names.get(code, "").casefold()))
    return {code: index for index, code in enumerate(order, 1)}


def rank_range(code: str, score: float, error: float, pool: Mapping[str, float]) -> tuple[int, int]:
    """Места при балле ± типичная ошибка, баллы прочих неизменны."""
    others = [value for other, value in pool.items() if other != code]
    high, low = min(100.0, score + error), max(0.0, score - error)
    return 1 + sum(value > high for value in others), 1 + sum(value >= low for value in others)


def forecast(institutions: Iterable[InstitutionMonth], base: BaseMonth, errors: Mapping[str, float], *,
             scale: float = 1.0, formula: Mapping[str, Any] = FORMULA_V1,
             history: Sequence[HistoricalMonth] = ()) -> list[dict[str, Any]]:
    weights = formula["weights"]
    student_scales = calibrate_student_scales(history, formula) if history else {}
    rutube_residuals = calibrate_rutube_residuals(history, student_scales, formula) if history else {}
    computed = []
    for institution in institutions:
        official = base.scores.get(institution.code, {})
        stu_scale = student_scales.get(institution.code, 1.0)
        rt_resid = rutube_residuals.get(institution.code)
        platforms = {platform: platform_score(platform, institution.platforms.get(platform),
                                              institution.students, official.get(platform),
                                              scale=scale, formula=formula,
                                              student_scale=stu_scale,
                                              rutube_residual=rt_resid if platform == "rutube" else None)
                     for platform in PLATFORMS}
        for platform, item in list(platforms.items()):
            if ignored_by_source(platform, institution.code, base, item, formula):
                platforms[platform] = PlatformScore(0.0, "source_zero", item.subscores, item.metrics)
        scores = {platform: platforms[platform].score for platform in PLATFORMS}
        scores["social"] = sum(weights[platform] * scores[platform] for platform in PLATFORMS)
        computed.append((institution, platforms, scores))
    ours = {institution.code for institution, _, _ in computed}
    # Официальные названия первыми: так равные баллы упорядочены как в источнике.
    names = {**{institution.code: institution.name for institution, _, _ in computed}, **base.names}
    pools: dict[str, dict[str, float]] = {}
    ranks: dict[str, dict[str, int]] = {}
    base_ranks: dict[str, dict[str, int]] = {}
    for category in (*CATEGORIES, "consolidated"):
        official_pool = {code: float(value[category]) for code, value in base.scores.items()
                         if value.get(category) is not None}
        base_ranks[category] = rank_in_pool(official_pool, base.names)
        if category == "consolidated":
            continue
        pool = {code: score for code, score in official_pool.items() if code not in ours}
        pool.update({institution.code: scores[category] for institution, _, scores in computed})
        pools[category], ranks[category] = pool, rank_in_pool(pool, names)
    rows = []
    for institution, platforms, scores in computed:
        categories = {}
        for category in CATEGORIES:
            best, worst = rank_range(institution.code, scores[category], errors[category], pools[category])
            if category == "social":
                source = "partial" if any(item.source == "fallback" for item in platforms.values()) else "formula"
            else:
                source = platforms[category].source
            categories[category] = {"score": round(scores[category], 2), "rank": ranks[category][institution.code],
                                    "rankBest": best, "rankWorst": worst,
                                    "baseRank": base_ranks[category].get(institution.code), "source": source}
        rows.append({
            "institutionId": institution.institution_id,
            "score": categories["social"]["score"], "rank": categories["social"]["rank"],
            "explanation": {
                "code": institution.code,
                "baseConsolidatedRank": base_ranks["consolidated"].get(institution.code),
                "categories": categories,
                "platforms": {platform: {"source": item.source,
                                         "subscores": {key: round(value, 2) for key, value in item.subscores.items()},
                                         "metrics": item.metrics}
                              for platform, item in platforms.items()},
            },
        })
    return rows


def typical_errors(predicted: Mapping[str, Mapping[str, float]],
                   actual: Mapping[str, Mapping[str, float | None]],
                   fallback: Mapping[str, float]) -> dict[str, float]:
    """MAE балла по категории; меньше 20 пар — значение по умолчанию."""
    result: dict[str, float] = {}
    for category in CATEGORIES:
        pairs = [(scores[category], actual[key][category]) for key, scores in predicted.items()
                 if category in scores and actual.get(key, {}).get(category) is not None]
        result[category] = (round(sum(abs(left - right) for left, right in pairs) / len(pairs), 2)
                            if len(pairs) >= 20 else fallback[category])
    return result


def _spearman(left: Mapping[str, float], right: Mapping[str, float]) -> float:
    keys = list(left)
    order_left = {key: index for index, key in enumerate(sorted(keys, key=lambda key: left[key]))}
    order_right = {key: index for index, key in enumerate(sorted(keys, key=lambda key: right[key]))}
    count = len(keys)
    if count < 2:
        return float("nan")
    squared = sum((order_left[key] - order_right[key]) ** 2 for key in keys)
    return 1 - 6 * squared / (count * (count * count - 1))


def evaluate(predicted: Mapping[str, float], actual: Mapping[str, float],
             predicted_ranks: Mapping[str, int], actual_ranks: Mapping[str, int]) -> dict[str, float]:
    """Метрики бэктеста по общим ключам: ошибка балла, ошибка места, ρ, топ-20."""
    keys = [key for key in predicted if key in actual and key in predicted_ranks and key in actual_ranks]
    rank_errors = sorted(abs(predicted_ranks[key] - actual_ranks[key]) for key in keys)
    top_actual = {key for key in keys if actual_ranks[key] <= 20}
    top_predicted = {key for key in keys if predicted_ranks[key] <= 20}
    return {
        "mae": round(statistics.fmean(abs(predicted[key] - actual[key]) for key in keys), 2),
        "rankMedian": statistics.median(rank_errors),
        "rankP80": rank_errors[int(0.8 * len(rank_errors))] if rank_errors else 0,
        "spearman": round(_spearman({key: predicted[key] for key in keys}, {key: actual[key] for key in keys}), 3),
        "top20Hits": len(top_actual & top_predicted), "top20Total": len(top_actual),
    }


MOSCOW = ZoneInfo("Europe/Moscow")
MONTH_NAMES = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август",
               "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")


def period_month(period: str) -> date:
    """Период импорта официального рейтинга («Сентябрь 2026») — первое число месяца."""
    parts = period.split()
    if len(parts) != 2 or parts[0] not in MONTH_NAMES or not parts[1].isdigit():
        raise ValueError(f"unknown official period: {period!r}")
    return date(int(parts[1]), MONTH_NAMES.index(parts[0]) + 1, 1)


def period_label(month: date) -> str:
    return f"{MONTH_NAMES[month.month - 1]} {month.year}"


def _next_month(month: date) -> date:
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def month_window(month: date) -> tuple[datetime, datetime]:
    return (datetime.combine(month, time(), MOSCOW), datetime.combine(_next_month(month), time(), MOSCOW))


def running_scale(month: date, as_of: datetime, formula: Mapping[str, Any] = FORMULA_V1) -> tuple[float, bool]:
    """Во сколько раз досчитать публикации незаконченного месяца и рано ли судить."""
    start, end = month_window(month)
    if as_of >= end:
        return 1.0, False
    days = calendar.monthrange(month.year, month.month)[1]
    # Прошедшее время, а не число начатых суток: ночной прогон в 01:47 d-го числа
    # видит d−1 сутки данных. Не меньше суток — первые часы месяца не раздувают масштаб.
    elapsed = max(1.0, (as_of - start).total_seconds() / 86400)
    day = (as_of.astimezone(MOSCOW).date() - month).days + 1
    return days / elapsed, day < formula["earlyBeforeDay"]


def months_to_forecast(as_of: datetime, published: Collection[date]) -> list[tuple[date, str]]:
    current = as_of.astimezone(MOSCOW).date().replace(day=1)
    previous = (current.replace(day=1) - timedelta(days=1)).replace(day=1)
    months = [] if previous in published else [(previous, "final")]
    return months + [(current, "running")]


def base_month_for(month: date, published: Collection[date]) -> date | None:
    earlier = [item for item in published if item < month]
    return max(earlier) if earlier else None
