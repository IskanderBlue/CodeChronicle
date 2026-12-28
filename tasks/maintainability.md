# Codebase Maintainability & Ergonomics

Architecture, frontend, API, CI, and developer-ergonomics improvements from the December 2026 codebase audit.

## 1. Extract uncached inline CSS & JS from templates
- **Files:** `templates/base.html` (834 lines of `<style>`, triple `{% load static %}` on lines 51, 902, 922), `templates/landing.html` (489 lines of `<style>`), `templates/search.html` (393 lines of `<script>`)
- **Problem:** Shipping ~1,300+ lines of unminified, comment-heavy inline CSS and ~400 lines of inline JS on every response bypasses `ManifestStaticFilesStorage` browser caching, bloats every Cloudflare/nginx cached HTML page (~30 KB+ in `base.html` alone), forces Tailwind v4 unlayered specificity hacks (`base.html:439,494`), and blocks strict CSP.
- **Action:**
  - Move `base.html` component CSS into `static/css/input.css` under `@layer components` (and `landing.html` styles into a dedicated static stylesheet or `input.css`).
  - Move `search.html` JS (`ccBuilding`, `ccDatum`, `ccPostEvent`, beacons) into `static/js/search.js`.
  - Remove duplicate `{% load static %}` tags in `base.html`.

## 2. Remove (or re-enable) dead viewer overlay in `search.html`
- **Files:** `templates/search.html` (lines 271–565, 803, 816–868), `web/views/viewer.py` (lines 80–255)
- **Problem:** `data-viewer-open` is never rendered on any element in the codebase, leaving ~200+ lines of unreachable overlay modal markup, Alpine state, PDF picker `<template>`s, and edition-nav JS shipped on every search load.
- **Action:** Coordinate with `tasks/no-byod-pdf-viewer-fate.md` — if the overlay is retired, delete the dead markup/JS and unused `viewer_edition_dates` / `viewer_edition_nav` views and tests.

## 3. Deduplicate in-force queries & date helpers
- **Files:**
  - In-force query duplicated 4× with inconsistent `version` ordering: `search/engine/orchestration.py` (131–140), `web/api/provisions.py` (80–86), `web/views/viewer.py` (152–159, 278–286).
  - ISO date parsing repeated 24× across 15 modules; `web/api/views.py:26` imports `parse_iso_date` from `search.formatters.band` (awkward cross-layer dependency).
  - `date.today()` called 20× across 13 modules while `core/models/provisions.py:305` uses `timezone.localdate()` and rate-limiting uses UTC `timezone.now()`.
- **Action:**
  - Add `CodeEditionProvisionVersionQuerySet.in_force_on(day)` in `core/models/provisions.py`.
  - Move `parse_iso_date` to `shared/`.
  - Standardize on `timezone.localdate()` (or a single UTC-today helper).

## 4. Django Ninja OpenAPI & HTTP status cleanup
- **Files:** `web/api/views.py` (lines 45–54, 240–384)
- **Problem:**
  - `POST /api/search` manually parses `request.POST` and `json.loads(request.body)` instead of declaring a Ninja `Schema`, so `/api/docs` shows no request body schema.
  - Auth calls `require_api_key(request)` manually in each view instead of using a Ninja `HttpBearer` class, so OpenAPI omits `securitySchemes` and Swagger UI has no "Authorize" button.
  - Non-date search errors (e.g., `ParserUnavailableError` / Anthropic outage) return HTTP `200` with `{"success": False, ...}` instead of `503` (unavailable) or `400` (validation error).
- **Action:** Introduce a custom `HttpBearer` subclass (preserving the `ApiErrorResponse` envelope via a Ninja exception handler), declare `SearchRequest(Schema)` for `/api/search`, and map `not_charged` / parser outages to `503` and validation failures to `400`.

## 5. Split modules approaching the 800-line ceiling
- **Files:** `corpus/lineage/compare.py` (738 lines), `web/views/search.py` (710 lines), `corpus/cross_refs.py` (708 lines), `web/views/provision_permalink.py` (677 lines).
- **Action:** Split along natural domain seams before new features push them past `tests/structure/test_file_size.py`:
  - `compare.py` → URL ref parsing/resolution vs. pairing/redline logic.
  - `web/views/search.py` → building-control/URL/teaser helpers vs. view handlers.
  - `corpus/cross_refs.py` → retire legacy pre-span `locate_surfaces`/`assign_occurrences` fallback once all editions ship spans.

## 6. Accessibility polish in `templates/base.html`
- **Files:** `templates/base.html` (lines 952–1064)
- **Action:**
  - Add a "Skip to main content" link before `<header>`.
  - Replace bare `focus:outline-none` on dark-mode toggle buttons (lines 998, 1017) and mobile menu button (line 1030) with visible `focus-visible` rings.
  - Add `aria-expanded` / `aria-controls` on the mobile menu toggle and `aria-pressed` on the dark-mode toggle.
  - Include the staff `Insights` link in the mobile menu (currently desktop-only, line 977).

## 7. CI, typing, migrations, tests & stale docs
- **CI (`.github/workflows/ci.yml`, `publish.yml`):**
  - Run Tailwind CSS build + `collectstatic --noinput --ignore input.css` in `ci.yml` so broken static/Tailwind config fails on PRs, not only on push to `main`.
  - Add `python manage.py makemigrations --check --dry-run` to `publish.yml` so direct pushes to `main` can't skip it.
  - Optionally run `pip-audit` and surface `pytest-cov` output in CI.
- **Migrations (`core/migrations/`):** Squash `0001`–`0070` (once production is past them) to speed up fresh test DB setup and CI runs.
- **Test factories:** Extract a small `tests/factories.py` with typed builders for `Code`, `CodeEdition`, `CodeEditionProvision`, and `CodeEditionProvisionVersion` to reduce boilerplate in `test_load_edition.py` (1,658 lines), `test_formatters.py` (1,624 lines), and `test_templates.py` (1,507 lines).
- **Typing & lint (`pyproject.toml`):** Uncap `django-stubs<6.1` once new errors are fixed; consider enabling `disallow_untyped_defs` incrementally and Ruff `UP`/`SIM`/`S` rules.
- **Stale docs:** Update `README.md` (still references retired `Canada_building_code_mcp` and obsolete `api/`/`config/` layout), `AGENTS.md:27`, and `code_chronicle/settings/development.py:34` (both still mention Tailwind CDN even though compiled `static/css/tailwind.css` is used everywhere).
