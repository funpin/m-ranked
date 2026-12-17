# Linear Feed Hardening (`linear_feed` v2.10) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate missed nocturnal and decoupled linear view feeds across MAX, VK, and Telegram, restore `audience_offset` for null-rhythm channels via sibling institution fallback, and stop `discount.py` from absorbing the `< 6 h` organic post launch — with zero false positives on clean, federal, eastern, and VK-promoted accounts.

**Architecture:** Keep `Grid.negative` semantics untouched in `series.py` and expose a pure `minor_view_jitter(data, grid)` mask for `linear_feed.py` and `discount.py` (views only). Keep `read_audience_offsets` fast via a lazy two-step indexed lookup (zero extra queries when no returned profile has `"rhythm": null`) with strict ADR-018 fail-closed vetoes. In `linear_feed.py` (v2.10.0), add `_refine` fallback, `_widen` `>= MIN_ONSET_AGE` clamping, burst-excluded reaction decoupling (with strict ADR-019 gating on overlapping VK `burst_response`), the `quiet_confirmed` path in `_judge` (with core rollback if widening breaks decoupling), and VK decoupled daytime/feed-limit rules; clamp left expansion of late `linear_feed` view seeds in `discount.py` to `>= MIN_ONSET_AGE`.

**Tech Stack:** Python 3.13, NumPy, SciPy, PostgreSQL 18 (psycopg 3, existing `analytics_worker` grants, no schema migrations), pytest, MDX docs.

**Spec:** `docs/superpowers/specs/2026-12-16-linear-feed-hardening-design.md`

## Global Constraints

- Branch from fresh `develop` as `feat/linear-feed-hardening`; PR into `develop` with Conventional Commits title `feat(anomaly): ...`. Never stage unrelated untracked files (`CODE_INTEGRITY_AUDIT.md`, `research/vk-engagement-2026-11/*`) or scratch dumps.
- Public repository: zero host addresses, SSH ports, endpoints, or credentials in any tracked file, test, or commit message.
- Zero DB schema migrations; `read_audience_offsets` reads only `analytics.account_tail_profile` and `catalog.visible_platform_account` (already granted to `analytics_worker`) and avoids extra queries when no `rhythm` is `null`.
- ADR-006 terminology: observable counter behavior only in formulas, comments, tests, and docs (no claims of intent or bots/«накрутка»/«бот»).
- ADR-018 audience clock: `audience_offset=None` abstains (fail closed) on all night/day checks; `"clockKnown": false` NEVER falls back to siblings and vetoes sibling fallback for the whole institution.
- Preserve existing `Grid.negative` contract in `series.py`; never mask `Metric.REACTIONS` drops or `source_counter=True` drops as jitter.
- Preserve existing `STEP_DOWN = 5.0` and `VIEW_SHORT_MIN_RATE = 150.0` (do not relax them).
- Keep `ABSOLUTE_PATTERNS` derived from `ABSOLUTE_DETECTORS`; do not weaken existing assertions or add broad `pytest.skip()`; keep the 5-detector 1,200-point benchmark under `30 ms` (`tests/test_anomaly_detectors_absolute.py::test_five_absolute_detectors_on_1200_points_are_fast`).
- Keep `docs/research/anomaly-methods-v2.md` and `frontend/content/methodology/signals.mdx` synchronized with code thresholds.
- Local Python command in this environment: `PYTHONPATH=.venv/lib/python3.13/site-packages:. /opt/homebrew/opt/python@3.13/bin/python3.13` (abbreviated `$PY` below).

## Review Focus

1. **Boundary/degenerate inputs to `minor_view_jitter`:** empty grid (`rates.size == 0`), `data.ages.size < 2`, `Metric.REACTIONS`, `source_counter=True`, `grid.rates[i] < 0` (net-negative hour), and drops strictly greater than `max(10.0, 0.02 * values[j])` must all return `False` without raising. (Pinned in Task 1.)
2. **`read_audience_offsets` sibling edge cases with `as_of`:** null-rhythm sibling query must respect `[as_of_date - 3d, as_of_date]` (never `current_date`), a sibling with `"rhythm": null` must NOT veto another valid sibling, a sibling with `clockKnown=False` MUST veto the whole institution to `None`, spread `> 2` returns `None`, and an account with *no* row in `account_tail_profile` stays absent from the returned dict (preserving worker's pre-profile `0` default). (Pinned in Task 2.)
3. **Existing formula regex preservation on `stepped_up` + `quiet_confirmed`:** append `"; ровный темп через тихое ночное окно аудитории без сопоставимого отклика"` only when `quiet_confirmed and not stepped_up and not stepped_down`, so `test_linear_feed_formula_names_rate_fit_and_interval` and other stepped-up feeds keep their exact existing formula. (Pinned in Task 3.)
4. **VK `burst_response` overlapping `"coupled"` / `"intermediate"` + `_widen` rollback + `bounded_views` split runs:** overlapping `coupled`/`intermediate` `burst_response` must block whole-segment `True` AND the `0.35 * out_rate` relaxed branch while allowing strict `0.20` burst-excluded decoupling; `_widen` pulling a `quiet_confirmed` core into organic-reaction hours must revert to `core` (keeping Level 3 `0.92`); `_widen` must never cross left below `MIN_ONSET_AGE`; Telegram `bounded_views` burst exclusion must evaluate `growth_bounds` on the longest contiguous non-burst run `>= 4 h` with lower bound `>= 100`. (Pinned in Task 3.)
5. **Early `short_views` vs late `_scan` in `discount.py`:** `short_views` (starting at `grid15.edges[0] >= 15 min`, or even `6–12 h`) must retain `min_start = 0.0` (preserving `allow_origin` and left ramp expansion), while late `_scan` `linear_feed` (`mode != "short_views"` and `start_age >= 6 h`) must stop left expansion at `6 h` and disable `allow_origin`; `minor_view_jitter` in `discount.py` must ignore MAX view wobbles without ignoring reaction drops. (Pinned in Task 4.)

## File Structure

| Action | Path | Responsibility |
|---|---|---|
| Modify | `anomaly_analysis/v2/series.py` | Add `MINOR_VIEW_JITTER_ABS`, `MINOR_VIEW_JITTER_REL`, and `minor_view_jitter(data, grid)` without changing `Grid.negative`. |
| Modify | `anomaly_analysis/v2/store.py` | Add lazy two-step cross-platform sibling fallback for `"rhythm": null` rows inside `read_audience_offsets(accounts, *, as_of=None)`. |
| Modify | `anomaly_analysis/v2/detectors/linear_feed.py` | Bump `VERSION = "2.10.0"`; apply view jitter mask, `_refine` fallback, `_widen` `>= MIN_ONSET_AGE` clamp, burst-robust `_view_feed_decoupled`, `quiet_confirmed` path + rollback, VK `DAYTIME_DECOUPLED_STEP = 15.0` and `FEED_LIMIT` bypass (`10×/10×`), `_with_burst` guard. |
| Modify | `anomaly_analysis/v2/discount.py` | Apply `minor_view_jitter` to view grids in `_expand_view_interval`, `_outside_rate`, `_outside_erv`; add `min_start` parameter preventing late `linear_feed` seeds from expanding into `< 6 h`. |
| Modify | `docs/research/anomaly-methods-v2.md` | Document `linear_feed` v2.10.0 rules (section 1) and null-rhythm sibling offset fallback (section 6b). |
| Modify | `frontend/content/methodology/signals.mdx` | Update «Линейная подача» with nocturnal decoupled path and VK 15×/feed-limit rules (ADR-006). |
| Modify | `tests/test_anomaly_series.py` | Unit tests for `minor_view_jitter` and unchanged `Grid.negative`. |
| Modify | `tests/test_anomaly_audit_hardening.py` | Unit tests for `read_audience_offsets` sibling fallback, veto, spread, and `as_of`. |
| Modify | `tests/test_anomaly_store_postgres.py` | Live Postgres integration test for `read_audience_offsets` sibling fallback under `analytics_worker` (runs in CI when DSNs are set). |
| Create | `tests/test_linear_feed_hardening.py` | Regression tests covering MAX jitter, `_refine` `CV` boundary, `_widen` clamp & rollback, burst-robust decoupling (Gubkin MAX & MIFI VK shapes), `bounded_views` quiet/split-run, VK `coupled`/`intermediate` `burst_response`, and federal/eastern/promo controls. |
| Modify | `tests/test_anomaly_discounts.py` | Tests for `discount.py` `min_start` (`short_views` vs late `_scan`) and MAX view jitter tolerance. |

---

### Task 0: Prepare Branch and Commit Approved Design & Plan

**Files:**
- Commit: `docs/superpowers/specs/2026-12-16-linear-feed-hardening-design.md`, `docs/superpowers/plans/2026-12-17-linear-feed-hardening.md`

- [ ] **Step 1: Verify `develop` is up to date and branch `feat/linear-feed-hardening`**

Run `git fetch origin develop && git checkout -b feat/linear-feed-hardening origin/develop` (note: keep untracked `docs/superpowers/` spec & plan files across checkout; verify no unrelated untracked files are staged).
Expected: on branch `feat/linear-feed-hardening` based on fresh `origin/develop`.

- [ ] **Step 2: Commit design spec and implementation plan**

```bash
git add docs/superpowers/specs/2026-12-16-linear-feed-hardening-design.md docs/superpowers/plans/2026-12-17-linear-feed-hardening.md
git commit -m "docs(anomaly): record linear_feed v2.10 hardening design and plan"
```

---

### Task 1: Add `minor_view_jitter` Helper in `series.py`

**Files:**
- Modify: `anomaly_analysis/v2/series.py` (constants near line 35; helper after `_grid` around line 767)
- Test: `tests/test_anomaly_series.py`

**Interfaces:**
- Consumes: `Metric`, `MetricSeries`, `Grid`, `np` in `anomaly_analysis/v2/series.py`.
- Produces:
  - `MINOR_VIEW_JITTER_ABS: float = 10.0`
  - `MINOR_VIEW_JITTER_REL: float = 0.02`
  - `minor_view_jitter(data: MetricSeries, grid: Grid) -> np.ndarray` returning a read-only or bool 1-D array of shape `grid.negative.shape`.

- [ ] **Step 1: Write failing tests in `tests/test_anomaly_series.py`**

Add tests pinning `minor_view_jitter`:
- `test_minor_view_jitter_marks_small_wobbles_in_growing_hour_without_altering_grid_negative`: build a MAX `PostSeries` with 5-minute polls where hour 2 grows `600 -> 660` with one wobble `630 -> 625` (`-5 <= max(10, 0.02*630)`), hour 3 drops net-negative `660 -> 655`, hour 4 has a large drop `655 -> 630 -> 700` (`-25 > max(10, 0.02*655) = 13.1`), and reactions have a wobble `50 -> 49 -> 55`. Assert:
  - `grid_v.negative` remains `True` on hours 2, 3, 4 (contract unchanged).
  - `minor_view_jitter(v_data, grid_v)` is `True` on hour 2, `False` on hour 3 (net-negative), `False` on hour 4 (major drop).
  - `minor_view_jitter(r_data, grid_r)` is all `False` (never masks `Metric.REACTIONS`).
- `test_minor_view_jitter_handles_source_counter_and_degenerate_inputs`: assert all `False` with matching shape when `replace(v_data, source_counter=True)`, when `grid.rates.size == 0`, when `data.ages.size == 1`, and when `not grid.negative.any()`.

- [ ] **Step 2: Run tests to verify failure**

Run: `$PY -m pytest tests/test_anomaly_series.py -k minor_view_jitter -v`
Expected: FAIL (`ImportError: cannot import name 'minor_view_jitter'`).

- [ ] **Step 3: Implement `minor_view_jitter` in `anomaly_analysis/v2/series.py`**

Add `MINOR_VIEW_JITTER_ABS = 10.0` and `MINOR_VIEW_JITTER_REL = 0.02`. Implement `minor_view_jitter(data: MetricSeries, grid: Grid) -> np.ndarray`:
- Fast-return `np.zeros(grid.negative.shape, dtype=bool)` when `data.metric is not Metric.VIEWS or data.source_counter or not grid.negative.size or data.ages.size < 2 or not grid.negative.any()`.
- Compute `deltas = np.diff(data.values)`, `major = (deltas < 0) & ((-deltas) > np.maximum(MINOR_VIEW_JITTER_ABS, MINOR_VIEW_JITTER_REL * data.values[:-1]))`.
- Reuse the exact same `start`/`stop` segment-overlap index math as `_grid` (`searchsorted(..., side="right") - 1` clipped to `[0, last_seg]`, `searchsorted(..., side="left")` clipped to `[1, last_seg + 1]`) and prefix sum of `major` to compute `touched_major`.
- Return `grid.negative & ~touched_major & (grid.rates >= 0)`.

- [ ] **Step 4: Run `series` tests to verify pass**

Run: `$PY -m pytest tests/test_anomaly_series.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/series.py tests/test_anomaly_series.py
git commit -m "feat(anomaly): add minor_view_jitter mask preserving Grid.negative"
```

---

### Task 2: Add Lazy Cross-Platform Sibling Fallback to `read_audience_offsets`

**Files:**
- Modify: `anomaly_analysis/v2/store.py:1059-1088`
- Test: `tests/test_anomaly_audit_hardening.py` (next to `test_read_audience_offsets_uses_as_of_date`)
- Test: `tests/test_anomaly_store_postgres.py`

**Interfaces:**
- Consumes: `analytics.account_tail_profile`, `catalog.visible_platform_account`, `MOSCOW`, `timedelta`, `statistics.median`.
- Produces: unchanged public signature `PostgresAnomalyStore.read_audience_offsets(self, accounts: Sequence[UUID], *, as_of: datetime | None = None) -> dict[UUID, int | None]`, plus module constant `AUDIENCE_OFFSET_MAX_SPREAD = 2`.

- [ ] **Step 1: Write failing unit tests in `tests/test_anomaly_audit_hardening.py`**

Add `test_read_audience_offsets_sibling_fallback_and_veto`:
- Using a fake `_Conn` dispatching on SQL text (1st query: `account_tail_profile` for requested IDs; 2nd query: `visible_platform_account` siblings; 3rd query: `account_tail_profile` for sibling IDs):
  - `acc_known`: own `{"clockKnown": True, "offsetHours": 1}` → `1`.
  - `acc_own_unknown`: own `{"clockKnown": False, "offsetHours": 7}` → `None` (NOT included in `visible_platform_account` sibling query!).
  - `acc_absent`: no row in query 1 → absent from returned dict.
  - `acc_tg_null_ok`: own `rhythm=None`; siblings have `(+3, True)`, `(+5, True)`, and `None` (null sibling ignored) → spread `2 <= 2`, median `4` → `4`.
  - `acc_tg_null_veto`: own `rhythm=None`; siblings have `(+6, True)` and `(+7, False)` → `None` (ADR-018 veto).
  - `acc_tg_null_spread`: own `rhythm=None`; siblings have `(0, True)` and `(+3, True)` → spread `3 > 2` → `None`.
  - Verify `as_of` propagates `(date(2026, 9, 13), date(2026, 9, 16))` to BOTH `account_tail_profile` queries (neither contains `current_date`).
- Add `test_read_audience_offsets_skips_sibling_query_when_no_null_rhythm`: when all returned rows have non-null `rhythm` (both `clockKnown=True` and `False`), `len(captured) == 1`.

- [ ] **Step 2: Run tests to verify failure**

Run: `$PY -m pytest tests/test_anomaly_audit_hardening.py -k read_audience_offsets -v`
Expected: FAIL (existing method returns `None` for `acc_tg_null_ok`).

- [ ] **Step 3: Implement lazy two-step fallback in `anomaly_analysis/v2/store.py`**

In `PostgresAnomalyStore`:
- Extract private helper `_fetch_rhythms(self, connection, account_ids: Sequence[UUID], window: tuple[date, date] | None)` executing the existing `DISTINCT ON (account_id)` query (`current_date - 3` when `window is None`, `BETWEEN %s AND %s` otherwise) with `metrics ? 'rhythm'`.
- In `read_audience_offsets(self, accounts, *, as_of=None)`:
  - Compute `window = None` if `as_of is None` else `(as_of.astimezone(MOSCOW).date() - timedelta(days=3), as_of.astimezone(MOSCOW).date())`.
  - Fetch `rows = self._fetch_rhythms(connection, list(accounts), window)`.
  - Build `result` and `null_accounts = [row["account_id"] for row in rows if row["rhythm"] is None]`.
  - For non-null rows: `int(r["offsetHours"]) if r.get("clockKnown") else None`.
  - If `null_accounts`:
    - Query `catalog.visible_platform_account` for `(s.id AS sibling_id, r.id AS requested_id)` where `r.id = ANY(%s::uuid[])` and `s.institution_id = r.institution_id AND s.id <> r.id`.
    - Collect unique `sibling_ids`; if non-empty, call `self._fetch_rhythms(connection, sorted(sibling_ids, key=str), window)`.
    - For each `req_id` in `null_accounts`: inspect non-null rhythms of its siblings; if any has `not r.get("clockKnown")`, leave `None`; else gather `offsets = [int(r["offsetHours"]) for r in non_null if r.get("clockKnown")]`; if `offsets and max(offsets) - min(offsets) <= AUDIENCE_OFFSET_MAX_SPREAD`, set `result[req_id] = int(round(median(offsets)))`.
- Also append a concise Postgres integration test `test_read_audience_offsets_resolves_null_rhythm_from_sibling(databases)` to `tests/test_anomaly_store_postgres.py` (verifying `analytics_worker` can execute both queries, resolving a null-rhythm Telegram sibling from a `clockKnown=True` VK sibling and returning `None` when a third sibling has `clockKnown=False`).

- [ ] **Step 4: Run store & audit-hardening tests**

Run: `$PY -m pytest tests/test_anomaly_store.py tests/test_anomaly_audit_hardening.py -v`
Expected: all PASS (including unchanged `test_read_audience_offsets_uses_as_of_date`).

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/store.py tests/test_anomaly_audit_hardening.py tests/test_anomaly_store_postgres.py
git commit -m "feat(anomaly): resolve null-rhythm audience offsets from consistent institution siblings"
```

---

### Task 3: Harden `linear_feed.py` (v2.10.0)

**Files:**
- Modify: `anomaly_analysis/v2/detectors/linear_feed.py`
- Create: `tests/test_linear_feed_hardening.py`

**Interfaces:**
- Consumes: `minor_view_jitter` from `..series` (Task 1); `DECOUPLED`, `burst_response` from `.view_burst_response`.
- Produces:
  - `VERSION = "2.10.0"`
  - `MIN_ONSET_AGE = 6 * HOUR` (already exists; imported by `discount.py` in Task 4)
  - `DAYTIME_DECOUPLED_STEP = 15.0`
  - `FEED_LIMIT_BYPASS_STEP_UP = 10.0`
  - `FEED_LIMIT_BYPASS_STEP_DOWN = 10.0`
  - `QUIET_FEED_MIN_RATE = 30.0`
  - `QUIET_FEED_MIN_UP = 1.2`
  - `QUIET_FEED_MIN_DOWN = 2.5`
  - `BURST_HOUR_MIN_REACTIONS = 5.0`
  - `BURST_HOUR_MIN_ERV = 0.05`
  - `BURST_HOUR_ERV_MULTIPLE = 3.0`
  - `BURST_RELAXED_MIN_REACTIONS = 20.0`
  - `BURST_RELAXED_MIN_VIEWS = 300.0`
  - `BURST_RELAXED_MAX_ERV = 0.005`
  - `BURST_RELAXED_OUT_MULTIPLE = 0.35`
  - `_view_feed_decoupled(prepared, start_age, end_age, bounded=None, *, grid=None, begin=None, end=None) -> bool` (backward-compatible signature)
  - `sign.render` gains `"throughQuiet": bool` and `"decoupled": bool` on `_judge` signs.

- [ ] **Step 1: Write failing regression tests in `tests/test_linear_feed_hardening.py`**

Include deterministic synthetic tests (ADR-006 neutral names/comments, no real URLs/IPs):
1. `test_max_minor_view_jitter_does_not_fragment_linear_feed`: MAX post (16:00 MSK) with 14 h steady `+65/h` views across `23:00–13:00 MSK`, tiny `-1..-5` single-poll drops in 6 of the 14 hours and in the cliff hours `13:00–14:00`, daytime background `~30/h`, after `~15/h`, `+45` reactions in hour 1 of the feed and `0` thereafter. Assert `linear_feed.detect` catches 1 `Metric.VIEWS` sign with `strength >= 0.9`, `plateauEvidence == CONFIRMED_HOURLY_MODE`, `throughQuiet is True`, `decoupled is True`, `start_age >= 6 * HOUR`. Also verify `audience_offset=None` returns `()` (ADR-018) and `audience_offset=+6` (shifting night to daytime) returns `()`.
2. `test_refine_fallback_keeps_flat_window_when_pelt_exceeds_max_cv`: hourly series whose 4+ h core has `cv <= 0.25` and a trailing ramp-down hour that pushes a PELT-refined window to `cv > 0.25`; assert `_scan` still emits the sign (not dropped).
3. `test_widen_clamps_to_min_onset_age_and_rolls_back_when_decoupling_flips`:
   - Subcase A: post starting at `16:00 MSK` with launch hour `1` rate `70/h`, hours `2–5` rate `25/h` / `70/h` (within `WIDEN_PAUSE=2` and `WIDEN_TOLERANCE=1.5` of `65/h`), night feed `7–20 h` at `65/h` decoupled. Assert emitted `sign.interval.start - published_at >= timedelta(hours=6)`.
   - Subcase B: `quiet_confirmed` 5 h night core (`0` reactions, `65/h`) bordered by daytime hours of `60/h` carrying heavy coupled organic reactions (`15/h` for 4 h) so widening flips `decoupled` to `False`. Assert emitted sign rolls back to `core` with `decoupled is True` and `strength >= 0.9`.
4. `test_burst_robust_decoupled_handles_high_rate_vk_and_multi_hour_max_burst`:
   - MIFI VK shape (`15:15 MSK`, daytime background `~55/h`, hours `18–26 h` = `1 530/h`, `+87` reactions in hour 1 [`87/1540 = 0.0565`], `0` reactions for hours 2–8, then `27/h` at `26 h` inside `FEED_LIMIT = (22h, 26h)`): assert detected (`up ~28x < 30x`, `decoupled is True`, `stepDown is True`, `strength >= 0.9`). Also verify `1 000/h` (`up ~18x`) with no cliff is detected when decoupled, and NOT detected when coupled (`3 %` reactions throughout, matching VK paid promotion).
   - Multi-hour MAX burst (4 h with `+40` reactions/h during a 14 h `+70/h` night feed, then 10 h with `0–1` reaction/h): assert detected via relaxed silent-core branch (`0.005` / `0.35 * out_rate`).
   - Too many burst hours (`> max(2, n // 3)`, e.g. 5 of 10 hours with reactions): assert `_view_feed_decoupled` returns `False`.
5. `test_vk_burst_response_coupled_or_intermediate_blocks_relaxed_branch`: monkeypatch or construct a VK post where `burst_response` overlaps with `outcome="coupled"` and `outcome="intermediate"`: assert `_view_feed_decoupled` returns `False` for whole-segment and `0.35 * out_rate` relaxed silent core, and returns `True` only when strict `DECOUPLED = 0.20` passes after burst-hour exclusion.
6. `test_bounded_views_telegram_quiet_feed_and_split_non_burst_run`: rounded Telegram views (`1.2K`, `1.3K`, ...) crossing the quiet window with `>= 30/h` lower-bound growth and a burst hour inside (leaving contiguous non-burst run `>= 4 h` with `growth_bounds >= 100`) → detected; split run leaving only `2 h` contiguous chunks or lower-bound rate `< 30/h` → returns `False` / `None`.
7. `test_quiet_feed_rejects_low_rate_and_decaying_federal_or_eastern_nights`:
   - `25/h` (`< 30/h`) night feed with `0` reactions → `()`.
   - `35/h` night feed when daytime background is `90/h` (`up = 0.39 < 1.2`) and `after = 20/h` (`dn = 1.75 < 2.5`) → `()`.
   - `60/h` VK organic exit at `24 h` (`up = 1.5`, `dn = 6.0`, inside `FEED_LIMIT`) → `()`.
8. `test_major_view_drop_and_reaction_wobble_are_not_masked`: view drop `> max(10, 2%)` still splits the scan; minor reaction wobble `-1` is NOT masked by `minor_view_jitter`.

- [ ] **Step 2: Run tests to verify failure**

Run: `$PY -m pytest tests/test_linear_feed_hardening.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement changes in `anomaly_analysis/v2/detectors/linear_feed.py`**

1. Import `minor_view_jitter` from `..series`; bump `VERSION = "2.10.0"`; add the named constants listed in Interfaces above.
2. In `_scan`: when `metric is Metric.VIEWS`, compute `effective_negative = grid.negative & ~minor_view_jitter(data, grid)` else `grid.negative`; use it in `observed`. Add `_is_flat_segment(rates, begin, end, min_cells) -> bool` helper and after `_refine(rates, valid, first, raw_end)` fall back to `(first, raw_end)` if not `_is_flat_segment(rates, begin, end, window)`.
3. In `_short_views`: compute `effective_negative = grid.negative[:size] & ~minor_view_jitter(data, grid)[:size]` and use it in `valid`.
4. Update `_widen(rates, valid, begin, end, mean, *, min_cell: int = 0) -> tuple[int, int]` (passing `min_cell` to `_stretch` so left index never goes below `min_cell`).
5. Update `_stop_with_bypass(...)` (tiny helper around `_stop`) to apply `FEED_LIMIT` bypass when `not stepped_down and at_feed_limit and decoupled and bg_med is not None and mean >= FEED_LIMIT_BYPASS_STEP_UP * bg_med` by checking `_stop(..., at_feed_limit=False)` and requiring `after.size >= AFTER_CELLS and mean >= FEED_LIMIT_BYPASS_STEP_DOWN * max(float(after.mean()), 1.0)`.
6. Update `_with_burst(prepared, strength, start_age, end_age, *, through_quiet=False, decoupled=False) -> float`: when `response.outcome == "coupled"`, return `strength` if `through_quiet or decoupled` else `min(strength, COUPLED_STRENGTH)`.
7. Update `_view_feed_decoupled(prepared, start_age, end_age, bounded=None, *, grid=None, begin=None, end=None) -> bool` per Spec §4.3.B (steps 1–4 exact).
8. Update `_judge` per Spec §4.3.C–D:
   - Compute `through_quiet` and `decoupled` on `core = (begin, end)` (only computing `decoupled` for `metric is Metric.VIEWS`).
   - Run `_stop_with_bypass` on `core`.
   - Evaluate `quiet_confirmed` (views + 1 h grid + `through_quiet` + `decoupled` + `mean >= QUIET_FEED_MIN_RATE` + `(not background.size or mean >= QUIET_FEED_MIN_UP * bg_med or (not at_feed_limit and after.size >= AFTER_CELLS and mean >= QUIET_FEED_MIN_DOWN * max(float(after.mean()), 1.0)))`).
   - Gate: `if not stepped_up and not stepped_down and not quiet_confirmed: return None`.
   - Handle `bounded is not None`: if `stepped_up or stepped_down`, run `_bounded_check`; if that returns `None` and `not quiet_confirmed`, return `None`. When falling back to `quiet_confirmed` (either `_bounded_check` returned `None` or neither `stepped_up`/`stepped_down`), verify `growth = growth_bounds(bounded, start_age, end_age)` is not `None` and `growth[0] / duration * HOUR >= QUIET_FEED_MIN_RATE`, setting `delta = growth[0]`, `stepped_up = stepped_down = False`, and always set `mode = "bounded_views"`.
   - Compute `min_cell = int(np.searchsorted(grid.edges[:-1], MIN_ONSET_AGE, side="left"))` and call `_widen(..., min_cell=min_cell)`.
   - If `(begin, end) != core`: recompute `start_age`, `end_age`, `decoupled_w` (for views). If `quiet_confirmed and not decoupled_w`, revert `(begin, end) = core` and recompute `start_age`, `end_age`, keeping `decoupled`. Else accept `decoupled = decoupled_w`, update `duration`, `start_value`, `delta` (and `bounded` `growth_bounds`), and if `not stepped_down` re-run `_stop_with_bypass`.
   - Recompute `through_quiet` on final `(begin, end)`.
   - VK daytime filter: `required_step = DAYTIME_DECOUPLED_STEP if decoupled else DAYTIME_STEP`.
   - Pass `decoupled=decoupled` to `_with_burst`.
   - `confirmed = grid.scale == timedelta(hours=1) and (stepped_down or through_quiet) and (metric is Metric.REACTIONS or decoupled)`.
   - Formula suffix: if `stepped_down` → `f"; затем обрыв до {number(float(after.mean()))}/ч"`; elif `quiet_confirmed and not stepped_up` → `"; ровный темп через тихое ночное окно аудитории без сопоставимого отклика"`; else `""`.
   - Add `"throughQuiet": bool(through_quiet)` and `"decoupled": bool(decoupled)` to `render`.

- [ ] **Step 4: Run all linear feed and absolute detector tests (including speed benchmark)**

Run: `$PY -m pytest tests/test_linear_feed_hardening.py tests/test_anomaly_linear_daytime.py tests/test_linear_feed_episode.py tests/test_linear_feed_quiet_background.py tests/test_obvious_anomaly_regressions.py tests/test_anomaly_detectors_absolute.py -v`
Expected: all PASS, benchmark `< 0.030 s`.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/detectors/linear_feed.py tests/test_linear_feed_hardening.py
git commit -m "feat(anomaly): harden linear_feed v2.10 for night decoupled feeds, jitter, and VK bursts"
```

---

### Task 4: Fix `discount.py` View Jitter Tolerance and Left-Expansion Floor

**Files:**
- Modify: `anomaly_analysis/v2/discount.py:135-145, 304-505, 514-605`
- Test: `tests/test_anomaly_discounts.py`

**Interfaces:**
- Consumes: `minor_view_jitter` from `.series` (Task 1); `MIN_ONSET_AGE` from `.detectors.linear_feed` (Task 3).
- Produces: unchanged public signature `estimate_post_discounts(prepared, level, signs) -> tuple[int | None, int | None]`.

- [ ] **Step 1: Write failing tests in `tests/test_anomaly_discounts.py`**

1. `test_late_linear_feed_discount_does_not_expand_into_organic_launch`: MAX post published at `16:00 MSK` with organic launch `0–6 h` (`+320` views, rates `85, 50, 40, 35, 25, 25`), night linear feed `7–21 h` (`+65/h`, `+910` views), quiet day-2 tail (`6/h`), and minor `-2` view wobbles in several hours (including `22–26 h` tail and `7–21 h` feed). Pass a strong `pattern=1, metric=VIEWS` sign on `[7h, 21h]` (mode absent / `"hourly"`). Assert `ep_v` is strictly less than raw `910` (subtracts organic background) and `700 <= ep_v <= 880` (does NOT swallow the `0–6 h` launch!).
2. `test_short_views_discount_preserves_origin_and_left_expansion`: post with `short_views` pack starting at `0 h` (first reading at `5 min`, `grid15.edges[0] = 15 min`, seed `[15 min, 2 h]`, `render={"kind": "linear", "mode": "short_views"}`). Assert `ep_v` includes the `[0, 15 min]` origin sliver (identical to `min_start = 0.0`).
3. `test_discount_does_not_mask_reaction_drops_as_view_jitter`: verify `_outside_rate` for `Metric.REACTIONS` still skips a negative reaction cell (`grid.negative = True`).

- [ ] **Step 2: Run tests to verify failure**

Run: `$PY -m pytest tests/test_anomaly_discounts.py -k "organic_launch or short_views_discount or reaction_drops" -v`
Expected: FAIL (`ep_v > 950` on `organic_launch`).

- [ ] **Step 3: Implement changes in `anomaly_analysis/v2/discount.py`**

1. Import `minor_view_jitter` from `.series` and `MIN_ONSET_AGE as LINEAR_FEED_MIN_ONSET_AGE` from `.detectors.linear_feed`.
2. Add tiny helper `_effective_negative(data: MetricSeries | None, grid: Grid) -> np.ndarray`: returns `grid.negative & ~minor_view_jitter(data, grid)` when `data is not None and data.metric is Metric.VIEWS` else `grid.negative`.
3. In `_outside_rate`: replace `valid = grid.usable & ~grid.negative` with `valid = grid.usable & ~_effective_negative(data, grid)`.
4. In `_outside_erv`: replace `~v_grid.negative[v_cells]` with `~_effective_negative(views, v_grid)[v_cells]` (leave `~r_grid.negative[r_cells]` untouched).
5. In `_expand_view_interval`:
   - Compute `min_start = 0.0 if sign.render.get("mode") == "short_views" else (LINEAR_FEED_MIN_ONSET_AGE if sign.pattern == 1 and sign.metric is Metric.VIEWS and start_age >= LINEAR_FEED_MIN_ONSET_AGE else 0.0)`.
   - Pass `min_start=min_start` and `ignore_minor_jitter=True` (or pass `neg_mask` via `_effective_negative(data, grid)` inside `_expand_two_scales` / `_expand_on_grid` when `data.metric is Metric.VIEWS`).
6. In `_expand_two_scales` and `_expand_on_grid`:
   - Accept optional keyword `min_start: float = 0.0` (default `0.0`).
   - In `_expand_on_grid`, pass `bool(eff_neg[idx])` instead of `bool(grid.negative[idx])` (using `_effective_negative(series, grid)`), skip partial-left and `left_cell` expansion when `c0 < min_start`, set `allow_origin = allow_origin and min_start <= 0.0`, and clamp return `max(min_start if start_age >= min_start else 0.0, cur_start)` (i.e. `max(0.0, cur_start)` since `left_cell` already respects `c0 >= min_start`).

- [ ] **Step 4: Run discount tests**

Run: `$PY -m pytest tests/test_anomaly_discounts.py tests/test_anomaly_view_discounts.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/discount.py tests/test_anomaly_discounts.py
git commit -m "fix(anomaly): stop late linear_feed discount from swallowing launch and tolerate view jitter"
```

---

### Task 5: Synchronize Methodology Docs and Run Full + Retrospective Verification

**Files:**
- Modify: `docs/research/anomaly-methods-v2.md` (lines ~58–117 and ~572–607)
- Modify: `frontend/content/methodology/signals.mdx` (lines ~15–59)

- [ ] **Step 1: Update `docs/research/anomaly-methods-v2.md` and `frontend/content/methodology/signals.mdx`**

- In `docs/research/anomaly-methods-v2.md`:
  - Document `linear_feed` v2.10.0: `minor_view_jitter` (`≤ max(10, 2 %)` при неотрицательном приросте часа, только просмотры, `Grid.negative` не меняется), откат `_refine` и левая граница `_widen` `≥ 6 ч`, расцепление с исключением локальных часов-пакетов реакций (`dr ≥ 5`, `dr/dv ≥ max(0.05, 3 × out_rate)`, не более `max(2, n//3)` часов, остаток `≥ 4 ч` и `≥ 50 %` просмотров; на ВК сцеплённый/промежуточный `burst_response` блокирует мягкую ветку `0.35 × out_rate`), ночной расцеплённый путь (`through_quiet`, `decoupled`, `≥ 30/ч`, `up ≥ 1.2×` или `dn ≥ 2.5×` или пустой фон), дневной порог ВК `15×` для расцеплённых участков (при сохранении `30×` для сцеплённых) и обход `FEED_LIMIT` (`22–26 ч`) при `up ≥ 10×`, `dn ≥ 10×` и расцеплении, а также ограничение левого расширения поздних подач в `discount.py` границей `≥ 6 ч`.
  - В разделе `6b` зафиксировать межплатформенный fallback `audience_offset` при `"rhythm": null` (медиана согласованных в пределах `±2 ч` `clockKnown=True` аккаунтов того же вуза; при `clockKnown=False` у самого аккаунта или любого соседа — fail-closed `None`).
- In `frontend/content/methodology/signals.mdx`: кратко и строго по ADR-006 (без слов «накрутка»/«бот» и обвинений) обновить «Линейная подача» (учёт мелкого шума счётчика просмотров, ночной расцеплённый путь `≥ 30/ч`, порог `15×` для расцеплённых участков ВК и обход 24-часовой границы ленты при сильном расцеплённом обрыве).

- [ ] **Step 2: Run full anomaly test suite + hygiene & doc-link checks**

Run:
```bash
$PY -m pytest -q tests/test_anomaly_*.py tests/test_linear_feed_*.py tests/test_obvious_anomaly_regressions.py tests/test_account_tail.py tests/test_account_findings.py tests/test_reach_findings.py tests/test_bounded_reaction_burst.py tests/test_repository_hygiene.py
$PY operations/scripts/check-runtime-config.py
$PY operations/scripts/check-doc-links.py
```
Expected: 0 failures (only Postgres-DSN-gated tests skipped when no local DSN is set).

- [ ] **Step 3: Run retrospective verification against the local 2,450-post December scratch slice**

Run a one-off script in `<Artifact Directory Path>/scratch/verify_v210.py` importing the **actual** updated `assess` / `linear_feed.detect` / `estimate_post_discounts` (no mock patches) across all 2,450 deduplicated posts (`sample_max.jsonl`, `sample_vk.jsonl`, `sample_telegram.jsonl`, `targeted_dec.jsonl`, `gubkin_max_dec.json`), verifying:
- Gubkin MAX `14.12.2026`: `10/10` detected, `discounted_views_full` leaves `600–985` remaining views on every post (matching control `AaJ5ydw4fZI` at `779`).
- Gubkin MAX control `15.12.2026`: `0` detections.
- MIFI VK `10.12.2026` (`36061`–`36063`): `3/3` detected with non-null `discounted_views_full` (`~11 000–13 000` each).
- Zero false positives across all `clean_bench`, `federal` (except confirmed metronomic MAX `AaI1H_O8LyA`), `eastern`, and `vk_promo` accounts.

- [ ] **Step 4: Commit docs**

```bash
git add docs/research/anomaly-methods-v2.md frontend/content/methodology/signals.mdx
git commit -m "docs(anomaly): sync methodology for linear_feed v2.10 and sibling offset fallback"
```

- [ ] **Step 5: Final branch check & handoff**

Run `git status -sb` and `git diff --stat origin/develop...HEAD` (confirming zero tracked scratch/untracked artifacts, no stray edits under `.github/` or `operations/`), verify `frontend` build/check only if MDX linting is configured, and push `feat/linear-feed-hardening` to open the PR into `develop` (or run a fresh code-review subagent over the full diff first).
