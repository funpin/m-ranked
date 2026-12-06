"""М-Рейтинг без накрутки: тот же балл соцсетей, но без замеренной накрутки.

Основа — формула прогноза (api.rating_forecast, версия 2). Для VK и MAX из
месяца вуза вычитаются:

* пакеты по постам — у поста уровня 3 крупнейший эпизод каждой метрики из
  сигналов силы не ниже 0.7 (просмотры и реакции отдельно, один эпизод на
  метрику, без двойного счёта), а по просмотрам ещё и волны по стене и всплески
  без отклика (``discounted_views``), если они больше;
* «умная» накрутка аккаунта — ровный отклик вместе с длинным хвостом: посты
  одного дня получают почти одинаковое число реакций (разброс сверх случайного
  не выше порога площадки) и старые посты добирают реакции на просмотр выше
  90-го перцентиля площадки. Вычитаются только поздние реакции сверх ожидаемых
  при медианном хвосте площадки; ровность сама по себе размера не имеет.

Сдвиг балла площадки — разница формулы на месяце как есть и без накрутки; её
вычитают из основы: официального балла опубликованного месяца или прогноза
неопубликованного. Места — среди всех вузов официального рейтинга, баллы прочих
не меняются. Это статистическая оценка, а не доказательство (ADR-006).
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from . import rating_forecast as rf

CLEAN_KEY = "m-rating-social-clean"

# Совпадает с definition строки rating.formula_definition (миграция 0094); тест
# сверяет их. Правка порогов — новая версия, а не правка этой.
FORMULA_CLEAN_V1: dict[str, Any] = {
    "formulaKey": CLEAN_KEY,
    "version": 1,
    "timezone": "Europe/Moscow",
    "base": {"formulaKey": rf.FORMULA_KEY, "version": 2},
    "platforms": ["max", "vk"],
    "packs": {"level": 3, "minStrength": 0.7, "perPost": "largest_episode_per_metric",
              "excludedKinds": ["gap", "write_off"], "views": "max(pack, discounted_views)"},
    "smart": {"minMedianReactions": 30, "minResiduals": 10, "maxEvenness": {"max": 0.10, "vk": 0.25},
              "tailAbove": "cohort_p90", "expectedTail": "cohort_median"},
    # Только отметка (решение владельца 20.11.2026): балл Rutube не меняется.
    "rutubeBatch": {"mark": True, "minVideos": 5, "minBatch": 3},
}

FORMULA_CLEAN_V2: dict[str, Any] = {
    "formulaKey": CLEAN_KEY,
    "version": 2,
    "timezone": "Europe/Moscow",
    "base": {"formulaKey": rf.FORMULA_KEY, "version": 2},
    "platforms": ["max", "vk"],
    "discounts": {
        "views": "discounted_views_full",
        "reactions": "discounted_reactions",
        "recheckBelowLevel": 2,
        "recheckFallbackViews": "discounted_views",
        "recheckFallbackReactions": "account_discounted_reactions",
    },
    "smart": {
        "minMedianReactions": 30,
        "minResiduals": 10,
        "maxEvenness": {"max": 0.1, "vk": 0.25},
        "tailAbove": "cohort_p90",
        "expectedTail": "cohort_median",
        "includeFarTail": True,
        "farTailMinReactions": 20,
        "combine": "max(discounts, smart)",
    },
    # Только отметка (решение владельца 20.11.2026): балл Rutube не меняется.
    "rutubeBatch": {"mark": True, "minVideos": 5, "minBatch": 3},
}

FORMULA_CLEAN_CURRENT = FORMULA_CLEAN_V2


@dataclass(frozen=True)
class Smart:
    """Признаки «умной» накрутки аккаунтов вуза на площадке за месяц."""
    evenness: float | None
    median_reactions: float | None
    tail_ratio: float | None
    tail_p90: float | None
    reactions: int  # лишние поздние реакции, уже в масштабе месяца


@dataclass(frozen=True)
class Inflation:
    views: int = 0
    reactions: int = 0
    smart: Smart | None = None

    @property
    def smart_reactions(self) -> int:
        return self.smart.reactions if self.smart is not None else 0


def smart_account(row: Mapping[str, Any], platform: str, interactions: int,
                  formula: Mapping[str, Any] = FORMULA_CLEAN_CURRENT) -> Smart | None:
    """Аккаунт с ровным откликом и длинным хвостом (ближним 4–14 или дальним 14–30 сут.); None — признаков нет."""
    rule = formula["smart"]
    evenness, median = row.get("evenness"), row.get("median_reactions")
    if (evenness is None or median is None
            or (row.get("residuals") or 0) < rule["minResiduals"] or median < rule["minMedianReactions"]
            or evenness > rule["maxEvenness"][platform]):
        return None
    ratio, p90 = row.get("tail_ratio"), row.get("tail_p90")
    near_hit = ratio is not None and p90 is not None and ratio >= p90
    far_ratio, far_p90 = row.get("far_tail_ratio"), row.get("far_tail_p90")
    far_late = float(row.get("far_late_reactions") or 0)
    far_min = float(rule.get("farTailMinReactions", 20))
    far_hit = (bool(rule.get("includeFarTail"))
               and far_ratio is not None and far_p90 is not None
               and far_ratio >= far_p90 and far_late >= far_min)
    if not near_hit and not far_hit:
        return None
    late, early = float(row.get("late_reactions") or 0), float(row.get("early_reactions") or 0)
    early_rate = float(row.get("early_rate") or 0)
    near_median = float(row.get("tail_median") or 0)
    near_excess = max(0.0, late - float(row.get("late_views") or 0) * early_rate * near_median)
    if rule.get("includeFarTail") and (far_late > 0 or row.get("far_late_views")):
        far_median = row.get("far_tail_median")
        far_med = float(far_median) if far_median is not None else near_median
        far_excess = max(0.0, far_late - float(row.get("far_late_views") or 0) * early_rate * far_med)
        denom = early + late + far_late
    else:
        far_excess = 0.0
        denom = early + late
    share = min(1.0, (near_excess + far_excess) / denom) if denom > 0 else 0.0
    rep_ratio, rep_p90 = (ratio, p90) if near_hit else (far_ratio, far_p90)
    return Smart(evenness=float(evenness), median_reactions=float(median), tail_ratio=float(rep_ratio),
                 tail_p90=float(rep_p90), reactions=int(round(share * interactions)))


def rutube_batch(row: Mapping[str, Any] | None,
                 formula: Mapping[str, Any] = FORMULA_CLEAN_CURRENT) -> dict[str, Any] | None:
    """Порог Rutube взят только пачкой загрузок одного дня; иначе None."""
    rule = formula["rutubeBatch"]
    if not row:
        return None
    videos, batch = int(row["videos"]), int(row["batch"])
    if videos < rule["minVideos"] or batch < rule["minBatch"] or videos - batch >= rule["minVideos"]:
        return None
    median = row.get("median_views")
    return {"videos": videos, "batch": batch, "day": str(row["day"]),
            "medianViews": None if median is None else round(float(median), 1)}


def _removed_reactions(interactions: int, inflation: Inflation,
                       clean_formula: Mapping[str, Any] = FORMULA_CLEAN_CURRENT) -> int:
    if clean_formula.get("version", 1) >= 2:
        return min(interactions, max(inflation.reactions, inflation.smart_reactions))
    return min(interactions, inflation.reactions + inflation.smart_reactions)


def cleaned(month: rf.PlatformMonth, inflation: Inflation, *,
            clean_formula: Mapping[str, Any] = FORMULA_CLEAN_CURRENT) -> rf.PlatformMonth:
    removed = _removed_reactions(month.interactions, inflation, clean_formula)
    return replace(month, views=max(0, month.views - inflation.views), interactions=month.interactions - removed)


def _clip(value: float) -> float:
    return min(100.0, max(0.0, value))


def clean_month(institutions: Iterable[rf.InstitutionMonth], inflation: Mapping[tuple[str, str], Inflation],
                basis: Mapping[str, Mapping[str, float | None]], names: Mapping[str, str], *, basis_kind: str,
                scale: float = 1.0, formula: Mapping[str, Any] = rf.FORMULA_V2,
                clean_formula: Mapping[str, Any] = FORMULA_CLEAN_CURRENT,
                rutube_batches: Mapping[str, Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Баллы и места без накрутки.

    basis — баллы месяца всех вузов рейтинга (официальные или прогноз) по
    категориям; наши вузы получают основу минус сдвиг формулы.
    """
    weights = formula["weights"]
    shifted: dict[str, dict[str, float]] = {}
    details: dict[str, dict[str, Any]] = {}
    v2 = clean_formula.get("version", 1) >= 2
    for institution in institutions:
        base = basis.get(institution.code)
        if not base or base.get("social") is None:
            continue
        platforms: dict[str, Any] = {}
        deltas = {platform: 0.0 for platform in rf.PLATFORMS}
        for platform in ("max", "vk"):
            month = institution.platforms.get(platform)
            item = inflation.get((institution.code, platform), Inflation())
            if month is None or not month.covered or base.get(platform) is None:
                continue
            raw = rf.platform_score(platform, month, institution.students, None, scale=scale, formula=formula)
            clean = rf.platform_score(platform, cleaned(month, item, clean_formula=clean_formula),
                                      institution.students, None, scale=scale, formula=formula)
            deltas[platform] = raw.score - clean.score
            removed_pack = min(month.interactions, item.reactions)
            if v2:
                extra_smart = max(0, min(month.interactions, item.smart_reactions) - removed_pack)
            else:
                extra_smart = min(month.interactions - removed_pack, item.smart_reactions)
            platforms[platform] = {
                "views": month.views, "interactions": month.interactions,
                "removedViews": min(month.views, item.views),
                "removedReactions": removed_pack,
                "smartReactions": extra_smart,
                "rawScore": round(raw.score, 2), "cleanScore": round(clean.score, 2),
                "smart": None if item.smart is None else {
                    "evenness": round(item.smart.evenness, 3), "medianReactions": item.smart.median_reactions,
                    "tailRatio": round(item.smart.tail_ratio, 3), "tailP90": round(item.smart.tail_p90, 3)},
            }
        scores = {platform: _clip(base[platform] - deltas[platform]) if base.get(platform) is not None else None
                  for platform in rf.PLATFORMS}
        # AUD-029: итоговый балл соцсетей считается по фактически обрезанным
        # сдвигам площадок и также ограничен диапазоном [0, 100].
        effective_deltas = {
            platform: (base[platform] - scores[platform])
            if base.get(platform) is not None and scores[platform] is not None
            else 0.0
            for platform in rf.PLATFORMS
        }
        scores["social"] = _clip(
            base["social"] - sum(weights[platform] * effective_deltas[platform] for platform in rf.PLATFORMS)
        )
        shifted[institution.code] = scores
        details[institution.code] = {"institutionId": institution.institution_id, "platforms": platforms,
                                     "rutubeBatch": rutube_batch((rutube_batches or {}).get(institution.code))}
    rows: dict[str, dict[str, Any]] = {code: {"categories": {}} for code in shifted}
    for category in rf.CATEGORIES:
        pool = {code: float(value[category]) for code, value in basis.items() if value.get(category) is not None}
        base_ranks = rf.rank_in_pool(pool, names)
        clean_pool = dict(pool)
        clean_pool.update({code: value[category] for code, value in shifted.items() if value[category] is not None})
        clean_ranks = rf.rank_in_pool(clean_pool, names)
        for code, value in shifted.items():
            if value[category] is None:
                continue
            rows[code]["categories"][category] = {
                "score": round(value[category], 2), "rank": clean_ranks[code],
                "baseScore": round(pool[code], 2), "baseRank": base_ranks[code]}
    result = []
    for code, row in rows.items():
        social = row["categories"]["social"]
        result.append({"institutionId": details[code]["institutionId"], "score": social["score"], "rank": social["rank"],
                       "explanation": {"code": code, "basis": basis_kind, "categories": row["categories"],
                                       "platforms": details[code]["platforms"],
                                       "rutubeBatch": details[code]["rutubeBatch"]}})
    return sorted(result, key=lambda item: (item["rank"], item["explanation"]["code"]))


def forecast_basis(results: Iterable[Mapping[str, Any]], base: rf.BaseMonth) -> dict[str, dict[str, float | None]]:
    """Основа неопубликованного месяца: прогноз наших вузов и прошлый балл прочих."""
    basis: dict[str, dict[str, float | None]] = {code: {category: value.get(category) for category in rf.CATEGORIES}
                                                  for code, value in base.scores.items()}
    for row in results:
        explanation = row["explanation"]
        basis[explanation["code"]] = {category: explanation["categories"][category]["score"]
                                      for category in rf.CATEGORIES}
    return basis


def finite(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None
