# Codebase Review Plan — December 2026

**Scope:** Security, code quality, performance, correctness, and ease of maintenance across CodeChronicle.
**Directory:** `tasks/done/review-2026-12/`

## Planned Artifacts

- `plan.md` — This plan, scope, agent topology, and progress checklist.
- `stage0-baseline.md` — Automated baseline results (`ruff` strict pass, `mypy`, `pytest --cov`, `manage.py check --deploy`, secret/build hygiene, git churn & complexity hotspots).
- `stage1-security-auth-infra.md` — Specialist findings: auth, Pro gating, rate limits, Stripe/dj-stripe, Django prod settings, Docker/nginx/CI, secrets.
- `stage1-search-llm-data.md` — Specialist findings: `search/`, `core/`, `telemetry/`, Anthropic LLM parsing/cost bounds, BM25F, DB queries & indexes.
- `stage1-corpus-loaders.md` — Specialist findings: `corpus/`, `scripts/`, `load_edition`, PDF/printing (`pymupdf`), subtrees, lineage, fail-loudly invariants.
- `stage1-web-templates-xss.md` — Specialist findings: `web/` views & Ninja API, `templates/` XSS (`|safe`, `x-html`, markdown), HTMX/Alpine coupling, gating parity.
- `stage1-architecture-maintainability.md` — Specialist findings: package DAG boundaries, complexity/churn hotspots, test coverage gaps & signal quality.
- `findings-report.md` — Stage 2 deduplicated, verified, severity-ranked (`P0`–`P3`) master report with proposed remediation slices.

---

## Stages & Execution Strategy

### Stage 0 — Automated Baseline (Coordinator) — DONE
Run deterministic checks once and hand the compact summary to Stage 1 specialists so they do not waste turns rediscovering linter, type, or coverage output:
- [x] Baseline `ruff check .` + expanded read-only pass `ruff check --select S,B,DJ,SIM,C90,PERF .`
- [x] Type check via `scripts/run_mypy.py .`
- [x] Django deployment check (`manage.py check --deploy`)
- [x] Full `pytest` suite with coverage report (`--cov`) to identify untested critical paths
- [x] Secret & build hygiene (`git ls-files`, `.gitignore`, `.dockerignore`, `Dockerfile`)
- [x] Maintenance hotspots (`git log` churn + largest files / complexity outliers)

### Stage 1 — Parallel Read-Only Specialist Reviews (5 Agents) — DONE
Partition by concern and bounded directory slice so each reviewer stays sharp (~45k–150k source tokens) and reads selectively:
1. [x] **Security, Auth & Infra** *(Wave 1 — `stage1-security-auth-infra.md`)*: `code_chronicle/`, `accounts/`, `shared/`, `nginx/`, `Dockerfile`, `docker-compose*.yml`, `.github/`, `web/middleware*`, `web/api/` auth, `accounts/access.py`, Stripe/dj-stripe webhooks, `shared/ip`.
2. [x] **Search, LLM & Data/Perf** *(Wave 2 — `stage1-search-llm-data.md`)*: `search/`, `core/`, `telemetry/`, `data/` structure, LLM input/output validation & cost controls, query/index efficiency.
3. [x] **Corpus & Loaders** *(Wave 2 — `stage1-corpus-loaders.md`)*: `corpus/`, `scripts/`, `load_edition`, `pymupdf` / printing, subtrees/lineage, fail-loudly compliance.
4. [x] **Web, API & Templates/XSS** *(Wave 1 — `stage1-web-templates-xss.md`)*: `web/` views & Ninja API, grep-driven `templates/` audit (`|safe`, `mark_safe`, `format_html`, `x-html`, inline JS, HTMX/Alpine coupling).
5. [x] **Architecture, Maintainability & Test Signal** *(Wave 2 — `stage1-architecture-maintainability.md`)*: downward-only package DAG (`shared -> data -> core -> accounts -> telemetry -> corpus -> search -> web`), `core/` purity, complexity/churn hotspots, test coverage gaps on critical paths.

### Stage 2 — Verification & Triage (Coordinator) — DONE
- [x] Deduplicate findings across specialists.
- [x] Independently verify every `P0` / `P1` finding directly against the source files to eliminate false positives (all 14 P1s verified).
- [x] Write `findings-report.md` grouped by severity (`P0`–`P3`) and proposed PR-sized remediation slices.
- [x] **Stop and review with the user before making any code edits.**

### Stage 3 — Remediation & Independent Diff Review (User-Approved Slices) — DONE
For each approved remediation slice:
- **Implementer** applies surgical fixes, adds/updates tests, and runs `pytest`, `ruff`, and `mypy`.
- **Fresh Reviewer** audits only the `git diff` + surrounding context with no shared bias from the implementer.

**Slice Progress (all merged to `main`):**
- [x] **Slice 1** (Security, Gating & CI) — PR #13 merged (`42ead10`)
- [x] **Slice 2** (Billing, Teams & Stripe Integrity) — PR #14 merged (`e8cf30f`)
- [x] **Slice 5** (Corpus, Loaders & Asset Sync Integrity) — PR #15 merged (`0bf335d`)
- [x] **Slice 3** (LLM Guards, Query Bounds & Search Correctness) — PR #16 merged (`c13c520`, migration `0076`)
- [x] **Slice 4** (Search, Formatter, Regulation & Telemetry Performance) — PR #17 merged (`f10c9e3`, migration `0077`)
- [x] **Slice 6** (Infra Hardening, Rate-Limit Concurrency & Audit Cascades) — PR #18 merged (`2d7b432`, migration `0078`)
- [x] **Slice 7a** (Test DX `pytest-xdist`, `ccm` Marker, Ruff `B`/`DJ`, Command Tests & Doc Fixes) — PR #19 merged (`8e88e9f`)
- [x] **Slice 7b** (800-Line Ceiling, `core/` Purity & File Splits) — completed on `main` (all 8 >800-line files split, 0 grandfathered files, `tests/structure/test_file_size.py`, `1,947 passed`)

**Candidate structural item for Stage 3:**
- Adopt CCM's 800-line file-size limit (`tests/structure/` enforcement test + standing instructions in `AGENTS.md`/`CLAUDE.md` to split along real domain boundaries rather than shaving lines). Current >800-line app files: `data/keywords.py` (7,173 — static data, likely exempt), `core/models.py` (2,903), `corpus/management/commands/load_edition.py` (1,777), `web/views/regulation.py` (1,535), `corpus/permit_check.py` (1,511), `search/formatters/formatters.py` (1,466), `web/views/search.py` (1,181), `telemetry/insights.py` (891).

**Completed quick wins:**
- [x] Hardened `.dockerignore` (excluded `.env.*`, `secrets/`, `*.pem`, `*.key`, `bundle.json`, `assets/`, `emails/`, `tests/`, caches, and local tools while preserving everything `Dockerfile` copies).

---

## Repo Size Snapshot (at start of review)
- **App Python** (excl. migrations): 144 files | 38,223 lines | ~361k raw tokens
- **Templates**: 111 files | 11,646 lines | ~179k raw tokens
- **Tests**: 96 files | 26,333 lines | ~280k raw tokens
- **Infra** (`nginx/`, `.github/`, Docker): ~3–5k raw tokens
- **Total**: 354 files | 76,503 lines | ~823k raw tokens
