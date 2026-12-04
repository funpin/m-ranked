"""«Находки»: пороги и эталон расчёта индекса к норме аккаунта.

SQL в api/sql/findings.py считает то же самое; эти функции закрепляют
семантику в модульных тестах и служат эталоном для проверки SQL на базе.
"""
from __future__ import annotations

from decimal import Decimal
import math
from statistics import median
from typing import Iterable

NORM_WINDOW_DAYS = 30
MIN_NORM_SAMPLE = 10
INTERACTION_NORM_FLOOR = 5
VIEW_NORM_FLOOR = 50
FINDING_MIN_INDEX = Decimal("1.5")
FINDING_MIN_INTERACTIONS = 10
FINDING_MIN_VIEWS = 100
AGE_HOURS = (24, 12, 6, 3, 1)
FINDINGS_PERIOD_DAYS = {"1d": 1, "7d": 7, "30d": 30}
FINDING_TYPES = ("text", "photo", "album", "video", "other")
MAIN_TYPES = ("text", "photo", "album", "video")
PAGE_CAP = 200
GROUP_POSTS = 3
# Комментарии и репосты редки: медиана аккаунта часто 0–1, поэтому норма
# ограничена снизу двумя, а в ленту «Репостят» пост попадает
# только с пятью и более репостами на возрасте h.
COMMENT_NORM_FLOOR = 2
SHARE_NORM_FLOOR = 2
FINDING_MIN_COMMENTS = 5
FINDING_MIN_SHARES = 5
CURVE_HOURS = (1, 3, 6, 12, 24)
TOP_REACTIONS = 3
# Раздел «Антинаходки» («Аномальные посты»): посты с выраженной аномалией
# (действующие уровни 2–3) и/или участники устойчивых механических находок аккаунта.
ANOMALOUS_MIN_LEVEL = 2
ANOMALOUS_SORTS = (
    "anomaly",
    "discounted_reactions",
    "discounted_reactions_share",
    "discounted_views",
    "published_at",
)
ANOMALOUS_SOURCES = ("all", "post", "account_pattern")
# Совпадает с anomaly_analysis.v2.account_findings (изоляция API не даёт импортировать).
MECHANICAL_ACCOUNT_FINDINGS = (
    "early_pack",
    "regular_reactions",
    "late_engagement",
    "late_growth",
    "synchronous_waves",
    "night_reactions",
    "view_packs",
    "view_waves",
    "early_response",
)
ORGANIZED_EXEMPT_KINDS = ("synchronous_waves", "early_response")


def type_bucket(publication_type: str) -> str:
    return publication_type if publication_type in MAIN_TYPES else "other"


def norm(values: Iterable[int | None]) -> tuple[Decimal | None, int]:
    known = [value for value in values if value is not None]
    if not known:
        return None, 0
    return Decimal(str(median(known))), len(known)


def index(value: int | None, norm_value: Decimal | None, sample: int,
          floor: int) -> Decimal | None:
    if value is None or norm_value is None or sample < MIN_NORM_SAMPLE:
        return None
    return Decimal(value) / max(norm_value, Decimal(floor))


def strong_lift(interactions: int | None, norm_value: Decimal | float | None,
                interaction_index: Decimal | float | None) -> float | None:
    if interactions is None or norm_value is None or interaction_index is None:
        return None
    excess = max(0.0, float(interactions) - float(norm_value))
    return float(interaction_index) * math.log(1.0 + excess)


def is_finding(interaction_index: Decimal | None, interactions: int | None) -> bool:
    return (interaction_index is not None and interactions is not None
            and interaction_index >= FINDING_MIN_INDEX
            and interactions >= FINDING_MIN_INTERACTIONS)


def is_view_finding(view_index: Decimal | None, views: int | None) -> bool:
    return (view_index is not None and views is not None
            and view_index >= FINDING_MIN_INDEX
            and views >= FINDING_MIN_VIEWS)
