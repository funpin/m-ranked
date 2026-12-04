# Repository agent instructions

## Production access is not recorded here

This repository is public. Host addresses, SSH ports, service endpoints and any
other operational access details belong in the operator's local notes, never in
a tracked file. A previous revision recorded them here and the history had to be
rewritten; gitleaks does not catch an address, so nothing but this rule stands
between the next such note and another public disclosure.

Deployment credentials live only in the GitHub `production` environment
secrets and on the servers. Workflows read them through `secrets.*`; examples
and docs use placeholders such as `<сервер>` and `<порт>`.

## Branches, pull requests and releases

`main` is what runs in production; `develop` is the integration branch. Both
are protected: nobody pushes to them directly, every change arrives by PR.
The full process and its reasons are in [CONTRIBUTING.md](CONTRIBUTING.md);
server-side deployment in [operations/deploy/README.md](operations/deploy/README.md).

For a task:

1. Branch from fresh `develop` as `<type>/<short-name>`, where type is one of
   `feat fix perf refactor docs test ci build chore deps data revert`.
2. Keep the branch to one concern; commit messages explain why.
3. Open the PR into `develop` with a Conventional Commits title,
   `type(scope): what and why`. The `branch-policy` check enforces both names.
4. Done when `develop-gate` is green and review threads are resolved; the PR
   is squash-merged and the branch deleted.

For a release (only when the owner asks for one):

1. Open a PR from `develop` into `main` titled `release: vYYYY.M.N` — the
   next version after the latest `v*` tag, N counting from 0 within the month.
2. It needs `develop-gate` and `release-gate`; no approval is required. Merge
   it with a merge commit.
3. The merge builds, tags and publishes the release, then the `Deploy`
   workflow waits for approval in the `production` environment. A release that
   brings migrations or server configuration changes stops before switching
   and names them; re-run `Deploy` with the matching flag once they are
   reviewed. Rollback is `Deploy` of the previous version.

Production changes outside this flow (a hotfix by hand, a manual migration)
are recorded in `/opt/m-ranked/deployments/` and then brought into `develop`
by a normal task PR, so the repository stays the source of truth.

### Solo-owner CI/CD risk boundary

Since 2026-11-12 both `develop` and `main` rulesets intentionally keep
`required_approving_review_count = 0` and `require_code_owner_review = false`
so a single maintainer can ship without deadlock. This is an accepted
operational trade-off: a PR that edits `.github/workflows/`,
`operations/deploy/`, or `operations/github/` can weaken its own checks if
merged without scrutiny. Compensating controls that agents MUST preserve:

- Never weaken or remove gates in `.github/workflows/{ci,release,release-gates,policy,deploy}.yml`
  or `tests/test_repository_hygiene.py`, and always call out any diff under
  `.github/`, `operations/deploy/`, or `operations/github/` explicitly for
  owner review before merge.
- Keep all GitHub Actions pinned to 40-char commit SHAs and all container
  images pinned to `@sha256:` digests; keep `gh attestation verify` and the
  GitHub `production` environment approval gate mandatory before deployment.
- Keep server-side `deploy-release.sh` checking `config_delta`, manual/new
  migrations, and backup freshness before `prepare_venv` and running smoke
  imports as an unprivileged user (`m-ranked-api`), never as `root`.

## Architecture and engineering invariants

Read [docs/architecture/AGENT_GUIDE.md](docs/architecture/AGENT_GUIDE.md) before
changing database migrations, API/Nginx security, collectors, transfer,
anomaly analysis v2, frontend caching, CI workflows, or operations scripts.
Key rules that must hold on every PR:

- **Database & migrations:** Migrations are expand-only and never run by
  applications at startup. Every `SECURITY DEFINER` function must set an
  explicit `search_path` starting with `pg_catalog`, revoke `PUBLIC` execute,
  and validate caller roles/identifiers server-side. Migrations requiring
  special operator sequencing carry `-- deploy: manual`.
- **Perimeter & auth:** Trust `X-Real-IP` only from loopback/configured
  proxies, strip spoofed headers at Nginx, keep `/api/v1/admin/*` non-cached
  (`no-store`) and rate-limited, and never bypass session-bound CSRF or TOTP
  replay checks.
- **Resource & cache budgets:** Every in-memory cache (`api.ts` ETag cache,
  Next.js `revision-cache.ts`, API LRU/Redis) must have an explicit byte/entry
  bound with headroom under its systemd `MemoryMax`. Whenever a new public
  route is added, update `PUBLIC_DOMAINS` in `frontend/lib/revision-cache.ts`
  and verify `ANOMALY_REPORT_VISIBLE=false` gating if anomaly data is shown.
- **Anomaly engine v2:** Keep `ABSOLUTE_PATTERNS` derived from
  `ABSOLUTE_DETECTORS`, preserve ADR-006 non-accusatory terminology, keep
  `EXPLORATORY_CAP = 0.45` on pattern 5, and keep `docs/research/anomaly-methods-v2.md`
  and `frontend/content/methodology/*.mdx` synchronized with detector thresholds.
- **Tests & CI:** Never silence test failures with broad `pytest.skip()` or
  weakened assertions. Respect the repository's 11-file root allowlist
  enforced by `tests/test_repository_hygiene.py`.

## No regressions in speed or functionality

Every change and every new feature must keep page response times, system
throughput and resource use (CPU, memory, disk) no worse than before, and must
not break or remove existing functionality. Improving these parameters is
welcome; making any of them worse is not acceptable.

- Measure before and after on production-sized data, not only on fixtures:
  page p50/p95 (cold and warm), the SQL behind the touched readers, and the CPU
  and memory of the affected services. A plan that is fine on a small test
  database can scan whole tables on production.
- Size every cache, buffer and limit against the memory limit of the service
  that holds it, with headroom for allocator overhead. On 2026-10-10 the Redis
  response cache had a data budget equal to its service limit: Redis stalled
  60% of the time, CPU rose several times over and page p95 climbed.
- If a change cannot avoid a regression, do not ship it as is: rework it, or
  bring the measured trade-off to the owner before deploying.

## Database decision: CSV export retired

- Decision owner: `funpin`; recorded on 2026-09-21. CSV export, its API/frontend/admin routes, background jobs, spool configuration, and collector-side CSV materialization are retired product behavior.
- Migration `db/migrations/0033_remove_csv_exports.sql` removes `analytics.legacy_native_export_lexeme`. The table duplicated every metric snapshot, was no longer read by the application, and consumed about 6 GB in production, accelerating disk growth.
- The same rollout corrected `0028_publication_latest_batch_revision.sql`: the ingestion finalizer authorizes membership in the `collector_ingest` capability role and grants execution only to that role. Production platform logins such as `collector_telegram` and `collector_rutube` are members rather than direct `collector_ingest` sessions.
- Treat this removal as an intentional compatibility boundary. Keep collectors writing only the live analytics model, and keep public, legacy, and administrative CSV surfaces absent. Parquet cold archives are a separate retention mechanism.
- For database or deployment work touching this boundary, read the CSV-export sections in `docs/OPERATIONS.md` and `operations/runbooks/DEPLOY.md`; migration `0033` has a collector-stop ordering requirement.

## Storage operations handoff

For disk, backup, retention or release-GC work, read
[STORAGE_BUDGET.md](operations/runbooks/STORAGE_BUDGET.md) first. It records the
measured budget, prepared-versus-deployed status, approval boundaries and the
unresolved delivery coverage/product retention decisions. Reuse multiplexed
SSH; preserve key-only authentication and fail2ban.
