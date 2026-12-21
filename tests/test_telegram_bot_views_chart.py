"""График просмотров вузов (Вариант C): данные, раскладка зон и рендер PNG."""
from __future__ import annotations

import random
from io import BytesIO

import pytest
from PIL import Image

from telegram_bot import views_chart
from telegram_bot.cover import LOGO_SIZE, MARGIN, Box
from telegram_bot.views_chart import (
    HEIGHT,
    WIDTH,
    InstitutionRow,
    ViewsChartData,
    chart_measure,
    draw,
    layout,
    views_chart_data,
)

PLATFORMS = ("telegram", "vk", "max", "rutube")


def _make_dashboard(entries: list[tuple[int, str, dict[str, tuple[int, int | None]]]]) -> dict:
    """entries: [(legacy_id, short_name, {platform: (viewsTotal, viewsAdjusted)})]."""
    institutions = []
    stats = []
    for legacy_id, name, by_platform in entries:
        iid = f"00000000-0000-0000-0000-{legacy_id:012d}"
        institutions.append({
            "institutionId": iid,
            "legacyId": legacy_id,
            "name": f"Университет {name}",
            "shortName": name,
        })
        for platform, (total, adjusted) in by_platform.items():
            row = {
                "institutionId": iid,
                "platform": platform,
                "viewsTotal": total,
            }
            if adjusted is not None:
                row["viewsAdjusted"] = adjusted
            stats.append(row)
    return {"institutions": institutions, "stats": stats}


# --- агрегация и ранжирование ------------------------------------------------

def test_views_chart_data_aggregates_clean_and_excess_and_clamps_corrupt_values() -> None:
    dashboard = _make_dashboard([
        (1, "Альфа", {
            "telegram": (100_000, 80_000),
            "vk": (50_000, 60_000),       # viewsAdjusted > viewsTotal -> clamp to total
            "max": (20_000, -500),        # negative viewsAdjusted -> clamp to 0
            "rutube": (10_000, None),     # missing viewsAdjusted -> fallback to total
            "all": (999_999, 999_999),    # summary row must be ignored
        }),
    ])
    data = views_chart_data(dashboard, 1, "top5", "1–7 дек")
    assert data is not None
    assert len(data.rows) == 1
    row = data.rows[0]
    assert row.rank == 1 and row.is_our is True
    assert row.clean == {"telegram": 80_000, "vk": 50_000, "max": 0, "rutube": 10_000}
    assert row.excess == {"telegram": 20_000, "vk": 0, "max": 20_000, "rutube": 0}
    assert row.clean_total == 140_000
    assert row.excess_total == 40_000
    assert row.full_total == 180_000


def test_views_chart_ranks_by_growth_including_waves_only_once() -> None:
    dashboard = _make_dashboard([
        (1, "Вуз А", {"vk": (1_500_000, 100_000), "telegram": (70_000, 70_000)}),
        (2, "Вуз Б", {"vk": (1_100_000, 1_100_000)}),
    ])
    data = views_chart_data(dashboard, 2, "top5", "14 дек 10:00 – 21 дек 10:00 мск")
    assert data is not None
    assert [r.legacy_id for r in data.rows] == [1, 2]
    assert data.rows[0].full_total == 1_570_000
    result = assert_zones(data)
    assert result.texts["label:r0"] == "1,6 млн"
    assert result.texts["badge:r0"] == "≈1,4 млн"


def test_views_chart_data_clamps_non_finite_values() -> None:
    dashboard = _make_dashboard([
        (1, "Альфа", {
            "telegram": (100_000, float("nan")),
            "vk": (float("inf"), 10_000),
        }),
    ])
    data = views_chart_data(dashboard, 1, "top5", "1–7 дек")
    assert data is not None
    assert data.rows[0].clean == {"telegram": 100_000, "vk": 0, "max": 0, "rutube": 0}
    assert data.rows[0].excess == {"telegram": 0, "vk": 0, "max": 0, "rutube": 0}


def test_views_chart_data_top5_outside_and_inside() -> None:
    entries = [
        (i, f"Вуз-{i}", {"telegram": (100_000 * (10 - i), 90_000 * (10 - i))})
        for i in range(1, 9)
    ]
    dashboard = _make_dashboard(entries)

    # Наш вуз #7 — вне Топ-5 -> появляется 6-й строкой extra_our.
    outside = views_chart_data(dashboard, 7, "top5", "1–7 дек")
    assert outside is not None
    assert [r.rank for r in outside.rows] == [1, 2, 3, 4, 5]
    assert all(not r.is_our for r in outside.rows)
    assert outside.extra_our is not None
    assert outside.extra_our.rank == 7 and outside.extra_our.legacy_id == 7 and outside.extra_our.is_our

    # Наш вуз #3 — внутри Топ-5 -> выделен без дублирования extra_our.
    inside = views_chart_data(dashboard, 3, "top5", "1–7 дек")
    assert inside is not None
    assert [r.rank for r in inside.rows] == [1, 2, 3, 4, 5]
    assert inside.extra_our is None
    assert [r.is_our for r in inside.rows] == [False, False, True, False, False]

    # Пустой дашборд -> None.
    assert views_chart_data({"institutions": [], "stats": []}, 1, "top5", None) is None


def test_views_chart_data_peers_window_middle_top_bottom() -> None:
    entries = [
        (i, f"Вуз-{i}", {"telegram": (10_000 * (12 - i), 10_000 * (12 - i))})
        for i in range(1, 11)
    ]
    dashboard = _make_dashboard(entries)

    mid = views_chart_data(dashboard, 6, "peers", "1–7 дек")
    assert mid is not None and mid.extra_our is None
    assert [r.rank for r in mid.rows] == [4, 5, 6, 7, 8]
    assert mid.rows[2].is_our and mid.rows[2].legacy_id == 6

    top = views_chart_data(dashboard, 1, "peers", "1–7 дек")
    assert top is not None
    assert [r.rank for r in top.rows] == [1, 2, 3, 4, 5]
    assert top.rows[0].is_our

    bottom = views_chart_data(dashboard, 10, "peers", "1–7 дек")
    assert bottom is not None
    assert [r.rank for r in bottom.rows] == [6, 7, 8, 9, 10]
    assert bottom.rows[-1].is_our

    # Если наш вуз не найден -> фолбэк на Топ-5.
    fallback = views_chart_data(dashboard, 999, "peers", "1–7 дек")
    assert fallback is not None
    assert [r.rank for r in fallback.rows] == [1, 2, 3, 4, 5]


# --- геометрия раскладки -----------------------------------------------------

def _inner() -> Box:
    return Box(MARGIN, MARGIN, WIDTH - 2 * MARGIN, HEIGHT - 2 * MARGIN)


def _card_owns(card_name: str, other_name: str) -> bool:
    if not card_name.startswith("card:"):
        return False
    row_id = card_name.partition(":")[2]
    kind, _, other_id = other_name.partition(":")
    return other_id == row_id and kind in {"accent", "rank", "name", "bar", "tail", "label", "badge"}


def assert_zones(data: ViewsChartData, measure=chart_measure) -> views_chart.ViewsChartLayout:
    result = layout(data, measure)
    inner = _inner()
    assert result.canvas == Box(0, 0, WIDTH, HEIGHT)
    assert result.logo.inside(inner)
    assert (result.logo.w, result.logo.h) == LOGO_SIZE
    assert not result.logo.intersects(result.header)
    assert not result.logo.intersects(result.chart)
    assert not result.header.intersects(result.legend)
    assert not result.legend.intersects(result.chart)
    assert not result.header.intersects(result.chart)
    if result.divider is not None:
        assert result.divider.inside(result.chart)

    for name, box in result.items.items():
        assert box.w >= 0 and box.h > 0, (name, box)
        assert box.inside(inner), (name, box)
        if name in {"title", "subtitle"}:
            assert box.inside(result.header), (name, box)
        elif name.startswith(("legend_dot:", "legend_label:")):
            assert box.inside(result.legend), (name, box)
        else:
            assert box.inside(result.chart), (name, box)
            if result.divider is not None:
                assert not box.intersects(result.divider), (name, box, result.divider)

    names = sorted(result.items)
    for i, first in enumerate(names):
        for second in names[i + 1:]:
            a, b = result.items[first], result.items[second]
            if _card_owns(first, second):
                assert b.inside(a), (first, a, second, b)
                continue
            if _card_owns(second, first):
                assert a.inside(b), (first, a, second, b)
                continue
            assert not a.intersects(b), (first, a, second, b)

    text_keys = {
        n for n in result.items
        if n in {"title", "subtitle"} or n.startswith(("legend_label:", "rank:", "name:", "label:", "badge:"))
    }
    assert set(result.texts) == text_keys
    return result


def _row(rank: int, name: str, clean: dict[str, int], excess: dict[str, int] | None = None, *, is_our: bool = False) -> InstitutionRow:
    return InstitutionRow(rank, rank, name, clean, excess or {}, is_our)


def test_layout_geometry_invariants_extremes_and_random() -> None:
    long_name = "Федеральное государственное автономное образовательное учреждение " * 4
    extremes = [
        ViewsChartData(
            "Топ-5 вузов по просмотрам",
            "1–7 дек · 4 соцсети",
            [
                _row(1, long_name[:200], {"telegram": 2_400_000, "vk": 890_000, "max": 210_000, "rutube": 95_000}),
                _row(2, "ВШЭ", {"telegram": 10_000}, {"vk": 10_000_000}),
                _row(3, "СПбГУ", {"vk": 1_500_000}),
                _row(4, "УрФУ", {"telegram": 410_000, "vk": 680_000}, {"vk": 290_000, "max": 50_000}),
                _row(5, "ИТМО", {"telegram": 590_000, "vk": 390_000}, {"telegram": 85_000}),
            ],
            _row(142, "МФТИ", {"telegram": 0, "vk": 0, "max": 0, "rutube": 0}, {}, is_our=True),
        ),
        ViewsChartData(
            "Соседи по просмотрам",
            "1–30 ноя · 4 соцсети",
            [
                _row(98, "Вуз 98", {"telegram": 500_000, "vk": 200_000}, {"vk": 100_000}),
                _row(99, "Вуз 99", {"telegram": 450_000}),
                _row(100, "Наш длинный университет имени Ломоносова", {"telegram": 300_000, "max": 50_000}, {"telegram": 40_000}, is_our=True),
                _row(101, "Вуз 101", {"rutube": 250_000}),
                _row(102, "Вуз 102", {"vk": 120_000}),
            ],
            None,
        ),
    ]
    for data in extremes:
        assert_zones(data)

    # Худший по ширине подписей случай: «999,9 тыс.» + плашка «≈999,8 тыс.» на самой длинной полосе.
    tight = ViewsChartData(
        "Топ-5 вузов по просмотрам",
        "1–7 дек · 4 соцсети",
        [_row(1, "Ш" * 40, {"telegram": 100}, {"vk": 999_800}, is_our=True)],
        None,
    )
    tight_layout = assert_zones(tight)
    assert "badge:r0" in tight_layout.items
    assert tight_layout.texts["label:r0"] == "999,9 тыс."
    assert tight_layout.texts["badge:r0"] == "≈999,8 тыс."

    # 50 случайных наборов.
    for seed in range(50):
        rng = random.Random(seed)
        rows = []
        our_idx = rng.randint(0, 6)
        for idx in range(5):
            clean = {p: rng.choice((0, rng.randint(1, 50_000), rng.randint(100_000, 5_000_000)))
                     for p in PLATFORMS}
            excess = {p: rng.choice((0, 0, rng.randint(1, 2_000_000))) for p in PLATFORMS}
            name = "В" * rng.randint(2, 45)
            rows.append(_row(idx + 1, name, clean, excess, is_our=(idx == our_idx)))
        extra = None
        if our_idx >= 5:
            extra = _row(
                rng.randint(6, 250),
                "Наш Вуз " + "Я" * rng.randint(0, 30),
                {p: rng.choice((0, rng.randint(100, 300_000))) for p in PLATFORMS},
                {p: rng.choice((0, rng.randint(0, 100_000))) for p in PLATFORMS},
                is_our=True,
            )
        assert_zones(ViewsChartData("Топ-5 вузов по просмотрам", "1–7 дек · 4 соцсети", rows, extra))


def test_text_boxes_hold_real_font_lines() -> None:
    checks = [("title", s) for s in range(34, 48, 2)] + [
        ("subtitle", 24), ("legend", 20), ("name", 25), ("name_bold", 25), ("number", 24), ("badge", 19),
    ]
    for key, size in checks:
        font = views_chart.load_chart_font(key, size)
        ascent, descent = font.getmetrics()
        assert ascent + descent <= views_chart.chart_line_height(key, size), (key, size)


def test_draw_produces_valid_1280x720_png_for_top5_and_peers() -> None:
    dashboard = _make_dashboard([
        (1, "МГУ", {"telegram": (1_240_000, 1_240_000), "vk": (890_000, 890_000)}),
        (2, "ВШЭ", {"telegram": (1_120_000, 980_000), "vk": (1_120_000, 640_000)}),
        (3, "СПбГУ", {"telegram": (620_000, 620_000), "vk": (710_000, 710_000)}),
        (4, "УрФУ", {"telegram": (410_000, 410_000), "vk": (970_000, 680_000), "max": (170_000, 120_000)}),
        (5, "ИТМО", {"telegram": (675_000, 590_000), "vk": (390_000, 390_000), "rutube": (52_000, 52_000)}),
        (6, "МФТИ", {"telegram": (215_000, 215_000), "vk": (183_000, 128_000), "max": (34_000, 34_000)}),
    ])
    for mode, our_id in (("top5", 6), ("top5", 2), ("peers", 6)):
        data = views_chart_data(dashboard, our_id, mode, "1–7 дек")
        assert data is not None
        png = draw(data)
        assert png.startswith(b"\x89PNG")
        img = Image.open(BytesIO(png))
        assert img.size == (WIDTH, HEIGHT)
