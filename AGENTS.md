# AGENTS.md

## Summary (for AI assistants)

For deep design rationale, invariants, and subsystem reference (crawlers, bulk extraction, dependency locking, etc.), see [docs/architecture.md](docs/architecture.md).

Before you run a git command, read [Git Safety in CLAUDE.md](CLAUDE.md#git-safety). The rules apply to all agents.

### Project
- CodeChronicle: Django 5 app for historical Canadian building code search (OBC/NBC).
- Natural-language queries are parsed via Anthropic tool calling into structured params (date, province, keywords, building_type), then searched against the in-force provision versions in the database.

### Key Commands (run inside `venv/`)
- Install: `pip install -e ".[dev]"`
- Run server: `python manage.py runserver`
- Tests: `pytest -n auto` (or `pytest tests/search/test_search.py`; CCM drift tests: `pytest -m ccm`)
- Lint: `ruff check .` (optionally `--fix`)
- Migrations: `python manage.py migrate`, `python manage.py makemigrations`
- Load an edition: `python manage.py load_edition --source ../CodeChronicleMapping/data/outputs`
- Optional Postgres: `docker-compose up -d`

### Architecture
- Packages, in dependency order; each imports downward only: `shared/` (`ip`, `email`, `html`), `data/` (fixed reference data), `core/` (models, migrations, admin — nothing else), `accounts/` (access, teams, pricing, allauth adapters, signal receivers), `telemetry/` (events, insights, reading ledger), `corpus/` (permalinks, seo, subtrees, citations, sitemaps, plus `lineage/`, `verification/`, `printing/`), `search/` (`service`, `prefs`, `engine/`, `llm/`, `formatters/`), `web/` (urls, middleware, `views/`, `api/`, `templatetags/`).
- `core/` keeps its name: `AUTH_USER_MODEL`, `DJSTRIPE_SUBSCRIBER_MODEL`, every `ForeignKey("core.X")` and 75+ migrations name it. `web/urls.py` sets `app_name = "web"`, so every route is addressed as `web:<route>`.
- `web/api/`: Django Ninja API (`/api/search`, `/api/history`, `/api/codes`, `/api/health`).
- Tests live in `tests/`, one directory per package, outside every package.
- Flow: Rate limit -> LLM parse -> cache -> `execute_search()` (per-version in-force query across all editions of the province's code -> `score_versions()`, untruncated -> `_split_by_access()` -> `_group_transitions()` -> `_limit_with_pairs()`) -> format -> history save. The tier split precedes the display limit so a gated searcher's cards come from editions they can open, and the locked counts are exact totals, not pool size. A relevance floor (`match_threshold`, default 0.8, continuous) is applied to both sides of the split so the shown count and the Pro-teaser count are measured identically; `weak_matches_only` marks the fallback where nothing cleared it, and `close_match_count` (above the line) is not `accessible_match_count` (what's shown). The control is a line dragged across the query's own score distribution (`score_buckets` + `window.ccDatum`), not named tiers — a fixed 0.8 keeps 20/90/1 matches on three real queries, so tier names can't stay honest; it lives in a dialog opened from the "close matches" noun in the header and closes when the re-run re-renders the partial. There is no page-size preference: `SEARCH_RESULT_CAP` (100) is a constant backstop, surfaced only when `cap_binds` (computed at the trim, not by comparing rows to counts). Searcher prefs (`results_per_search`, `match_threshold`) live in `data/search_limits.py` + `search/prefs.py`. No edition-resolution step; query-term synonyms come from `data/synonyms.py` (vendored from the retired `building-code-mcp` dependency).
- Scoring is BM25F over two fields: CCM ships `keyword_counts` (title + body + table-text union) and `title_keyword_counts` (title alone, same tokenizer), and the body's counts are the difference floored at zero. Fields are summed as length-normalized frequencies and saturated **once** — per-field saturation would let a long body plus a matching title double the ceiling. With no title counts it reduces exactly to the previous single-field BM25, so un-reloaded editions rank unchanged. `BM25F_TITLE_WEIGHT` (3.0) is the tuning knob; the title field carries the topicality that `BM25_B` (0.75, set to suppress Part 11 mega-tables) cannot, since b only knows "long is suspicious". Title weighting applies to indirect terms too — CCM's tokenizer does no stemming.
- Frontend: Django templates + HTMX + Alpine.js + Tailwind CSS v4 (standalone CLI build: `static/css/input.css` -> `static/css/tailwind.css`). Partials in `templates/partials/`.

### Settings & Env
- Settings: `code_chronicle/settings/{base,development,production}.py`.
- Env vars: `ANTHROPIC_API_KEY`, `CLAUDE_MODEL`, `DATABASE_URL`.

### Rate Limits & Subscriptions
- Anonymous: 1 search/day. Authenticated (free and Pro): unlimited.
- Content gating (`accounts/access.py`, unconditional): anonymous + non-Pro users are scoped
  to `FREE_TIER_CODE_NAMES` (OBC 2006); Pro (Stripe/dj-stripe or `pro_courtesy`)
  unrestricted. History: `tasks/complete/free-tier-obc2006-scope.md`.

### Code Style
- Ruff: `E,F,I,N,W,B,DJ`, line length 100, py312.
- **800-line module ceiling** (`tests/structure/test_file_size.py`): every hand-written Python module in the app packages, `code_chronicle/`, and `scripts/` must stay at or under 800 physical lines (`migrations/` and generated `data/keywords.py` are exempt). When a file approaches 800 lines, split it along a real domain seam — do not shave blank lines, shorten docstrings, or move a single trivial helper just to sneak back under.
- Typed function signatures.
- API response: `{"success": bool, "data": {...}, "error": str|null, "meta": {...}}`.
- Conventional commits (`feat:`, `fix:`, etc.).
- Fail loudly on invalid or missing upstream data — no silent fallbacks.

### HTML Pages
- Each HTML page that we make for this repository outside the app uses the light theme of the app: a report, a review page, or an artifact. The source is the `:root` block in `templates/base.html`.
- Colours: page `rgb(251 248 241)`, text `rgb(26 23 20)`, panel white, thin lines `rgb(205 196 182)`, accent `rgb(122 31 43)`.
- Fonts: "Source Serif 4" for headings, "Inter Tight" for text, "JetBrains Mono" for codes. Corners are square.

### Agent Notes
- **Workspace root is `c:/Users/victu/Documents/repos/CodeChronicle`.** When using `cwd` in Bash calls, use this path exactly — do NOT concatenate it with itself.
- **Temporary files**: Write throwaway scripts, debug helpers, and scratch files to `.tmp/` (gitignored). Never create them in the project root.

### Historical Planning Notes (obsolete but context)
- MVP: OBC full text + NBC coordinate index (BYOD). Maps stored in S3, loaded into memory at startup.
- Phased roadmap, Stripe integration, optional AI synthesis post-MVP, expansion to pre-2004.
- NBC copyright constraints: coordinate index only, no full text storage.
