# Anomaly Detection v3, Norms Protection, Findings Upgrade & Bot Calibration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade anomaly detection (linear/gradual, joint view+reaction, 14–30d tails, L3 coverage), prevent norm self-poisoning, compute full per-post `discounted_reactions` / `discounted_views_full` without breaking v1 ratings, add post-level VK promotion/staircase tagging, modernize `/findings` and `/findings/anomalous`, and calibrate Telegram bot viral-post alerts.

**Architecture:** Preserve the `level ∈ {0, 1, 2, 3}` contract across all existing consumers (keeping Level 2 strict so `telegram_bot`, `/compare`, `/overview`, and `norms_job` do not get noisy). Separate post-level episode volume estimation (`anomaly_analysis/v2/discount.py`) and account-pattern membership (`account_anomaly_finding.members` with `organized_response` exemption) from `level`, store them in dedicated non-competing columns alongside untouched `discounted_views`, and surface them in `/findings/anomalous` and post analysis cards while keeping VK `promotion` at `level = 0`.

**Tech Stack:** Python 3.13+, NumPy/SciPy, PostgreSQL 18 (psycopg3), FastAPI, Next.js / TypeScript (App Router, Vitest), pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-anomaly-detection-v3-design.md`

## Global Constraints

- Neutral statistical terminology everywhere on public UI/API (ADR-006: «признаки искусственной активности», «похоже на продвижение или ленту ВК», never «накрутка» in site UI/API).
- All diurnal/night/daytime checks in new or modified detectors use `audience_offset` (ADR-018); when `audience_offset is None`, night/daytime proofs abstain rather than falling back to Moscow time.
- VK promotion (`promotion`) and mobilized audiences (`organized_response`) never raise `post_anomaly_state.level` (Variant A, ADR-019); `promotion` defaults to `'all'` everywhere with visible badge.
- Existing `analytics.post_anomaly_state.discounted_views` (migration `0092`) stays strictly backward-compatible (wall waves + decoupled bursts only) so `FORMULA_V1`, `FORMULA_CLEAN_V1`, and `/compare` are untouched in Project 1.
- Migrations use `SET LOCAL lock_timeout = '5s'`, online-safe `ADD COLUMN`, and partial indexes; zero prod hosts/credentials in tracked files (`AGENTS.md`).
- No performance or memory regressions (`AGENTS.md`): worker `≤ 50 ms/post` and `≤ 384 MB` RAM; `norms_job` / `account_tail_job` and `/api/v1/findings*` p50/p95 verified on `mranked_prod_20261117`.
- Git workflow (`AGENTS.md`): branch from fresh `develop` as `feat/<short-name>` (never commit directly to `main` or `develop`); can be split into 3 PRs matching Stages A, B, C.

## Review Focus

- `audience_offset is None` (e.g. КамГУ / СахГУ / ВВГУ): `linear_feed`, `joint_cliff`, and `vk_promotion` must abstain cleanly on night/daytime clauses without crashing or using MSK hours (pinned in Tasks 2 and 6).
- Pre-v8 `tail_ledger` payloads (v3–v7) and `NULL` `episode_*` / `discounted_*` rows during rolling backfill: `ledger_from_payload` must read v3–v7 safely and `/findings/anomalous` must fall back to `episodeGrowth` without division-by-zero (pinned in Tasks 4 and 8).
- Account having `organized_response` simultaneously with BOTH an exempted finding (`synchronous_waves`/`early_response`) AND an explicit bot finding (`night_reactions`/`late_engagement`): only `synchronous_waves` and `early_response` are exempted, never masking real bot findings (pinned in Tasks 3 and 4).
- Concurrent worker and nightly `account_tail_job` updates to `post_anomaly_state`: worker writes must never overwrite `account_discounted_reactions`/`discounted_views`, and `account_tail_job` writes must never overwrite `episode_*`/`promotion_kind` (pinned in Tasks 1 and 5).
- Legacy bookmarked URLs (`sort=comment_index`, `sort=erv24`, `sort=anomaly_volume`, `sort=anomaly_share`) and missing `interactionP95` during rolling deploy: API normalizes legacy sorts without `400` and `_is_spike` safely returns `False` when `interactionP95 is None` (pinned in Tasks 8 and 9).

---

## File Structure

### Stage A — Core Detectors, Norms Protection, 30d Tails & Volume Discounts (PR 1)
- **Create:** `db/migrations/0096_post_discounted_reactions_and_promotion.sql` — adds `episode_reactions`, `episode_views`, `account_discounted_reactions`, `discounted_reactions`, `discounted_views_full`, `promotion_kind`, `promotion_meta` + partial indexes.
- **Create:** `anomaly_analysis/v2/discount.py` — full-series multi-episode merger, background-boundary expander, and organic-baseline subtractor producing `(episode_reactions, episode_views)`.
- **Modify:** `anomaly_analysis/v2/domain.py` — extend `PostVerdict` with `episode_reactions`, `episode_views`, `promotion`.
- **Modify:** `anomaly_analysis/v2/detectors/__init__.py` — export `ABSOLUTE_PATTERNS` dynamically from `ABSOLUTE_DETECTORS`.
- **Modify:** `anomaly_analysis/v2/detectors/linear_feed.py` — add `0–6h` & `10–30/h` reaction linear branch, switch daytime/night checks to `context.audience_offset`, add confirmed L3 for hourly linear feed, preserve night-crossing joint linear feeds.
- **Modify:** `anomaly_analysis/v2/detectors/joint_cliff.py` — switch daytime window to `context.audience_offset`, emit both `episodeViews` and `episodeReactions` in `render`, add confirmed 10× L3 mode.
- **Modify:** `anomaly_analysis/v2/detectors/reaction_stream.py` — add extreme L3 mode (`≥ 50` reactions, `≥ 90%`, `−log₁₀ p ≥ 25`, outside `≤ 20%`).
- **Modify:** `anomaly_analysis/v2/detectors/late_spike.py` & `anomaly_analysis/v2/detectors/base.py` — exclude first-24h strong absolute episodes when fitting early decay.
- **Modify:** `anomaly_analysis/v2/levels.py` — update `_confirmed_plateau` for new L3 modes, invoke `discount.estimate_discounts`, wire `vk_promotion` result into `PostVerdict`.
- **Modify:** `anomaly_analysis/v2/norms.py` & `anomaly_analysis/norms_job.py` — bump `NORM_MODEL_VERSION = "2.3.0"`, use full `ABSOLUTE_PATTERNS`, pass `audience_offset`, isolate accounts with active status-2 mechanical findings (respecting `organized_response` exemption).
- **Modify:** `anomaly_analysis/v2/tail_ledger.py` — bump to `VERSION = 8` adding 14–30d far-tail endpoints and 30d daily growth while reading v3–v7.
- **Modify:** `anomaly_analysis/v2/account_tail.py` — compute `K_{14-30}` far-tail ratio and allow persistent 14–30d tail to reach status 2.
- **Modify:** `anomaly_analysis/v2/account_findings.py` — define `MECHANICAL_ACCOUNT_FINDINGS` and `effective_mechanical_kinds()`, complete `members` for `regular_reactions` and `late_engagement` (including 14–30d).
- **Modify:** `anomaly_analysis/v2/store.py`, `anomaly_analysis/v2/worker.py`, `anomaly_analysis/account_tail_job.py` — persist worker-owned `episode_*`/`promotion_*` and nightly-owned `account_discounted_reactions` without races, recomputing `discounted_reactions` & `discounted_views_full`.
- **Modify:** `anomaly_analysis/v2/reference.py` — add synthetic reference cases for new L3 modes and honest controls.

### Stage B — Post-Level VK Promotion / Staircase & Post Card UI (PR 2)
- **Create:** `anomaly_analysis/v2/vk_promotion.py` — post-level VK daytime staircase (days 2–8 vs VK platform norm + `audience_offset` night plateau + optional stop + live coupled reactions), `late_start`, `live_burst`; never alters `level`.
- **Modify:** `anomaly_analysis/v2/reach_findings.py` — update `_promotion_days` to compare against VK platform day-`k` median (avoiding self-blinding on BGTU Shukhova) and combine with post-level `vk_promotion` reasons for spot promotion.
- **Modify:** `api/sql/analysis.py`, `api/routes/analysis.py` — return `promotion: {kind, summary, meta} | null` on post anomaly state & combine post-level + account-level promotion in `ACCOUNT_LEVELS`.
- **Modify:** `frontend/lib/types.ts`, `frontend/components/anomaly-analysis.tsx` — render neutral blue «Похоже на продвижение или ленту ВК» pill & explanation when `level === 0 && analysis.promotion`.

### Stage C — Findings / Anti-findings Upgrade, Bot Spike Calibration & Calibration Gate (PR 3)
- **Modify:** `api/findings.py`, `api/params.py`, `api/sql/findings.py`, `api/routes/findings.py`, `api/dto.py` — add `p95` to `NORMS`, `strong_lift` default sort, fix `view_index`/`views24` eligibility, add `accountPatternKinds` + `source=all|post|account_pattern` + `discounted_reactions` / `discounted_reactions_share` / `discounted_views` sorts to `ANOMALOUS`, keep `promotion='all'` default and legacy sort compatibility.
- **Modify:** `frontend/lib/findings.ts`, `frontend/lib/types.ts`, `frontend/components/findings/findings-screen.tsx`, `frontend/components/findings/anomalous-results.tsx` (+ small `source-filter.tsx`) — expose updated sorts, source switcher on `/findings/anomalous`, and `discountedReactions` / `accountPatternKinds` display.
- **Modify:** `telegram_bot/content.py`, `telegram_bot/source.py` — update `_is_spike` to `p95 + age ≥ 6 + ×3.5 + exc ≥ 25` OR views `p95 + ×3.0 + exc ≥ 500`, exclude `promotion` and `accountPatternKinds`, follow `nextCursor` up to `PAGE_CAP = 200` in `check_spikes`.

---

## Stage A: Core Detectors, Norms Protection, 30d Tails & Volume Discounts

### Task 1: Migration `0096` & Race-Free Store Contract

**Files:**
- Create: `db/migrations/0096_post_discounted_reactions_and_promotion.sql`
- Modify: `anomaly_analysis/v2/domain.py:214-230`
- Modify: `anomaly_analysis/v2/store.py:611-670,910-935`
- Test: `tests/test_anomaly_store_postgres.py`

**Interfaces:**
- Produces (SQL columns on `analytics.post_anomaly_state`):
  - `episode_reactions integer` (worker-owned)
  - `episode_views integer` (worker-owned)
  - `account_discounted_reactions integer` (nightly-owned)
  - `discounted_reactions integer GENERATED ALWAYS AS (NULLIF(GREATEST(COALESCE(episode_reactions, 0), COALESCE(account_discounted_reactions, 0)), 0)) STORED`
  - `discounted_views_full integer GENERATED ALWAYS AS (NULLIF(GREATEST(COALESCE(episode_views, 0), COALESCE(discounted_views, 0)), 0)) STORED`
  - `promotion_kind text`, `promotion_meta jsonb` (worker-owned)
  - Existing `discounted_views integer` remains strictly nightly-owned (`view_waves` + decoupled bursts).
- Produces (Python):
  - `PostVerdict` optional fields: `episode_reactions: int | None = None`, `episode_views: int | None = None`, `promotion: Mapping[str, Any] | None = None`
  - `PostgresAnomalyStore.write_account_reaction_discounts(self, discounts: Mapping[UUID, int | None]) -> None`
  - `PostgresAnomalyStore.read_mechanical_finding_accounts(self) -> tuple[dict[UUID, frozenset[str]], frozenset[UUID]]` (returns `(status2_kinds_by_account, organized_response_accounts)` for exemption).

- [ ] **Step 1: Write failing Postgres store tests for race-free columns & `GENERATED` totals**

Add to `tests/test_anomaly_store_postgres.py`:
```python
def test_worker_and_nightly_discounts_do_not_clobber_each_other(anomaly_store, sample_publication):
    # Worker writes episode_reactions=80, episode_views=500, promotion_kind="staircase"
    # Nightly writes discounted_views=1200 and account_discounted_reactions=150
    # Worker re-analyzes with episode_reactions=90, episode_views=400
    # Assert: discounted_views remains 1200, account_discounted_reactions remains 150,
    #         discounted_reactions == 150, discounted_views_full == 1200,
    #         promotion_kind == "staircase"
```
And `test_read_mechanical_finding_accounts_includes_organized_response` verifying that accounts with status-2 findings and/or `organized_response` are returned cleanly.

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_anomaly_store_postgres.py -k "clobber or mechanical_finding" -v`
Expected: FAIL (missing columns / methods).

- [ ] **Step 3: Write `db/migrations/0096_post_discounted_reactions_and_promotion.sql`**

Use `BEGIN; SET LOCAL lock_timeout = '5s';`, `ALTER TABLE analytics.post_anomaly_state ADD COLUMN IF NOT EXISTS ...` for the 7 columns above, and partial indexes:
- `post_anomaly_state_discounted_reactions_idx` on `(publication_id) INCLUDE (discounted_reactions) WHERE discounted_reactions IS NOT NULL`
- `post_anomaly_state_discounted_views_full_idx` on `(publication_id) INCLUDE (discounted_views_full) WHERE discounted_views_full IS NOT NULL`
- `post_anomaly_state_promotion_idx` on `(publication_id) WHERE promotion_kind IS NOT NULL`
Include rollback comments matching `0092_post_discounted_views.sql` and ADR-006 `COMMENT ON COLUMN`.

- [ ] **Step 4: Update `PostVerdict` in `anomaly_analysis/v2/domain.py` and `store.py`**

- Add optional `episode_reactions`, `episode_views`, `promotion` fields to `PostVerdict` (preserving all existing positional args).
- Update `write_states` in `anomaly_analysis/v2/store.py` to write ONLY `episode_reactions`, `episode_views`, `promotion_kind`, `promotion_meta` (never touching `discounted_views` or `account_discounted_reactions`).
- Implement `write_account_reaction_discounts(self, discounts: Mapping[UUID, int | None]) -> None` mirroring `write_view_discounts` (updating only `account_discounted_reactions` where `IS DISTINCT FROM`).
- Implement `read_mechanical_finding_accounts(self) -> tuple[dict[UUID, frozenset[str]], frozenset[UUID]]` returning `(status2_kinds_by_account, organized_response_accounts)`.

- [ ] **Step 5: Run tests and verify pass**

Run: `.venv/bin/python -m pytest tests/test_anomaly_store.py tests/test_anomaly_store_postgres.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add db/migrations/0096_post_discounted_reactions_and_promotion.sql anomaly_analysis/v2/domain.py anomaly_analysis/v2/store.py tests/test_anomaly_store_postgres.py
git commit -m "feat(anomaly): add race-free post/account discount and promotion columns (0096)"
```

---

### Task 2: Detector Blind Spots & Expanded L3 Coverage (`linear_feed`, `joint_cliff`, `reaction_stream`, `late_spike`, `levels`)

**Files:**
- Modify: `anomaly_analysis/v2/detectors/linear_feed.py`
- Modify: `anomaly_analysis/v2/detectors/joint_cliff.py`
- Modify: `anomaly_analysis/v2/detectors/reaction_stream.py`
- Modify: `anomaly_analysis/v2/detectors/late_spike.py`
- Modify: `anomaly_analysis/v2/detectors/base.py`
- Modify: `anomaly_analysis/v2/levels.py:200-240,420-450`
- Modify: `anomaly_analysis/v2/reference.py`
- Test: `tests/test_anomaly_detectors_absolute.py`, `tests/test_anomaly_detectors_relative.py`, `tests/test_anomaly_levels.py`, `tests/test_anomaly_reaction_stream.py`, `tests/test_anomaly_reference.py`

**Interfaces:**
- Consumes: `DetectorContext.audience_offset: int | None`
- Produces:
  - `linear_feed.CONFIRMED_HOURLY_MODE = "confirmed_linear_feed_v1"` (L3 when hourly reaction feed or decoupled view feed has `CV ≤ 0.25`, `≥ 4h`, and either audience-daytime cliff `≥ 5×` or passes through audience quiet window `≥ 2h` at `≥ 50%` rate)
  - `linear_feed._gradual_reactions(prepared, context)` catching `10–30 reactions/h` steady feeds over `2–12h` starting in `0–12h` age (`≥ 40` reactions, `CV ≤ 0.25`, drift `0.7–1.4×`, with `≥ 8×` cliff → L3 `0.92`, or `≥ 5×` cliff / rising reactions-per-view against falling views → L2 `0.75`)
  - `joint_cliff.CONFIRMED_CLIFF_MODE = "confirmed_joint_cliff_v1"` (L3 `0.92` at `≥ 10×` drop in both metrics, `views >= 200`, `reactions >= 40`, audience-daytime check; `render` always includes `episodeViews`, `episodeReactions`, `startAge`, `endAge`)
  - `reaction_stream.CONFIRMED_STREAM_MODE = "confirmed_reaction_stream_v1"` (L3 `0.92` at `key_delta >= 50`, `share >= 0.90`, `surprise >= 25.0`, `outside_share <= 0.20`)
  - `DetectorContext.excluded_early_spans: dict[Metric, tuple[tuple[float, float], ...]]` populated by `run_detectors` from strong absolute signs in `[0, 24h]` before running `NORM_RELATIVE_DETECTORS` (`late_spike` excludes those hours from `early_fit`).

- [ ] **Step 1: Write failing unit tests for all new branches + `audience_offset=None` Review Focus**

Add targeted tests:
- `test_gradual_early_linear_reactions_0_to_6h_detected` (steady `18/h` over `6h` starting at `t=1h`, `+108` reactions while views decay, cliff to `1/h` → pattern 1, L3).
- `test_hourly_linear_feed_through_quiet_window_reaches_level3` (steady feed across quiet window with `audience_offset=+4` Siberian timezone → L3; with `audience_offset=None` → abstains on night proof, no crash).
- `test_joint_cliff_uses_audience_offset_and_emits_both_metrics` (`audience_offset=+5`, daytime cliff `≥ 10×` with `250` views & `50` reactions → L3, `render["episodeViews"]` and `render["episodeReactions"]` populated; `audience_offset=None` → returns `()`).
- `test_joint_night_linear_feed_not_suppressed_by_coupled_reactions` (proportional views + reactions running flat through audience quiet window → still flagged).
- `test_extreme_reaction_stream_reaches_level3` (Telegram single emoji `+60` of `64` in 2h, outside share `10%`, `−log₁₀ p ≥ 25` → L3; poll post with `70%` outside share → no signal).
- `test_late_spike_ignores_first_24h_absolute_pack_in_early_fit` (post with `+200` reaction burst at `t=2h` and second `+150` spike at `t=36h` → `late_spike` still fires at `t=36h`).

- [ ] **Step 2: Run new tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_anomaly_detectors_absolute.py tests/test_anomaly_detectors_relative.py tests/test_anomaly_levels.py tests/test_anomaly_reaction_stream.py -k "gradual_early or quiet_window_reaches or joint_cliff_uses or joint_night or extreme_reaction_stream or ignores_first_24h" -v`
Expected: FAIL.

- [ ] **Step 3: Implement detector updates and `levels.py` `_confirmed_plateau`**

- `linear_feed.py`: replace hardcoded `DAY_HOURS_MSK` / `NIGHT_HOURS_MSK` in `_after`, `_short_views`, and `_daytime_cells` with audience-local clock using `context.audience_offset` (abstain on daytime/night checks when `context.audience_offset is None`); add `_gradual_reactions`; emit `plateauEvidence = CONFIRMED_HOURLY_MODE` when hourly linear feed passes quiet window or cliffs in audience daytime (and is not coupled VK promotion); allow night-crossing flat view+reaction feeds without coupled suppression.
- `joint_cliff.py`: accept `context.audience_offset` (return `()` when `None`), compute `episodeViews` and `episodeReactions` over `[at - WINDOW, at]`, emit `strength = 0.92` + `plateauEvidence = CONFIRMED_CLIFF_MODE` at `≥ 10×` drop with `≥ 200` views and `≥ 40` reactions.
- `reaction_stream.py`: add L3 tier (`MIN_CONFIRMED_STREAM = 50`, `MIN_CONFIRMED_SHARE = 0.90`, `MIN_CONFIRMED_SURPRISE = 25.0`, `MAX_CONFIRMED_OUTSIDE = 0.20`, `strength = 0.92`, `plateauEvidence = CONFIRMED_STREAM_MODE`).
- `base.py` / `levels.py` / `late_spike.py`: in `run_detectors`, run `ABSOLUTE_DETECTORS` first, collect strong (`≥ 0.70`) `[start_age, end_age]` spans in `[0, 24h]` per metric into `context.excluded_early_spans`, and filter those hours out in `early_fit` when enough clean hours (`≥ 6`) remain; extend `_confirmed_plateau` in `levels.py` for the 3 new modes; bump `AGGREGATION_VERSION = "2.8.0"`.
- `reference.py`: add matching synthetic cases (both new L3 boosts and honest organic/Siberian controls).

- [ ] **Step 4: Run full detector & reference test suites**

Run: `.venv/bin/python -m pytest tests/test_anomaly_detectors_absolute.py tests/test_anomaly_detectors_relative.py tests/test_anomaly_levels.py tests/test_anomaly_linear_daytime.py tests/test_anomaly_reaction_stream.py tests/test_anomaly_reference.py -v`
Expected: PASS (all existing honest reference cases remain `≤ Level.WEAK_SIGNAL`).

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/detectors/ anomaly_analysis/v2/levels.py anomaly_analysis/v2/reference.py tests/test_anomaly_*.py
git commit -m "feat(anomaly): close linear, joint-cliff, early-fit blind spots and expand L3 modes"
```

---

### Task 3: Norm Poisoning Protection (`norms_job.py`, `norms.py`, `account_findings.py` exemption helper)

**Files:**
- Modify: `anomaly_analysis/v2/detectors/__init__.py`
- Modify: `anomaly_analysis/v2/account_findings.py:60-95`
- Modify: `anomaly_analysis/v2/norms.py:35,370-395`
- Modify: `anomaly_analysis/norms_job.py:30-66,113-192`
- Test: `tests/test_anomaly_norms.py`, `tests/test_anomaly_norms_job.py`, `tests/test_anomaly_norms_job_postgres.py`

**Interfaces:**
- Produces:
  - `anomaly_analysis/v2/detectors.ABSOLUTE_PATTERNS: frozenset[int]` (derived from `{d.PATTERN for d in ABSOLUTE_DETECTORS}` = `{1, 6, 7, 8, 9, 13, 14, 15, 16, 17, 18, 19, 20, 21}`)
  - `anomaly_analysis/v2/account_findings.MECHANICAL_ACCOUNT_FINDINGS: frozenset[str] = frozenset({"early_pack", "regular_reactions", "late_engagement", "late_growth", "synchronous_waves", "night_reactions", "view_packs", "view_waves", "early_response"})`
  - `anomaly_analysis/v2/account_findings.ORGANIZED_EXEMPT_KINDS: frozenset[str] = frozenset({"synchronous_waves", "early_response"})`
  - `anomaly_analysis/v2/account_findings.effective_mechanical_kinds(status2_kinds: Iterable[str], has_organized_response: bool) -> frozenset[str]`
  - `anomaly_analysis/v2/norms.combine(platform: str, raw: Mapping[UUID, Norm], *, isolated: frozenset[UUID] = frozenset()) -> NormSet`

- [ ] **Step 1: Write failing tests for full `ABSOLUTE_PATTERNS`, norm isolation, and `organized_response` exemption**

Add tests:
- `test_absolute_patterns_matches_all_absolute_detectors` (`ABSOLUTE_PATTERNS == {1, 6, 7, 8, 9, 13, 14, 15, 16, 17, 18, 19, 20, 21}`).
- `test_is_clean_rejects_weak_signals_from_patterns_14_to_21` (`level=1` with `pattern=14` or `17` or `19` → `is_clean` returns `False`).
- `test_combine_excludes_isolated_accounts_from_platform_and_own_norm` (isolated account is excluded from platform median `voters` AND omitted from `NormSet.accounts`, so `norm_set.for_account(isolated_id) == norm_set.platform`).
- `test_effective_mechanical_kinds_organized_response_exemption`:
  - `({"synchronous_waves", "early_response", "engagement_shift"}, True)` → `frozenset()` (ЮЗГУ ВК / РТУ МИРЭА not isolated).
  - `({"synchronous_waves", "night_reactions"}, True)` → `frozenset({"night_reactions"})` (Review Focus: real bot finding NOT masked by `organized_response`).
  - `({"late_engagement", "regular_reactions"}, False)` → `frozenset({"late_engagement", "regular_reactions"})` (ЮЗГУ MAX isolated).
- `test_norms_job_passes_audience_offset_and_isolates_mechanical_accounts` in `tests/test_anomaly_norms_job.py`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_anomaly_norms.py tests/test_anomaly_norms_job.py -k "absolute_patterns or patterns_14 or isolated or effective_mechanical" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `ABSOLUTE_PATTERNS`, `effective_mechanical_kinds`, `norms.combine(..., isolated=...)`, and `norms_job.py` wiring**

- Export `ABSOLUTE_PATTERNS` in `anomaly_analysis/v2/detectors/__init__.py` and import it in `norms_job.py`.
- Add `MECHANICAL_ACCOUNT_FINDINGS`, `ORGANIZED_EXEMPT_KINDS`, and `effective_mechanical_kinds()` to `anomaly_analysis/v2/account_findings.py`.
- Update `norms.py`: bump `NORM_MODEL_VERSION = "2.3.0"`; in `combine`, exclude `account in isolated` from both `voters` and `accounts` dict (guard: if excluding `isolated` leaves `< 15` voters when `len(all_voters) >= 15`, log warning and keep platform norm from clean voters only if `≥ 3`, else fallback gracefully).
- Update `norms_job.py`: load `audience_offsets` via `store.read_audience_offsets` and pass into `absolutely_clean(prepared, audience_offset)`; load isolated accounts via `store.read_mechanical_finding_accounts()` + `effective_mechanical_kinds()` and pass `isolated` into `combine(...)`.

- [ ] **Step 4: Run norm tests**

Run: `.venv/bin/python -m pytest tests/test_anomaly_norms.py tests/test_anomaly_norms_job.py tests/test_anomaly_norms_job_postgres.py tests/test_anomaly_norm_support.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/detectors/__init__.py anomaly_analysis/v2/account_findings.py anomaly_analysis/v2/norms.py anomaly_analysis/norms_job.py tests/test_anomaly_norms*.py
git commit -m "feat(anomaly): harden norm filtering and isolate persistent mechanical accounts"
```

---

### Task 4: 30-Day Tail Ledger (`v8`), Far-Tail Detection & Complete Account Finding `members`

**Files:**
- Modify: `anomaly_analysis/v2/tail_ledger.py`
- Modify: `anomaly_analysis/v2/account_tail.py`
- Modify: `anomaly_analysis/v2/account_findings.py`
- Test: `tests/test_account_findings.py`, `tests/test_anomaly_account_signals.py`

**Interfaces:**
- Produces:
  - `tail_ledger.VERSION = 8`, `READABLE_VERSIONS = (3, 4, 5, 6, 7, 8)`
  - `TailLedger` new optional fields: `far_start: Point | None = None`, `far_end: Point | None = None` (`14–30d` window, `MIN_FAR_SPAN = 3 * DAY`), property `far_late -> tuple[int, int] | None`
  - `TailLedger` daily `covered`/`growth` extended up to `30 * DAY` post age
  - `account_tail.py`: `metrics["farTail"]` (`posts`, `lateViews`, `lateReactions`, `ratio`, `cohort`) and `_status()` returning `2` on persistent `4–14d` tail OR persistent `14–30d` far tail (`far_late_reactions >= 20`, `ratio >= max(p90, 3*median)`, both halves, `≥ 4` active days in `≥ 2` ISO weeks)
  - `account_findings.py`: `regular_reactions` populates `members` with posts from flat days; `late_engagement` includes posts with late growth in either `4–14d` or `14–30d`.

- [ ] **Step 1: Write failing tests for `tail_ledger` v8, v3–v7 backward compatibility (Review Focus), 14–30d far-tail status 2, and `regular_reactions` members**

Add tests:
- `test_tail_ledger_v8_records_14_to_30d_far_tail_and_reads_v7` (post aged 28d gaining `+40` reactions on days 16–27 populates `far_start`/`far_end`/`far_late == (dv, 40)` and `growth` keys in days 15–28; `ledger_from_payload` on a v7 dict succeeds with `far_start is None`).
- `test_account_tail_detects_persistent_14_to_30d_far_tail` (account clean on days 4–14, but systematically gaining reactions on posts aged 15–29 days across 2+ weeks → `status == 2` via `farTail`; clean cohort stays `status == 0`).
- `test_regular_reactions_populates_members_from_even_days` (`finding.kind == "regular_reactions"` has non-empty `members` covering the posts from flat days).

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_account_findings.py tests/test_anomaly_account_signals.py -k "v8_records or 14_to_30d or regular_reactions_populates" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `tail_ledger` v8, `account_tail` far-tail metrics, and `account_findings` member population**

- Keep `payload()` compact (`farStart`/`farEnd` omitted when `None`; check serialized size stays `≤ ~500 B/post`).
- Extend `account_tail.py` `POSTS_FROM_DAYS = 30` (keep `POSTS_UNTIL_DAYS = 4`, `DAYS_WINDOW = 28`) and evaluate far-tail cohort across platforms when `≥ MIN_COHORT` accounts have eligible `14–30d` ledgers.
- Populate `members` for `regular_reactions` (posts belonging to day groups contributing to sub-threshold evenness) and `late_engagement` (posts with positive `late[1]` or `far_late[1]`).

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_account_findings.py tests/test_anomaly_account_signals.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/tail_ledger.py anomaly_analysis/v2/account_tail.py anomaly_analysis/v2/account_findings.py tests/test_account_findings.py tests/test_anomaly_account_signals.py
git commit -m "feat(anomaly): extend tail_ledger to 30 days (v8) and populate mechanical finding members"
```

---

### Task 5: Full-Series Volume Discount Estimator (`discount.py`) & Worker/Nightly Integration

**Files:**
- Create: `anomaly_analysis/v2/discount.py`
- Modify: `anomaly_analysis/v2/levels.py:163-205,295-315`
- Modify: `anomaly_analysis/v2/worker.py:240-265`
- Modify: `anomaly_analysis/account_tail_job.py:49-86`
- Test: `tests/test_anomaly_discounts.py` (create), `tests/test_anomaly_worker.py`, `tests/test_anomaly_view_discounts.py`

**Interfaces:**
- Consumes: `PreparedSeries`, `Sequence[Sign]` (from `levels.verdict`), `TailLedger`, `AccountFinding`, `effective_mechanical_kinds()`
- Produces:
  - `anomaly_analysis/v2/discount.estimate_post_discounts(prepared: PreparedSeries, level: Level, signs: Sequence[Sign]) -> tuple[int | None, int | None]` returning `(episode_reactions, episode_views)`
  - `anomaly_analysis/v2/discount.account_reaction_discounts(posts: Sequence[LedgerPost], findings: Sequence[AccountFinding], tail_profiles: Mapping[UUID, Mapping[str, Any]]) -> dict[UUID, int | None]`

- [ ] **Step 1: Write failing unit tests covering multi-wave, gradual expansion ("+50 vs +150"), dual-metric `joint_cliff`, exclusions, and account-pattern discounts**

Create `tests/test_anomaly_discounts.py`:
- `test_sums_multiple_non_overlapping_reaction_waves` (two separate `+60` and `+90` reaction packs on one post → `episode_reactions ≈ 150`, not `90`).
- `test_expands_burst_boundaries_to_capture_ramp_and_tail` (sharp `+50` burst embedded in a `+150` elevated-rate episode → expands boundaries until rate/ERV drops back to `< 3×` background, yielding `≥ 120` instead of `50`, subtracting organic background).
- `test_joint_cliff_discounts_both_views_and_reactions` (`joint_cliff` sign yields both `episode_reactions > 0` and `episode_views > 0`).
- `test_excludes_gap_write_off_erv_and_level1` (`level = 1`, `pattern = 4`, `10`, `15`, `21` → `(None, None)`).
- `test_account_reaction_discounts_respects_organized_response_exemption` (`early_pack` / `late_engagement` / `night_reactions` status 2 compute per-post excess from `tail_ledger`; `synchronous_waves` / `early_response` on an `organized_response` account produce `None`; capped at post counter).

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_anomaly_discounts.py -v`
Expected: FAIL (`ModuleNotFoundError: anomaly_analysis.v2.discount`).

- [ ] **Step 3: Implement `anomaly_analysis/v2/discount.py` and wire into `levels.py`, `worker.py`, `account_tail_job.py`**

- Eligible patterns: `ELIGIBLE_PATTERNS = frozenset({1, 2, 6, 7, 8, 9, 13, 14, 16, 17, 18, 19, 20})` with `strength >= STRONG` (`0.70`) and `level >= Level.PRONOUNCED_ANOMALY` (exclude `render.kind in {"gap", "write_off"}` and exclude `pattern == 2` when `render.get("consistent") is True`).
- For each metric (`Metric.REACTIONS`, `Metric.VIEWS`):
  - Collect `[start_age, end_age]` intervals from matching signs (for pattern `16` `joint_cliff`, contribute interval to BOTH metrics).
  - Expand each interval left/right on 15m/1h grid (max 1-cell pause, max 24h span) while rate `≥ 3×` background rate outside candidate intervals (or reaction-per-view share `≥ 3×` outside median ERV for reactions).
  - Merge overlapping intervals; compute sum of `max(0, observed_delta - expected_bg_delta)` using exact or bounded counter estimates; cap at final post counter; return `None` if `<= 0`.
- Call `estimate_post_discounts` in `levels.verdict` and attach to `PostVerdict`; persist via `worker.py` → `store.write_states`.
- In `account_tail_job.py` `run_findings`: compute `account_reaction_discounts` for status-2 effective mechanical findings (never touching `discounted_views` semantics!) and persist via `store.write_account_reaction_discounts`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_anomaly_discounts.py tests/test_anomaly_worker.py tests/test_anomaly_worker_postgres.py tests/test_anomaly_view_discounts.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/discount.py anomaly_analysis/v2/levels.py anomaly_analysis/v2/worker.py anomaly_analysis/account_tail_job.py tests/test_anomaly_discounts.py
git commit -m "feat(anomaly): add full-series post and account discount volume estimator"
```

---

## Stage B: Post-Level VK Promotion / Staircase & Post Card UI

### Task 6: Post-Level VK Promotion / Staircase Detector (`vk_promotion.py`) & `reach_findings.py` Upgrade

**Files:**
- Create: `anomaly_analysis/v2/vk_promotion.py`
- Modify: `anomaly_analysis/v2/levels.py:163-205`
- Modify: `anomaly_analysis/v2/reach_findings.py:340-530`
- Test: `tests/test_anomaly_vk_promotion.py` (create), `tests/test_reach_findings.py`

**Interfaces:**
- Consumes: `PreparedSeries`, `Norm | None` (VK platform norm), `audience_offset: int | None`, `BurstResponse | None`
- Produces:
  - `anomaly_analysis/v2/vk_promotion.detect_promotion(prepared: PreparedSeries, *, platform_norm: Norm | None, audience_offset: int | None, burst: BurstResponse | None) -> dict[str, Any] | None`
    Returns `None` or `{"kind": "staircase" | "late_start" | "live_burst", "summary": str, "days": int, "lateViews": int, "stopped": bool, "reasons": list[str]}`. Never emits `Sign` and never alters `Level`.
  - Updated `reach_findings._promotion_days` comparing day-`k` views against `min(own_base[k], platform_vk_base[k])` (so heavily promoted accounts like БГТУ им. Шухова do not blind themselves).

- [ ] **Step 1: Write failing tests for BGTU-style daytime staircase, spot promotion, Siberian offset, `audience_offset=None` (Review Focus), and bot rejection**

Create `tests/test_anomaly_vk_promotion.py`:
- `test_bgtu_style_5day_staircase_detected_with_level_zero` (5-day post with daytime ramps on days 2–6, flat night plateaus at 02–06 local, flat day 4→5 ratio `1.0`, stop on day 7, live reactions `5/1000` → `detect_promotion` returns `kind="staircase"`, `stopped=True`; full `assess()` returns `level == Level.NONE` and `verdict.promotion["kind"] == "staircase"`).
- `test_decoupled_bot_burst_never_marked_as_promotion` (same multi-day views but `0` reactions / `burst.outcome == "decoupled"` → `detect_promotion` returns `None`).
- `test_staircase_uses_audience_offset_and_abstains_when_none` (Siberian `audience_offset=+4` with local night plateau → detected; `audience_offset=None` → abstains on night-plateau staircase without error).
- `test_vk_video_and_repost_and_non_vk_return_none`.
- Add to `tests/test_reach_findings.py`: `test_promotion_days_not_blinded_when_account_promotes_most_posts` (account where 70% of posts have high day-2..5 views still detected via VK platform day-`k` baseline).

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_anomaly_vk_promotion.py tests/test_reach_findings.py -k "bgtu or decoupled_bot or audience_offset or not_blinded" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `vk_promotion.py`, wire into `levels.assess`, and update `reach_findings.py`**

- In `vk_promotion.py`:
  - Require `platform == "vk"`, not repost, not `views_ratio_unreliable`, not `burst.outcome == "decoupled"` (`surprise >= 4.0`).
  - **Staircase (`staircase`):** aggregate hourly views into audience-local days (requires `audience_offset is not None`) for post days `k ∈ [2..8]`. Find longest run of `≥ 3` consecutive days where each day has `views >= 300`, `views >= 3×` VK platform day-`k` expected views (from `platform_norm` or default VK decay fallback), quiet 4-hour audience window `≤ 0.25 ×` peak 4-hour window, day-over-day ratio within `[0.35, 1.05]`, total late views across run `≥ 3 000`, and reactions across run `≥ 25%` of post's early ERV (or `≥ 1.5 / 1000`). Mark `stopped = True` if the day after the run drops to `≤ 15%` of the run's last day.
  - Also support `late_start` (`V6 < 5% V72`, `V72 >= 2 000`, not decoupled) and `live_burst` (`burst.outcome == "coupled"`).
  - Generate concise Russian ADR-006 summary string.
- Wire `detect_promotion` into `levels.assess` passing `norms.platform if norms else None`, `audience_offset`, and `burst`; persist via `worker.py` → `store.write_states`.
- Update `reach_findings.py`: compute platform VK day-`k` median across all VK accounts in `_promotion_days` and compare against `min(own_base[k], platform_base[k])`; include posts with `promotion_kind IS NOT NULL` in account `promotion` summary where appropriate.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_anomaly_vk_promotion.py tests/test_reach_findings.py tests/test_anomaly_vk_reference.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add anomaly_analysis/v2/vk_promotion.py anomaly_analysis/v2/levels.py anomaly_analysis/v2/reach_findings.py tests/test_anomaly_vk_promotion.py tests/test_reach_findings.py
git commit -m "feat(anomaly): add post-level VK promotion staircase detector and fix self-blinding"
```

---

### Task 7: Post Analysis API & Post Card UI for VK Promotion

**Files:**
- Modify: `api/sql/analysis.py:19-61`
- Modify: `api/routes/analysis.py`
- Modify: `frontend/lib/types.ts`
- Modify: `frontend/components/anomaly-analysis.tsx:30-130`
- Test: `tests/test_api_anomaly_analysis.py`, `frontend/tests/anomaly.test.ts`

**Interfaces:**
- Consumes: `post_anomaly_state.promotion_kind`, `post_anomaly_state.promotion_meta`
- Produces (JSON on `GET /api/v1/publications/{id}/anomaly-analysis`):
  - `promotion: {"kind": str, "summary": str, "meta": dict} | null`
  - `ACCOUNT_LEVELS` `promotion` boolean = `(state.promotion_kind IS NOT NULL OR publication.id IN (SELECT publication_id FROM promoted))`

- [ ] **Step 1: Write failing API and frontend unit tests**

- In `tests/test_api_anomaly_analysis.py`: `test_publication_analysis_returns_post_level_promotion_with_level_zero` (asserts `body["level"] == 0` and `body["promotion"]["kind"] == "staircase"` and `body["promotion"]["summary"]`).
- In `frontend/tests/anomaly.test.ts`: test rendering `Summary` / card when `level === 0` and `promotion` is set → shows blue «Похоже на продвижение или ленту ВК» pill + summary + ADR-019 disclaimer instead of bare «Нет признаков».

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_api_anomaly_analysis.py -k "promotion" -v && cd frontend && pnpm test tests/anomaly.test.ts`
Expected: FAIL.

- [ ] **Step 3: Update SQL, API route, TS types, and `anomaly-analysis.tsx`**

- Add `state.promotion_kind, state.promotion_meta` to `STATE` in `api/sql/analysis.py` and combine `state.promotion_kind IS NOT NULL` in `ACCOUNT_LEVELS`.
- Return `promotion` object in `api/routes/analysis.py` (falling back to account-level `promotion` finding if `promotion_kind IS NULL` and post is in `POST_FINDINGS`).
- Add `promotion?: { kind: string; summary: string; meta?: Record<string, unknown> } | null` to `PublicationAnomalyAnalysis` in `frontend/lib/types.ts`.
- In `frontend/components/anomaly-analysis.tsx`: in `Summary`, when `line.level === 0 && analysis.promotion`, render a blue `StatusPill` / `PromotionMark` «Похоже на продвижение или ленту ВК» alongside calm status, and inside the expanded panel show `analysis.promotion.summary` + ADR-019 note («счётчики не различают платное продвижение и рекомендации ленты ВК; это контекст поста, а не признак накрутки»).

- [ ] **Step 4: Run API and frontend tests**

Run: `.venv/bin/python -m pytest tests/test_api_anomaly_analysis.py -v && cd frontend && pnpm test tests/anomaly.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add api/sql/analysis.py api/routes/analysis.py frontend/lib/types.ts frontend/components/anomaly-analysis.tsx tests/test_api_anomaly_analysis.py frontend/tests/anomaly.test.ts
git commit -m "feat(ui): surface post-level VK promotion context on publication analysis card"
```

---

## Stage C: Findings / Anti-findings Upgrade, Telegram Bot Calibration & Verification

### Task 8: Findings & Anti-findings Backend (`p95`, `strong_lift`, `view_index` fix, `discounted_*`, `source` filter)

**Files:**
- Modify: `api/findings.py`
- Modify: `api/params.py:114-195`
- Modify: `api/sql/findings.py`
- Modify: `api/routes/findings.py`
- Modify: `api/dto.py:498-576`
- Test: `tests/test_findings.py`, `tests/test_findings_postgres.py`

**Interfaces:**
- Produces (API query params & defaults):
  - `/api/v1/findings`: default `sort = "strong_lift"`, `promotion = "all"` (unchanged default everywhere). Allowed `sort`: `strong_lift`, `interaction_index`, `view_index`, `interactions24`, `views24`, `share_index`, `published_at`; legacy `comment_index` / `erv24` normalized to `strong_lift` (no 400 — Review Focus).
  - `/api/v1/findings/anomalous`: new `source` param (`all` default | `post` | `account_pattern`); allowed `sort`: `anomaly` (default), `discounted_reactions`, `discounted_reactions_share`, `discounted_views`, `published_at`; legacy `anomaly_share` → `discounted_reactions_share`, `anomaly_volume` → `discounted_reactions`.
- Produces (DTO fields):
  - `dto.finding`: adds `interactionP95: float | None`, `viewP95: float | None`, `accountPatternKinds: list[str]`.
  - `dto.anomalous_post`: adds `discountedReactions: int | None`, `discountedReactionsShare: float | None`, `discountedViews: int | None`, `discountedViewsShare: float | None`, `accountPatternKinds: list[str]`.

- [ ] **Step 1: Write failing unit & Postgres tests for all SQL/API behaviors + Review Focus edge cases**

Add to `tests/test_findings.py` and `tests/test_findings_postgres.py`:
- `test_norms_returns_p95_for_interactions_and_views` (single-pass `percentile_cont(0.95)` matches expected 95th percentile).
- `test_strong_lift_ranks_high_volume_university_above_tiny_baseline` (`150 → 600` ranks above `5 → 30`).
- `test_view_index_sort_uses_views_eligibility_not_interactions` (post with `view_index = 4.0`, `views = 500`, `interaction_index = 1.2` appears under `sort=view_index` and `sort=views24`).
- `test_legacy_sort_params_normalized_without_400` (`comment_index`, `erv24`, `anomaly_volume`, `anomaly_share` return `200`).
- `test_anomalous_sorts_by_discounted_reactions_and_views_full_with_fallback` (sorts cleanly by `discounted_reactions`, `discounted_reactions_share`, `discounted_views`; post with `NULL` `discounted_reactions` falls back to `episodeGrowth`, zero denominator returns `NULL` share without error).
- `test_anomalous_source_account_pattern_includes_level0_members_and_respects_organized_response` (`source=account_pattern` returns level-0 post from `early_pack` status 2, excludes `synchronous_waves` post on `organized_response` account, `source=post` returns only `level >= 2`).
- `test_findings_combines_post_level_and_account_level_promotion_with_default_all`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_findings.py tests/test_findings_postgres.py -k "p95 or strong_lift or view_index_sort or legacy_sort or discounted_reactions or source_account_pattern" -v`
Expected: FAIL.

- [ ] **Step 3: Implement backend changes in `api/findings.py`, `api/params.py`, `api/sql/findings.py`, `api/routes/findings.py`, `api/dto.py`**

- `NORMS` in `api/sql/findings.py`: add `percentile_cont(0.95) WITHIN GROUP (ORDER BY interactions) AS interaction_p95` and `percentile_cont(0.95) WITHIN GROUP (ORDER BY views) AS view_p95` in the exact same `GROUP BY account_id, hour_offset`.
- `FINDINGS`:
  - `promoted` CTE combines `account_anomaly_finding` (`kind='promotion'`) UNION `post_anomaly_state` (`promotion_kind IS NOT NULL`).
  - `account_patterns` CTE reads `account_anomaly_finding` with `status = 2` and `kind = ANY(MECHANICAL_ACCOUNT_FINDINGS)` excluding `kind IN ('synchronous_waves', 'early_response')` when the same `account_id` has `kind = 'organized_response'`, aggregating `array_agg(DISTINCT kind)` per `member AS publication_id`.
  - Compute `strong_lift = interaction_index * ln(1 + greatest(0, interactions - interaction_norm))`.
  - Fix `eligible` `above_norm`: for `sort IN ('view_index', 'views24')` require `view_index >= %(min_index)s AND views >= %(min_views)s` (`FINDING_MIN_VIEWS = 100`).
- `ANOMALOUS`:
  - Include posts matching `source = 'post'` (`level >= 2`), `source = 'account_pattern'` (`publication_id IN account_patterns`), or `source = 'all'` (union of both).
  - Read `state.discounted_reactions` and `state.discounted_views_full` (fallback to `top.growth` only for `anomaly` legacy display when both are `NULL`); compute shares safely with `nullif(latest.reactions_count, 0)` and `nullif(latest.views_count, 0)`.
- Update `api/params.py` (`FindingsQuery.source`, legacy sort normalization, `dimensions` cache key), `api/routes/findings.py` (accept `source` param), and `api/dto.py`.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_findings.py tests/test_findings_postgres.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add api/findings.py api/params.py api/sql/findings.py api/routes/findings.py api/dto.py tests/test_findings.py tests/test_findings_postgres.py
git commit -m "feat(findings): add p95 norms, strong_lift, views eligibility fix, and discounted anti-findings"
```

---

### Task 9: Findings / Anti-findings Frontend & Telegram Bot Viral-Post Calibration

**Files:**
- Create: `frontend/components/findings/source-filter.tsx`
- Modify: `frontend/lib/findings.ts`
- Modify: `frontend/lib/types.ts`
- Modify: `frontend/components/findings/findings-screen.tsx`
- Modify: `frontend/components/findings/anomalous-results.tsx`
- Modify: `telegram_bot/content.py:42-60,153-211`
- Modify: `telegram_bot/source.py:174-185`
- Test: `frontend/tests/findings.test.ts`, `tests/test_telegram_bot_content.py`, `tests/test_telegram_bot_source.py`

**Interfaces:**
- Consumes: Task 8 API params (`source`, new `sort` values) & DTO fields (`interactionP95`, `viewP95`, `accountPatternKinds`, `discountedReactions`, `discountedViews`).
- Produces:
  - `telegram_bot/content.py` constants: `SPIKE_MIN_AGE_HOURS = 6`, `SPIKE_MAX_AGE_HOURS = 48`, `SPIKE_INDEX = 3.5`, `SPIKE_MIN_EXCESS = 25`, `SPIKE_VIEW_INDEX = 3.0`, `SPIKE_MIN_VIEW_EXCESS = 500`
  - `telegram_bot/source.py` `findings_all_pages(*, institution: int, platform: str, period: str, suspicious: bool, max_pages: int = 4) -> dict` following `nextCursor` while `hasMore` is true.

- [ ] **Step 1: Write failing frontend and bot tests**

- In `frontend/tests/findings.test.ts`:
  - Default `above_norm` sort is `strong_lift`, `promotion` default stays `all`, `comment_index`/`erv24` removed from `FINDINGS_SORT_OPTIONS` and legacy URLs normalize safely.
  - `anomalous` exposes `source` (`all | post | account_pattern`) and new sort options (`discounted_reactions`, `discounted_reactions_share`, `discounted_views`, `anomaly`, `published_at`).
- In `tests/test_telegram_bot_content.py` & `tests/test_telegram_bot_source.py`:
  - `test_is_spike_requires_age_6_p95_index_and_excess` (1h post with `×4.0` → `False`; 6h post below `p95` → `False`; 6h post with `×3.6`, `>= p95`, excess `+30` → `True`; 6h post with `views >= viewP95`, `viewIndex = 3.2`, excess `+600` → `True`).
  - `test_is_spike_excludes_promotion_and_account_patterns_and_missing_p95` (`promotion=True` → `False`; `accountPatternKinds=["early_pack"]` → `False`; `interactionP95=None` → `False`, Review Focus).
  - `test_check_spikes_paginates_next_cursor_for_views_spike_past_limit_50` (page 1 has `hasMore=True, nextCursor="c2"`, page 2 contains a views-only spike → announced).

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/python -m pytest tests/test_telegram_bot_content.py tests/test_telegram_bot_source.py -k "is_spike or paginates" -v && cd frontend && pnpm test tests/findings.test.ts`
Expected: FAIL.

- [ ] **Step 3: Implement frontend findings UI & Telegram bot updates**

- Frontend:
  - Update `frontend/lib/findings.ts` (`AboveNormSort`, `AnomalousSort`, `FindingsSource`, `FINDINGS_SORT_OPTIONS`, `ANOMALOUS_SORT_OPTIONS`, `normalizeFindingsQuery`, `findingsHrefQuery`).
  - Update `frontend/lib/types.ts` with new optional fields.
  - Add `source-filter.tsx` segmented filter (`Все / Постовые L2–L3 / По схеме аккаунта`) shown on `view === "anomalous"` in `findings-screen.tsx`.
  - Update `anomalous-results.tsx` to display `discountedReactions` / `discountedViews` and `accountPatternKinds` pills cleanly (ADR-006 phrasing).
- Telegram bot:
  - Update `_is_spike(item)` in `telegram_bot/content.py` with the exact rules from §5.7.
  - Add `findings_all_pages` in `telegram_bot/source.py` (capped at `max_pages = 4` = `PAGE_CAP = 200`, reusing the existing cache per `(path, params)`) and call it from `check_spikes`.

- [ ] **Step 4: Run bot and frontend test suites**

Run: `.venv/bin/python -m pytest tests/test_telegram_bot_content.py tests/test_telegram_bot_source.py tests/test_telegram_bot_render.py -v && cd frontend && pnpm check`
Expected: PASS (lint, types, unit, and browser checks green).

- [ ] **Step 5: Commit**

```bash
git add frontend/lib/findings.ts frontend/lib/types.ts frontend/components/findings/ frontend/tests/findings.test.ts telegram_bot/content.py telegram_bot/source.py tests/test_telegram_bot_*.py
git commit -m "feat(findings,bot): upgrade findings UI/anti-findings filters and calibrate bot spike alerts"
```

---

### Task 10: Calibration & No-Regression Gate on Production Copy (`mranked_prod_20261117`)

**Files:**
- Create (scratch or `research/`): calibration verification script run against local `mranked_prod_20261117` (read-only)
- Modify (only if calibration reveals threshold tuning): constants in `linear_feed.py`, `reaction_stream.py`, `vk_promotion.py`, `account_tail.py`, `api/sql/findings.py` + `docs/features/anomaly-analysis.md` / `docs/research/anomaly-methods-v2.md`

- [ ] **Step 1: Run quality calibration on `mranked_prod_20261117`**

Verify across the benchmark cohorts from Spec §6:
- Clean/federal accounts (`МФТИ`, `ВШЭ`, `РАНХиГС`, `СФУ`, `ПНИПУ`): L2–L3 share does not increase; 0 false positives from new `linear_feed` / `joint_cliff` / `farTail`.
- VK promotion (`БГТУ им. Шухова` incl. `#33249`, `СмолГУ`, 5 MIPT Ads posts): tagged with `promotion`, `level == 0`.
- Mobilized audiences (`ЮЗГУ ВК`, `РТУ МИРЭА`): stay on `organized_response`, NOT isolated in norms, NOT flagged in `source=account_pattern`.
- Known mechanical boosts (`Губкинский`, `МИФИ`, `МИСИС`, `СКФУ`, `КБГУ`, `ЧГУ MAX`, `ЮЗГУ MAX`): higher `discounted_reactions` capture on multi-wave/gradual posts, isolated from inflating own norms.

- [ ] **Step 2: Run performance & memory benchmarks (`AGENTS.md`)**

Run:
- `.venv/bin/python benchmarks/anomaly_throughput.py` → verify p95 per post stays well inside `50 ms` budget and peak RAM `≤ 384 MB`.
- Run `EXPLAIN (ANALYZE, BUFFERS)` on `NORMS`, `FINDINGS` (`strong_lift`, `view_index`), and `ANOMALOUS` (`source=all`, `source=account_pattern`, `sort=discounted_reactions`) against `mranked_prod_20261117` → verify index usage (no full seq scan of `post_anomaly_state`), cold/warm p50/p95 no worse than baseline.
- Verify `tail_ledger` v8 average jsonb payload size stays `≤ 500 bytes/post`.

- [ ] **Step 3: Update docs & run full repository gate**

- Update `docs/features/anomaly-analysis.md` and `docs/research/anomaly-methods-v2.md` to document v3 detectors, norm isolation, `tail_ledger` v8, `discounted_reactions`, and post-level VK `promotion`.
- Run: `make test` (`.venv/bin/python -m pytest tests anomaly_analysis -q` + `cd frontend && pnpm check`).
Expected: 100% PASS.

- [ ] **Step 4: Commit calibration & docs**

```bash
git add docs/features/anomaly-analysis.md docs/research/anomaly-methods-v2.md
git commit -m "docs(anomaly): document v3 detectors, norm isolation, discounts, and calibration results"
```
