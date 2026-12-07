# Telegram Bot Digest Layout, Stacked Views Chart & `/views` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the Telegram bot digest into a clean 5-message flow ("Us" → "Market") with visible-UTF-16 section splitting, a readable two-line `НЕДЕЛЯ` block, a Pillow stacked-bar chart (`viewsAdjusted` + hatched burst extension & pill badge, Variant C), an interactive `/views` command (`Топ-5 / Соседи`, `Неделя / Месяц` via `editMessageMedia`), and a reprioritized command menu.

**Architecture:** `telegram_bot/views_chart.py` mirrors `telegram_bot/cover.py` with pure `layout(data, measure) -> Layout` geometry + Pillow `draw(data) -> bytes` sharing `cover._DRAW_LOCK`, fonts, colors, and logo. `telegram_bot/render.py` measures Telegram limits by visible UTF-16 units (`visible_units`), builds sections without detaching `band(...)` banners, formats `_week_stats` in two-line blocks with `<blockquote>` totals and fixed pluralization, and encodes `/views` callbacks (`v|<mode>|<period>[|<author>]`). `telegram_bot/telegram.py` adds optional `keyboard` on `send_photo` and `edit_message_media`; `telegram_bot/source.py` parameterizes `dashboard(period="7d")`; `telegram_bot/content.py` and `telegram_bot/handlers.py` wire the 5-message digest and `/views` with safe fallbacks.

**Tech Stack:** Python 3.13, Pillow (`PIL`), `httpx`, `pytest`.

**Spec:** `docs/superpowers/specs/2026-12-07-telegram-bot-digest-layout-and-views-design.md`

## Global Constraints

- No new dependencies, DB migrations, or API endpoints; reuse `/api/v1/compare/dashboard?period=7d|30d` and existing fonts/icons/logo under `telegram_bot/assets/`.
- Non-accusatory terminology (ADR-006): use «волны и всплески», never «накрутка/грязные», on the chart and captions.
- All Pillow imports and rendering run inside `asyncio.to_thread` under `cover._DRAW_LOCK`; log only exception class names (`type(error).__name__`), never tokens, URLs, or chat IDs.
- All in-memory caches stay bounded (`ApiSource.CACHE_ENTRIES = 32`, bounded `lru_cache` on masks/fonts).
- Alert subsystem (`alerts_inbox.py`, `operations/scripts/alerts.py`) is untouched.
- Default period across all switches (`/top`, `/week`, `/digest`, `/views`) is `"7d"` (неделя).

## Review Focus

1. **Corrupt or missing `viewsAdjusted` in dashboard stats (`None`, negative, or `viewsAdjusted > viewsTotal`):** clamp `clean = min(total, max(0, viewsAdjusted))` when present else `total`, and `excess = max(0, total - clean)` — pinned in Task 2.
2. **Extreme burst ratio (e.g. `clean = 10_000`, `excess = 10_000_000`) or ultra-long institution name:** every `Box` stays strictly inside `Box(MARGIN, MARGIN, WIDTH - 2*MARGIN, HEIGHT - 2*MARGIN)` with zero `Box.intersects` overlaps — pinned in Task 2.
3. **Custom `<tg-emoji>` HTML inflating raw string past 4096 while visible text is ~1200 UTF-16 units:** `split_message` / `render_digest` keeps sections unbroken and never splits inside an HTML tag or detaches `band(...)` from its first content line — pinned in Task 1.
4. **Telegram rejects `sendPhoto` on message 4 (the Top-5 chart) during digest broadcast:** `_send_parts` skips message 4 cleanly (`drop_on_photo_error=True`), does not send an empty text message, delivers message 5 (`ДРУГИЕ ВУЗЫ`), and evicts stale `file_id` — pinned in Task 5.
5. **`/views` edge cases (foreign group tap, missing `OUR_INSTITUTION`, chart draw failure, `"message is not modified"`):** answers callback cleanly with `FOREIGN_MENU` / `NO_OURS` / error note without crashing — pinned in Task 5.

---

### Task 1: Render Layer — Visible UTF-16 Splitting, Two-Line `НЕДЕЛЯ`, 5-Message Digest, `/views` Callbacks & `/help`

**Files:**
- Modify: `telegram_bot/render.py:64-183`, `telegram_bot/render.py:459-592`
- Test: `tests/test_telegram_bot_render.py`

**Interfaces:**
- Consumes: `telegram_bot.emoji.{band, icon}`
- Produces:
  - `Message(text: str, keyboard: list[list[dict]] | None = None, photo: bytes | None = None, drop_on_photo_error: bool = False)`
  - `visible_units(text: str) -> int`
  - `split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]`
  - `render_sections(sections: list[list[str]], limit: int = TELEGRAM_LIMIT) -> list[Message]`
  - `render_week(current, previous, forecast, our_id, *, cover=None, label=None) -> list[Message]`
  - `render_digest(ours, others, current, previous, forecast, our_id, *, cover=None, name=None, views_chart: bytes | None = None) -> list[Message]` (returns `[cover_caption?, *week_forecast, *ours, views_chart_msg?, *others]`)
  - `ViewsMode = Literal["top5", "peers"]`, `ViewsPeriod = Literal["7d", "30d"]`
  - `encode_views_callback(mode: ViewsMode, period: ViewsPeriod, author: int | None = None) -> str`
  - `decode_views_callback(data: str) -> tuple[ViewsMode, ViewsPeriod, int | None] | None`
  - `views_keyboard(mode: ViewsMode, period: ViewsPeriod, author: int | None = None) -> list[list[dict]]`
  - `views_caption(mode: ViewsMode, label: str | None) -> str`

- [ ] **Step 1: Write failing tests in `tests/test_telegram_bot_render.py`**

Add tests covering:
- `test_visible_units_ignores_html_tags_and_counts_utf16`: verifies `<tg-emoji emoji-id="1234567890123456789">✈️</tg-emoji>` counts as 2 UTF-16 units (not 55), `&amp;` counts as 1, astral emoji `🚀` counts as 2.
- `test_split_message_counts_visible_text_and_never_breaks_tags`: verifies a message with many `<tg-emoji>` tags whose raw HTML > 5000 chars but visible text < 2000 stays in 1 message, and an over-limit line never splits inside `<a href="...">...</a>`.
- `test_week_stats_two_line_format_blockquote_total_and_plural_over_1000`: verifies `_stats_line` renders two lines per platform, `2,2 тыс. реакций` (not `реакции`) for `reactions=2202`, blank line between platforms, and `<blockquote><b>Всего: ...</b>...\n...</blockquote>` when > 1 platform.
- `test_digest_returns_sectioned_messages_in_new_order`: verifies `render_digest` with `cover` returns `[cover_caption, week+forecast, ours, others]` (4 items before chart insertion), `band("band_week", "НЕДЕЛЯ")` is at the start of message 2, `band("band_ours", "НАШИ ЛУЧШИЕ")` at start of message 3, `band("band_others", "ДРУГИЕ ВУЗЫ")` at start of message 4, and without cover the header `<b>Дайджест · ...</b>` prepends message 1 (`НЕДЕЛЯ`). Also verifies with custom `emoji.IDS` loaded that no `band(...)` is ever detached from its section.
- `test_views_callback_roundtrip_and_keyboard`: verifies `encode_views_callback("top5", "7d", 42) == "v|t|w|42"`, `decode_views_callback` round-trips all combinations + rejects garbage, `views_keyboard` has 2 rows (`[Топ-5, Соседи]` and `[Неделя, Месяц]`) with `✅`/`⬜` states.
- `test_help_includes_views_and_updated_order`: verifies `/digest` and `/views` are in `render_help` and HTML stays balanced.

Update existing assertions in `tests/test_telegram_bot_render.py` that checked the old 1-line `_stats_line` or old digest section order (`ours` before `week`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_telegram_bot_render.py -v`
Expected: FAIL on missing `visible_units`, `encode_views_callback`, new `_week_stats` format, and new digest message order.

- [ ] **Step 3: Implement changes in `telegram_bot/render.py`**

- Add `drop_on_photo_error: bool = False` to `Message`.
- Add `visible_units(text: str) -> int` using tag stripping + `html.unescape` + `_units`.
- Update `split_message` to measure chunks by `visible_units` and split over-limit plain segments safely without cutting inside `<...>` HTML tags; update `text_only` to check `visible_units`.
- Add `render_sections(sections: list[list[str]], limit: int = TELEGRAM_LIMIT) -> list[Message]` that keeps `[band_header, first_content_line]` atomic and prefers breaking between sections.
- Fix `_stats_line` pluralization (`"реакций" if reactions >= 1000 else plural(reactions, 'реакция', 'реакции', 'реакций')`) and switch to two-line layout (`f"{title} <b>{format_count(current['views'])}</b> просм.{change('views')}\n{posts} {plural(posts, 'пост', 'поста', 'постов')}{change('posts')} · {format_count(reactions)} {react_word}{change('reactions')}"`).
- Update `_week_stats` to separate platform blocks with blank lines and wrap `Всего:` in `<blockquote>...</blockquote>`.
- Update `render_digest` to accept `views_chart: bytes | None = None` and return messages in the new order: optional cover caption, `[week + forecast]`, `[ours]`, optional `Message("<b>Топ-5 вузов по просмотрам за неделю</b>", photo=views_chart, drop_on_photo_error=True)`, `[others]`; when `cover is None`, prepend `<b>Дайджест · {head}</b>\n\n` to the first message (`week`).
- Add `ViewsMode`, `ViewsPeriod`, `encode_views_callback`, `decode_views_callback`, `views_keyboard`, `views_caption`.
- Update `render_help` to include `<b>/views</b> — просмотры вузов: топ-5 и соседи` and reflect the updated command grouping.

- [ ] **Step 4: Run render tests to verify they pass**

Run: `.venv/bin/pytest tests/test_telegram_bot_render.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add telegram_bot/render.py tests/test_telegram_bot_render.py
git commit -m "feat(bot): section-based digest layout, two-line week stats, and views callbacks"
```

---

### Task 2: Stacked-Bar Views Chart (`telegram_bot/views_chart.py`, Variant C)

**Files:**
- Create: `telegram_bot/views_chart.py`
- Test: `tests/test_telegram_bot_views_chart.py`

**Interfaces:**
- Consumes: `telegram_bot.cover.{BACKGROUND, LOGO_SIZE, MARGIN, PLATFORM_COLORS, SUPERSAMPLE, TEXT_MUTED, TEXT_NUMBER, WHITE, Box, Measure, _DRAW_LOCK, _fit, _hex, _logo, _mix, _rounded_mask, line_height, load_font, pil_measure}`, `telegram_bot.render.{PLATFORM_ORDER, ViewsMode, ViewsPeriod, format_count}`
- Produces:
  - `WIDTH = 1280`, `HEIGHT = 720`
  - `InstitutionRow(rank: int, legacy_id: int, name: str, clean: dict[str, int], excess: dict[str, int], is_our: bool)`
  - `ViewsChartData(title: str, subtitle: str, rows: list[InstitutionRow], extra_our: InstitutionRow | None)`
  - `ViewsChartLayout(canvas: Box, header: Box, logo: Box, legend: Box, chart: Box, divider: Box | None, title: str, title_size: int, items: dict[str, Box], texts: dict[str, str])`
  - `views_chart_data(dashboard: dict[str, Any], our_id: int | None, mode: ViewsMode, label: str | None) -> ViewsChartData | None`
  - `layout(data: ViewsChartData, measure: Measure) -> ViewsChartLayout`
  - `draw(data: ViewsChartData) -> bytes`

- [ ] **Step 1: Write failing tests in `tests/test_telegram_bot_views_chart.py`**

Include tests covering:
- `test_views_chart_data_aggregates_clean_and_excess_and_clamps_corrupt_values`: verifies `viewsAdjusted` + `excess = viewsTotal - viewsAdjusted`, fallback to `viewsTotal` when `viewsAdjusted` is `None`, clamping when `viewsAdjusted > viewsTotal` or negative, ignoring `platform == "all"`.
- `test_views_chart_data_top5_outside_and_inside`: verifies Top-5 ranking by clean views descending, `extra_our` populated with real rank (`#7`) when our institution is outside Top-5, `extra_our is None` and `is_our=True` on row when inside Top-5, and `None` returned when dashboard has no institutions with views.
- `test_views_chart_data_peers_window_middle_top_bottom`: verifies `peers` mode returns 5 rows centered on our institution (`2 above + us + 2 below`), shifts cleanly at rank #1/#2 (`#1..#5`) and at bottom (`last 5`), and falls back to `top5` if `our_id` is absent.
- `test_layout_geometry_invariants_extremes_and_random`: mirrors `test_telegram_bot_cover.py`'s `assert_zones` — checks every box is inside `Box(MARGIN, MARGIN, WIDTH - 2*MARGIN, HEIGHT - 2*MARGIN)`, zero `Box.intersects` between non-nested items (highlight card contains its row items, everything else pairwise disjoint), covers 200-char institution names, extreme burst ratios (`10_000` clean + `10_000_000` excess), zero-view our institution, and 50 deterministic random seeds.
- `test_draw_produces_valid_1280x720_png_for_top5_and_peers`: verifies `draw(...)` outputs valid PNG bytes of exact size `(1280, 720)` in both `top5` (with `extra_our` and without) and `peers` modes.
- `test_text_boxes_hold_real_font_lines`: verifies font line height ratios hold real Pillow font metrics (including `Onest-Variable` SemiBold).

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_telegram_bot_views_chart.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'telegram_bot.views_chart'`.

- [ ] **Step 3: Implement `telegram_bot/views_chart.py`**

Implement data aggregation (`views_chart_data`), pure geometry (`layout`), and Variant C Pillow renderer (`draw`) under `cover._DRAW_LOCK`:
- `CARD_OURS = (0x16, 0x1E, 0x2B)`, `ACCENT_OURS = (0x5C, 0xBC, 0xF3)`, `DIVIDER = (0x26, 0x2E, 0x3A)`, `BURST_STROKE = (0x9E, 0xA7, 0xB3)`, `BURST_AMBER = (0xD2, 0x99, 0x22)`, `AMBER_TEXT = (0xE3, 0xB3, 0x41)`.
- Legend row: 4 platform colored dots + labels (`Telegram`, `ВКонтакте`, `MAX`, `Rutube`) + 5th hatched icon `волны и всплески`.
- Clean stacked bar segments (in `PLATFORM_ORDER`, 2px gap when `clean_w >= 24`, rounded left, rounded right iff `excess == 0`) + hatched platform-tinted dashed extension (`excess > 0`, 2px gap from clean bar, rounded right) + total clean number + rounded amber badge `f"+{format_count(excess)}"` (omitted only if it wouldn't fit inside `chart.right`).
- All font/mask caches bounded via `lru_cache(maxsize=32)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_telegram_bot_views_chart.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add telegram_bot/views_chart.py tests/test_telegram_bot_views_chart.py
git commit -m "feat(bot): add Variant C stacked views chart renderer and layout tests"
```

---

### Task 3: Telegram Client (`send_photo` keyboard + `edit_message_media`) & `ApiSource.dashboard(period)`

**Files:**
- Modify: `telegram_bot/telegram.py:190-225`
- Modify: `telegram_bot/source.py:231-233`
- Test: `tests/test_telegram_bot_client.py`, `tests/test_telegram_bot_source.py`

**Interfaces:**
- Produces:
  - `TelegramClient.send_photo(self, chat_id: int, photo: bytes | str, caption: str, keyboard: list[list[dict]] | None = None) -> dict`
  - `TelegramClient.edit_message_media(self, chat_id: int, message_id: int, photo: bytes, caption: str, keyboard: list[list[dict]] | None = None) -> None`
  - `ApiSource.dashboard(self, period: str = "7d") -> dict`

- [ ] **Step 1: Write failing tests in `tests/test_telegram_bot_client.py` and `tests/test_telegram_bot_source.py`**

- In `tests/test_telegram_bot_client.py`:
  - `test_send_photo_supports_inline_keyboard_bytes_and_file_id`: checks `reply_markup` is JSON-serialized in multipart form data for `bytes` and dict in JSON payload for `file_id`.
  - `test_edit_message_media_uploads_multipart_photo_and_keyboard`: checks `editMessageMedia` sends `chat_id`, `message_id`, JSON `media` (`{"type": "photo", "media": "attach://photo", "caption": ..., "parse_mode": "HTML"}`), JSON `reply_markup`, and multipart `photo` file; verifies 400 `"message is not modified"` returns `None` and token never leaks in errors.
- In `tests/test_telegram_bot_source.py`:
  - `test_dashboard_accepts_period_and_caches_separately`: verifies `source.dashboard("7d")` and `source.dashboard("30d")` pass `period=7d` / `period=30d` and occupy distinct cache keys.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_telegram_bot_client.py tests/test_telegram_bot_source.py -v`
Expected: FAIL on unexpected `keyboard` argument, missing `edit_message_media`, and unexpected `period` argument on `dashboard()`.

- [ ] **Step 3: Implement client & source updates**

- In `telegram_bot/telegram.py`:
  - Import `json`.
  - Update `send_photo` to accept `keyboard: list[list[dict]] | None = None`; include `reply_markup` as dict when JSON (`file_id`) or `json.dumps(markup)` when multipart (`bytes`).
  - Add `edit_message_media(self, chat_id: int, message_id: int, photo: bytes, caption: str, keyboard: list[list[dict]] | None = None) -> None` calling `self._call("editMessageMedia", payload, chat_id=chat_id, files=files)`.
- In `telegram_bot/source.py`:
  - Update `async def dashboard(self, period: str = "7d") -> dict:` to pass `{"period": period}` (validate `period in ("7d", "30d")`, raising `ValueError` otherwise).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_telegram_bot_client.py tests/test_telegram_bot_source.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add telegram_bot/telegram.py telegram_bot/source.py tests/test_telegram_bot_client.py tests/test_telegram_bot_source.py
git commit -m "feat(bot): support photo keyboards, editMessageMedia, and 30d dashboard period"
```

---

### Task 4: 5-Message `build_digest` & Threaded Views Chart Helpers (`telegram_bot/content.py`)

**Files:**
- Modify: `telegram_bot/content.py:341-425`
- Test: `tests/test_telegram_bot_content.py`

**Interfaces:**
- Consumes: `telegram_bot.views_chart.{ViewsChartData, views_chart_data, draw}`, `telegram_bot.render.{Message, ViewsMode, ViewsPeriod, period_label, render_digest, views_caption}`
- Produces:
  - `views_chart_for(dashboard: dict[str, Any], our: int | None, mode: ViewsMode, label: str | None) -> ViewsChartData | None`
  - `render_views_photo(dashboard: dict[str, Any], our: int | None, mode: ViewsMode, label: str | None) -> bytes | None` (async, runs `views_chart_for` + `views_chart.draw` via `asyncio.to_thread`, logs only `type(error).__name__` on failure and returns `None`)
  - `build_digest(bot: Bot) -> list[Message]` (returns up to 5 messages: `[cover_photo, week+forecast, ours, top5_photo(drop_on_photo_error=True, keyboard=None), others]`)

- [ ] **Step 1: Write failing tests in `tests/test_telegram_bot_content.py`**

Add/update tests covering:
- `test_build_digest_five_message_order_with_two_photos`: verifies `messages` has 5 items: `[0]` PNG cover + `<b>Дайджест · Дельта · 10–16 окт</b>`, `[1]` `НЕДЕЛЯ` + `ПРОГНОЗ`, `[2]` `НАШИ ЛУЧШИЕ`, `[3]` PNG Top-5 chart + `<b>Топ-5 вузов по просмотрам за неделю</b>` with `keyboard is None` and `drop_on_photo_error is True`, `[4]` `ДРУГИЕ ВУЗЫ`.
- `test_digest_views_chart_draw_failure_still_sends_other_four_messages`: monkeypatches `views_chart.draw` to raise `MemoryError`, verifies 4 messages are sent (cover + 3 texts), `MemoryError` is logged, and digest job is marked done.
- `test_digest_both_images_drawn_off_event_loop`: verifies `cover` and `views_chart` both run in worker threads (`ident != main`).
- Update existing `test_telegram_bot_content.py` tests that asserted old 2-message order (`messages[1].text.startswith("🏆 <b>НАШИ ЛУЧШИЕ</b>")` → now `📅 <b>НЕДЕЛЯ</b>`, 2 photos uploaded per digest with `file_id` reuse for second recipient).

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_telegram_bot_content.py -v`
Expected: FAIL on missing `render_views_photo` and old 2-message structure.

- [ ] **Step 3: Implement changes in `telegram_bot/content.py`**

- Add `views_chart_for`, `_draw_views`, and `async def render_views_photo(dashboard, our, mode, label) -> bytes | None` (importing `views_chart` lazily inside `asyncio.to_thread`, catching `Exception` and logging only `type(error).__name__`).
- Update `build_digest` to build cover + `chart_png = await render_views_photo(dashboard, our, "top5", week_label(ours))` + `render_digest(..., cover=data, name=..., views_chart=chart_png)` + `await with_cover(messages, data)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_telegram_bot_content.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add telegram_bot/content.py tests/test_telegram_bot_content.py
git commit -m "feat(bot): assemble 5-message digest with threaded Top-5 views chart"
```

---

### Task 5: `/views` Command, Interactive Callback, Safe Photo Drop & Updated Menu (`access.py`, `handlers.py`)

**Files:**
- Modify: `telegram_bot/access.py:14-16`
- Modify: `telegram_bot/handlers.py:22-72`, `telegram_bot/handlers.py:296-335`, `telegram_bot/handlers.py:429-440`, `telegram_bot/handlers.py:600-650`
- Test: `tests/test_telegram_bot_handlers.py`

**Interfaces:**
- Consumes: `telegram_bot.content.render_views_photo`, `telegram_bot.render.{decode_views_callback, views_caption, views_keyboard, period_label}`, `telegram_bot.telegram.TelegramClient.{send_photo, edit_message_media}`
- Produces:
  - `/views` command in `CONTENT_COMMANDS` and `BASE_COMMANDS` (ordered: `digest`, `views`, `top`, `week`; `/id` and `/help` still handled, `/id` omitted from `BASE_COMMANDS`)
  - `Bot._views_command(chat_id, author)` and `Bot._views_callback(callback, access, message)` wired on `data.startswith("v|")`

- [ ] **Step 1: Write failing tests in `tests/test_telegram_bot_handlers.py`**

Update `FakeTelegram.send_photo` to accept `keyboard=None`, add `FakeTelegram.edit_message_media`, and update `FakeSource.dashboard(self, period="7d")`. Add/update tests:
- `test_views_command_sends_top5_week_photo_with_keyboard`: checks `/views` calls `dashboard("7d")`, sends PNG photo with `<b>Топ-5 вузов по просмотрам · 10–16 окт</b>` and 2-row keyboard (`✅ Топ-5`, `⬜ Соседи`, `✅ Неделя`, `⬜ Месяц`).
- `test_views_callback_edits_media_in_place_for_peers_and_month`: simulates clicking `v|p|w` and `v|p|m`, verifies `source.dashboard("30d")` is called, `edit_message_media` updates PNG + caption + keyboard in place, and `answer_callback` is called.
- `test_views_callback_respects_group_author_lock_and_access`: verifies another user pressing in a group gets `FOREIGN_MENU` without touching API or editing; stranger gets `NO_ACCESS`; missing `OUR_INSTITUTION` replies `NO_OURS`.
- `test_views_draw_failure_replies_gracefully`: monkeypatches `views_chart.draw` to raise `RuntimeError`, verifies `/views` replies with fallback message and callback answers cleanly without crashing.
- `test_send_parts_drops_optional_photo_on_telegram_error`: verifies when `sendPhoto` raises `TelegramError` on a `Message(..., drop_on_photo_error=True)` (like digest message 4), `_send_parts` skips it without sending empty text and still sends message 5 (`ДРУГИЕ ВУЗЫ`).
- `test_setup_registers_updated_command_menu`: verifies `BASE_COMMANDS` order is `["digest", "views", "top", "week"]` (`id` omitted from menu, `/id` command still works).

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_telegram_bot_handlers.py -v`
Expected: FAIL on missing `/views` command, `v|` callback, `drop_on_photo_error`, and old `BASE_COMMANDS`.

- [ ] **Step 3: Implement changes in `telegram_bot/access.py` and `telegram_bot/handlers.py`**

- In `telegram_bot/access.py`: add `"views"` to `CONTENT_COMMANDS`.
- In `telegram_bot/handlers.py`:
  - Reorder `BASE_COMMANDS` to `digest`, `views`, `top`, `week`.
  - In `_send_parts`: pass `message.keyboard` to `send_photo`; on `TelegramError`, if `message.drop_on_photo_error` then `uploaded.pop(message.photo, None); index += 1; continue` (else fall back to `text_only(parts[index:])` as before).
  - Add `edit_media_and_answer(callback_id, chat_id, message_id, photo, caption, keyboard, note=None)` mirroring `edit_and_answer`.
  - Add `_views_command(chat_id, author)` and `_views_callback(callback, access, message)` wired to `command == "views"` and `data.startswith("v|")`.

- [ ] **Step 4: Run full bot + hygiene test suite**

Run: `.venv/bin/pytest tests/test_telegram_bot_*.py tests/test_repository_hygiene.py -v`
Expected: all PASS, zero skipped/weakened assertions.

- [ ] **Step 5: Commit**

```bash
git add telegram_bot/access.py telegram_bot/handlers.py tests/test_telegram_bot_handlers.py
git commit -m "feat(bot): add interactive /views command, safe photo skip, and updated menu"
```
