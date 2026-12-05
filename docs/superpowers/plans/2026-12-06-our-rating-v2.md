# Project 2: «Наша формула» v2, Auth-Only «М-Рейтинг без накрутки» v2 & Findings Badge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement «Наша формула» v2 (`m-ranked-own-social` v2) with fair size normalization (`trim10(V) / √N` + view-scaled ERV) and full `0099` anomaly cleaning, upgrade «М-Рейтинг без накрутки» (`m-rating-social-clean` v2) to `0099` and restrict it strictly to authenticated users, refresh `/rating/own` and `/methodology/rating-forecast` to concise visual/formula presentation with a beta badge, and fix the wrapping account-pattern badge on `/findings/anomalous`.

**Architecture:** Expand-only migration `0100` appends immutable `version = 2` definitions for both formulas while preserving v1 intact; SQL aggregates drop `LATERAL jsonb_array_elements` in favor of `0099` columns with `context_recheck` L2 fallback, window-function 10%-trimmed views, `farTail` excess, and `organized_response` lookup; «М-Рейтинг без накрутки» moves to `/api/v1/admin/rating/clean*` (`no-store`, `VIEWER`/`EDITOR`/`ADMIN`), SSR-gated `/rating/clean` (`X-Accel-Expires: 0`, `notFound()` when anonymous), and a client-side `/manage/session` probe in `RatingTabs` so public Nginx HTML caches never leak the private tab.

**Tech Stack:** Python 3.13, FastAPI, PostgreSQL 18, Next.js App Router (TypeScript, React, Tailwind/shadcn), OpenAPI (`m-ranked-v1.yaml`), pytest, Vitest/Node test runner.

**Spec:** `docs/superpowers/specs/2026-12-04-our-rating-v2-design.md`

## Global Constraints

- `FORMULA_V1` (`m-ranked-own-social` v1) and `FORMULA_CLEAN_V1` (`m-rating-social-clean` v1) remain immutable in code and DB; v2 is added via expand-only `db/migrations/0100_own_and_clean_rating_v2.sql` with exact `source_hash` verified by Postgres tests.
- Strict ADR-006 / ADR-019 neutral terminology everywhere in UI, tooltips, OpenAPI descriptions, and methodology (statistical indicators, never accusations of cheating; VK promotion is not penalized or labeled artificial).
- No changes to `operations/nginx/`; private `/rating/clean` must set `X-Accel-Expires: 0` + `Cache-Control: no-store`, and public `/rating` & `/rating/own` SSR HTML must never include the private tab.
- OpenAPI changes require `cd frontend && pnpm generate:api && pnpm check:api`; public `PUBLIC_DOMAINS` in `frontend/lib/revision-cache.ts` must not include `clean`.
- No regressions in SQL plans (`EXPLAIN (ANALYZE, BUFFERS)`), job runtime/memory, or existing tests (`AGENTS.md`, `docs/architecture/AGENT_GUIDE.md`); work only in branch `feat/own-rating-v2`.

## Review Focus

- **Small post sample (`n = 1..4`) in SQL trimmed mean:** `floor(0.10 * n) = 0` must average all `n` posts (never drop every row or return `NULL` when `viewed_posts > 0`). Pinned in Task 3 Postgres test.
- **Zero clean views after full discount (`views == pack_views`):** `trimmed_views = 0`, `reach = 0`, `erv = None`, `erv_adj = None` must produce subscores `0.0` without `ZeroDivisionError` or `math.log` domain error. Pinned in Task 1 unit test.
- **`context_recheck` downgrading an L2 post to `< 2` when `discounted_views_full` & `discounted_reactions` are populated:** both `OWN_ACCOUNTS` and `PLATFORM_INFLATION` must suppress `episode_*` and fall back only to `discounted_views` and `account_discounted_reactions`. Pinned in Task 3 Postgres tests.
- **`farTail`-only account in `smart_account()` (`near < p90`, `far >= p90`, `far_late_reactions >= 20` vs `< 20`):** must trigger when `>= 20` and abstain when `< 20`, reporting far-tail `tailRatio`/`tailP90` in `explanation.smart` and never exceeding 100% total removal when combined via `max(discounts, smart)`. Pinned in Task 2 unit tests.
- **Anonymous access to `/rating/clean`, `/api/v1/admin/rating/clean*`, `/api/v1/rating/clean*`, and `/manage/session`:** `/api/v1/rating/clean*` must 404, `/api/v1/admin/rating/clean*` must 401 without session, `/rating/clean` must 404 with `X-Accel-Expires: 0` + `Cache-Control: no-store`, and `/manage/session` without cookie must return `200 {"signedIn": false}` without calling FastAPI. Pinned in Tasks 4 & 5 tests.

---

## File Structure

- **Backend formula & jobs:**
  - `api/own_rating.py` — `FORMULA_V2`, `FORMULA_CURRENT = FORMULA_V2`, v1/v2 dispatch, `trimmed_views` / `raw_trimmed_views` / `has_organized_response`, `reach = V80% / N^0.5`, `erv_adj = ERV * (V80%/1000)^beta`, `even_account()` exemption.
  - `api/tools/own_rating.py` — map new SQL columns (`mature_trimmed_views`, `mature_raw_trimmed_views`, `trimmed_views`, `raw_trimmed_views`, `has_organized_response`) in `account_month()`.
  - `api/rating_clean.py` — `FORMULA_CLEAN_V2`, `FORMULA_CLEAN_CURRENT = FORMULA_CLEAN_V2`, `farTail` trigger & excess in `smart_account()`, `max(reactions, smart_reactions)` combination in `cleaned()`/`clean_month()`.
  - `api/tools/rating_forecast.py` — pass `formula_clean=rc.FORMULA_CLEAN_CURRENT` to `clean_month()`.
- **Database & SQL:**
  - `db/migrations/0100_own_and_clean_rating_v2.sql` — insert `version = 2` rows for `m-ranked-own-social` and `m-rating-social-clean`.
  - `api/sql/own_rating.py` — `OWN_ACCOUNTS` using `0099` columns + `context_recheck` fallback + window trimmed mean + `farTail` + `has_organized_response`.
  - `api/sql/rating.py` — `PLATFORM_INFLATION` using `0099` columns + `context_recheck` fallback; `ACCOUNT_SMART` adding `farTail` fields.
- **API routes & OpenAPI contract:**
  - `api/routes/rating.py` — v1/v2 `own_body()`; replace public `/api/v1/rating/clean*` with admin `/api/v1/admin/rating/clean*` (`READ`, `no-store`).
  - `contracts/openapi/m-ranked-v1.yaml` & `contracts/openapi/m-ranked-v1-client.ts` — sync paths and `OwnRatingFormula` / `OwnRatingPlatformMetrics` schemas.
  - `frontend/lib/revision-cache.ts`, `frontend/lib/api-reference.ts`, `frontend/lib/api-reference.generated.json`, `frontend/lib/api.ts`, `frontend/lib/catalog-api.ts` — remove `clean` from public cache/API/reference; add clean readers to `catalogReader`.
- **Frontend pages, components, methodology & badge fix:**
  - `frontend/proxy.ts` — treat `/rating/clean` as `administrative`; set `X-Accel-Expires: 0` on administrative responses.
  - `frontend/app/manage/session/route.ts` — lightweight `GET /manage/session` Route Handler.
  - `frontend/components/rating/rating-tabs.tsx` — client component checking `/manage/session` to show 3rd tab only to authenticated users.
  - `frontend/app/rating/clean/page.tsx` & `frontend/components/rating/clean-table.tsx` — auth-only page (`notFound()` when anonymous) and restored clean table.
  - `frontend/app/rating/own/page.tsx`, `frontend/lib/own-rating.ts`, `frontend/lib/types.ts` — visual-first v2 method block with `Тестируем формулу · v2` badge and v1/v2 rendering.
  - `frontend/content/methodology/rating-forecast.mdx` — concise formula-first v2 «Наш рейтинг» section.
  - `frontend/lib/findings.ts` & `frontend/components/findings/anomalous-results.tsx` — short single-line account-pattern chips (`rounded-md whitespace-nowrap`) with full title tooltip.

---

### Task 1: «Наша формула» v2 — Python calculation module & job mapper

**Files:**
- Modify: `api/own_rating.py`
- Modify: `api/tools/own_rating.py:50-67`
- Test: `tests/test_own_rating.py`
- Test: `tests/test_own_rating_job.py`

**Interfaces:**
- Produces in `api/own_rating.py`:
  - `FORMULA_V2: dict[str, Any]` (`version = 2`, `beta = True`, `viewsAgg = {"kind": "trimmed_mean", "trimFraction": 0.1}`, `reachExponent = 0.5`, `reach = {"telegram": {"low": 6.5, "high": 35.5}, "vk": {"low": 9.3, "high": 62.5}, "max": {"low": 4.8, "high": 17.9}, "rutube": {"low": 0.11, "high": 5.2}}`, `ervScaleRefViews = 1000`, `ervScaleBeta = {"telegram": 0.2, "vk": 0.1, "max": 0.35, "rutube": 0.0}`, `erv = {"telegram": {"low": 0.0093, "high": 0.0354}, "vk": {"low": 0.0099, "high": 0.0295}, "max": {"low": 0.0109, "high": 0.038}, "rutube": {"low": 0.0015, "high": 0.0391}}`, `discounts = {...}`, `lateExcess = {..., "includeFarTail": True, "combine": "max(discounts, late)"}`, `evenResponse = {..., "needsLateExcess": False, "exemptFindings": ["organized_response"], "cap": "platform_median_erv_adjusted"}`)
  - `FORMULA_CURRENT = FORMULA_V2`
  - `AccountMonth(..., trimmed_views: float | None = None, raw_trimmed_views: float | None = None, has_organized_response: bool = False)`
  - `PlatformMonth(..., trimmed_views: float | None = None, raw_trimmed_views: float | None = None)`
  - `adjusted_erv(erv: float | None, views_level: float | None, platform: str, formula: Mapping[str, Any] = FORMULA_CURRENT) -> float | None`
  - `platform_score(...)` emitting `metrics["ervAdjusted"]` (v2) alongside existing keys, and preserving exact v1 behavior when `formula=FORMULA_V1`.

- [ ] **Step 1: Write failing unit tests in `tests/test_own_rating.py` and `tests/test_own_rating_job.py`**

Add tests pinning:
- `test_v2_reach_uses_trimmed_views_and_sqrt_students`: verifies `reach = trimmed_views / math.sqrt(students)` and log subscore against `FORMULA_V2["reach"]`.
- `test_v2_erv_is_scaled_by_views_beta`: verifies `erv_adj = erv * (trimmed_views / 1000) ** beta[platform]` for `max` (`beta=0.35`) and unchanged for `rutube` (`beta=0.0`), and `metrics["ervAdjusted"]` is populated.
- `test_v2_even_response_triggers_without_tail_unless_organized_response`: verifies `even_account()` returns `True` when `late_share=None` and `has_organized_response=False`, and `False` when `has_organized_response=True` (Variant A exemption).
- `test_v2_zero_clean_views_does_not_crash`: `views == pack_views`, `trimmed_views = 0.0` yields `reach = 0.0`, `engagement = 0.0`, `erv = None`, `ervAdjusted = None`.
- `test_v1_formula_remains_unchanged_and_compatible`: passing `formula=own.FORMULA_V1` reproduces V1 linear `mean(V)/N`, flat ERV, and `needsLateExcess=True`.
- In `tests/test_own_rating_job.py`: `test_account_month_maps_v2_trimmed_views_and_organized_flag` verifying mature vs fallback non-mature selection of `trimmed_views` / `raw_trimmed_views` and `has_organized_response`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_own_rating.py tests/test_own_rating_job.py -v`
Expected: FAIL (`AttributeError: module 'api.own_rating' has no attribute 'FORMULA_V2'`).

- [ ] **Step 3: Implement `FORMULA_V2` in `api/own_rating.py` and mapper in `api/tools/own_rating.py`**

- Keep `FORMULA_V1` untouched; add `FORMULA_V2` with exact spec thresholds and set `FORMULA_CURRENT = FORMULA_V2`.
- Extend `AccountMonth` and `PlatformMonth` with optional fields (`trimmed_views`, `raw_trimmed_views`, `has_organized_response`). In `combine()`, compute `viewed_posts`-weighted mean of `trimmed_views` / `raw_trimmed_views` (falling back to `(views - pack_views) / viewed_posts` or `views / viewed_posts` when `None` for backwards compatibility in tests/v1).
- In `even_account()`, return `False` when `account.has_organized_response and "organized_response" in rule.get("exemptFindings", ())`.
- Add `adjusted_erv(erv, views_level, platform, formula)`: for `version == 1` or `beta == 0` return `erv`; if `erv is None or views_level is None or views_level <= 0` return `None`; return `erv * ((views_level / ref) ** beta)`.
- In `clean_erv()` / `median_clean_erv()`, compute median over `adjusted_erv` when `formula["version"] >= 2`.
- In `platform_score()`, dispatch cleanly on `v2 = formula["version"] >= 2`:
  - `average`: for v2 use `month.trimmed_views` (clean) or `month.raw_trimmed_views` (raw), with fallback to `views / month.viewed_posts`; for v1 use `views / month.viewed_posts`.
  - `reach`: `average / (students ** formula.get("reachExponent", 1.0))` and range key `"reach"` if v2 else `"reachPerStudent"`.
  - `erv_metric`: `adjusted_erv(erv, average, platform, formula)` if v2 else `erv`; apply `erv_cap` to `erv_metric` (and scale raw `erv` or store `ervAdjusted` in `metrics`).
- Update `api/tools/own_rating.py::account_month()` to pass `trimmed_views`, `raw_trimmed_views`, and `has_organized_response=bool(row.get("has_organized_response"))`.

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv/bin/pytest tests/test_own_rating.py tests/test_own_rating_job.py -v`
Expected: PASS (all existing + new tests green).

- [ ] **Step 5: Commit**

```bash
git add api/own_rating.py api/tools/own_rating.py tests/test_own_rating.py tests/test_own_rating_job.py
git commit -m "feat(rating): add own rating FORMULA_V2 math and job mapping"
```

---

### Task 2: «М-Рейтинг без накрутки» v2 — Python calculation module & forecast job wiring

**Files:**
- Modify: `api/rating_clean.py`
- Modify: `api/tools/rating_forecast.py:162-215`
- Test: `tests/test_rating_clean.py`
- Test: `tests/test_rating_forecast_job.py`

**Interfaces:**
- Produces in `api/rating_clean.py`:
  - `FORMULA_CLEAN_V2: dict[str, Any]` (`version = 2`, `discounts` + `smart` with `includeFarTail: True`, `farTailMinReactions: 20`, `combine: "max(discounts, smart)"`)
  - `FORMULA_CLEAN_CURRENT = FORMULA_CLEAN_V2`
  - `smart_account(row, platform, interactions, formula=FORMULA_CLEAN_CURRENT) -> Smart | None` accepting optional `far_tail_ratio`, `far_tail_p90`, `far_tail_median`, `far_late_reactions`, `far_late_views` keys in `row`
  - `cleaned(month, inflation, *, clean_formula=FORMULA_CLEAN_CURRENT) -> rf.PlatformMonth` using `max(inflation.reactions, inflation.smart_reactions)` when `clean_formula["version"] >= 2` (and `+` when `version == 1`)
  - `clean_month(..., clean_formula: Mapping[str, Any] = FORMULA_CLEAN_CURRENT)` reporting incremental `smartReactions = max(0, min(month.interactions, item.smart_reactions) - removed_reactions)` for v2.

- [ ] **Step 1: Write failing unit tests in `tests/test_rating_clean.py`**

Add tests pinning:
- `test_smart_account_v2_triggers_on_far_tail_only_when_min_reactions_met`: `tail_ratio < tail_p90`, `far_tail_ratio >= far_tail_p90`, `far_late_reactions = 25` triggers `Smart` with `tail_ratio == far_tail_ratio`, `tail_p90 == far_tail_p90`; same input with `far_late_reactions = 15` returns `None`.
- `test_smart_account_v2_sums_near_and_far_tail_excess`: both near and far tails present → excess combines both, denominator includes `early + near_late + far_late`, clamped to `1.0`.
- `test_cleaned_v2_uses_max_of_discounts_and_smart_without_double_count`: `reactions=120, smart.reactions=150` removes `150` total (`removedReactions=120`, incremental `smartReactions=30`), and `reactions=120, smart.reactions=80` removes `120` total (`smartReactions=0`).
- `test_clean_v1_remains_additive_when_explicitly_passed`: `clean_formula=rc.FORMULA_CLEAN_V1` retains v1 additive behavior.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_rating_clean.py tests/test_rating_forecast_job.py -v`
Expected: FAIL (`AttributeError: module 'api.rating_clean' has no attribute 'FORMULA_CLEAN_V2'`).

- [ ] **Step 3: Implement `FORMULA_CLEAN_V2` in `api/rating_clean.py` and wire in `api/tools/rating_forecast.py`**

- Keep `FORMULA_CLEAN_V1` untouched; add `FORMULA_CLEAN_V2` and set `FORMULA_CLEAN_CURRENT = FORMULA_CLEAN_V2`.
- Update `smart_account()` to check near tail (`tail_ratio >= tail_p90`) OR (when `rule.get("includeFarTail")`) far tail (`far_tail_ratio >= far_tail_p90` and `(far_late_reactions or 0) >= rule.get("farTailMinReactions", 20)`). Compute `near_excess` and `far_excess`, `denom = early + late + far_late`, `share = min(1.0, (near_excess + far_excess) / denom)`. Store near `tail_ratio`/`tail_p90` if near triggered, else far `far_tail_ratio`/`far_tail_p90`.
- Update `cleaned()` and `clean_month()` to combine via `max` when `clean_formula.get("version", 1) >= 2` and compute incremental `smartReactions` in `explanation`.
- In `api/tools/rating_forecast.py::_record_clean()`, pass `clean_formula=rc.FORMULA_CLEAN_CURRENT` into `rc.clean_month(...)`.

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv/bin/pytest tests/test_rating_clean.py tests/test_rating_forecast_job.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add api/rating_clean.py api/tools/rating_forecast.py tests/test_rating_clean.py tests/test_rating_forecast_job.py
git commit -m "feat(rating): add FORMULA_CLEAN_V2 with farTail and max-dedup"
```

---

### Task 3: Migration `0100` & SQL v2 aggregates (`OWN_ACCOUNTS`, `PLATFORM_INFLATION`, `ACCOUNT_SMART`)

**Files:**
- Create: `db/migrations/0100_own_and_clean_rating_v2.sql`
- Modify: `api/sql/own_rating.py`
- Modify: `api/sql/rating.py:168-302`
- Test: `tests/test_own_rating_postgres.py`
- Test: `tests/test_rating_clean_postgres.py`

**Interfaces:**
- Consumes: `analytics.post_anomaly_state.{discounted_reactions, discounted_views_full, discounted_views, account_discounted_reactions, review_status}` (from `0099`), `analytics.post_anomaly_context_recheck`, `analytics.account_tail_profile.metrics->'farTail'`, `analytics.account_anomaly_finding` (`kind = 'organized_response'`).
- Produces:
  - Migration `0100` rows in `rating.formula_definition`:
    - `('m-ranked-own-social', 2)` with `source_hash = 'a8590ea71f77ea9a183b685f201596f8c7ccd6672bc30b0212dd4726b772f4d1'`
    - `('m-rating-social-clean', 2)` with `source_hash = '6d38dcf48da8091608d95f6cf1882c661fc54be77a7b5ae89a7a1e1b254ec5b9'`
  - `OWN_ACCOUNTS` columns added: `mature_trimmed_views`, `mature_raw_trimmed_views`, `trimmed_views`, `raw_trimmed_views`, `has_organized_response`.
  - `ACCOUNT_SMART` columns added: `far_tail_ratio`, `far_tail_p90`, `far_tail_median`, `far_late_reactions`, `far_late_views`.

- [ ] **Step 1: Write failing Postgres tests in `tests/test_own_rating_postgres.py` and `tests/test_rating_clean_postgres.py`**

Add/update Postgres tests (under role `api_read`) pinning:
- `test_own_formula_v2_matches_the_python_definition`: checks `version = 2` row in `rating.formula_definition` equals `own.FORMULA_V2` and matches canonical SHA-256 `source_hash` (while keeping `version = 1` check!).
- `test_own_accounts_v2_discounts_recheck_trimmed_mean_fartail_and_organized_as_api_read`:
  - 10 posts with 1 huge outlier (`views = 100_000`) and 9 normal posts (`views = 1000..1800`) → `mature_trimmed_views` drops top & bottom 10% (`floor(0.10 * 10) = 1` from each end) while small 2-post account keeps all 2 posts (`floor(0.10 * 2) = 0`).
  - L2 post with `discounted_views_full=500, discounted_reactions=80` → deducted normally.
  - L2 post downgraded by `post_anomaly_context_recheck` (`effective_level = 1`) with `discounted_views_full=500, discounted_views=100, discounted_reactions=80, account_discounted_reactions=20` → deducts ONLY fallback `100` views and `20` reactions.
  - `review_status = 'dismissed'` → deducts `0`.
  - `account_tail_profile` with `farTail` JSONB → `late_share` includes both near and far excess.
  - `account_anomaly_finding(kind='organized_response', status=1)` → `has_organized_response is True`.
- `test_clean_formula_v2_matches_the_python_definition`: checks `version = 2` row equals `rc.FORMULA_CLEAN_V2` + `source_hash` (keeping `version = 1` check!).
- `test_platform_inflation_v2_uses_0099_columns_and_recheck_fallback_as_api_read`: verifies `discounted_views_full`/`discounted_reactions` on L2/L3, fallback to `discounted_views`/`account_discounted_reactions` on `context_recheck` downgrade, `0` on `dismissed`, and `farTail` fields returned by `ACCOUNT_SMART`.

- [ ] **Step 2: Apply migration `0100` & create `db/migrations/0100_own_and_clean_rating_v2.sql`**

Create `db/migrations/0100_own_and_clean_rating_v2.sql` (`BEGIN; SET LOCAL lock_timeout = '5s'; INSERT ... ON CONFLICT (formula_key, version) DO NOTHING; COMMIT;` with rollback comment matching `0094`/`0095`).

- [ ] **Step 3: Update `api/sql/own_rating.py` and `api/sql/rating.py`**

- In `api/sql/own_rating.py::OWN_ACCOUNTS`:
  - Remove `from .rating import _SIGNAL_SIZE` and `LATERAL jsonb_array_elements(post.signals)`.
  - Compute per-post `pack_views` and `pack_reactions` using `state.review_status` and `coalesce(recheck.effective_level, state.level, 0) < 2` fallback to `state.discounted_views` / `state.account_discounted_reactions`, else `state.discounted_views_full` / `state.discounted_reactions` (clamped by `least(..., views/interactions)` and `0` when `views IS NULL`).
  - Add CTEs `ranked_all` and `ranked_mature` (filtering `views IS NOT NULL`) with `row_number() OVER (PARTITION BY account_id ORDER BY clean_views, pub_id)` and `row_number() OVER (PARTITION BY account_id ORDER BY views, pub_id)` + `count(*) OVER (PARTITION BY account_id)` to compute `trimmed_views`, `raw_trimmed_views`, `mature_trimmed_views`, `mature_raw_trimmed_views` via `avg(...) FILTER (WHERE rn > floor(0.10 * cnt) AND rn <= cnt - floor(0.10 * cnt))` (with `coalesce(..., avg(...))` safety fallback).
  - Extend `tail` CTE to sum near excess + `farTail` excess divided by `earlyReactions + lateReactions + coalesce(farTail.lateReactions, 0)` clamped by `least(1.0, ...)`.
  - Add `EXISTS (SELECT 1 FROM analytics.account_anomaly_finding f WHERE f.account_id = account.id AND f.kind = 'organized_response' AND f.status >= 1) AS has_organized_response`.
- In `api/sql/rating.py`:
  - Update `PLATFORM_INFLATION` to remove `LATERAL jsonb_array_elements` and apply the exact same `0099` + `context_recheck` fallback rule. (Remove unused `_SIGNAL_SIZE` only if nothing else in the repo imports it; verify with `git grep _SIGNAL_SIZE` first.)
  - Extend `ACCOUNT_SMART` SELECT with `(tail.metrics->'farTail'->>'ratio')::float8 AS far_tail_ratio`, `far_tail_p90`, `far_tail_median`, `far_late_reactions`, `far_late_views`.

- [ ] **Step 4: Run Postgres tests on `mranked_findings_it` (with `0099` + `0100` applied)**

Run: `.venv/bin/pytest tests/test_own_rating_postgres.py tests/test_rating_clean_postgres.py -v`
Expected: PASS (zero skips; all `api_read` tests green).

- [ ] **Step 5: Commit**

```bash
git add db/migrations/0100_own_and_clean_rating_v2.sql api/sql/own_rating.py api/sql/rating.py tests/test_own_rating_postgres.py tests/test_rating_clean_postgres.py
git commit -m "feat(db,rating): add migration 0100 and SQL v2 aggregates using 0099 discounts"
```

---

### Task 4: API routes, auth-only `/api/v1/admin/rating/clean*`, OpenAPI & cache boundaries

**Files:**
- Modify: `api/routes/rating.py`
- Modify: `contracts/openapi/m-ranked-v1.yaml`
- Regenerate: `contracts/openapi/m-ranked-v1-client.ts`
- Modify: `frontend/lib/revision-cache.ts:12-15`
- Modify: `frontend/lib/api-reference.ts` & regenerate `frontend/lib/api-reference.generated.json`
- Modify: `frontend/lib/api.ts:185-195`
- Modify: `frontend/lib/catalog-api.ts`
- Modify: `tests/test_rating_routes.py`, `tests/test_api_contract.py`, `frontend/tests/revision-cache.test.ts`

**Interfaces:**
- Produces:
  - `GET /api/v1/rating/own` returning `OwnRating` whose `formula` supports v1 (`reachPerStudent`, `erv`) and v2 (`beta`, `reach`, `reachExponent`, `trimFraction`, `ervScaleRefViews`, `ervScaleBeta`, `erv`), and `OwnRatingPlatformMetrics` including optional `ervAdjusted: number | null`.
  - `GET /api/v1/admin/rating/clean/months` & `GET /api/v1/admin/rating/clean?month=YYYY-MM` protected by `Depends(require_roles("VIEWER", "EDITOR", "ADMIN"))`, returning `JSONResponse(..., headers={"Cache-Control": "no-store"})`.
  - Public `/api/v1/rating/clean` & `/api/v1/rating/clean/months` removed.
  - `catalogReader(incoming).ratingCleanMonths()` and `catalogReader(incoming).ratingClean(month?: string)` in `frontend/lib/catalog-api.ts`.

- [ ] **Step 1: Write failing API & cache-policy tests**

- In `tests/test_rating_routes.py`:
  - `test_own_rating_v2_body_matches_the_contract`: validates v2 `own_body()` against `OwnRating` schema (with `beta: True`, `reach`, `reachExponent`, `ervScaleBeta`, `ervAdjusted`) AND keeps v1 `own_body()` test passing.
  - `test_admin_clean_rating_requires_auth_and_sets_no_store`: calls FastAPI app/route via TestClient or route dependencies verifying `/api/v1/rating/clean` returns 404, `/api/v1/admin/rating/clean` returns 401 without session, and returns 200 with `Cache-Control: no-store` for `VIEWER` role.
- In `tests/test_api_contract.py`: update expected rating paths (replace `/api/v1/rating/clean*` with `/api/v1/admin/rating/clean*`).
- In `frontend/tests/revision-cache.test.ts`: assert `publicCacheKey` returns `null` for `/api/v1/rating/clean`, `/api/v1/rating/clean/months`, `/api/v1/admin/rating/clean`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_rating_routes.py tests/test_api_contract.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement route updates, OpenAPI sync, and client reader updates**

- Update `api/routes/rating.py`:
  - Update `_own_platform()` to include `ervAdjusted` (nullable) and `own_body()` to serialize v1 or v2 formula fields cleanly.
  - Replace public `@router.get("/api/v1/rating/clean/months")` and `/api/v1/rating/clean` with `@router.get("/api/v1/admin/rating/clean/months")` and `/api/v1/admin/rating/clean` using `Depends(require_roles("VIEWER", "EDITOR", "ADMIN"))` and returning `JSONResponse(content=..., headers={"Cache-Control": "no-store"})` (no `serve(...)` cache!).
- Update `contracts/openapi/m-ranked-v1.yaml`:
  - Move clean rating paths to `/api/v1/admin/rating/clean/months` and `/api/v1/admin/rating/clean` with `AdminSessionCookie` security & `401`/`403` responses (matching other `/api/v1/admin/*` GET routes).
  - Update `OwnRatingFormula` (allow v1 `reachPerStudent` or v2 `reach`, plus optional `beta`, `reachExponent`, `trimFraction`, `ervScaleRefViews`, `ervScaleBeta`) and `OwnRatingPlatformMetrics` (optional nullable `ervAdjusted`).
- Update `frontend/lib/revision-cache.ts` (`rating/(?:forecast|own)`), remove `ratingClean*` from `frontend/lib/api.ts` and `frontend/lib/api-reference.ts`, add `ratingCleanMonths()` / `ratingClean(month)` to `frontend/lib/catalog-api.ts`.
- Run `cd frontend && pnpm generate:api && pnpm generate:api-reference` (check exact script name in `frontend/package.json`).

- [ ] **Step 4: Run contract, API, and cache tests**

Run: `.venv/bin/pytest tests/test_rating_routes.py tests/test_api_contract.py -v && cd frontend && pnpm check:api && pnpm test -- tests/revision-cache.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add api/routes/rating.py contracts/openapi/ frontend/lib/ tests/test_rating_routes.py tests/test_api_contract.py frontend/tests/revision-cache.test.ts
git commit -m "feat(api,openapi): expose v2 own-rating schema and move clean rating to admin API"
```

---

### Task 5: Frontend — Auth-only `/rating/clean`, visual `/rating/own` (beta v2), concise methodology & Findings badge fix

**Files:**
- Modify: `frontend/proxy.ts:65-88`
- Create: `frontend/app/manage/session/route.ts`
- Modify: `frontend/components/rating/rating-tabs.tsx`
- Create: `frontend/app/rating/clean/page.tsx`
- Create: `frontend/components/rating/clean-table.tsx`
- Modify: `frontend/app/rating/own/page.tsx`, `frontend/lib/own-rating.ts`, `frontend/lib/types.ts`
- Modify: `frontend/content/methodology/rating-forecast.mdx`
- Modify: `frontend/lib/findings.ts` & `frontend/components/findings/anomalous-results.tsx:134-157`
- Test: `frontend/tests/own-rating.test.ts`, `frontend/tests/rating.test.ts`, `frontend/tests/findings.test.ts`, `frontend/tests/api-fixture.mts`, `frontend/tests/browser/rating.spec.ts`

**Interfaces:**
- Consumes: `catalogReader(incoming).ratingCleanMonths()` & `.ratingClean(month)` (Task 4), `OwnRating` v1/v2 types (Task 4), `prepareManage` (`frontend/lib/manage-facade.ts`).
- Produces:
  - `GET /manage/session` returning `200 {"signedIn": boolean}` with `Cache-Control: no-store`.
  - `RatingTabs({ active, initialShowClean = false }: { active: "/rating" | "/rating/own" | "/rating/clean"; initialShowClean?: boolean })`.
  - `ACCOUNT_PATTERN_SHORT_LABELS` + `accountPatternShortLabel(kind: string): string` in `frontend/lib/findings.ts`.

- [ ] **Step 1: Write failing frontend unit tests**

- In `frontend/tests/findings.test.ts`: test `accountPatternShortLabel("late_engagement") === "Поздний хвост"`, `accountPatternShortLabel("regular_reactions") === "Ровный отклик"`, fallback for unknown kind, and render test checking `anomalous-account-pattern-pill` has `whitespace-nowrap`, `rounded-md`, short text, and full `FINDING_TITLES` label in `title`.
- In `frontend/tests/own-rating.test.ts`: test v2 `platformTitle()` (shows `V₈₀% / √N` reach and adjusted ERV cleanly) and v1 fallback.
- Add unit tests for `GET /manage/session` (no cookie → `200 { signedIn: false }` with `Cache-Control: no-store` and 0 upstream fetches; valid cookie → `200 { signedIn: true }`), `proxy.ts` (`/rating/clean` gets `X-Accel-Expires: 0` + `Cache-Control: no-store`), and `RatingTabs` (SSR omits `/rating/clean` when `initialShowClean` is false).

- [ ] **Step 2: Run frontend tests to verify failure**

Run: `cd frontend && pnpm test`
Expected: FAIL on new tests.

- [ ] **Step 3: Implement auth-only `/rating/clean`, `/manage/session`, `RatingTabs`, and `proxy.ts`**

- In `frontend/proxy.ts`:
  - `const administrative = request.nextUrl.pathname === "/manage" || request.nextUrl.pathname.startsWith("/manage/") || request.nextUrl.pathname === "/rating/clean";`
  - For `administrative`, set `response.headers.set("X-Accel-Expires", "0")` (and `Cache-Control: no-store` already comes from `prepareManage`).
- Create `frontend/app/manage/session/route.ts`:
  - Read `__Host-mranked-admin` cookie; if missing or invalid format, return `NextResponse.json({ signedIn: false }, { headers: { "Cache-Control": "no-store" } })` immediately without upstream fetch.
  - Otherwise fetch `GET /api/v1/admin/catalog/session` (`cache: "no-store"`, timeout 5s) with forwarded cookie and return `{ signedIn: upstream.ok }` with `Cache-Control: no-store`.
- Update `frontend/components/rating/rating-tabs.tsx` (`"use client"`):
  - Default renders 2 tabs (`/rating`, `/rating/own`). When `initialShowClean` is `false`, `useEffect` fetches `/manage/session` once (`credentials: "same-origin"`, `cache: "no-store"`); if `signedIn === true`, renders 3rd tab `{ href: "/rating/clean", label: "М-Рейтинг без накрутки" }` and switches grid to `grid-cols-3`.
- Create `frontend/components/rating/clean-table.tsx` (restoring the clean table from `b75ac642^` adapted to current shadcn/types) and `frontend/app/rating/clean/page.tsx`:
  - `dynamic = "force-dynamic"`, `revalidate = 0`, `robots: { index: false, follow: false, nocache: true }`.
  - Check `incoming.get("x-mranked-signed-in") === "true"`; otherwise call `notFound()`.
  - Load via `catalogReader(incoming).ratingCleanMonths()` and `.ratingClean(month)`, render `<RatingTabs active="/rating/clean" initialShowClean />`, compact visual method block (v2 cleaning summary), and `<CleanTable />`.

- [ ] **Step 4: Implement visual-first `/rating/own` (beta v2), concise `/methodology/rating-forecast`, and Findings badge fix**

- Update `frontend/app/rating/own/page.tsx` & `frontend/lib/own-rating.ts`:
  - Add compact `Badge variant="secondary"` **`Тестируем формулу · v2`** in the method header when `formula.beta` (with neutral tooltip *«Пробуем разные варианты расчёта, формула может уточняться»*).
  - Visual-first `Method`: `WeightStrip`, concise formula `PartsEquation` (`дней / 30`, `V₈₀% / √N`, `ERV · (V/1000)^β`), 3 concise `Glyphs` («Пакеты и схемы аккаунта», «Поздние хвосты 4–30 сут.», «Ровный отклик»), compact collapsible `<details>` table rendered from `formula.reach ?? formula.reachPerStudent`, `formula.erv`, `formula.ervScaleBeta`.
- Update `frontend/content/methodology/rating-forecast.mdx`:
  - Rewrite `## Наш рейтинг` to concise formula-first v2 (explicit equations, compact threshold + `β` table, 4-bullet ADR-006 cleaning summary, note that v2 is in testing; no mention of private `/rating/clean`).
- Update `frontend/lib/findings.ts` and `frontend/components/findings/anomalous-results.tsx`:
  - Add `ACCOUNT_PATTERN_SHORT_LABELS` + `accountPatternShortLabel(kind)` and render `anomalous-account-pattern-pill` with `rounded-md whitespace-nowrap px-1.5 py-0.5 text-[11px] font-normal leading-none` and full `title={`Схема аккаунта: ${fullLabel}`}`.
- Update `frontend/tests/api-fixture.mts` and `frontend/tests/browser/rating.spec.ts` for v2 fixture and admin `/api/v1/admin/rating/clean*` paths.

- [ ] **Step 5: Run frontend verification**

Run: `cd frontend && pnpm lint && pnpm typecheck && pnpm check:api && pnpm test`
Expected: PASS (0 ESLint errors/warnings, 0 TS errors, all unit tests pass).

- [ ] **Step 6: Commit**

```bash
git add frontend/
git commit -m "feat(frontend): visual v2 own-rating with beta badge, auth-only clean rating, concise methodology, fix findings chip"
```

---

### Task 6: Production-sized verification («без регрессий») & full test suite

**Files:**
- No product code edits (only fixes if verification uncovers an issue).

- [ ] **Step 1: Verify SQL plans (`EXPLAIN (ANALYZE, BUFFERS)`) and job runtime/memory**

- Run `EXPLAIN (ANALYZE, BUFFERS)` on `OWN_ACCOUNTS` and `PLATFORM_INFLATION` against the migrated Postgres test DB (`mranked_findings_it`) AND run the equivalent window-trimmed-mean + `context_recheck` query on read-only `mranked_prod_20261117` (100k+ posts) to confirm index usage on `publication_account_published_idx` and `post_anomaly_state_pkey`, zero seq scan on `post_anomaly_state`, and latency/buffers <= V1.
- Measure wall-clock time and peak RSS of `api/tools/own_rating.py` compute pipeline on `mranked_prod_20261117` snapshot data.

- [ ] **Step 2: Run full backend & repo hygiene verification**

Run:
- `.venv/bin/pytest -q tests/test_own_rating.py tests/test_own_rating_job.py tests/test_own_rating_postgres.py tests/test_rating_clean.py tests/test_rating_clean_postgres.py tests/test_rating_forecast.py tests/test_rating_forecast_job.py tests/test_rating_routes.py tests/test_api_contract.py tests/test_repository_hygiene.py tests/test_operations_profiles.py`
- `.venv/bin/python operations/scripts/check-runtime-config.py`
- `.venv/bin/python operations/scripts/check-doc-links.py`
- `cd frontend && pnpm lint && pnpm typecheck && pnpm check:api && pnpm test && pnpm build`
Expected: ALL PASS with zero errors.

- [ ] **Step 3: Commit spec & plan documents and verify clean git status**

```bash
git add docs/superpowers/specs/2026-12-04-our-rating-v2-design.md docs/superpowers/plans/2026-12-06-our-rating-v2.md
git commit -m "docs(rating): add Project 2 own-rating v2 design spec and implementation plan"
git status
```
Expected: clean working tree on `feat/own-rating-v2` (ignoring pre-existing untracked scratch/research files outside branch scope).
