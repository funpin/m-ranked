"""Нормализация параметров публичных запросов.

Прежний HTML трактовал неподдерживаемую сортировку как запрос значения по
умолчанию, а не как ошибку. Нормализация обязана происходить до построения
ключа кэша и до SQL: иначе ?sort=views и ?sort=мусор дадут одинаковый ответ,
но разные записи кэша.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import uuid
from dataclasses import dataclass

from .errors import BadRequest
from .findings import ANOMALOUS_SORTS, ANOMALOUS_SOURCES, FINDING_TYPES, FINDINGS_PERIOD_DAYS

PLATFORMS = ("all", "telegram", "vk", "max", "rutube")
PERIODS = ("3h", "1d", "7d", "30d")
# legacy id попадает в SQL как bigint: больше не влезет и даст 500 вместо 400.
MAX_LEGACY_ID = (1 << 63) - 1

SORTS_ALL = frozenset({"anomalies", "name", "m_rating", "coverage", "accounts",
                       "views", "reactions", "posts", "subscribers"})
SORTS_PLATFORM = frozenset({"name", "subscribers", "posts", "views", "reactions",
                            "median_reactions", "m_rating", "anomalies"})

STATISTICS_VIEWS = frozenset({"publications", "entities"})
STATISTICS_PUBLICATION_SORTS = frozenset({
    "erv", "views", "interactions", "published_at",
})
STATISTICS_ENTITY_SORTS = frozenset({
    "erv", "median_interactions", "interactions", "views", "publications",
})


def platform(value: str | None) -> str:
    resolved = value or "all"
    if resolved not in PLATFORMS:
        raise BadRequest(f"платформа должна быть одной из {', '.join(PLATFORMS)}")
    return resolved


def period(value: str | None) -> str:
    resolved = value or "1d"
    if resolved not in PERIODS:
        raise BadRequest(f"период должен быть одним из {', '.join(PERIODS)}")
    return resolved


@dataclass(frozen=True, slots=True)
class OverviewQuery:
    platform: str
    period: str
    search: str
    sort: str
    direction: str

    @property
    def all_platforms(self) -> bool:
        return self.platform == "all"


@dataclass(frozen=True, slots=True)
class StatisticsQuery:
    view: str
    platform: str
    period: str
    search: str
    publication_sort: str
    publication_direction: str
    entity_sort: str
    entity_direction: str

    @property
    def dimensions(self) -> str:
        return ":".join((self.view, self.platform, self.period, self.search,
                         self.publication_sort, self.publication_direction,
                         self.entity_sort, self.entity_direction))


def statistics_query(view_value: str | None, platform_value: str | None,
                     period_value: str | None, search_value: str | None,
                     publication_sort: str | None, publication_direction: str | None,
                     entity_sort: str | None, entity_direction: str | None) -> StatisticsQuery:
    normalized_platform = (platform_value or "all").strip().lower()
    if normalized_platform == "tg":
        normalized_platform = "telegram"
    if normalized_platform not in PLATFORMS:
        normalized_platform = "all"

    normalized_period = (period_value or "30d").strip().lower()
    if normalized_period not in PERIODS:
        normalized_period = "30d"
    text = (search_value or "").strip()
    if len(text) > 200:
        raise BadRequest("поисковый фрагмент длиннее 200 символов")
    resolved_view = view_value if view_value in STATISTICS_VIEWS else "publications"
    if normalized_platform == "all":
        resolved_view = "publications"
    normalized_publication_sort = (
        "interactions" if publication_sort == "reactions" else publication_sort
    )
    return StatisticsQuery(
        resolved_view, normalized_platform, normalized_period, text,
        normalized_publication_sort if normalized_publication_sort in STATISTICS_PUBLICATION_SORTS else "erv",
        publication_direction if publication_direction in ("asc", "desc") else "desc",
        entity_sort if entity_sort in STATISTICS_ENTITY_SORTS else "erv",
        entity_direction if entity_direction in ("asc", "desc") else "desc",
    )


FINDINGS_SORTS = frozenset({
    "strong_lift", "interaction_index", "view_index", "share_index",
    "interactions24", "views24", "published_at",
})
FINDINGS_SORT_ALIASES = {
    "comment_index": "strong_lift",
    "erv24": "strong_lift",
}
ANOMALOUS_SORT_ALIASES = {
    "anomaly_share": "discounted_reactions_share",
    "anomaly_volume": "discounted_reactions",
}


@dataclass(frozen=True, slots=True)
class FindingsQuery:
    mode: str
    institution: int | None
    platform: str
    period: str
    types: tuple[str, ...]
    sort: str
    direction: str
    group: str
    search: str
    anomalies: str
    # Скрыть посты аккаунтов с устойчивыми (статус 2) аккаунтными находками.
    clean: bool = False
    # «above_norm» — посты выше нормы, «anomalous» — рейтинг аномальных постов.
    view: str = "above_norm"
    # Посты с пометкой «похоже на продвижение»: all — все, only — только они, hide — без них.
    promotion: str = "all"
    # Источник антинаходок: all — все, post — постовые (L2–L3), account_pattern — по схеме аккаунта.
    source: str = "all"

    @property
    def dimensions(self) -> str:
        return ":".join((self.view, self.mode, str(self.institution or ""), self.platform, self.period,
                         ",".join(self.types), self.sort, self.direction, self.group,
                         self.search, self.anomalies, "clean" if self.clean else "")) \
            + ("" if self.promotion == "all" else f":promotion={self.promotion}") \
            + ("" if self.source == "all" else f":source={self.source}")


def findings_query(mode: str | None, institution: str | None, platform: str | None,
                   period: str | None, types: list[str] | None, sort: str | None,
                   direction: str | None, group: str | None, q: str | None,
                   anomalies: str | None, clean: str | None = None,
                   view: str = "above_norm", promotion: str | None = None,
                   source: str | None = None) -> FindingsQuery:
    resolved_mode = mode or "all"
    if resolved_mode not in ("all", "institution"):
        raise BadRequest("режим должен быть all или institution")
    resolved_platform = (platform or "all").strip().lower()
    if resolved_platform == "tg":
        resolved_platform = "telegram"
    if resolved_platform not in PLATFORMS:
        raise BadRequest(f"платформа должна быть одной из {', '.join(PLATFORMS)}")
    resolved_period = period or "7d"
    if resolved_period not in FINDINGS_PERIOD_DAYS:
        raise BadRequest(f"период должен быть одним из {', '.join(FINDINGS_PERIOD_DAYS)}")
    requested_types = set(types or ())
    if requested_types - set(FINDING_TYPES):
        raise BadRequest(f"тип публикации должен быть одним из {', '.join(FINDING_TYPES)}")
    if view == "anomalous":
        sorts = frozenset(ANOMALOUS_SORTS)
        raw_sort = sort or "anomaly"
        resolved_sort = ANOMALOUS_SORT_ALIASES.get(raw_sort, raw_sort)
    else:
        sorts = FINDINGS_SORTS
        raw_sort = sort or "strong_lift"
        resolved_sort = FINDINGS_SORT_ALIASES.get(raw_sort, raw_sort)
    if resolved_sort not in sorts:
        raise BadRequest(f"сортировка должна быть одной из {', '.join(sorted(sorts))}")
    resolved_direction = direction or "desc"
    if resolved_direction not in ("asc", "desc"):
        raise BadRequest("направление должно быть asc или desc")
    resolved_group = group or "none"
    if resolved_group not in ("none", "institution"):
        raise BadRequest("группировка должна быть none или institution")
    resolved_anomalies = anomalies or "exclude"
    if resolved_anomalies not in ("exclude", "include"):
        raise BadRequest("значение anomalies должно быть exclude или include")
    resolved_institution: int | None = None
    if resolved_mode == "institution":
        if (not institution or not institution.isascii() or not institution.isdigit()
                or not 0 < int(institution) <= MAX_LEGACY_ID):
            raise BadRequest("для режима institution нужен вуз: положительный legacy id")
        resolved_institution = int(institution)
        if resolved_group != "none":
            raise BadRequest("группировка по вузам доступна только в режиме all")
    if clean not in (None, "", "0", "1"):
        raise BadRequest("значение clean должно быть 0 или 1")
    resolved_promotion = promotion or "all"
    if resolved_promotion not in ("all", "only", "hide"):
        raise BadRequest("значение promotion должно быть all, only или hide")
    resolved_source = source or "all"
    if resolved_source not in ANOMALOUS_SOURCES:
        raise BadRequest(f"источник должен быть одним из {', '.join(ANOMALOUS_SOURCES)}")
    if view != "anomalous":
        resolved_source = "all"
    text = (q or "").strip()
    if len(text) > 200:
        raise BadRequest("поисковый фрагмент длиннее 200 символов")
    return FindingsQuery(
        resolved_mode, resolved_institution, resolved_platform, resolved_period,
        tuple(value for value in FINDING_TYPES if value in requested_types),
        resolved_sort, resolved_direction, resolved_group, text, resolved_anomalies,
        clean == "1", view, resolved_promotion, resolved_source,
    )


def overview_query(platform_value: str | None, period_value: str | None,
                   search: str | None, sort: str | None, direction: str | None) -> OverviewQuery:
    resolved_platform = platform(platform_value)
    resolved_period = period(period_value)

    text = (search or "").strip()
    if len(text) > 200:
        raise BadRequest("поисковый фрагмент длиннее 200 символов")

    supported = SORTS_ALL if resolved_platform == "all" else SORTS_PLATFORM
    fallback = "anomalies"
    resolved_sort = sort if sort in supported else fallback
    resolved_direction = (direction if direction in ("asc", "desc")
                          else ("asc" if resolved_sort == "name" else "desc"))
    return OverviewQuery(resolved_platform, resolved_period, text, resolved_sort, resolved_direction)


def limit(value: int | None, default: int = 50, maximum: int = 200) -> int:
    resolved = default if value is None else value
    if not 1 <= resolved <= maximum:
        raise BadRequest(f"limit должен быть в диапазоне 1..{maximum}")
    return resolved


def cursor(value: str | None) -> str | None:
    """Курсор непрозрачен снаружи и несёт идентификатор последней карточки страницы.

    Декодирование строгое. base64 по умолчанию молча выбрасывает символы вне
    алфавита, поэтому "%%%%%%" разбирается в пустую строку и доезжает до SQL
    как пустой UUID. Здесь мусор отвергается на границе.
    """
    if value is None or value == "":
        return None
    if len(value) > 512:
        raise BadRequest("курсор длиннее 512 символов")
    try:
        decoded = base64.urlsafe_b64decode(
            (value + "=" * (-len(value) % 4)).encode("ascii"), ).decode("utf-8")
        if base64.urlsafe_b64encode(decoded.encode("utf-8")).decode("ascii").rstrip("=") != value.rstrip("="):
            raise ValueError("курсор не является каноническим base64url")
        uuid.UUID(decoded)
    except (binascii.Error, UnicodeDecodeError, UnicodeEncodeError, ValueError) as error:
        raise BadRequest("курсор повреждён") from error
    return decoded


def encode_cursor(value: str | None) -> str | None:
    if value is None:
        return None
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


def entity_id(value: str) -> tuple[str | None, int | None]:
    """Разбирает совместимый идентификатор: UUID либо положительный legacy id."""
    if value.isascii() and value.isdigit() and not value.startswith("0"):
        legacy = int(value)
        if 0 < legacy <= (1 << 63) - 1:
            return None, legacy
        raise BadRequest("legacy id не помещается в int64")
    try:
        parsed = uuid.UUID(value)
    except ValueError as error:
        raise BadRequest("идентификатор должен быть UUID или положительным целым") from error
    if str(parsed) != value.lower():
        raise BadRequest("UUID должен быть записан в каноническом виде")
    return str(parsed), None


def _fingerprint(dimensions: str) -> str:
    return hashlib.sha256(dimensions.encode("utf-8")).hexdigest()


def scoped_cursor(value: str | None, revision: int, dimensions: str) -> str | None:
    """Курсор списка привязан к ревизии и нормализованным параметрам запроса."""
    if value is None or value == "":
        return None
    if len(value) > 512:
        raise BadRequest("курсор длиннее 512 символов")
    try:
        decoded_bytes = base64.b64decode(
            (value + "=" * (-len(value) % 4)).encode("ascii"), altchars=b"-_", validate=True)
        decoded = decoded_bytes.decode("ascii")
        if base64.urlsafe_b64encode(decoded_bytes).decode("ascii").rstrip("=") != value:
            raise ValueError("неканонический base64url")
        cursor_revision, fingerprint, identifier = decoded.split(":", 2)
        if int(cursor_revision) != revision or fingerprint != _fingerprint(dimensions):
            raise ValueError("курсор относится к другому набору данных")
        uuid.UUID(identifier)
    except (binascii.Error, UnicodeDecodeError, UnicodeEncodeError, ValueError) as error:
        raise BadRequest("курсор повреждён или устарел") from error
    return identifier


def cursor_revision(value: str | None) -> int | None:
    """Ревизия, которую несёт курсор, без проверки остального.

    Продолжение списка обязано собираться по тому же снимку, что и первая
    страница, иначе scoped_cursor его отвергнет. Повреждённый курсор здесь
    не ошибка: его отвергнет scoped_cursor с внятным сообщением.
    """
    if not value or len(value) > 512:
        return None
    try:
        decoded = base64.b64decode(
            (value + "=" * (-len(value) % 4)).encode("ascii"), altchars=b"-_", validate=True,
        ).decode("ascii")
        revision = int(decoded.split(":", 1)[0])
    except (binascii.Error, UnicodeDecodeError, UnicodeEncodeError, ValueError):
        return None
    return revision if revision > 0 else None


def encode_scoped_cursor(identifier: str | None, revision: int, dimensions: str) -> str | None:
    if identifier is None:
        return None
    value = f"{revision}:{_fingerprint(dimensions)}:{identifier}"
    return base64.urlsafe_b64encode(value.encode("ascii")).decode("ascii").rstrip("=")
