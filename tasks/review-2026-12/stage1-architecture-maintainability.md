# Stage 1 Audit — Architecture, Maintainability & Test Signal

**Scope**: `tests/structure/`, `tests/core/test_module_conventions.py`, `conftest.py`, package dependency DAG & `core/` purity, tooling/config/docs drift (`pyproject.toml`, `pyrightconfig.json`, `.pre-commit-config.yaml`, `.github/workflows/`, `AGENTS.md`, `CLAUDE.md`, `package.json`, `tailwind.config.js`), test suite DX & signal (`tests/web/`, `tests/search/`, `tests/corpus/`, `tests/data/test_query_keywords.py`), and 800-line file-size policy design.

---

## P0 (Critical)

None in this slice. The package import graph is strictly acyclic and enforces downward-only dependencies across all eight app packages.

---

## P1 (High)

### 1. `core/` Purity Violated by Non-Model Helpers and Embedded Business Logic
- **Location**: `core/provision_notes.py:1-227`, `core/code_names.py:1-37`, `core/regulation_citation.py:1-23`, `core/models.py:23-35,118-151,287-332,2492-2656,2747-2785` (vs. `core/__init__.py:1`, `AGENTS.md:16`, `CLAUDE.md:124`)
- **Category**: Architecture / `core/` Purity
- **Evidence / Impact**:
  - `AGENTS.md:16`, `CLAUDE.md:124`, and `core/__init__.py:1` declare that `core/` holds *"The models, the migrations and the admin. Nothing else."*
  - In practice, `core/` contains three non-model/non-admin modules:
    1. `core/provision_notes.py` (227 lines): pure presentation tier-bucketing (`group_notes`, `_KIND_TIER`, `_KIND_LABEL`) and CCM load-boundary validation (`normalize_loaded_notes`, `_checked_links`) with zero DB/model imports. Imported by `core/models.py:18` and `corpus/management/commands/load_edition.py:41`.
    2. `core/regulation_citation.py` (23 lines): pure string formatting (`regulation_citation`, `legal_regulation_citation`) with zero DB/model imports. Imported by `core/models.py:19`, `corpus/`, `search/`, and `web/`.
    3. `core/code_names.py` (37 lines): DB query helper (`get_code_display_name`, `edition_display_name`) querying `Code.objects.filter(...)` with `data.code_metadata.DISPLAY_NAMES` fallback, imported by `corpus/`, `search/`, and `web/`.
  - In addition, `core/models.py` has grown to **2,903 lines** (52 commits in the last 200) because domain/business logic is implemented directly inside it: `natural_provision_key` (`:23-35`), search-question grouping helpers `question_keys` / `grouped_by_question` (`:287-332`), Stripe/seat queries (`User.has_active_subscription` at `:118-151`, `Organization.seats_bought` / `is_personal` at `:2581-2656`), token crypto/lifecycle (`Invite.generate` / `open_for_token`, `ApiKey.generate`), and corpus-wide aggregation (`CorpusCurrency.refresh` at `:2492-2560`).
  - Because `core/__init__.py` only declares `ALLOWED_IMPORTS = ("data",)` (not `"shared"`), pure helpers called from `core/models.py` were placed directly inside `core/` instead of `shared/` or `data/`, eroding `core/`'s boundary and driving high churn on `core/models.py`.
- **Recommended Fix**:
  1. Move pure formatting/taxonomy helpers (`core/regulation_citation.py`, `core/provision_notes.py`) down to `data/` (or `shared/`, updating `core/__init__.py` to `("shared", "data")` if `shared/` is used), or explicitly narrow `core/`'s documented scope if `core/models.py` must depend on them.
  2. Move `core/code_names.py` above `core/` (e.g., `corpus/code_names.py`, since `corpus`, `search`, and `web` are the only callers and `search`/`web` already depend on `corpus`), or onto `Code` manager/queryset methods if kept in `core/models.py`.
  3. Split `core/models.py` (2,903 lines) into domain submodules under `core/models/` (re-exported in `core/models/__init__.py` so migrations and callers stay unchanged) and extract non-ORM billing/corpus logic into `accounts/` and `corpus/`.

### 2. CI Deploy Gate Runs Neither `ruff` Nor `mypy`
- **Location**: `.github/workflows/publish.yml:62-97` (vs. `.pre-commit-config.yaml:24-56`)
- **Category**: Tooling / CI Gate Gap
- **Evidence / Impact**:
  - `.github/workflows/publish.yml` runs `manage.py check`, `manage.py check --deploy`, and `pytest` before building and pushing the production Docker image, but **never runs `ruff check .` or `python scripts/run_mypy.py .`**.
  - As `tests/core/test_module_conventions.py:7-9` itself notes, `pre-commit` is local and can be skipped (`--no-verify` or uncommitted hook install). Any lint or type error introduced when pre-commit is bypassed reaches `main` and deploys to production.
- **Recommended Fix**:
  - Add `ruff check .` and `mypy .` steps to the `build-and-push` job in `.github/workflows/publish.yml` (before `Run tests`) using the already-installed `requirements-dev.lock` environment (`DATABASE_URL` is already set on the job for `django-stubs`).

### 3. Serial `pytest` Execution (6m 15s) Without `pytest-xdist` and Out-of-Repo Coupling
- **Location**: `pyproject.toml:128-137`, `requirements-dev.lock:1664-1678`, `tests/data/test_query_keywords.py:36-40,103-192`, `tests/corpus/test_load_edition.py:48-1570`
- **Category**: Test Suite DX
- **Evidence / Impact**:
  - Running the 1,825-test suite takes **375.10s (6m 15s)** serially on PostgreSQL.
  - `pytest-xdist` is neither declared in `pyproject.toml` `[project.optional-dependencies].dev` nor locked in `requirements-dev.lock`. Checking shared state across all 96 test files (`conftest.py:15-60`, plus all 147 `tmp_path` / `ASSET_ROOT` / `CACHES` references) confirms that tests use `tmp_path`, per-process `LocMemCache`, and per-test `settings` overrides — **`pytest-xdist` (`-n auto`) is viable with zero structural blockers** (Note: `tests/corpus/test_production_settings.py:41-55` reloads `code_chronicle.settings.production` in-process, which is even safer under separate xdist worker processes).
  - `tests/corpus/test_load_edition.py` (1,570 lines) executes ~75 separate `call_command("load_edition", ...)` runs, each parsing JSON and writing full edition/regulation/clause/version/consolidation graphs into PostgreSQL.
  - `tests/data/test_query_keywords.py:36-40,103-192` reaches outside the repository to `../CodeChronicleMapping` (`_CCM`) and spawns two subprocesses (`timeout=120` each) against CCM's venv whenever a sibling checkout exists locally, while silently skipping in CI (`needs_ccm`). This creates asymmetric local vs. CI runtimes and cross-repo coupling during routine `pytest` runs.
- **Recommended Fix**:
  1. Add `pytest-xdist` to `pyproject.toml` (`[project.optional-dependencies].dev`) and re-lock `requirements-dev.lock`; run `pytest -n auto` in CI and document `--reuse-db` for local iteration.
  2. Mark `TestNoDriftFromCCM` in `tests/data/test_query_keywords.py` with a dedicated pytest marker (e.g., `@pytest.mark.ccm`, deselected by default or run explicitly before CCM reloads) so standard unit runs stay fast and self-contained.
  3. Share module/class-scoped read-only edition fixtures in `tests/corpus/test_load_edition.py` for non-mutating assertion tests rather than re-running `load_edition` ~75 times.

---

## P2 (Medium)

### 4. Ruff Config Ignores `E501` and Omits High-Signal `S, B, DJ` Rules
- **Location**: `pyproject.toml:88-93`
- **Category**: Tooling / Linter Configuration
- **Evidence / Impact**:
  - `pyproject.toml:89` sets `line-length = 100` (and `AGENTS.md:39` / `CLAUDE.md:902` state line length 100), yet `pyproject.toml:93` sets `ignore = ["E501"]` and no formatter (`ruff format`) is configured in `.pre-commit-config.yaml`. As a result, 25 lines across 17 files already exceed 100 characters.
  - `select = ["E", "F", "I", "N", "W"]` omits `B` (flake8-bugbear), `DJ` (flake8-django), and `S` (flake8-bandit). Stage 0 confirmed that enabling `S,B,DJ` finds only ~61 hits across 38k lines of app Python while catching real defects:
    - `B904`: `search/llm/llm_parser.py:323,327` (`raise ParserUnavailableError(...)` inside `except` without `from err`/`from None`, dropping exception cause).
    - `B905`: `search/formatters/formatters.py:256`, `telemetry/insights.py:161` (`zip()` without `strict=`).
    - `B018`: `code_chronicle/wsgi.py:17` (bare attribute expression `get_resolver().url_patterns`).
    - `B010`: `web/views/history.py:55` (`setattr` with constant attribute name).
    - `DJ001`: `core/models.py:1407,1408` (`null=True` on `TextField` `strike_text`/`sub_text`).
    - `DJ008`: `core/models.py:257` (`QueryCache` model lacks `__str__`).
- **Recommended Fix**:
  - Expand `select` in `pyproject.toml` to include `"B"` and `"DJ"` (plus targeted `"S"` rules with per-file ignores on `core/migrations/*` and documented `# noqa` where intentional), resolve the ~10 `B`/`DJ` findings, and either enforce `E501` or document explicitly why `E501` is excluded.

### 5. Over-Mocked API & Middleware Tests Hide Integration Regressions and Miss Error Paths
- **Location**: `tests/web/test_api.py:130-191`, `tests/web/test_middleware.py:21-75`, `tests/search/test_llm_parser.py:1-309`
- **Category**: Test Signal / Over-Mocking & Missing Negative Cases
- **Evidence / Impact**:
  - `tests/web/test_api.py:130-191` (`test_search_allows_paid_user`, `test_search_date_province_overrides`) mocks all three pipeline functions (`parse_user_query`, `execute_search`, `format_search_results`) with `autospec=False` and `mock_format.return_value = []`. As `tests/web/test_search_response.py:1-8` documents, this exact mocking pattern previously masked a live 500 `TypeError` when serializing non-empty formatter cards. Even with `test_search_response.py` added, `test_api.py` lacks negative input tests for `/api/search` (empty query, malformed JSON, invalid `date` override returning 400).
  - `tests/web/test_middleware.py:21-75` passes bare `MagicMock()` requests and patches `RateLimitMiddleware.check_rate_limit` on the class under test instead of exercising `RequestFactory` + middleware dispatch.
  - `tests/search/test_llm_parser.py` has **0 tests** for the failure paths in `search/llm/llm_parser.py:298-335`: missing `ANTHROPIC_API_KEY` (`ParserUnavailableError`), `anthropic.AuthenticationError` -> `ParserUnavailableError`, generic API exception -> `ParserUnavailableError`, and responses lacking a `tool_use` block.
- **Recommended Fix**:
  - Replace the triple-mocked tests in `tests/web/test_api.py` with `autospec=True` (or consolidate into `tests/web/test_search_response.py` where only `parse_user_query` is mocked) and add 400 negative-case tests for `/api/search`.
  - Replace `MagicMock()` requests and self-patching in `tests/web/test_middleware.py:21-75` with `self.factory` requests.
  - Add unit tests in `tests/search/test_llm_parser.py` covering missing API key, `AuthenticationError`, generic SDK error, and missing `tool_use` block.

### 6. Management Commands With 0%–15% Coverage Despite Critical Corpus/Deploy Roles
- **Location**: `web/management/commands/verify_guard_height_article.py:54-247` (15% cov), `web/management/commands/set_site_domain.py:1-59` (0% cov), `corpus/management/commands/refresh_corpus_currency.py:1-25` (0% cov)
- **Category**: Test Signal / Coverage Gaps
- **Evidence / Impact**:
  - `tests/web/test_guard_height_article.py` builds the complete OBC 1997/2006/2012 fixture (`ROWS`) and imports `allows_800_mm`, but never calls `call_command("verify_guard_height_article")`. 90 of 106 statements in `verify_guard_height_article.py` (`Command.handle`, complexity 39) are unexecuted in tests, so regressions in the verification script itself (e.g., stale phrase checks or `CommandError` formatting) go unnoticed until manual post-load execution.
  - `set_site_domain.py` (which prevents `example.com` in `/sitemap.xml` and allauth emails) and `refresh_corpus_currency.py` (which updates the `Last-Modified` validator on deploy) have zero test coverage.
- **Recommended Fix**:
  - Add tests calling `call_command("verify_guard_height_article")` (pass + at least one violated-claim `CommandError` case) in `tests/web/test_guard_height_article.py`, plus concise tests for `set_site_domain` (`--domain`, `ALLOWED_HOSTS` fallback, wildcard `CommandError`) and `refresh_corpus_currency`.

### 7. Documentation Drift Across `CLAUDE.md`, `AGENTS.md`, and Module Docstrings
- **Location**: `CLAUDE.md:36,39,124,138,203-208,451,645,915`, `AGENTS.md:10,16-17`, `core/code_names.py:5`, `core/models.py:1788`, `tests/search/test_integration.py:8`, `code_chronicle/settings/base.py:349`
- **Category**: Docs & Config Drift
- **Evidence / Impact**:
  - **Stale test paths**: `CLAUDE.md:36,39` and `AGENTS.md:10` instruct `pytest tests/test_search.py` (actual path: `tests/search/test_search.py`); `CLAUDE.md:451` names `tests/test_search_response.py` (`tests/web/test_search_response.py`); `CLAUDE.md:645` names `tests/test_module_conventions.py` (`tests/core/test_module_conventions.py`, whereas line 187 is correct); `tests/search/test_integration.py:8` names `tests/test_integration.py`.
  - **Stale counts & package names**: `AGENTS.md:17` and `CLAUDE.md:138` cite `"56 migrations"` — `core/migrations/` now has **76** migration files (`0001`–`0075` with two `0074` files). `CLAUDE.md:203,208` still references `search/engine.execute_search()` and `api/formatters.format_search_results()` (now `search/engine/orchestration.py` and `search/formatters/formatters.py`). `core/code_names.py:5` references retired package names `config` and `api`; `core/models.py:1788` references `views.regulation._related_links` (now `corpus.subtrees.related_links` / `web.views.regulation`). `CLAUDE.md:915` still describes `boto3` as `"S3 access for code PDF map files"` (now R2 asset sync and encrypted backups).
  - **Dead setting**: `code_chronicle/settings/base.py:349` defines `RATE_LIMIT_AUTHENTICATED = 3  # searches per day for logged-in free users`, which is unused in runtime code (`web/middleware.py` allows unlimited authenticated searches, as documented in `CLAUDE.md:332` and `AGENTS.md:28`) and only referenced in `tests/web/test_middleware.py:240`.
- **Recommended Fix**:
  - Update the stale paths, migration count ("76 migrations" or omit exact count), retired module names, and `boto3` description in `CLAUDE.md`, `AGENTS.md`, and the three docstrings; delete `RATE_LIMIT_AUTHENTICATED` from `code_chronicle/settings/base.py` and `tests/web/test_middleware.py:240`.

---

## P3 (Low)

### 8. Minor Structural Guard Blind Spots & System-Check Namespace Mismatch
- **Location**: `tests/core/test_module_conventions.py:193-216`, `tests/corpus/test_production_settings.py:41-55`, `corpus/asset_signing.py:92`
- **Category**: Structural Tests / Maintainability
- **Evidence / Impact**:
  - `test_no_private_cross_module_imports` (`tests/core/test_module_conventions.py:193-216`) checks `ast.ImportFrom` (`from pkg.mod import _priv`) but does not check attribute access on imported module aliases (`import pkg.mod; pkg.mod._priv`). A scan of all 8 packages confirms zero current violations (only `CodeEditionProvision._meta` in `corpus/subtrees.py:110`, which is Django's standard model `_meta`).
  - `tests/corpus/test_production_settings.py:41-55` reloads `code_chronicle.settings.production` in-process via `importlib.reload()` (unlike `tests/core/test_production_settings.py:17-30`, which uses isolated subprocesses), and `corpus/asset_signing.py:92` emits Django system check error ID `"core.E001"` despite residing in `corpus/` (`corpus/apps.py`).
  - `tests/core/test_module_conventions.py` re-parses every `.py` file via `ast.parse` once per test function (5 full passes) instead of sharing a parsed module cache.
  - `pyrightconfig.json` uses `"typeCheckingMode": "basic"` without the Django plugin (mypy uses `mypy_django_plugin`), forcing manual `id: int` / `fk_id: int` / `if TYPE_CHECKING:` annotations in `core/models.py` that must be maintained alongside model edits.
- **Recommended Fix**:
  - Optionally extend `test_no_private_cross_module_imports` to check `ast.Attribute` on imported first-party module bindings (exempting `_meta` and dunders), cache `_parse` per module in `tests/core/test_module_conventions.py`, and align `check_asset_signing_key`'s ID (`corpus.E001`) if check IDs aren't externally pinned.

---

## Checked & Clean

- **Package Dependency DAG (`tests/structure/test_import_manifests.py`)**: All 8 packages (`shared`, `data`, `core`, `accounts`, `telemetry`, `corpus`, `search`, `web`) declare `ALLOWED_IMPORTS` in `__init__.py`; no undeclared imports, no unused declarations, and the graph is strictly acyclic (`shared` and `data` at `()`, `accounts` and `telemetry` independent above `core`, `web` at top).
- **Module Conventions (`tests/core/test_module_conventions.py`)**: Enforces no function-body imports (except `apps.py`), no relative imports, no private `ImportFrom` across module boundaries, no duplicate top-level names, and no duplicate constant values — without an allowlist. Verified across all 8 packages that no `mod._private` attribute leak exists either.
- **Deploy Hygiene Tests (`tests/structure/test_deploy_files.py`)**: Verifies non-root `USER app` in `Dockerfile`, owner DB secret piped over stdin (`set -o pipefail`, `--secret database_url_owner`, `--interactive`), SSH key pre-init ordering in `publish.yml`, `--preload` + `get_resolver().url_patterns` preloading, and `bash -n` syntax validation of container scripts.
- **Pytest Fixtures (`conftest.py`) & xdist Safety**: All 4 `autouse` fixtures (`_cache_starts_empty`, `_free_scope_covers_fixture_editions`, `_turnstile_is_off`, `_team_memberships_are_honoured`) and all file-writing tests use process-local settings/cache and `tmp_path`, leaving no shared mutable test-state blockers for `pytest-xdist`.
- **Vendored Frontend Config (`package.json`, `tailwind.config.js`)**: Clean and intentionally scoped (`package.json` tracks vendored `static/vendor/` versions for `npm audit` in `.github/workflows/audit.yml`; `tailwind.config.js` aligns with Tailwind v4 `@config` + `base.html` CSS custom properties).

---

## 800-Line Policy Design

### Current Baseline (App Python Files Outside `migrations/`)
1. **Static data exemption**: `data/keywords.py` (**7,173** lines — generated/vendored CCM keyword vocabulary constants). All other `data/*.py` files are `<= 510` lines (`data/part_applicability.py` is 510).
2. **Seven current logic files exceeding 800 lines** (must be grandfathered with a shrinking ceiling):
   - `core/models.py`: **2,903** lines
   - `corpus/management/commands/load_edition.py`: **1,777** lines
   - `web/views/regulation.py`: **1,535** lines
   - `corpus/permit_check.py`: **1,511** lines
   - `search/formatters/formatters.py`: **1,466** lines
   - `web/views/search.py`: **1,181** lines
   - `telemetry/insights.py`: **891** lines
   *(Next largest files are `corpus/lineage/compare.py` at 736 and `search/engine/orchestration.py` at 725 — both already under the 800-line ceiling.)*

### Proposed Enforcement Test (`tests/structure/test_file_size.py`)
Create `tests/structure/test_file_size.py` modeled on `test_import_manifests.py`:
- **Scope**: All `.py` files under `("shared", "data", "core", "accounts", "telemetry", "corpus", "search", "web", "code_chronicle", "scripts")`.
- **Hard Exemptions** (structural, not logic):
  - Any path with `"migrations"` in `path.parts` (Django-generated).
  - `data/keywords.py` (generated static vocabulary table; other `data/*.py` modules are **not** exempt because `data/part_applicability.py` and `data/query_keywords.py` contain executable logic).
- **Constants & Ratchet**:
  - `MAX_LINES = 800` (physical newline count via `len(path.read_text(encoding="utf-8").splitlines())`, preventing blank-line/comment gaming).
  - `GRANDFATHERED_MAX_LINES: dict[str, int]` initialized to the exact current counts of the 7 files above (`{"core/models.py": 2903, "corpus/management/commands/load_edition.py": 1777, ...}`).
- **Three Checks**:
  1. `test_no_file_exceeds_line_ceiling`: Every non-exempt `.py` file must have `lines <= GRANDFATHERED_MAX_LINES.get(rel, MAX_LINES)`. Fails immediately if any new file exceeds 800 lines or any grandfathered file grows by even 1 line.
  2. `test_grandfathered_ceilings_stay_tight`: Fails if any file in `GRANDFATHERED_MAX_LINES` has shrunk to `<= MAX_LINES` (must be removed from the allowlist) or has dropped by more than a small grace margin (e.g., `lines <= cap - 25`, forcing the author to ratchet `cap` down in the same PR).
  3. `test_grandfathered_files_exist`: Fails if any path in `GRANDFATHERED_MAX_LINES` no longer exists (prevents stale entries after renames/splits).

### Proposed Standing Rule (for `AGENTS.md` / `CLAUDE.md`)
> **800-Line Module Ceiling (`tests/structure/test_file_size.py`)**: Every hand-written Python module in the app packages, `code_chronicle/`, and `scripts/` must be `<= 800` physical lines (`migrations/` and the static `data/keywords.py` vocabulary are exempt). Existing >800-line files are tracked in `GRANDFATHERED_MAX_LINES` with a monotonically shrinking ratchet: do not add new entries, do not grow any grandfathered file, and lower its cap (or remove the entry once `<= 800`) when refactoring.
