"""График просмотров вузов (Вариант C): чистые просмотры + штрихованные всплески.

Построен по тому же принципу, что и `telegram_bot/cover.py`:
- `views_chart_data` агрегирует ответ `/api/v1/compare/dashboard` (без новых
  запросов к API/БД) в Топ-5 + наш вуз или окно «Соседи» вокруг нашего вуза;
- `layout` — чистая геометрия «данные → прямоугольники» для тестов без рендера;
- `draw` — рисование PNG 1280×720 в Pillow под общим `cover._DRAW_LOCK`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .cover import (
    BACKGROUND,
    FONTS,
    LOGO_SIZE,
    MARGIN,
    PLATFORM_COLORS,
    SUPERSAMPLE,
    TEXT_MUTED,
    TEXT_NUMBER,
    WHITE,
    Box,
    Measure,
    _DRAW_LOCK,
    _fit,
    _hex,
    _logo,
    _mix,
)
from .render import PLATFORM_ORDER, ViewsMode, format_count

WIDTH = 1280
HEIGHT = 720
TOP_LIMIT = 5
PEERS_WINDOW = 5

HEADER_GAP = 32
LEGEND_TOP = 192
LEGEND_HEIGHT = 30
CHART_TOP = 236

TITLE_MAX = 46
TITLE_MIN = 34
TITLE_STEP = 2
SUBTITLE_SIZE = 24
LEGEND_SIZE = 20
RANK_SIZE = 24
NAME_SIZE = 25
NUMBER_SIZE = 24
BADGE_SIZE = 19
BADGE_PAD = 10
BADGE_HEIGHT = 30
BADGE_GAP = 10
BADGE_RADIUS = 8

CARD_PAD_X = 16
ACCENT_WIDTH = 5
ACCENT_INSET_Y = 8
RANK_WIDTH = 74
RANK_GAP = 10
NAME_WIDTH = 186
NAME_GAP = 14
LABEL_GAP = 16
LABEL_RESERVE = 312
BAR_HEIGHT = 38
BAR_RADIUS = 10
BAR_MIN = 10
TAIL_MIN = 8
TAIL_GAP = 2
ROW_HEIGHT = 54
ROW_GAP = 10
DIVIDER_GAP_TOP = 16
DIVIDER_HEIGHT = 2
DIVIDER_GAP_BOTTOM = 16

LEGEND_DOT_SIZE = 14
LEGEND_DOT_GAP = 9
LEGEND_ITEM_GAP = 22
LEGEND_BURST_W = 26
LEGEND_BURST_H = 18
LEGEND_BURST_LABEL = "волны и всплески"

CARD_OURS = (0x16, 0x1E, 0x2B)
ACCENT_OURS = (0x5C, 0xBC, 0xF3)
DIVIDER_COLOR = (0x26, 0x2E, 0x3A)
TEXT_NAME = (0xE6, 0xED, 0xF3)
BURST_STROKE = (0x9E, 0xA7, 0xB3)
BURST_AMBER = (0xD2, 0x99, 0x22)
AMBER_TEXT = (0xE3, 0xB3, 0x41)

PLATFORM_LABELS = {
    "telegram": "Telegram",
    "vk": "ВКонтакте",
    "max": "MAX",
    "rutube": "Rutube",
}

CHART_FONT_FILES = {
    "title": ("Geologica-Variable.ttf", "Bold"),
    "subtitle": ("Onest-Variable.ttf", "Regular"),
    "legend": ("Onest-Variable.ttf", "Regular"),
    "name": ("Onest-Variable.ttf", "Regular"),
    "name_bold": ("Onest-Variable.ttf", "SemiBold"),
    "number": ("JetBrainsMono-Variable.ttf", "Medium"),
    "badge": ("JetBrainsMono-Variable.ttf", "Medium"),
}
CHART_LINE_RATIO = {
    "title": 1.28,
    "subtitle": 1.32,
    "legend": 1.32,
    "name": 1.32,
    "name_bold": 1.32,
    "number": 1.37,
    "badge": 1.37,
}


# --- данные -------------------------------------------------------------------

@dataclass(frozen=True)
class InstitutionRow:
    rank: int
    legacy_id: int
    name: str
    clean: dict[str, int]
    excess: dict[str, int]
    is_our: bool = False

    @property
    def clean_total(self) -> int:
        return sum(self.clean.values())

    @property
    def excess_total(self) -> int:
        return sum(self.excess.values())

    @property
    def full_total(self) -> int:
        return self.clean_total + self.excess_total


@dataclass(frozen=True)
class ViewsChartData:
    title: str
    subtitle: str
    rows: list[InstitutionRow]
    extra_our: InstitutionRow | None = None


@dataclass(frozen=True)
class ViewsChartLayout:
    canvas: Box
    header: Box
    logo: Box
    legend: Box
    chart: Box
    divider: Box | None
    title: str
    title_size: int
    items: dict[str, Box]
    texts: dict[str, str] = field(default_factory=dict)


def _safe_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return max(0, int(round(value)))


def views_chart_data(
    dashboard: dict[str, Any],
    our_id: int | None,
    mode: ViewsMode,
    label: str | None,
) -> ViewsChartData | None:
    """Агрегировать `/api/v1/compare/dashboard` в данные графика (`top5` или `peers`)."""
    institutions = dashboard.get("institutions") or []
    if not institutions:
        return None

    clean_by_id: dict[str, dict[str, int]] = {}
    excess_by_id: dict[str, dict[str, int]] = {}
    for row in dashboard.get("stats") or []:
        platform = row.get("platform")
        if platform not in PLATFORM_ORDER:
            continue
        iid = str(row.get("institutionId") or "")
        if not iid:
            continue
        total = _safe_int(row.get("viewsTotal"))
        raw_adjusted = row.get("viewsAdjusted")
        if (
            raw_adjusted is None
            or isinstance(raw_adjusted, bool)
            or not isinstance(raw_adjusted, (int, float))
            or not math.isfinite(raw_adjusted)
        ):
            clean = total
        else:
            clean = min(total, max(0, int(round(raw_adjusted))))
        excess = max(0, total - clean)
        clean_map = clean_by_id.setdefault(iid, {})
        excess_map = excess_by_id.setdefault(iid, {})
        clean_map[platform] = clean_map.get(platform, 0) + clean
        excess_map[platform] = excess_map.get(platform, 0) + excess

    candidates: list[tuple[int, int, str, int, dict[str, int], dict[str, int]]] = []
    for entry in institutions:
        iid = str(entry.get("institutionId") or "")
        legacy_id = entry.get("legacyId")
        if not iid or isinstance(legacy_id, bool) or not isinstance(legacy_id, int):
            continue
        clean = {p: clean_by_id.get(iid, {}).get(p, 0) for p in PLATFORM_ORDER}
        excess = {p: excess_by_id.get(iid, {}).get(p, 0) for p in PLATFORM_ORDER}
        clean_total = sum(clean.values())
        full_total = clean_total + sum(excess.values())
        if full_total == 0 and legacy_id != our_id:
            continue
        name = entry.get("shortName") or entry.get("name") or f"вуз №{legacy_id}"
        candidates.append((clean_total, full_total, name, legacy_id, clean, excess))

    if not any(full_total > 0 for _, full_total, *_ in candidates):
        return None

    candidates.sort(key=lambda item: (-item[0], -item[1], item[2].casefold(), item[3]))
    ranked = [
        InstitutionRow(
            rank=index,
            legacy_id=legacy_id,
            name=name,
            clean=clean,
            excess=excess,
            is_our=(our_id is not None and legacy_id == our_id),
        )
        for index, (_, _, name, legacy_id, clean, excess) in enumerate(candidates, 1)
    ]

    our_index = next((i for i, row in enumerate(ranked) if row.is_our), None)
    subtitle = f"{label} · 4 соцсети" if label else "4 соцсети"

    if mode == "peers" and our_index is not None:
        window = min(PEERS_WINDOW, len(ranked))
        half = window // 2
        start = max(0, min(our_index - half, len(ranked) - window))
        rows = ranked[start:start + window]
        return ViewsChartData("Соседи по просмотрам", subtitle, rows, None)

    top_rows = ranked[:TOP_LIMIT]
    extra_our = ranked[our_index] if (our_index is not None and our_index >= TOP_LIMIT) else None
    title = "Топ-5 вузов по просмотрам" if mode == "top5" else "Соседи по просмотрам"
    return ViewsChartData(title, subtitle, top_rows, extra_our)


# --- шрифты -------------------------------------------------------------------

def chart_line_height(font_key: str, size: int) -> int:
    return math.ceil(size * CHART_LINE_RATIO[font_key])


@lru_cache(maxsize=32)
def load_chart_font(font_key: str, size: int) -> ImageFont.FreeTypeFont:
    name, instance = CHART_FONT_FILES[font_key]
    font = ImageFont.truetype(str(FONTS / name), size)
    font.set_variation_by_name(instance)
    return font


def chart_measure(text: str, font_key: str, size: int) -> int:
    return math.ceil(load_chart_font(font_key, size).getlength(text))


# --- раскладка ----------------------------------------------------------------

def _title(text: str, width: int, measure: Measure) -> tuple[str, int]:
    for size in range(TITLE_MAX, TITLE_MIN - 1, -TITLE_STEP):
        if measure(text, "title", size) <= width:
            return text, size
    return _fit(text, "title", TITLE_MIN, width, measure), TITLE_MIN


def _bar_widths(clean_total: int, excess_total: int, peak: int, max_w: int) -> tuple[int, int]:
    """(ширина чистой полосы, ширина хвоста всплесков), суммарно + зазор <= max_w."""
    full_total = clean_total + excess_total
    if full_total <= 0 or peak <= 0 or max_w <= 0:
        return 0, 0
    full_w = min(max_w, max(BAR_MIN, round(full_total * max_w / peak)))
    if excess_total == 0:
        return full_w, 0
    if clean_total == 0:
        return 0, full_w

    clean_w = max(BAR_MIN, round(clean_total * max_w / peak))
    tail_w = max(TAIL_MIN, full_w - clean_w - TAIL_GAP)
    overflow = clean_w + TAIL_GAP + tail_w - max_w
    if overflow > 0:
        # Ужимаем более широкую часть, сохраняя обе видимыми.
        if clean_w >= tail_w:
            shrink = min(overflow, max(0, clean_w - BAR_MIN))
            clean_w -= shrink
            overflow -= shrink
        if overflow > 0:
            tail_w = max(1, tail_w - overflow)
            overflow = clean_w + TAIL_GAP + tail_w - max_w
        if overflow > 0:
            clean_w = max(1, clean_w - overflow)
    return clean_w, tail_w


def _layout_legend(legend: Box, measure: Measure) -> tuple[dict[str, Box], dict[str, str]]:
    items: dict[str, Box] = {}
    texts: dict[str, str] = {}
    lh = min(legend.h, chart_line_height("legend", LEGEND_SIZE))
    label_y = legend.y + (legend.h - lh) // 2
    dot_y = legend.y + (legend.h - LEGEND_DOT_SIZE) // 2
    lx = legend.x

    for platform in PLATFORM_ORDER:
        label = PLATFORM_LABELS[platform]
        lw = measure(label, "legend", LEGEND_SIZE)
        need = LEGEND_DOT_SIZE + LEGEND_DOT_GAP + lw
        if lx + need > legend.right:
            break
        items[f"legend_dot:{platform}"] = Box(lx, dot_y, LEGEND_DOT_SIZE, LEGEND_DOT_SIZE)
        lx += LEGEND_DOT_SIZE + LEGEND_DOT_GAP
        items[f"legend_label:{platform}"] = Box(lx, label_y, lw, lh)
        texts[f"legend_label:{platform}"] = label
        lx += lw + LEGEND_ITEM_GAP

    burst_w = measure(LEGEND_BURST_LABEL, "legend", LEGEND_SIZE)
    burst_need = LEGEND_BURST_W + LEGEND_DOT_GAP + burst_w
    if lx + burst_need <= legend.right:
        items["legend_dot:burst"] = Box(lx, legend.y + (legend.h - LEGEND_BURST_H) // 2,
                                        LEGEND_BURST_W, LEGEND_BURST_H)
        lx += LEGEND_BURST_W + LEGEND_DOT_GAP
        items["legend_label:burst"] = Box(lx, label_y, burst_w, lh)
        texts["legend_label:burst"] = LEGEND_BURST_LABEL
    return items, texts


def _layout_row(
    key: str,
    row: InstitutionRow,
    y: int,
    chart: Box,
    peak: int,
    measure: Measure,
) -> tuple[dict[str, Box], dict[str, str]]:
    items: dict[str, Box] = {}
    texts: dict[str, str] = {}

    if row.is_our:
        items[f"card:{key}"] = Box(chart.x, y, chart.w, ROW_HEIGHT)
        items[f"accent:{key}"] = Box(chart.x, y + ACCENT_INSET_Y, ACCENT_WIDTH,
                                     ROW_HEIGHT - 2 * ACCENT_INSET_Y)

    rank_x = chart.x + CARD_PAD_X
    rank_text = f"#{row.rank}"
    rank_w = min(RANK_WIDTH, measure(rank_text, "number", RANK_SIZE))
    rank_h = min(ROW_HEIGHT, chart_line_height("number", RANK_SIZE))
    items[f"rank:{key}"] = Box(rank_x, y + (ROW_HEIGHT - rank_h) // 2, rank_w, rank_h)
    texts[f"rank:{key}"] = rank_text

    name_x = rank_x + RANK_WIDTH + RANK_GAP
    name_font_key = "name_bold" if row.is_our else "name"
    fitted_name = _fit(row.name, name_font_key, NAME_SIZE, NAME_WIDTH, measure)
    name_w = min(NAME_WIDTH, measure(fitted_name, name_font_key, NAME_SIZE))
    name_h = min(ROW_HEIGHT, chart_line_height(name_font_key, NAME_SIZE))
    items[f"name:{key}"] = Box(name_x, y + (ROW_HEIGHT - name_h) // 2, name_w, name_h)
    texts[f"name:{key}"] = fitted_name

    bar_x = name_x + NAME_WIDTH + NAME_GAP
    content_right = chart.right - CARD_PAD_X
    bar_max_w = max(BAR_MIN + TAIL_GAP + TAIL_MIN, content_right - LABEL_RESERVE - LABEL_GAP - bar_x)
    clean_w, tail_w = _bar_widths(row.clean_total, row.excess_total, peak, bar_max_w)
    bar_y = y + (ROW_HEIGHT - BAR_HEIGHT) // 2

    bar_end = bar_x
    if clean_w > 0:
        items[f"bar:{key}"] = Box(bar_x, bar_y, clean_w, BAR_HEIGHT)
        bar_end = bar_x + clean_w
    if tail_w > 0:
        tx = bar_end + TAIL_GAP if clean_w > 0 else bar_x
        items[f"tail:{key}"] = Box(tx, bar_y, tail_w, BAR_HEIGHT)
        bar_end = tx + tail_w

    label_x = bar_end + LABEL_GAP if bar_end > bar_x else bar_x
    label_text = format_count(row.clean_total)
    avail_label = max(0, content_right - label_x)
    label_w = min(avail_label, measure(label_text, "number", NUMBER_SIZE))
    label_h = min(ROW_HEIGHT, chart_line_height("number", NUMBER_SIZE))
    items[f"label:{key}"] = Box(label_x, y + (ROW_HEIGHT - label_h) // 2, label_w, label_h)
    texts[f"label:{key}"] = label_text

    if row.excess_total > 0:
        badge_text = f"+{format_count(row.excess_total)}"
        badge_w = measure(badge_text, "badge", BADGE_SIZE) + 2 * BADGE_PAD
        badge_x = label_x + label_w + BADGE_GAP
        if badge_x + badge_w <= content_right:
            items[f"badge:{key}"] = Box(badge_x, y + (ROW_HEIGHT - BADGE_HEIGHT) // 2,
                                        badge_w, BADGE_HEIGHT)
            texts[f"badge:{key}"] = badge_text

    return items, texts


def layout(data: ViewsChartData, measure: Measure) -> ViewsChartLayout:
    canvas = Box(0, 0, WIDTH, HEIGHT)
    logo_w, logo_h = LOGO_SIZE
    logo = Box(WIDTH - MARGIN - logo_w, MARGIN, logo_w, logo_h)
    header = Box(MARGIN, MARGIN, logo.x - HEADER_GAP - MARGIN, logo_h)
    legend = Box(MARGIN, LEGEND_TOP, WIDTH - 2 * MARGIN, LEGEND_HEIGHT)
    chart = Box(MARGIN, CHART_TOP, WIDTH - 2 * MARGIN, HEIGHT - MARGIN - CHART_TOP)

    items: dict[str, Box] = {}
    texts: dict[str, str] = {}

    title, title_size = _title(data.title, header.w, measure)
    title_h = chart_line_height("title", title_size)
    items["title"] = Box(header.x, header.y, measure(title, "title", title_size), title_h)
    texts["title"] = title

    subtitle = _fit(data.subtitle, "subtitle", SUBTITLE_SIZE, header.w, measure)
    subtitle_h = chart_line_height("subtitle", SUBTITLE_SIZE)
    items["subtitle"] = Box(header.x, header.bottom - subtitle_h,
                            measure(subtitle, "subtitle", SUBTITLE_SIZE), subtitle_h)
    texts["subtitle"] = subtitle

    leg_items, leg_texts = _layout_legend(legend, measure)
    items.update(leg_items)
    texts.update(leg_texts)

    rows = list(data.rows[:TOP_LIMIT])
    all_rows = rows + ([data.extra_our] if data.extra_our is not None else [])
    peak = max((r.full_total for r in all_rows), default=0)

    total_h = len(rows) * ROW_HEIGHT + max(0, len(rows) - 1) * ROW_GAP
    if data.extra_our is not None:
        total_h += DIVIDER_GAP_TOP + DIVIDER_HEIGHT + DIVIDER_GAP_BOTTOM + ROW_HEIGHT
    y = chart.y + max(0, (chart.h - total_h) // 2)

    for idx, row in enumerate(rows):
        row_items, row_texts = _layout_row(f"r{idx}", row, y, chart, peak, measure)
        items.update(row_items)
        texts.update(row_texts)
        y += ROW_HEIGHT + ROW_GAP

    divider: Box | None = None
    if data.extra_our is not None:
        div_y = y - ROW_GAP + DIVIDER_GAP_TOP
        divider = Box(chart.x + CARD_PAD_X, div_y, chart.w - 2 * CARD_PAD_X, DIVIDER_HEIGHT)
        extra_y = div_y + DIVIDER_HEIGHT + DIVIDER_GAP_BOTTOM
        extra_items, extra_texts = _layout_row("our", data.extra_our, extra_y, chart, peak, measure)
        items.update(extra_items)
        texts.update(extra_texts)

    return ViewsChartLayout(canvas, header, logo, legend, chart, divider, title, title_size, items, texts)


# --- рисование ----------------------------------------------------------------

@lru_cache(maxsize=64)
def _pill_mask(w: int, h: int, radius: int, left_round: bool, right_round: bool) -> Image.Image:
    big = Image.new("L", (w * SUPERSAMPLE, h * SUPERSAMPLE), 0)
    r = min(radius, w // 2, h // 2) * SUPERSAMPLE
    big_w, big_h = w * SUPERSAMPLE, h * SUPERSAMPLE
    pen = ImageDraw.Draw(big)
    pen.rounded_rectangle((0, 0, big_w - 1, big_h - 1), radius=r, fill=255)
    if not left_round and r > 0:
        pen.rectangle((0, 0, r, big_h - 1), fill=255)
    if not right_round and r > 0:
        pen.rectangle((big_w - 1 - r, 0, big_w - 1, big_h - 1), fill=255)
    return big.resize((w, h), Image.LANCZOS)


def _paste_pill(image: Image.Image, box: Box, radius: int, fill: tuple[int, int, int]) -> None:
    if box.w > 0 and box.h > 0:
        image.paste(fill, (box.x, box.y), _pill_mask(box.w, box.h, radius, True, True))


def _segment_widths(total_w: int, values: dict[str, int]) -> tuple[list[tuple[str, int]], int]:
    non_zero = [(p, values.get(p, 0)) for p in PLATFORM_ORDER if values.get(p, 0) > 0]
    if not non_zero or total_w <= 0:
        return [], 0
    total_val = sum(v for _, v in non_zero)
    gap = 2 if total_w >= 24 else 0
    avail = total_w - gap * (len(non_zero) - 1)
    if avail <= len(non_zero):
        gap = 0
        avail = total_w
    raw = [avail * v / total_val for _, v in non_zero]
    min_seg = 4 if avail >= 4 * len(non_zero) else 1
    widths = [max(min_seg, int(math.floor(r))) for r in raw]
    diff = sum(widths) - avail
    if diff > 0:
        for _ in range(diff):
            idx = max(range(len(widths)), key=lambda i: widths[i])
            if widths[idx] > 1:
                widths[idx] -= 1
    elif diff < 0:
        order = sorted(range(len(raw)), key=lambda i: raw[i] - math.floor(raw[i]), reverse=True)
        for i in order[:-diff]:
            widths[i] += 1
    return [(p, w) for (p, _), w in zip(non_zero, widths)], gap


def _draw_clean_bar(
    image: Image.Image,
    box: Box,
    values: dict[str, int],
    bg: tuple[int, int, int],
    *,
    has_tail: bool,
) -> None:
    segs, gap = _segment_widths(box.w, values)
    if not segs:
        return
    bar_img = Image.new("RGB", (box.w, box.h), bg)
    pen = ImageDraw.Draw(bar_img)
    cx = 0
    for platform, sw in segs:
        pen.rectangle((cx, 0, cx + sw - 1, box.h - 1), fill=_hex(PLATFORM_COLORS[platform]))
        cx += sw + gap
    image.paste(bar_img, (box.x, box.y), _pill_mask(box.w, box.h, BAR_RADIUS, True, not has_tail))


def _draw_burst_tail(
    image: Image.Image,
    box: Box,
    values: dict[str, int],
    bg: tuple[int, int, int],
    *,
    left_round: bool = False,
) -> None:
    if box.w <= 1 or box.h <= 1:
        return
    segs, gap = _segment_widths(box.w, values)
    if not segs:
        segs, gap = [("telegram", box.w)], 0
    scale = 2
    big_w, big_h = box.w * scale, box.h * scale
    tail = Image.new("RGB", (big_w, big_h), bg)
    pen = ImageDraw.Draw(tail)
    cx = 0
    for platform, sw in segs:
        fill = _mix(bg, _hex(PLATFORM_COLORS[platform]), 0.28)
        pen.rectangle((cx * scale, 0, (cx + sw) * scale - 1, big_h - 1), fill=fill)
        cx += sw + gap
    step = 10 * scale
    for start in range(-big_h, big_w + big_h, step):
        pen.line((start, big_h, start + big_h, 0), fill=bg, width=3 * scale)
    small = tail.resize((box.w, box.h), Image.LANCZOS)
    pen2 = ImageDraw.Draw(small)
    dash, gap_len = 6, 4
    pos = 1
    while pos < box.w - 3:
        end = min(pos + dash, box.w - 2)
        pen2.rectangle((pos, 0, end, 1), fill=BURST_STROKE)
        pen2.rectangle((pos, box.h - 2, end, box.h - 1), fill=BURST_STROKE)
        pos += dash + gap_len
    if box.h >= 6:
        pen2.rectangle((box.w - 2, 2, box.w - 1, box.h - 3), fill=BURST_STROKE)
    image.paste(small, (box.x, box.y), _pill_mask(box.w, box.h, BAR_RADIUS, left_round, True))


def _draw_text(
    pen: ImageDraw.ImageDraw,
    box: Box,
    text: str,
    font_key: str,
    size: int,
    fill: tuple[int, int, int],
    *,
    caps: bool,
) -> None:
    if not text:
        return
    font = load_chart_font(font_key, size)
    if caps:
        cap = -font.getbbox("H", anchor="ls")[1]
        baseline = box.y + (box.h + cap) / 2
    else:
        ascent, descent = font.getmetrics()
        baseline = box.y + (box.h - (ascent + descent)) / 2 + ascent
    pen.text((box.x, round(baseline)), text, font=font, fill=fill, anchor="ls")


def draw(data: ViewsChartData) -> bytes:
    """PNG графика 1280×720 в стиле Вариант C по раскладке `layout`."""
    with _DRAW_LOCK:
        result = layout(data, chart_measure)
        image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
        pen = ImageDraw.Draw(image)

        logo = _logo()
        image.paste(logo, (result.logo.x, result.logo.y), logo)

        _draw_text(pen, result.items["title"], result.texts["title"], "title",
                   result.title_size, WHITE, caps=False)
        _draw_text(pen, result.items["subtitle"], result.texts["subtitle"], "subtitle",
                   SUBTITLE_SIZE, TEXT_MUTED, caps=False)

        for name, box in result.items.items():
            if name.startswith("legend_dot:"):
                platform = name.partition(":")[2]
                if platform == "burst":
                    _draw_burst_tail(image, box, {"telegram": 1, "vk": 1}, BACKGROUND, left_round=True)
                else:
                    _paste_pill(image, box, box.h // 2, _hex(PLATFORM_COLORS[platform]))
            elif name.startswith("legend_label:"):
                _draw_text(pen, box, result.texts[name], "legend", LEGEND_SIZE, TEXT_MUTED, caps=False)

        if result.divider is not None:
            d = result.divider
            pen.rectangle((d.x, d.y, d.right - 1, d.bottom - 1), fill=DIVIDER_COLOR)

        rows_by_key: dict[str, InstitutionRow] = {
            f"r{idx}": row for idx, row in enumerate(data.rows[:TOP_LIMIT])
        }
        if data.extra_our is not None:
            rows_by_key["our"] = data.extra_our

        for key, row in rows_by_key.items():
            bg = CARD_OURS if row.is_our else BACKGROUND
            card = result.items.get(f"card:{key}")
            if card is not None:
                _paste_pill(image, card, 12, CARD_OURS)
            accent = result.items.get(f"accent:{key}")
            if accent is not None:
                _paste_pill(image, accent, 3, ACCENT_OURS)

            _draw_text(pen, result.items[f"rank:{key}"], result.texts[f"rank:{key}"],
                       "number", RANK_SIZE, ACCENT_OURS if row.is_our else TEXT_MUTED, caps=True)
            _draw_text(pen, result.items[f"name:{key}"], result.texts[f"name:{key}"],
                       "name_bold" if row.is_our else "name", NAME_SIZE,
                       WHITE if row.is_our else TEXT_NAME, caps=False)

            bar = result.items.get(f"bar:{key}")
            tail = result.items.get(f"tail:{key}")
            if bar is not None:
                _draw_clean_bar(image, bar, row.clean, bg, has_tail=tail is not None)
            if tail is not None:
                _draw_burst_tail(image, tail, row.excess, bg, left_round=bar is None)

            _draw_text(pen, result.items[f"label:{key}"], result.texts[f"label:{key}"],
                       "number", NUMBER_SIZE, WHITE if row.is_our else TEXT_NUMBER, caps=True)

            badge = result.items.get(f"badge:{key}")
            if badge is not None:
                _paste_pill(image, badge, BADGE_RADIUS, _mix(bg, BURST_AMBER, 0.18))
                inner_badge = Box(badge.x + BADGE_PAD, badge.y, badge.w - 2 * BADGE_PAD, badge.h)
                _draw_text(pen, inner_badge, result.texts[f"badge:{key}"],
                           "badge", BADGE_SIZE, AMBER_TEXT, caps=True)

        out = BytesIO()
        image.save(out, format="PNG", optimize=True)
        return out.getvalue()
