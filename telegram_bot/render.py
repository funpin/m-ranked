"""Тексты и кнопки бота. Чистые функции: ни ввода-вывода, ни часов.

Сообщения идут в режиме HTML, поэтому всё динамическое (названия, ссылки,
подписи периода) проходит через html.escape. Текста постов в API нет, строка
поста — значок площадки, место, ссылка на слове типа поста, индекс «во сколько
раз выше нормы», просмотры; вуз — только там, где вузы смешаны. Значки — через
слоты emoji.py.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from .emoji import band, icon
from .words import TopQuery

if TYPE_CHECKING:  # cover импортирует render: во время работы — только аннотации
    from .cover import CoverData

TELEGRAM_LIMIT = 4096
CAPTION_LIMIT = 1024  # подпись к картинке в Telegram
CALLBACK_PREFIX = "t|"
CALLBACK_LIMIT = 64
DEFAULT_COUNT = 3
DEFAULT_COUNT_ALL = 10
DIGEST_OTHERS_COUNT = 10
MOSCOW = ZoneInfo("Europe/Moscow")
MINUS = "−"
ELLIPSIS = "…"

PLATFORM_ORDER = ("telegram", "vk", "max", "rutube")
PLATFORM_NAMES = {"telegram": "Telegram", "vk": "ВКонтакте", "max": "MAX", "rutube": "Rutube"}
# Пять кнопок в ряд не влезали в ширину телефона («…m», «…be»): четыре площадки
# с короткими подписями, «все площадки» — когда отмечены все четыре.
PLATFORM_BUTTONS = (("telegram", "ТГ"), ("vk", "ВК"), ("max", "MAX"), ("rutube", "Рутуб"))
PUBLICATION_TYPES = {"text": "текст", "photo": "фото", "album": "альбом", "video": "видео"}
# Страница поста на нашем сайте: /publications/<uuid публикации>.
SITE_ORIGIN = "https://m.funpin.org"
# Порог «выше нормы» совпадает с api.findings.FINDING_MIN_INDEX (1.5).
ABOVE_NORM_MIN_INDEX = 1.5
_PUBLICATION_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PERIOD_BUTTONS = (("1d", "Сутки"), ("7d", "Неделя"), ("30d", "Месяц"))
MONTHS = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")

_WHO_CODES = {"ours": "o", "all": "a"}
_PLATFORM_CODES = {"all": "a", "telegram": "t", "vk": "v", "max": "m", "rutube": "r"}
_PERIOD_CODES = {"1d": "d", "7d": "w", "30d": "m"}
_CALLBACK_RE = re.compile(
    r"t\|(?P<who>o|a|i[1-9][0-9]{0,9})\|(?P<platform>[atvmr])\|(?P<period>[dwm])"
    r"\|(?P<count>[1-9]|1[0-9]|20)?\|(?P<suspicious>[01])"
    # Автор меню (необязателен: кнопки до замка — без него). Со знаком: от имени
    # чата (анонимный админ, канал) автор — отрицательный id чата.
    r"(?:\|(?P<author>-?[1-9][0-9]{0,18}))?",
    re.ASCII,
)
_AUTHOR_LIMIT = 10**19  # 19 цифр — с запасом больше любых id Telegram


_VIEWS_MODE_CODES = {"top5": "t", "peers": "p"}
_VIEWS_PERIOD_CODES = {"7d": "w", "30d": "m"}
_VIEWS_CALLBACK_RE = re.compile(
    r"v\|(?P<mode>[tp])\|(?P<period>[wm])(?:\|(?P<author>-?[1-9][0-9]{0,18}))?",
    re.ASCII,
)
_HTML_TAG_RE = re.compile(r"<[^<>]*>")
_HTML_TOKEN_RE = re.compile(r"<tg-emoji\b[^<>]*>.*?</tg-emoji>|<[^<>]*>|&[a-zA-Z0-9#]+;|.", re.DOTALL)
_OPEN_TAG_RE = re.compile(r"<(/?)([a-z-]+)(?:\s[^<>]*)?>", re.ASCII)

ViewsMode = Literal["top5", "peers"]
ViewsPeriod = Literal["7d", "30d"]


@dataclass(frozen=True)
class Message:
    text: str  # при photo — подпись к картинке
    keyboard: list[list[dict]] | None = None
    photo: bytes | None = None  # PNG; пустое у подписи-шапки, пока обложку не нарисовали
    drop_on_photo_error: bool = False  # при отказе sendPhoto пропустить (не слать текстом)


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


# --- числа и даты -----------------------------------------------------------

def _comma(value: Decimal) -> str:
    return str(value).replace(".", ",")


def _decimal_comma(value: float | Decimal) -> str:
    return _comma(Decimal(str(value)).quantize(Decimal("0.1"), ROUND_HALF_UP))


def format_index(value: object) -> str:
    return "×" + _decimal_comma(float(value))


def format_count(value: int) -> str:
    """До 1000 как есть, тысячи «9,2 тыс.», миллионы «1,3 млн»."""
    if value < 1000:
        return str(value)
    thousands = (Decimal(value) / 1000).quantize(Decimal("0.1"), ROUND_HALF_UP)
    if thousands < 1000:
        return f"{_comma(thousands)} тыс."
    return f"{_comma((Decimal(value) / 1_000_000).quantize(Decimal('0.1'), ROUND_HALF_UP))} млн"


def _day(moment: datetime) -> str:
    return f"{moment.day} {MONTHS[moment.month - 1]}"


def period_label(period: str, as_of: datetime) -> str:
    """Скользящее окно API по Москве: оба крайних дня неполные."""
    end = as_of.astimezone(MOSCOW) if as_of.tzinfo else as_of
    if period == "1d":
        return f"сутки до {_day(end)}"
    start = end - timedelta(days=7 if period == "7d" else 30)
    return f"{_day(start)} {start:%H:%M} – {_day(end)} {end:%H:%M} мск"


# --- разбиение длинного текста ---------------------------------------------

def _units(text: str) -> int:
    """Длина так, как её считает Telegram: в кодовых единицах UTF-16."""
    return len(text.encode("utf-16-le")) // 2


def visible_units(text: str) -> int:
    """Длина видимого текста HTML в кодовых единицах UTF-16 (как считает Telegram
    Bot API при проверке лимита 4096): теги не считаются, сущности декодируются."""
    return _units(html.unescape(_HTML_TAG_RE.sub("", text)))


def _apply_tags(open_tags: list[tuple[str, str]], fragment: str) -> list[tuple[str, str]]:
    """Обновить стек открытых HTML-тегов после фрагмента (игнорируя атомарные tg-emoji)."""
    tags = list(open_tags)
    for token in _HTML_TOKEN_RE.findall(fragment):
        if token.startswith("<tg-emoji") or not (token.startswith("<") and token.endswith(">")):
            continue
        match = _OPEN_TAG_RE.fullmatch(token)
        if not match:
            continue
        is_closing, tag_name = bool(match.group(1)), match.group(2)
        if is_closing:
            for idx in range(len(tags) - 1, -1, -1):
                if tags[idx][0] == tag_name:
                    tags.pop(idx)
                    break
        else:
            tags.append((tag_name, token))
    return tags


def _close_tags(open_tags: list[tuple[str, str]]) -> str:
    return "".join(f"</{name}>" for name, _ in reversed(open_tags))


def _reopen_tags(open_tags: list[tuple[str, str]]) -> str:
    return "".join(raw for _, raw in open_tags)


def _split_long_html_line(
    line: str,
    limit: int,
    initial_open: list[tuple[str, str]] | None = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Разбить одиночную HTML-строку по видимому тексту UTF-16: не разрывает теги,
    сущности и `<tg-emoji>`, не порождает пустых `<tag></tag>` на стыке."""
    open_tags: list[tuple[str, str]] = list(initial_open or ())
    pending_open: list[tuple[str, str]] = []
    parts: list[str] = []
    buf: list[str] = [raw for _, raw in open_tags]
    used = 0

    def flush() -> None:
        nonlocal buf, used
        if not buf and not used:
            return
        parts.append("".join(buf) + _close_tags(open_tags))
        buf = [raw for _, raw in open_tags]
        used = 0

    for token in _HTML_TOKEN_RE.findall(line):
        if token.startswith("<") and token.endswith(">") and not token.startswith("<tg-emoji"):
            match = _OPEN_TAG_RE.fullmatch(token)
            if match:
                is_closing, tag_name = bool(match.group(1)), match.group(2)
                if is_closing:
                    popped_pending = False
                    for idx in range(len(pending_open) - 1, -1, -1):
                        if pending_open[idx][0] == tag_name:
                            pending_open.pop(idx)
                            popped_pending = True
                            break
                    if not popped_pending:
                        for idx in range(len(open_tags) - 1, -1, -1):
                            if open_tags[idx][0] == tag_name:
                                open_tags.pop(idx)
                                break
                        buf.append(token)
                else:
                    pending_open.append((tag_name, token))
            else:
                buf.append(token)
            continue

        cost = visible_units(token) if token.startswith("<tg-emoji") else _units(html.unescape(token))
        if used + cost > limit and used > 0:
            flush()
        if pending_open:
            open_tags.extend(pending_open)
            buf.extend(raw for _, raw in pending_open)
            pending_open.clear()
        buf.append(token)
        used += cost

    if used > 0 or not parts:
        parts.append("".join(buf) + _close_tags(open_tags))
    if pending_open:
        open_tags.extend(pending_open)
    return parts or [""], open_tags


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Режет по строкам по видимому тексту UTF-16; строка длиннее лимита
    режется без разрыва HTML-тегов, многострочные теги закрываются/переоткрываются."""
    parts: list[str] = []
    current = ""
    current_units = 0
    open_tags: list[tuple[str, str]] = []
    for line in text.split("\n"):
        line_units = visible_units(line)
        if line_units > limit:
            if current:
                parts.append(current + _close_tags(open_tags))
                current = ""
                current_units = 0
            pieces, open_tags = _split_long_html_line(line, limit, open_tags)
            parts.extend(pieces[:-1])
            # Убираем закрывающие теги из хвоста, если далее продолжается текст
            tail = pieces[-1]
            closing = _close_tags(open_tags)
            if closing and tail.endswith(closing):
                tail = tail[:-len(closing)]
            current = tail
            current_units = visible_units(current)
            continue
        if current and current_units + 1 + line_units <= limit:
            current += "\n" + line
            current_units += 1 + line_units
            open_tags = _apply_tags(open_tags, line)
        else:
            if current:
                parts.append(current + _close_tags(open_tags))
            current = _reopen_tags(open_tags) + line
            current_units = line_units
            open_tags = _apply_tags(open_tags, line)
    parts.append(current + _close_tags(open_tags))
    return parts


def _section_units(section: list[str]) -> list[str]:
    """Разложить секцию на неделимые блоки; плашка-заголовок склеена с первым
    непустым блоком содержимого, чтобы никогда не остаться оторванной в конце."""
    items = [item for item in section]
    if len(items) < 2:
        return items
    first_content = next((i for i in range(1, len(items)) if items[i] != ""), None)
    if first_content is None:
        return ["\n".join(items)]
    head = "\n".join(items[:first_content + 1])
    return [head, *items[first_content + 1:]]


def render_sections(sections: list[list[str]], limit: int = TELEGRAM_LIMIT,
                    keyboard: list[list[dict]] | None = None) -> list[Message]:
    """Собрать логические секции в сообщения Telegram: секции предпочитают
    держаться целиком, плашка никогда не отрывается от первого элемента секции."""
    parts: list[str] = []
    current = ""
    current_units = 0

    def append_block(block: str, sep: str) -> None:
        nonlocal current, current_units
        block_units = visible_units(block)
        sep_units = len(sep)
        if block_units > limit:
            if current:
                parts.append(current)
                current = ""
                current_units = 0
            split_blocks = split_message(block, limit)
            parts.extend(split_blocks[:-1])
            current = split_blocks[-1]
            current_units = visible_units(current)
            return
        if current and current_units + sep_units + block_units <= limit:
            current += sep + block
            current_units += sep_units + block_units
        else:
            if current:
                parts.append(current)
            current = block
            current_units = block_units

    for section in sections:
        if not section:
            continue
        whole = "\n".join(section)
        whole_units = visible_units(whole)
        if whole_units <= limit:
            append_block(whole, "\n\n")
            continue
        for idx, unit in enumerate(_section_units(section)):
            if unit == "" and not current:
                continue
            append_block(unit, "\n\n" if idx == 0 else "\n")

    if current or not parts:
        parts.append(current)
    return [Message(part, keyboard if index == len(parts) - 1 else None)
            for index, part in enumerate(parts)]


def _messages(text: str, keyboard: list[list[dict]] | None = None) -> list[Message]:
    # Кнопки правят одно сообщение, поэтому они на последней части.
    parts = split_message(text)
    return [Message(part, keyboard if index == len(parts) - 1 else None)
            for index, part in enumerate(parts)]


# --- подпись-шапка обложки ----------------------------------------------------


def cover_caption(prefix: str, name: str, label: str | None) -> str:
    """«<b>Дайджест · МФТИ · 12–18 окт</b>» не длиннее CAPTION_LIMIT: длинное
    название режется с «…». Меряем уже экранированный HTML — видимый текст
    подписи после разбора разметки никогда не длиннее."""
    head = f"<b>{esc(prefix)} · "
    tail = f" · {esc(label)}</b>" if label else "</b>"
    room = CAPTION_LIMIT - _units(head) - _units(tail)
    if _units(esc(name)) <= room:
        return head + esc(name) + tail
    pieces, used = [], _units(ELLIPSIS)
    for char in name:  # html.escape меняет символы по одному
        piece = esc(char)
        if used + _units(piece) > room:
            break
        pieces.append(piece)
        used += _units(piece)
    return head + "".join(pieces).rstrip() + ELLIPSIS + tail


def text_only(messages: list[Message]) -> list[Message]:
    """Обложки нет (не нарисовалась или Telegram её не принял): подпись-шапка
    первого сообщения становится текстом и встаёт в начало следующей части,
    если влезает в одно сообщение, иначе уходит отдельной."""
    if not messages:
        return []
    caption, rest = Message(messages[0].text, messages[0].keyboard), list(messages[1:])
    if rest and rest[0].photo is None and \
            visible_units(caption.text) + 2 + visible_units(rest[0].text) <= TELEGRAM_LIMIT:
        return [replace(rest[0], text=f"{caption.text}\n\n{rest[0].text}"), *rest[1:]]
    return [caption, *rest]


# --- /top -------------------------------------------------------------------

def default_count(query: TopQuery) -> int:
    if query.count:
        return query.count
    return DEFAULT_COUNT_ALL if query.who == "all" else DEFAULT_COUNT


def _name(item: dict[str, Any]) -> str:
    return item.get("institutionShortName") or item.get("institutionCanonicalName") or "—"


def _rank(number: int) -> str:
    return icon(f"rank_{number}") if number <= 3 else f"{number}."


def _platform_icon(code: object) -> str:
    return icon(code) if code in PLATFORM_ORDER else esc(code or "—")


def _post_link(item: dict[str, Any]) -> str:
    """Ссылка на слове типа поста; ссылки не http(s) не рисуем — остаётся слово."""
    kind = PUBLICATION_TYPES.get(item.get("publicationType"), "пост")
    url = item.get("publicUrl")
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        return f'<a href="{esc(url)}">{kind}</a>'
    return kind


def post_head(item: dict[str, Any]) -> str:
    """Площадка нашим значком и ссылка на слове типа поста: «🔵 фото»."""
    return f"{_platform_icon(item.get('platform'))} {_post_link(item)}"


def site_line(item: dict[str, Any], site_origin: str = SITE_ORIGIN) -> str | None:
    """Отдельная строка со ссылкой на разбор поста у нас; без uuid строки нет."""
    publication = item.get("publicationId")
    if not isinstance(publication, str) or not _PUBLICATION_UUID.fullmatch(publication):
        return None
    origin = site_origin.rstrip("/")
    return f'{icon("logo")} <a href="{esc(origin)}/publications/{publication}">Разбор на сайте</a>'


ENGAGEMENT = (("reactions", ("реакция", "реакции", "реакций")),
              ("comments", ("комментарий", "комментария", "комментариев")),
              ("shares", ("репост", "репоста", "репостов")))


def engagement_line(item: dict[str, Any]) -> str | None:
    """«412 реакций · 37 комментариев · 25 репостов · 9,2 тыс. просм.»: из чего
    сложился индекс, и просмотры. Чего площадка не отдаёт, того в строке нет."""
    supported = item.get("capabilities") or {}
    parts = []
    for key, forms in ENGAGEMENT:
        value = item.get(key)
        if supported.get(key) is False or not isinstance(value, int) or isinstance(value, bool):
            continue
        # «1,2 тыс. реакций»: после «тыс.» и «млн» — всегда родительный множественного.
        word = forms[2] if value >= 1000 else plural(value, *forms)
        parts.append(f"{format_count(value)} {word}")
    if item.get("views") is not None:
        parts.append(f"{format_count(int(item['views']))} просм.")
    return " · ".join(parts) or None


def _numbers(item: dict[str, Any], views: bool) -> list[str]:
    parts = []
    if item.get("interactionIndex") is not None:
        parts.append(format_index(item["interactionIndex"]))
    if views and item.get("views") is not None:
        parts.append(f"{format_count(int(item['views']))} просм.")
    if item.get("promotion"):
        parts.append(f"{icon('promo')} продвижение")
    return parts


def _own_line(number: int, item: dict[str, Any]) -> str:
    """Строка поста одного вуза: вуз — в шапке, площадка — значком."""
    head = f"{_platform_icon(item.get('platform'))} {_rank(number)} {_post_link(item)}"
    return " · ".join([head, *_numbers(item, views=True)])


def _mixed_line(number: int, item: dict[str, Any], our_id: int | None, views: bool) -> str:
    """Строка поста среди всех вузов: место, вуз, площадка значком."""
    name = f"{_rank(number)} <b>{esc(_name(item))}</b>"
    # our_id задан только там, где мы среди других (/top все); в «Других вузах» нас нет.
    if our_id is not None and item.get("institutionLegacyId") == our_id:
        name += " (мы)"
    return " · ".join([name, post_head(item), *_numbers(item, views)])


def _mixed_list(items: list[dict[str, Any]], count: int, our_id: int | None,
                views: bool) -> list[str]:
    if not items:
        return ["Постов выше нормы за период нет."]
    lines = [_mixed_line(number, item, our_id, views) for number, item in enumerate(items[:count], 1)]
    if len(items) < count:
        lines.append(f"<i>выше нормы только {len(items)}</i>")
    return lines


def _is_above_norm(item: dict[str, Any]) -> bool:
    index = item.get("interactionIndex")
    return (
        isinstance(index, (int, float))
        and not isinstance(index, bool)
        and index >= ABOVE_NORM_MIN_INDEX
    )


def _own_list(items: list[dict[str, Any]], platform: str, count: int) -> list[str]:
    """Посты одного вуза плоским списком в порядке площадок, без подзаголовков.

    API в режиме вуза отдаёт все его посты; выше нормы считаются только посты
    с индексом не ниже ABOVE_NORM_MIN_INDEX (как на странице «Находки»).
    Площадку, где у вуза постов нет вовсе, не рисуем, если её не просили явно;
    где есть, но выше нормы ни одного — одна строка «выше нормы постов нет».
    """
    lines: list[str] = []
    wanted = PLATFORM_ORDER if platform == "all" else (platform,)
    for code in wanted:
        present = [item for item in items if item.get("platform") == code]
        if not present and platform == "all":
            continue
        above = [item for item in present if _is_above_norm(item)]
        if not above:
            lines.append(f"{icon(code)} <i>выше нормы постов нет</i>")
            continue
        lines += [_own_line(number, item) for number, item in enumerate(above[:count], 1)]
        if len(above) < count:
            lines.append(f"{icon(code)} <i>выше нормы только {len(above)}</i>")
    return lines or ["Постов выше нормы за период нет."]


def _institution_title(query: TopQuery, body: dict[str, Any]) -> str:
    for entry in body.get("institutions") or []:
        if entry.get("legacyId") == query.institution:
            return entry.get("shortName") or entry.get("canonicalName") or "вуз"
    for item in body.get("items") or []:
        if item.get("institutionLegacyId") == query.institution:
            return _name(item)
    return f"вуз №{query.institution}"


def render_top(query: TopQuery, body: dict[str, Any], our_id: int | None,
               period_label: str, author: int | None = None) -> list[Message]:
    items = list(body.get("items") or [])
    count = default_count(query)
    scope = "" if query.platform == "all" else f" · {PLATFORM_NAMES[query.platform]}"
    if query.who == "all":
        title = f"Лучшие посты всех вузов{scope}"
    elif query.who == "ours":
        title = f"Наши лучшие посты{scope}"
    else:
        title = f"Лучшие посты: {_institution_title(query, body)}{scope}"
    lines = []
    if query.unknown:
        lines.append(f"не понял: {esc(', '.join(query.unknown))} — подсказка в /help")
    lines.append(f"<b>{esc(title)} · {esc(period_label)}</b>")
    if query.suspicious:
        lines.append("<i>Включая подозрительные посты.</i>")
    lines.append("")
    if query.who == "all":
        lines += _mixed_list(items, count, our_id, views=True)
    else:
        lines += _own_list(items, query.platform, count)
    hidden = body.get("hiddenAnomalous") or 0
    if hidden > 0 and not query.suspicious:
        lines += ["", f"Скрыто подозрительных: {int(hidden)}"]
    return _messages("\n".join(lines), top_keyboard(query, author))


# --- кнопки и callback data -------------------------------------------------

def encode_callback(query: TopQuery, author: int | None = None) -> str:
    """`t|кто|площадка|период|сколько|подозрительные[|автор]`; автор — кто вызвал меню
    (id человека или, от имени чата, отрицательный id чата)."""
    if query.who == "institution":
        if query.institution is None:
            raise ValueError("для вуза нужен legacy id")
        who = f"i{query.institution}"
    else:
        who = _WHO_CODES[query.who]
    data = "|".join((
        "t", who, _PLATFORM_CODES[query.platform], _PERIOD_CODES[query.period],
        "" if query.count is None else str(query.count), "1" if query.suspicious else "0",
    ))
    if author is not None:
        if (not isinstance(author, int) or isinstance(author, bool) or author == 0
                or abs(author) >= _AUTHOR_LIMIT):
            raise ValueError("автор меню — ненулевой id Telegram")
        data += f"|{author}"
    if len(data.encode("utf-8")) > CALLBACK_LIMIT:
        raise ValueError("callback data длиннее 64 байт")
    return data


def decode_callback(data: str) -> tuple[TopQuery, int | None] | None:
    """(запрос, автор меню или None для кнопок без автора) или None для мусора."""
    match = _CALLBACK_RE.fullmatch(data) if isinstance(data, str) else None
    if match is None:
        return None
    who_code = match["who"]
    who = {"o": "ours", "a": "all"}.get(who_code, "institution")
    platform = next(key for key, code in _PLATFORM_CODES.items() if code == match["platform"])
    period = next(key for key, code in _PERIOD_CODES.items() if code == match["period"])
    query = TopQuery(
        who=who,  # type: ignore[arg-type]
        institution=int(who_code[1:]) if who == "institution" else None,
        platform=platform,  # type: ignore[arg-type]
        period=period,  # type: ignore[arg-type]
        count=int(match["count"]) if match["count"] else None,
        suspicious=match["suspicious"] == "1",
    )
    return query, int(match["author"]) if match["author"] else None


def top_keyboard(query: TopQuery, author: int | None = None) -> list[list[dict]]:
    """Кнопки под ответом: каждая даёт запрос с одним изменённым полем.
    Выбранное — «✅», остальное — «⬜» (как в «Моих уведомлениях»)."""
    base = replace(query, unknown=(), candidates=(), suggestions=())

    def button(label: str, chosen: bool, target: TopQuery) -> dict:
        return {"text": ("✅ " if chosen else "⬜ ") + label,
                "callback_data": encode_callback(target, author)}

    return [
        [button("Наши", query.who == "ours", replace(base, who="ours", institution=None)),
         button("Все вузы", query.who == "all", replace(base, who="all", institution=None))],
        # Все площадки — отмечены все четыре; нажатие оставляет одну, повторное
        # нажатие на выбранную возвращает все.
        [button(label, query.platform in ("all", code),
                replace(base, platform="all" if query.platform == code else code))
         for code, label in PLATFORM_BUTTONS],
        [button(label, query.period == code, replace(base, period=code))
         for code, label in PERIOD_BUTTONS],
        [button("Подозрительные", query.suspicious, replace(base, suspicious=not query.suspicious))],
    ]


def encode_views_callback(mode: ViewsMode, period: ViewsPeriod, author: int | None = None) -> str:
    """`v|режим|период[|автор]` для переключения графика `/views`."""
    data = f"v|{_VIEWS_MODE_CODES[mode]}|{_VIEWS_PERIOD_CODES[period]}"
    if author is not None:
        if (not isinstance(author, int) or isinstance(author, bool) or author == 0
                or abs(author) >= _AUTHOR_LIMIT):
            raise ValueError("автор меню — ненулевой id Telegram")
        data += f"|{author}"
    if len(data.encode("utf-8")) > CALLBACK_LIMIT:
        raise ValueError("callback data длиннее 64 байт")
    return data


def decode_views_callback(data: str) -> tuple[ViewsMode, ViewsPeriod, int | None] | None:
    """(режим, период, автор или None) или None для мусора."""
    match = _VIEWS_CALLBACK_RE.fullmatch(data) if isinstance(data, str) else None
    if match is None:
        return None
    mode: ViewsMode = "top5" if match["mode"] == "t" else "peers"
    period: ViewsPeriod = "7d" if match["period"] == "w" else "30d"
    return mode, period, int(match["author"]) if match["author"] else None


def views_keyboard(mode: ViewsMode, period: ViewsPeriod, author: int | None = None) -> list[list[dict]]:
    """Кнопки под графиком `/views`: режим (`Топ-5` / `Соседи`) и период (`Неделя` / `Месяц`)."""
    def button(label: str, chosen: bool, target_mode: ViewsMode, target_period: ViewsPeriod) -> dict:
        return {"text": ("✅ " if chosen else "⬜ ") + label,
                "callback_data": encode_views_callback(target_mode, target_period, author)}

    return [
        [button("Топ-5", mode == "top5", "top5", period),
         button("Соседи", mode == "peers", "peers", period)],
        [button("Неделя", period == "7d", mode, "7d"),
         button("Месяц", period == "30d", mode, "30d")],
    ]


def views_caption(mode: ViewsMode, label: str | None) -> str:
    """Подпись под графиком `/views`."""
    title = "Топ-5 вузов по просмотрам" if mode == "top5" else "Соседи по просмотрам"
    return f"<b>{esc(title)} · {esc(label)}</b>" if label else f"<b>{esc(title)}</b>"


# --- /week и дайджест -------------------------------------------------------

def _our_rows(dashboard: dict[str, Any], our_id: int) -> list[dict]:
    ours = next((str(entry["institutionId"]) for entry in dashboard.get("institutions") or []
                 if entry.get("legacyId") == our_id), None)
    if ours is None:
        return []
    return [row for row in dashboard.get("stats") or []
            if str(row.get("institutionId")) == ours and row.get("platform") in PLATFORM_ORDER]


def our_week_stats(dashboard: dict[str, Any], our_id: int) -> dict[str, dict[str, int | None]]:
    """Новые публикации и прирост по всем отслеживаемым постам из «Обзора»."""
    return {
        row["platform"]: {"posts": row["posts"], "views": row.get("viewsTotal"),
                          "reactions": row.get("reactionsTotal")}
        for row in _our_rows(dashboard, our_id)
    }


def previous_week_stats(dashboard: dict, our_id: int, snapshot: dict | None) -> dict | None:
    """Из снимка берём число постов. Старые снимки считали просмотры и реакции
    только новых публикаций, поэтому сравниваем прирост из соседних окон витрины."""
    if snapshot is None:
        return None
    rows = {r["platform"]: r for r in _our_rows(dashboard, our_id)}
    return {
        platform: {"posts": snapshot.get(platform, {}).get("posts", 0),
                   "views": rows.get(platform, {}).get("previousViewsTotal"),
                   "reactions": rows.get(platform, {}).get("previousReactionsTotal")}
        for platform in (rows.keys() | snapshot.keys()) & set(PLATFORM_ORDER)
    }


def _change(current: int, previous: int | None) -> str:
    if previous is None:
        return ""
    if previous == 0:
        return "" if current == 0 else " (раньше 0)"
    percent = (current - previous) * 100 / previous
    rounded = int(abs(percent) + 0.5)
    if rounded > 999:  # как на обложке: шестизначный процент — шум
        return " (>+999 %)"
    sign = "" if rounded == 0 else ("+" if percent > 0 else MINUS)
    return f" ({sign}{rounded} %)"


def plural(count: int, one: str, few: str, many: str) -> str:
    """«1 пост», «24 поста», «13 постов»."""
    tail = count % 100
    if 11 <= tail <= 14:
        return many
    return {1: one, 2: few, 3: few, 4: few}.get(count % 10, many)


def _stats_line(title: str, current: dict, previous: dict | None,
                have_previous: bool, *, bold_title: bool = False,
                include_views: bool = True) -> str:
    """Строка площадки или итога:
    - с просмотрами (без обложки и для «Всего:»): две короткие строки;
    - без просмотров (под обложкой, где просмотры уже нарисованы): одна короткая строка."""
    def change(key: str) -> str:
        if current[key] is None:
            return ""
        return _change(current[key], (previous or {}).get(key, 0) if have_previous else None)

    posts, reactions = current["posts"], current["reactions"]
    # «2,2 тыс. реакций»: после «тыс.» и «млн» — всегда родительный множественного.
    react_word = ("реакций" if reactions is None or reactions >= 1000
                  else plural(reactions, "реакция", "реакции", "реакций"))
    react_str = format_count(reactions) if reactions is not None else "—"
    tail = (f"{posts} {plural(posts, 'пост', 'поста', 'постов')}{change('posts')} · "
            f"{react_str} {react_word}{change('reactions')}")
    if not include_views:
        return f"{title} {tail}"
    views_str = format_count(current["views"]) if current["views"] is not None else "—"
    if bold_title:
        head = f"<b>{title} {views_str}</b> просм.{change('views')}"
    else:
        head = f"{title} <b>{views_str}</b> просм.{change('views')}"
    return f"{head}\n{tail}"


def _forecast_line(forecast: dict[str, Any] | None, our_id: int) -> str | None:
    if not forecast:
        return None
    row = next((r for r in forecast.get("rows") or [] if r.get("legacyId") == our_id), None)
    try:
        rank = round(float(row["categories"]["social"]["rank"]))
    except (TypeError, KeyError, ValueError):
        return None
    line = f"М-Рейтинг (соцсети): ≈{rank}-е"
    error = (forecast.get("errors") or {}).get("social")
    if isinstance(error, (int, float)):
        line += f" ± {int(error) if float(error).is_integer() else _decimal_comma(error)}"
    if forecast.get("early"):
        line += " — ранний прогноз, месяц только начался"
    return line


def _week_stats(current: dict, previous: dict | None, *, include_views: bool = True) -> list[str]:
    blocks: list[str] = []
    empty = {"posts": 0, "views": None, "reactions": None}
    codes = [code for code in PLATFORM_ORDER if code in current or code in (previous or {})]
    if not codes:
        blocks.append("Данных за неделю пока нет.")
    totals = [dict(empty), dict(empty)]
    for idx, code in enumerate(codes):
        if idx > 0 and include_views:
            blocks.append("")
        now, before = {**empty, **current.get(code, {})}, {**empty, **(previous or {}).get(code, {})}
        blocks.append(_stats_line(icon(code), now, before, previous is not None,
                                  include_views=include_views))
        for total, values in zip(totals, (now, before)):
            for key in empty:
                if values[key] is not None:
                    total[key] = (total[key] or 0) + values[key]
    if len(codes) > 1:
        blocks.append("")
        total_block = _stats_line("Всего:", totals[0], totals[1], previous is not None,
                                  bold_title=True, include_views=True)
        blocks.append(f"<blockquote>{total_block}</blockquote>")
    if previous is None:
        blocks.append("<i>Первая неделя наблюдений: сравнение появится через неделю.</i>")
    return blocks


def week_label(body: dict[str, Any]) -> str | None:
    """Подпись недели по `asOf` ответа API. Если нет даты, возвращает None."""
    try:
        return period_label("7d", datetime.fromisoformat(body["asOf"]))
    except (KeyError, TypeError, ValueError):
        return None


def _prepend_header(header: str, messages: list[Message]) -> list[Message]:
    """Вставить текстовую шапку в начало первого сообщения (или отдельной частью)."""
    if not messages:
        return [Message(header)]
    if visible_units(header) + 2 + visible_units(messages[0].text) <= TELEGRAM_LIMIT:
        return [replace(messages[0], text=f"{header}\n\n{messages[0].text}"), *messages[1:]]
    return [Message(header), *messages]


def render_week(current: dict, previous: dict | None, forecast: dict | None,
                our_id: int, *, cover: CoverData | None = None,
                label: str | None = None, name: str | None = None) -> list[Message]:
    # Первая строка — шапка; с обложкой её несёт подпись, а просмотры по площадкам
    # уже нарисованы на обложке, поэтому в тексте остаются активность и итог «Всего:».
    sections: list[list[str]] = [[band("band_week", "НЕДЕЛЯ"),
                                  *_week_stats(current, previous, include_views=cover is None)]]
    forecast_line = _forecast_line(forecast, our_id)
    if forecast_line:
        sections.append([band("band_forecast", "ПРОГНОЗ"), esc(forecast_line)])
    body = render_sections(sections)
    if cover is None:
        head = cover_caption("Неделя к неделе", name, label) if name else "<b>Неделя к неделе</b>"
        return _prepend_header(head, body)
    return [Message(cover_caption("Неделя к неделе", cover.title, label)), *body]


def render_digest(ours: dict, others: dict, current: dict, previous: dict | None,
                  forecast: dict | None, our_id: int, *,
                  cover: CoverData | None = None, name: str | None = None,
                  views_chart: bytes | None = None, label: str | None = None) -> list[Message]:
    """5-сообщенческий дайджест («Мы» → «Рынок»):
    1) обложка (подпись-шапка, фото подставит вызывающий);
    2) НЕДЕЛЯ + ПРОГНОЗ (с обложкой — без дубля просмотров по площадкам);
    3) НАШИ ЛУЧШИЕ;
    4) график «Топ-5 вузов по просмотрам за неделю» (если нарисован, без кнопок);
    5) ДРУГИЕ ВУЗЫ (все 10 мест вместе).
    Без обложки шапка «Дайджест · вуз · неделя» встаёт в начало сообщения НЕДЕЛЯ."""
    label = label or week_label(ours)
    foreign = [item for item in others.get("items") or []
               if item.get("institutionLegacyId") != our_id]
    head = " · ".join(esc(part) for part in (name, label) if part) or "за неделю"

    week_sections: list[list[str]] = [[band("band_week", "НЕДЕЛЯ"),
                                       *_week_stats(current, previous, include_views=cover is None)]]
    forecast_line = _forecast_line(forecast, our_id)
    if forecast_line:
        week_sections.append([band("band_forecast", "ПРОГНОЗ"), esc(forecast_line)])
    week_msgs = render_sections(week_sections)
    ours_msgs = render_sections([[band("band_ours", "НАШИ ЛУЧШИЕ"),
                                  *_own_list(list(ours.get("items") or []), "all", DEFAULT_COUNT)]])
    others_msgs = render_sections([[band("band_others", "ДРУГИЕ ВУЗЫ"),
                                    *_mixed_list(foreign, DIGEST_OTHERS_COUNT, None, views=False)]])

    messages: list[Message] = []
    if cover is not None:
        messages.append(Message(cover_caption("Дайджест", cover.title, label)))
        messages.extend(week_msgs)
    else:
        messages.extend(_prepend_header(f"<b>Дайджест · {head}</b>", week_msgs))
    messages.extend(ours_msgs)
    if views_chart is not None:
        messages.append(Message(
            "<b>Топ-5 вузов по просмотрам за неделю</b>",
            photo=views_chart,
            drop_on_photo_error=True,
        ))
    messages.extend(others_msgs)
    return messages


# --- /help ------------------------------------------------------------------

def render_help(*, alerts: bool, admin: bool) -> str:
    """HTML в стиле дайджеста. Весь текст постоянный, динамического нет —
    экранировать нечего (литералов <, > и & в нём нет)."""
    lines = [
        f"{icon('logo')} <b>m-ranked · что умеет бот</b>",
        "",
        band("band_week", "НЕДЕЛЯ"),
        "<b>/digest</b> — дайджест прямо сейчас",
        "<b>/views</b> — просмотры вузов: топ-5 и соседи",
        "<b>/week</b> — неделя к неделе и прогноз места в М-Рейтинге",
        "",
        band("band_ours", "ПОСТЫ"),
        "<b>/top</b> — лучшие посты. Слова в любом порядке, все необязательны:",
        "• кто: наши (по умолч.) · все · название вуза (например, мфти)",
        f"• площадка: {icon('telegram')} тг · {icon('vk')} вк · {icon('max')} макс"
        f" · {icon('rutube')} рутуб"
        " (можно и tg, telegram, vk, max, rutube — регистр не важен)",
        "• период: сутки · неделя (по умолч.) · месяц",
        "• сколько: число до 20",
        "Примеры: <code>/top</code> · <code>/top все тг</code> · "
        "<code>/top мфти месяц</code> · <code>/top все вк 20</code>",
    ]
    if alerts or admin:
        lines += ["", band("alert_urgent", "СЕРВЕР")]
        if alerts:
            lines.append("<b>/status</b> — главные проверки сервера и сбора")
        if admin:
            lines.append("<b>/settings</b> — наш вуз, чат, люди и подписки (только в личке)")
            lines.append("<b>/emoji</b> — id кастомных эмодзи: пришлите их вместе с командой")
    lines += ["", "<b>/id</b> — ваш Telegram ID (нужен админу, чтобы добавить вас)"]
    return "\n".join(lines)
