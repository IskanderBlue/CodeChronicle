# Stage 0 — Automated Baseline & Hotspots

*Generated: 2026-12-26*

## 1. Existing Gates (All Green)
- **`ruff check .`** (`E, F, I, N, W`): **0 errors** (All checks passed).
- **`mypy`** (`python scripts/run_mypy.py .` with `django-stubs`): **0 errors** across 242 source files.
- **`manage.py check --deploy --fail-level WARNING`** (against `code_chronicle.settings.production` with dummy runtime secrets): **0 issues (0 silenced)**.
  - Custom production deploy guards verified firing when secrets are absent: `accounts.E001` (`TURNSTILE_SECRET_KEY`) and `core.E001` (`ASSET_SIGNING_KEY`).
- **`pytest --cov` (1,825 tests)**: **1,825 passed, 0 failed** in `6m 15s` (`375.10s`).
  - **Overall coverage**: **92%** (10,292 statements, 803 missed; 159 files at 100% coverage).
  - **DX/Maintainability note**: Running serially without `pytest-xdist` takes >6 minutes on local PostgreSQL.

### Notable Coverage Gaps (Priority Inputs for Stage 1)
| File | Stmts | Miss | Cover | Stage 1 Owner |
|---|---:|---:|---:|---|
| `web/views/billing.py` | 130 | 61 | **53%** | Security, Auth & Infra |
| `web/views/teams.py` | 77 | 23 | **70%** | Security, Auth & Infra |
| `accounts/management/commands/backup_userdata.py` | 153 | 41 | **73%** | Security, Auth & Infra |
| `accounts/signals/stripe_handlers.py` | 33 | 8 | **76%** | Security, Auth & Infra |
| `corpus/management/commands/sync_images.py` | 162 | 38 | **77%** | Corpus & Loaders |
| `search/service.py` | 71 | 13 | **82%** | Search, LLM & Data |
| `accounts/teams.py` | 76 | 13 | **83%** | Security, Auth & Infra |
| `web/views/search.py` | 261 | 41 | **84%** | Web, API & Templates |
| `search/engine/engine.py` | 193 | 28 | **85%** | Search, LLM & Data |
| `code_chronicle/settings/production.py` | 106 | 16 | **85%** | Security, Auth & Infra |
| `telemetry/management/commands/purge_reading_records.py` | 25 | 25 | **0%** | Search, LLM & Data |
| `web/management/commands/set_site_domain.py` | 20 | 20 | **0%** | Architecture / Infra |
| `corpus/management/commands/refresh_corpus_currency.py` | 8 | 8 | **0%** | Corpus & Loaders |
| `web/management/commands/verify_guard_height_article.py` | 106 | 90 | **15%** | Architecture |

---

## 2. Expanded Static Analysis (`ruff --select S,B,DJ,SIM,C90,PERF`)

Run read-only against app packages (`shared`, `data`, `core`, `accounts`, `telemetry`, `corpus`, `search`, `web`, `code_chronicle`, `scripts`). Excluding `core/migrations/0058_subscriber_is_the_organization.py` (8× `S608` migration SQL) and `venv` artifacts, there are only **~61 findings** across 38k lines of app Python — a remarkably clean baseline.

### Security (`S`) — Audit Candidates for Stage 1
| Rule | File:Line | Summary | Stage 1 Owner |
|---|---|---|---|
| `S608` | `corpus/subtrees.py:113` | String-based SQL construction (verify parameterization/identifiers) | Corpus & Loaders |
| `S308` | `corpus/seo.py:450` | `mark_safe(json.dumps(...).translate(_SCRIPT_ESCAPES))` — verify `_SCRIPT_ESCAPES` completeness | Web & Templates/XSS |
| `S310` | `accounts/management/commands/backup_userdata.py:329,332` | `urllib.request.urlopen` on healthcheck URL (verify scheme validation) | Security & Infra |
| `S310` | `accounts/turnstile.py:58,63` | `urllib.request.urlopen` on hardcoded `SITEVERIFY_URL` (likely benign) | Security & Infra |
| `S603` | `accounts/management/commands/backup_userdata.py:373` | `subprocess.run(argv, ...)` (verify argv construction) | Security & Infra |
| `S603` | `scripts/run_mypy.py:28` | `subprocess` call in dev helper (likely benign) | Architecture |
| `S101` | `corpus/lineage/compare.py:448`, `corpus/transition_rules.py:67,117` | Runtime `assert` statements (stripped under `python -O`; verify not guarding invariants) | Corpus & Loaders |
| `S105` | 6 hits (`turnstile.py`, `models.py`, `asset_signing.py`, `formatters.py`, `api_keys.py`) | Likely false positives on field/key/param name constants (`TOKEN_FIELD`, `TOKEN_PREFIX`, etc.) | Security & Infra |

### Bugbear (`B`) & Django (`DJ`)
- `B904` (2): `search/llm/llm_parser.py:323,327` — `raise` inside `except` without `from err`/`from None`.
- `B905` (2): `search/formatters/formatters.py:256`, `telemetry/insights.py:161` — `zip()` without `strict=`.
- `B018` (1): `code_chronicle/wsgi.py:17` — useless attribute access.
- `B010` (1): `web/views/history.py:55` — `setattr` with constant attribute name.
- `DJ001` (2): `core/models.py:1407,1408` — `null=True` on `TextField`.
- `DJ008` (1): `core/models.py:257` — Model without `__str__`.

### Cyclomatic Complexity (`C901 > 10`) — Top Maintainability Hotspots (25 functions)
Highest complexity functions (>15):
1. `corpus/lineage/provision_lineage.py:219` — `resolve_lineage` (**42**)
2. `web/management/commands/verify_guard_height_article.py:54` — `handle` (**39**)
3. `corpus/management/commands/sync_images.py:204` — `handle` (**25**)
4. `search/engine/orchestration.py:526` — `_merge_provision_mapping_transitions` (**22**)
5. `search/engine/engine.py:284` — `score_versions` (**21**)
6. `search/formatters/formatters.py:134` — `diff_html_content` (**20**)
7. `web/views/search.py:555` — `viewer_section_content` (**20**)
8. `corpus/lineage/subject_walk.py:63` — `walk_back_to_day` (**18**)
9. `corpus/management/commands/load_edition.py:1426` — `_load_cross_references` (**18**)
10. `corpus/verification/verification.py:121,351` — `derive_status` (**18**), `rail_geometry` (**18**)
11. `search/formatters/formatters.py:182` — `_render_side` (**18**)
12. `web/views/regulation.py:1106` — `provision_permalink` (**15**)

---

## 3. Secrets & Build Hygiene
- **`git ls-files` sensitive pattern scan**: **Clean** — none of `.env`, `.env.prod`, `secrets/`, `*.pem`, `bundle.json`, `emails/`, `assets/`, or `tailwindcss.exe` are tracked in git. Only `.env.example` and standard `templates/account/password_*.html` matched.
- **`.gitignore`**: Properly excludes `.env*`, `*.pem`, `*.key`, `secrets/`, `bundle.json`, `assets/`, `emails/`, `tailwindcss.exe`.
- **`Dockerfile`**: Strong baseline — non-root `USER app` (uid 10001), pinned `requirements.lock` with `--require-hashes --only-binary :all:`, explicit per-package `COPY` (no `COPY . .`).
- **`.dockerignore` (minor defense-in-depth gap)**: Only ignores 11 entries (`.env`, `.git`, `venv`, etc.) and does **not** ignore `.env.prod`, `secrets/`, `*.pem`, `*.key`, `bundle.json`, `assets/`, `emails/`, or `tailwindcss.exe`. Safe today only because `Dockerfile` uses explicit `COPY`s, but bloats Docker build context and creates a footgun if a broad `COPY` is ever introduced.

---

## 4. Template & Python HTML/XSS Surface (`|safe`, `innerHTML`, `mark_safe`)
- **Python**: Very disciplined — only 3 `mark_safe` sites (`corpus/note_links.py:35`, `corpus/seo.py:450`, `web/templatetags/permit_tags.py:26`), two already documented with `# noqa: S308`.
- **Templates (`|safe`)**: **22 sites** across 9 templates — mostly corpus HTML, diff HTML, table HTML/notes, transition text, and `field.help_text|safe` (`settings.html:122`, `password_change.html:53`). Stage 1 (Web/Templates) should verify upstream sanitization/trust boundaries for:
  - `templates/landing.html:932` (`specimen.lead_html|safe`)
  - `templates/partials/_result_document_block.html` (lines 100, 103, 107, 184, 193, 198, 218)
  - `templates/partials/_result_expanded.html:95` (`transition_context.transition_text|safe`)
  - `templates/provenance/` (`_appendix_notes.html`, `_compare_pane.html`, `_provision_content.html`, `_table.html`, `_transition_view.html`)
  - `templates/regulation/detail.html` (lines 203, 284, 286)
- **Inline JS `innerHTML`**: Used in `templates/search.html` (copying `#loading-tpl` or clearing containers) and `hx-on::before-request` in `_search_form.html:60` / `search_results_partial.html:245`. No `x-html` found.

---

## 5. File Size & Git Churn Hotspots (Last 200 Commits)

### Top Churn Files (non-test, non-migration)
1. `core/models.py` (52 commits) — also 2,903 lines (largest active logic file)
2. `templates/base.html` (35 commits)
3. `web/views/regulation.py` (30 commits as `core/views/regulation.py`) — 1,535 lines
4. `templates/partials/search_results_partial.html` (26 commits)
5. `search/formatters/formatters.py` (24 commits as `api/formatters.py`) — 1,466 lines
6. `code_chronicle/settings/base.py` (23 commits) — 410 lines
7. `corpus/management/commands/load_edition.py` (22 commits) — 1,777 lines
8. `templates/regulation/detail.html` (21 commits)
9. `web/views/search.py` (20 commits) — 1,181 lines
10. `templates/regulation/provision_permalink.html` (19 commits)

### Largest App Python Files (excluding `data/keywords.py` at 7,173 lines)
- `core/models.py` (2,903 lines)
- `corpus/management/commands/load_edition.py` (1,777 lines)
- `web/views/regulation.py` (1,535 lines)
- `corpus/permit_check.py` (1,511 lines)
- `search/formatters/formatters.py` (1,466 lines)
- `web/views/search.py` (1,181 lines)
- `telemetry/insights.py` (891 lines)
- `corpus/lineage/compare.py` (736 lines)
- `search/engine/orchestration.py` (725 lines)
