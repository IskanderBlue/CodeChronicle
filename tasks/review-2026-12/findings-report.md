# CodeChronicle Codebase Review — Master Findings Report

*Completed: 2026-12-27*
*Baseline: 1,825 tests passing (92% cov), `ruff` 0 errors, `mypy` 0 errors, `manage.py check --deploy` 0 issues.*
*All P1 findings below were independently verified directly against the source files in Stage 2 (zero false positives).*

### Source Reports
- [stage0-baseline.md](stage0-baseline.md) — Automated baseline, coverage gaps, complexity/churn hotspots.
- [stage1-security-auth-infra.md](stage1-security-auth-infra.md) — Auth, billing, teams, IP trust, backups, Docker/nginx/CI.
- [stage1-web-templates-xss.md](stage1-web-templates-xss.md) — Views, Ninja API, gating parity, 22 `|safe` sites, JS/HTMX.
- [stage1-search-llm-data.md](stage1-search-llm-data.md) — Search engine, LLM parser, models/indexes, formatters, telemetry.
- [stage1-corpus-loaders.md](stage1-corpus-loaders.md) — Corpus logic, CTEs, asset signing, `load_edition`, `sync_images`, `permit_check`.
- [stage1-architecture-maintainability.md](stage1-architecture-maintainability.md) — Package DAG, `core/` purity, CI gates, test DX, 800-line policy.

---

## Executive Summary

- **P0 (Critical): 0** — No unauthenticated RCE, auth bypass, XSS (all 22 `|safe` and 3 `mark_safe` sites verified clean), IDOR on user/org records, or leaked secrets in git.
- **P1 (High): 14** (all verified) — Concentrated in CI deploy input validation, Stripe Team checkout linking, Pro-gating parity on one viewer endpoint, IP/rate-limit fail-open, LLM query bounds/cache validation, search/formatter DB performance, HTML entity highlighting corruption, `sync_images` R2 hash poisoning, cumulative anti-copying coverage metric, CI lint/type gates, `core/` purity, and 6m 15s serial test runtime.
- **P2 (Medium): 30** — Backup bucket fallback, Stripe mode mismatch, team invite/race bugs, API error leakage, N+1 queries (`regulation_detail`, `load_edition`, `insights`), CTE cycle guard, cross-ref span validation, R2 `ContentType`, CSP, rate-limit concurrency, `User` cascade deletes, and test/doc hygiene.
- **P3 (Low): 15+** — Minor defensive guards, Ruff `B`/`DJ`/`S101` polish, and CI/Docker pinning nits.

---

## Verified P1 (High) Findings

| # | Area | Finding | Location |
|---|---|---|---|
| **P1-1** | CI/CD Security | Unvalidated `workflow_dispatch` input `deploy_tag` interpolated into `sudo` SSH commands (including `database_url_owner` stdin migration step) | `.github/workflows/publish.yml:13-17, 134, 169-189` |
| **P1-2** | Billing Integrity | `stripe_success` calls `organization_for_checkout(request.user)` with no `name`, linking a new Team Stripe customer to buyer's personal org; webhook then skips reconciliation, stranding the firm org at 0 seats | `web/views/billing.py:160-163, 194-231`; `accounts/signals/stripe_handlers.py:34-35` |
| **P1-3** | Access Control | `viewer_edition_nav` never checks `edition_allowed(request.user, code)`, leaking Pro-edition existence, discontinuation metadata, and cross-edition lineage | `web/views/search.py:428-496` |
| **P1-4** | IP Trust / Rate Limit | Origin `nginx.conf` does not restrict to Cloudflare IPs / Origin Pulls; `RateLimitMiddleware` fails open (`if not ip: return None`) when IP is missing | `nginx/nginx.conf:8-36`; `shared/ip.py:34`; `web/middleware.py:72-74` |
| **P1-5** | LLM Abuse / Schema | Authenticated & API queries have no max length; >~2.7 KB queries overflow `SearchHistory(user, query)` Postgres B-tree index, silently dropping rows and **bypassing the API daily throttle** | `search/service.py:92-102, 247-260`; `core/models.py:378` |
| **P1-6** | LLM Reliability / Cache | `anthropic.Anthropic()` has no `timeout`/`max_retries` (10-min default on sync WSGI); unvalidated tool-call `date`/`keywords` can poison `QueryCache`; `QueryCache.hits` has a lost-update race | `search/llm/llm_parser.py:298-385` |
| **P1-7** | Search DB Perf | Missing `GinIndex` on `CodeEditionProvisionVersion.keyword_counts`; uncached full-corpus IDF scan per search; 7 heavy `prefetch_related` queries run *before* scoring/threshold/cap | `core/models.py:1744-1747`; `search/engine/engine.py:217-244, 354`; `search/engine/orchestration.py:124-175` |
| **P1-8** | Formatter N+1 | 100+ N+1 queries per search: `get_code_display_name()` runs `Code.objects.filter(...).first()` per result; `ap.versions.order_by("-version").first()` discards prefetch | `search/formatters/formatters.py:662-667, 768`; `core/code_names.py:14-24` |
| **P1-9** | Rendering Bug | `highlight_terms()` matches keywords (`amp`, `times`, `copy`, `reg`, `sub`, `para` — all in `KEYWORD_SET`) inside HTML entities, corrupting `&amp;` into `&<mark>amp</mark>;` | `search/formatters/formatters.py:85-107` |
| **P1-10** | Anti-Copying Telemetry | `reading_coverage()` filters `ProvisionFetch` by `last_fetched_at__gte=since` before grouping, hiding cumulative slow-scraper corpus holdings | `telemetry/insights.py:822-885` |
| **P1-11** | Asset Integrity | `sync_images.py` uploads before verifying hash and stamps `expected_sha` (not `actual_sha`) as R2 metadata, permanently hiding corrupted assets from `--strict-manifest` reruns | `corpus/management/commands/sync_images.py:296-312` |
| **P1-12** | CI Quality Gate | `.github/workflows/publish.yml` runs neither `ruff check .` nor `mypy .` before building/deploying production images | `.github/workflows/publish.yml:62-97` |
| **P1-13** | Architecture | `core/` purity eroded by non-model modules (`provision_notes.py`, `code_names.py`, `regulation_citation.py`) and 2,903-line `core/models.py` with embedded business logic | `core/models.py`; `core/{provision_notes,code_names,regulation_citation}.py` |
| **P1-14** | Test Suite DX | Serial `pytest` takes `6m 15s` (verified `pytest-xdist` has zero structural blockers); `test_query_keywords.py` reaches out of repo to `../CodeChronicleMapping` | `pyproject.toml:128-137`; `tests/data/test_query_keywords.py:36-40` |

---

## Deduplicated P2 (Medium) Findings

### Security, Billing & Privacy
1. **`backup_userdata` falls back to public `R2_BUCKET`** if `R2_BACKUP_BUCKET` is unset (`accounts/management/commands/backup_userdata.py:353`).
2. **Stripe live/test mode keyed on `settings.DEBUG`** instead of `settings.STRIPE_LIVE_MODE` (`web/views/billing.py:52-55, 217`).
3. **Expired team invites permanently block re-inviting** (missing `expires_at__gt=timezone.now()`) + concurrency races in `remove_from_team` and `invite_member` (`accounts/teams.py:124-166`, `web/views/teams.py:113-124`, `core/models.py:2734-2736`).
4. **Multi-org portal lockout** in `billing_organization()`, unhandled `StripeError`, orphaned orgs on cancelled checkout, no duplicate-subscription guard (`web/views/billing.py:157-177, 247-281`).
5. **Raw exception details leaked** in unauthenticated `/api/health`, `/api/codes`, `search/service.py:313-321`, and `web/views/billing.py:177`.
6. **Concurrent request races** bypass anonymous rate limit, `failed_searches`, and API search throttle (`web/middleware.py:62-145`, `web/failed_searches.py:42-49`, `web/api/auth.py:199-236`).
7. **Missing `Content-Security-Policy` and `Permissions-Policy`** headers (`production.py`, `nginx/nginx.conf`).
8. **`User` deletion cascades** wipe `ApiKey`, `ProvisionFetch`, `EngagementEvent`, and `SearchHistory` (`core/models.py:353, 456, 765, 891`).
9. **`purge_reading_records.py` has 0% coverage** and allows `--days <= 0` to delete all reading records (`telemetry/management/commands/purge_reading_records.py:59-75`).
10. **Synchronous `send_mail()` in `notify_api_throttle()`** with no `EMAIL_TIMEOUT` can hang API requests (`telemetry/throttle_notice.py:90-113`, `base.py`).

### Correctness, Data Integrity & API
11. **`results_csv` omits `building` ranking params**, diverging from screen results (`web/views/exports.py:216-237`, `templates/partials/search_results_partial.html:162-168`).
12. **`run_search()` validates `date_override` after paying for the LLM call** (`search/service.py:105-169`).
13. **Multi-word/hyphenated synonyms in `data/synonyms.py`** never match tokenized `keyword_counts` and deflate scores (`data/synonyms.py:18-36`, `search/engine/engine.py:354, 461, 476`).
14. **`cap_binds` can report `False`** when `len(accessible) > pool` and transition pairs fill the cap (`search/engine/orchestration.py:216-226`).
15. **Unhandled `UnicodeDecodeError`** in `/api/search` body parsing (`web/api/views.py:224-228`) + Ninja API envelope drift vs `AGENTS.md`.
16. **Unbounded `WITH RECURSIVE` CTE** without cycle guard in `corpus/subtrees.py:111-125` + silent drop of unresolved `parent_id`/`appendix_of_id` in `load_edition.py:905-922`.
17. **Unvalidated/overlapping cross-reference spans** can corrupt HTML in `linkify()` (`corpus/cross_refs.py:338-355`, `load_edition.py:1479-1482`).
18. **`_R2Backend.put()` omits `ContentType`** on R2 uploads (`corpus/management/commands/sync_images.py:138-140`).
19. **Silent partial regeneration** in `scripts/extract_keywords.py:49-62`.

### Performance & Maintainability
20. **N+1 queries in `regulation_detail`** clause target resolution (`web/views/regulation.py:818-825`).
21. **N+1 queries in `load_edition`** (`_load_provision_mappings`, `_load_provision_dispositions` at lines 1317-1328, 1621-1630).
22. **Unmemoized exponential tree walk** in `permit_check._one_text()` (`corpus/permit_check.py:1188-1201`).
23. **Missing standalone indexes** on `ProvisionFetch(last_fetched_at)`, `ProvisionFetch(first_fetched_at)`, and `EngagementEvent(user, event_type, timestamp)` (`core/models.py:483-487, 948-956`).
24. **`telemetry/insights.py` query amplification** (~45+ queries/load, index-defeating `__date__gte`, N+1 in `feedback_reports`, unbounded RAM in `_sittings_in_window`).
25. **`resolve_lineage` complexity (C901=42)** and mixed-target PK collision risk (`corpus/lineage/provision_lineage.py:219-546`).
26. **In-repo `docker-compose.prod.yml` & `nginx.conf` broken** against `entrypoint.sh`'s `127.0.0.1:8000` bind (`scripts/entrypoint.sh:22`).
27. **Ruff config omits `B, DJ, S`** and ignores `E501` (`pyproject.toml:88-93`).
28. **Over-mocked tests** (`tests/web/test_api.py`, `tests/web/test_middleware.py`) & **missing LLM failure-path tests** (`tests/search/test_llm_parser.py`).
29. **0%–15% coverage on critical management commands**: `verify_guard_height_article.py` (15%), `set_site_domain.py` (0%), `refresh_corpus_currency.py` (0%).
30. **Doc drift** across `CLAUDE.md`, `AGENTS.md`, module docstrings, and dead `RATE_LIMIT_AUTHENTICATED` setting (`base.py:349`).

*(P3 items are documented in full in each individual Stage 1 report.)*

---

## Proposed Stage 3 Remediation Slices (Ordered by Risk & ROI)

Each slice is sized as a focused, independently testable PR with a fresh diff-reviewer pass:

1. **Slice 1 — Quick Security, Gating & CI Hardening** *(small diff, highest immediate risk reduction)*
   - Validate `deploy_tag` + add `ruff` & `mypy` steps + `persist-credentials: false` in `publish.yml` (`P1-1`, `P1-12`).
   - Add `edition_allowed` gate to `viewer_edition_nav` (`P1-3`).
   - Fail closed in `RateLimitMiddleware` on `ip is None` (`P1-4`); remove `R2_BUCKET` fallback & validate `urlopen` scheme in `backup_userdata.py` (`P2-1`).
   - Sanitize exception leaks in `/api/health`, `/api/codes`, `search/service.py`, `billing.py` (`P2-5`); catch `UnicodeDecodeError` in `/api/search` (`P2-15`); set `EMAIL_TIMEOUT = 10` (`P2-10`).

2. **Slice 2 — Billing, Teams & Stripe Integrity + Test Suite** *(fixes real revenue/org corruption + closes 53%/70%/76% coverage gap)*
   - Fix `stripe_success` / `_sync_customer_after_checkout` org resolution via Stripe metadata (`P1-2`).
   - Use `STRIPE_LIVE_MODE` instead of `DEBUG` (`P2-2`); fix `billing_organization()` multi-org lockout, catch `StripeError`, guard duplicate subscriptions (`P2-4`).
   - Fix expired-invite re-invite filter + `select_for_update` locks in `teams.py` / `web/views/teams.py` (`P2-3`); guard `ValueError` in `stripe_handlers.py`.
   - Add `tests/web/test_billing.py` and expand `tests/accounts/test_teams.py`.

3. **Slice 3 — LLM Guards, Query Bounds & Search Correctness**
   - Cap authenticated/API query length + replace/drop `SearchHistory(user, query)` B-tree index (`P1-5`); validate `date_override` before LLM parse (`P2-12`).
   - Set Anthropic `timeout`/`max_retries`, strictly validate tool-call output before caching, atomic `F("hits") + 1` (`P1-6`).
   - Fix `highlight_terms()` HTML entity corruption (`P1-9`), `results_csv` missing `building` params (`P2-11`), `cap_binds` check (`P2-14`), and multi-word `data/synonyms.py` (`P2-13`).
   - Add LLM error-path tests in `tests/search/test_llm_parser.py`.

4. **Slice 4 — Search, Formatter, Regulation & Telemetry Performance**
   - Fix 100+ N+1 queries in `format_search_results()` (`P1-8`) and N+1 in `regulation_detail` (`P2-20`).
   - Add `GinIndex` on `keyword_counts`, cache `CorpusStats`, defer heavy prefetches until after scoring/cap (`P1-7`).
   - Fix `reading_coverage()` 90-day pre-filter (`P1-10`), add `ProvisionFetch`/`EngagementEvent` indexes (`P2-23`), optimize `telemetry/insights.py` (`P2-24`), and harden + test `purge_reading_records.py` (`P2-9`).

5. **Slice 5 — Corpus, Loaders & Asset Sync Integrity**
   - Fix `sync_images.py` hash-before-upload & `actual_sha` metadata (`P1-11`) + `ContentType` (`P2-18`) + tests.
   - Add CTE cycle guard + quoting in `corpus/subtrees.py` and acyclicity/parent validation in `load_edition.py` (`P2-16`).
   - Validate cross-ref spans (`P2-17`), batch N+1 queries in `load_edition.py` (`P2-21`), memoize `permit_check._one_text()` (`P2-22`), fix `extract_keywords.py` (`P2-19`), replace `S101` asserts.

6. **Slice 6 — Infra Hardening, Rate-Limit Concurrency & Audit Cascades**
   - Origin nginx Cloudflare restriction + `GUNICORN_BIND` parity (`P1-4`, `P2-26`), CSP `Report-Only` + `Permissions-Policy` (`P2-7`).
   - Atomic rate-limit / throttle reservation (`P2-6`).
   - Audit `User` `on_delete=CASCADE` on `ApiKey`/`SearchHistory`/`EngagementEvent` (`P2-8`).

7. **Slice 7 — Test DX, Tooling & 800-Line Structural Refactoring**
   - Add `pytest-xdist` (`-n auto`) + `@pytest.mark.ccm` marker (`P1-14`).
   - Enable Ruff `B, DJ` (and targeted `S`), fix doc drift + dead `RATE_LIMIT_AUTHENTICATED` (`P2-27`, `P2-30`), add tests for 0%–15% management commands (`P2-29`).
   - Add `tests/structure/test_file_size.py` (800-line ratchet) + standing rules, restore `core/` purity (`P1-13`), and split the 7 >800-line files using the seams documented in Stage 1 reports.
