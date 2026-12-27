# Stage 1 — Search, LLM & Data/Perf Audit

*Audited slice: `search/`, `core/models.py`, `core/provision_notes.py`, `core/admin.py`, `core/code_names.py`, `telemetry/`, `data/` (`search_limits.py`, `part_applicability.py`, `query_keywords.py`, `synonyms.py`).*

---

## P0 (Critical)

No P0 vulnerabilities found in this slice. (The highest-impact abuse/correctness/performance issues are tracked as P1 below.)

---

## P1 (High)

### 1. Unbounded Query Length for Authenticated/API Users + Postgres B-Tree Index Crash on `SearchHistory(user, query)`
- **Location**: `search/service.py:92-102`, `search/llm/llm_parser.py:253-321`, `core/models.py:378`, `search/service.py:247-260`
- **Category**: Security / Abuse / Reliability / Schema
- **Evidence / Failure Scenario**:
  - `run_search()` enforces `ANONYMOUS_QUERY_MAX_CHARS = 500` **only** when `user is None` (`search/service.py:92`). Authenticated users (free accounts are unlimited) and API key holders have no maximum query length anywhere before `parse_user_query()`.
  - **Cost/DoS**: Any free signed-in account can send multi-kilobyte/megabyte queries straight to Anthropic's `messages.create()` (`llm_parser.py:314`), incurring unbounded input-token spend.
  - **Silent API quota bypass & history loss**: `SearchHistory` defines a B-tree index `models.Index(fields=["user", "query"])` on `query = models.TextField()` (`core/models.py:360, 378`). PostgreSQL enforces a hard ~2,704-byte maximum B-tree index tuple size; inserting any query >~2.7 KB raises `ProgramLimitExceeded` (`index row size ... exceeds btree version 4 maximum 2704`). `search/service.py:259-260` catches and logs the exception and returns `success: True` with `search_history_id: None`. Because the API daily throttle counts `SearchHistory` rows (`source=API`), an API caller sending >2.7 KB queries silently bypasses the daily throttle.
- **Recommended Fix**:
  1. Enforce a hard authenticated/API query length ceiling (e.g. `AUTHENTICATED_QUERY_MAX_CHARS = 2000`, or reject >2,000 chars in `run_search()` before `parse_user_query()` with `not_charged=True`).
  2. Replace `models.Index(fields=["user", "query"])` on `SearchHistory` with either a hash/functional index (e.g. `MD5(query)` / prefix) or remove it if `user + timestamp` suffices for history lookups.

### 2. Anthropic LLM Client Has No Timeout/Retry Cap and Persists Unvalidated Tool-Call Payloads into `QueryCache`
- **Location**: `search/llm/llm_parser.py:298-300, 306-385`
- **Category**: LLM Reliability / Cache Poisoning / Concurrency
- **Evidence / Failure Scenario**:
  - `anthropic.Anthropic(api_key=...)` (`llm_parser.py:306`) is instantiated per request with no `timeout` or `max_retries` (SDK defaults to a 10-minute timeout and 2 retries). Under Anthropic latency spikes, synchronous WSGI workers can be pinned for minutes.
  - Tool-call output `params = cast(dict[str, Any], block.input)` (`llm_parser.py:333`) is trusted without runtime schema validation before being saved to `QueryCache` (`llm_parser.py:371-383`):
    - **Cache poisoning on `date`**: `params.get("date")` is never validated with `date.fromisoformat()`. If the model emits an invalid date (e.g. `"2024-02-30"`, `"today"`, or omits it), it is persisted in `QueryCache` (`date_is_relative=False` if != today). Every subsequent search for that query hits the cache and crashes in `execute_search()` at `date.fromisoformat(params["date"])` (`search/engine/orchestration.py:97`).
    - **Uncaught `TypeError`/`AttributeError` on malformed `keywords` / `table_references`**: If `keywords` is `None`/non-list or contains non-strings, `[k for k in keywords if k.lower() in KEYWORD_SET]` (`llm_parser.py:343`) raises `TypeError`/`AttributeError`, escaping `parse_user_query` to `run_search`'s bare `except Exception` (returning `"An unexpected error occurred"` and **not** setting `not_charged=True`). Same for `table_references` if an element is not a `str`.
    - **Lost-update race on `QueryCache.hits`**: `cached.hits += 1; cached.save(update_fields=["hits"])` (`llm_parser.py:298-299`) is a read-modify-write race under concurrent hits.
- **Recommended Fix**:
  1. Reuse a module-level or configured `anthropic.Anthropic(api_key=..., timeout=15.0, max_retries=1)` client (fail fast on sync web workers).
  2. Strictly validate tool-call output before caching: verify `isinstance(block.input, dict)`, validate `date` with `date.fromisoformat()` (raising `ParserUnavailableError` if invalid — fail loudly, never cache), validate `keywords` and `table_references` are lists of strings, and validate `province`/`occupancy` against allowed enums.
  3. Update hits atomically with `QueryCache.objects.filter(pk=cached.pk).update(hits=F("hits") + 1)`.

### 3. Missing GIN Index on `keyword_counts`, Full-Corpus JSONB Scan per Search, and Over-Prefetching Before Scoring
- **Location**: `core/models.py:1737-1748`, `search/engine/engine.py:217-244, 354`, `search/engine/orchestration.py:124-175`
- **Category**: Database Performance / Scalability
- **Evidence / Failure Scenario**:
  - **No GIN index**: `score_versions()` filters `Q(keyword_counts__has_key=term)` (`engine.py:354`, Postgres `?` operator), but `CodeEditionProvisionVersion.Meta.indexes` (`core/models.py:1744-1747`) has no `GinIndex` on `keyword_counts` (the old `CodeMapNode` had one in migration `0010`, dropped in `0024`, never re-added to `CodeEditionProvisionVersion`). Every search performs a sequential scan evaluating JSONB key containment across all in-force versions.
  - **Uncached full-corpus IDF scan on every search**: `compute_corpus_stats(in_force_qs)` (`orchestration.py:171`, `engine.py:217-244`) fetches and deserializes `keyword_counts` and `title_keyword_counts` for **every in-force provision version** on every single search request with no caching, even though corpus stats only change on `load_edition` (and depend only on `(province, search_date)` or `CorpusCurrency.refreshed_at`).
  - **Eager prefetching before scoring/filtering**: `in_force_qs` (`orchestration.py:124-169`) attaches 7 heavy `prefetch_related` queries — including full `provision__versions` (with full `html` text), `tables`, `cross_references__to_provision`, `cross_references__alternates__to_provision`, `appendix_entries__versions`, and `regulations` — **before** passing the queryset to `score_versions()`. For broad queries matching hundreds or thousands of candidate versions via OR'd `has_key`, Django executes all 7+ prefetch queries and hydrates megabytes of HTML for versions immediately discarded by `match_threshold`, `allowed_editions`, or `result_cap`.
- **Recommended Fix**:
  1. Add `GinIndex(fields=["keyword_counts"], name="ver_kw_counts_gin")` to `CodeEditionProvisionVersion.Meta.indexes`.
  2. Cache `CorpusStats` keyed by `(province, search_date, corpus_refreshed_at)` (or precompute/cache per edition-combination window).
  3. Split search into two query stages: score over a lightweight queryset (`.only(...)` + `select_related("provision__edition")` + minimal table_id fetch only when `has_refs`), then hydrate the full prefetches (`html`, `provision__versions`, `cross_references`, `appendix_entries`, etc.) **only** for the final <= `result_cap` (100) surviving `version_ids`.

### 4. Severe N+1 Database Queries in Result Formatting (100+ Queries per Search)
- **Location**: `search/formatters/formatters.py:310-316, 662-667, 768`, `core/code_names.py:14-24`
- **Category**: Database Performance (N+1)
- **Evidence / Failure Scenario**:
  - **`Code` lookup per result**: `_format_single_result()` calls `_build_code_display_name(code_edition)` (`formatters.py:768`), which calls `get_code_display_name(prefix)` (`core/code_names.py:21`), executing `Code.objects.filter(code=system_code).first()` on **every single result** — up to 100+ identical queries per search — even though `provision.edition.code` is already loaded via `select_related("provision__edition__code")` (`orchestration.py:132`).
  - **Appendix versions bypass prefetch**: `_format_single_result()` (`formatters.py:663-664`) runs:
    ```python
    for ap in provision.appendix_entries.all():
        latest = ap.versions.order_by("-version").first() if ap.versions.all() else None
    ```
    Calling `.order_by("-version").first()` creates a new queryset that **discards** the `provision__appendix_entries__versions` prefetch (`orchestration.py:167`), firing one SQL query per appendix entry per result.
- **Recommended Fix**:
  1. Read `provision.edition.code.display_name` directly (or pass a per-call memo / `functools.lru_cache` in `get_code_display_name`, invalidated on `load_edition`).
  2. Replace `ap.versions.order_by("-version").first()` with Python-side `max(versions, key=lambda v: v.version, default=None)` over `list(ap.versions.all())`.

### 5. `highlight_terms()` Corrupts HTML Entities (`&amp;`, `&times;`, `&copy;`, etc.)
- **Location**: `search/formatters/formatters.py:85-107`
- **Category**: Correctness / HTML Integrity
- **Evidence / Failure Scenario**:
  - `highlight_terms()` splits HTML on `HTML_TAG_RE` and applies `(?<!\w)(term1|term2|...)(?!\w)` to raw HTML text segments.
  - Verified directly against `data.query_keywords.KEYWORD_SET`: `['amp', 'copy', 'para', 'reg', 'sub', 'times']` are all valid searchable keywords in the corpus vocabulary.
  - Because `&` and `;` are non-word characters (`\W`), searching for `"amp"` (electrical amps), `"times"` (e.g. `"two times"`), `"reg"`, `"sub"`, `"para"`, or `"copy"` matches inside HTML character entities, rewriting `&amp;` to `&<mark class="match-highlight">amp</mark>;` and `&times;` to `&<mark class="match-highlight">times</mark>;`, which breaks entity decoding in the browser and renders literal `&amp;` / `&times;` text.
- **Recommended Fix**:
  - Exclude HTML entities from highlighting by splitting text segments on entities (`r"(&(?:#\d+|#x[\da-fA-F]+|[a-zA-Z]\w+);)"`) alongside `HTML_TAG_RE` and passing entity tokens through untouched, or add a negative lookbehind/lookahead for `&...;`.

### 6. `reading_coverage()` Filters `ProvisionFetch` to the 90-Day Window Before Computing All-Time `held`/`coverage`
- **Location**: `telemetry/insights.py:822-826, 850-861, 869-885`
- **Category**: Telemetry / Anti-Copying Correctness
- **Evidence / Failure Scenario**:
  - The docstring (`insights.py:822-826`) states: *"`coverage` is measured against every version this product holds, not against the window, because what matters is the share of the whole an account has accumulated — a copy made a month at a time is still a copy."*
  - However, lines 850-861 execute:
    ```python
    ProvisionFetch.objects.filter(last_fetched_at__gte=since).values("user__email").annotate(
        held=Count("id"),
        fetches=Sum("fetch_count"),
        new_in_window=Count("id", filter=Q(first_fetched_at__gte=since)), ...
    )
    ```
    Filtering by `last_fetched_at__gte=since` **before** grouping drops all rows not touched in the last 90 days. A slow scraper copying 10% of the corpus per month over 10 months only shows ~30% `coverage` instead of 100%, defeating the stated anti-copying signal.
  - Additionally, `fetches = Sum("fetch_count")` sums the **all-time** `fetch_count` of rows touched in the window rather than fetches within the window (as commented on line 871), skewing `new_share = new_in_window / fetches` downward for accounts that re-read previously fetched provisions.
- **Recommended Fix**:
  - Remove the pre-filter on `last_fetched_at__gte=since` (or filter to users active in the window via `user_id__in=...` while aggregating over all of those users' `ProvisionFetch` rows) so `held`, `web_held`, `api_held`, and `coverage` truly reflect cumulative corpus holdings. Clarify/rename `fetches` as all-time fetches on active rows (or track window fetches separately if needed).

---

## P2 (Medium)

### 7. `User` Deletion Cascades and Wipes Audit, Telemetry, and Anti-Copying Tables
- **Location**: `core/models.py:353` (`SearchHistory`), `core/models.py:456` (`EngagementEvent`), `core/models.py:765` (`ApiKey`), `core/models.py:891` (`ProvisionFetch`)
- **Category**: Data Integrity / Audit Hygiene
- **Evidence / Failure Scenario**:
  - `TermsAcceptance`, `AuthEvent`, `EditionRequest`, and `ProvisionFeedback` all use `on_delete=models.SET_NULL` so audit/demand records survive account deletion.
  - By contrast, `ApiKey`, `ProvisionFetch`, `EngagementEvent`, and `SearchHistory` all use `on_delete=models.CASCADE`. Deleting a `User` destroys:
    - `ApiKey` rows (contradicting `ApiKey`'s docstring at line 774: *"Revoked, never deleted: the row is the record that the key existed"*).
    - `ProvisionFetch` rows (destroying anti-copying ledger evidence if an account is deleted).
    - `EngagementEvent` / `SearchHistory` rows (silently rewriting historical conversion/funnel metrics on `/insights/`).
- **Recommended Fix**:
  - Change `EngagementEvent.user`, `SearchHistory.user`, and `ApiKey.user` to `on_delete=models.SET_NULL` (with `null=True, blank=True` on `ApiKey.user` and optional `email` mirror if needed), or enforce soft-deactivation (`is_active=False`) instead of hard-deleting `User` rows in admin/workflows. Document the intended GDPR/retention policy explicitly for `ProvisionFetch` (cascade on account erasure vs. retain for abuse investigation).

### 8. Missing Standalone Indexes on `ProvisionFetch` Timestamps and `EngagementEvent(user, event_type, timestamp)`
- **Location**: `core/models.py:483-487, 948-956`, `telemetry/management/commands/purge_reading_records.py:61`, `telemetry/throttle_notice.py:52`, `telemetry/insights.py:685, 725, 772, 851`
- **Category**: Database Performance / Schema
- **Evidence / Failure Scenario**:
  - `ProvisionFetch` only indexes `(user, first_fetched_at)`, `(user, last_fetched_at)`, and `(user, source, first_fetched_at)`. Every table-wide query — `purge_reading_records` (`last_fetched_at__lt=cutoff`), `ledger_health` (`last_fetched_at__gte=since`, `order_by("-last_fetched_at")`), `_sittings_in_window` (`first_fetched_at__gte=since`), and `reading_coverage` (`last_fetched_at__gte=since`) — omits `user` and cannot use these composite indexes, forcing full table scans.
  - `EngagementEvent` has no `(user, event_type, timestamp)` index, which `notify_api_throttle()` (`throttle_notice.py:52`) queries on **every** throttled API search.
- **Recommended Fix**:
  - Add `models.Index(fields=["last_fetched_at"])` and `models.Index(fields=["first_fetched_at"])` on `ProvisionFetch`.
  - Add `models.Index(fields=["user", "event_type", "timestamp"])` on `EngagementEvent`.

### 9. Multi-Word and Hyphenated Synonyms in `data/synonyms.py` Never Match `keyword_counts` and Deflate Scores
- **Location**: `data/synonyms.py:18-36`, `search/engine/engine.py:354, 461, 476`
- **Category**: Search Ranking Correctness / Query Efficiency
- **Evidence / Failure Scenario**:
  - `SYNONYMS` includes multi-word and hyphenated phrases: `"water closet"`, `"means of egress"`, `"fire resistance"`, `"fire separation"`, `"fire-resistance"`, `"parking garage"`, `"parking structure"`, `"barrier-free"`.
  - CCM's tokenizer (`data/query_keywords.py`) splits on spaces and hyphens, so `keyword_counts` only ever stores single non-hyphenated tokens.
  - In `score_versions()`:
    - Line 354 emits dead `keyword_counts ? 'fire resistance'` JSONB predicates on every search for `"fire"`.
    - Line 461 includes every unmatchable phrase in `indirect_terms` with `get_idf(t) = 1.0` in `denom`, artificially deflating synonym-only scores (e.g. searching `"fire"` divides by 3 dead phrases).
    - Line 476 divides fuzzy scores by `len(expanded_terms)`, penalizing fuzzy matches when synonyms include multi-word phrases.
- **Recommended Fix**:
  - Tokenize `SYNONYMS` values into single corpus terms (filtering against `KEYWORD_SET`) or split multi-word/hyphenated synonyms in `_expand_query_with_synonyms()`, and add a unit test asserting every expanded synonym is a single token present in `KEYWORD_SET`.

### 10. `run_search()` Validates `date_override` After Paying for the LLM Call and Leaks Raw Exception Strings
- **Location**: `search/service.py:105-169, 305-322`
- **Category**: Cost Control / Error Handling / Security
- **Evidence / Failure Scenario**:
  - `date_override` is validated at `search/service.py:153-167` **after** `parse_user_query(query)` at line 105. An invalid `date_override` pays for an Anthropic API call before returning `invalid_date`, and does not set `not_charged: True`.
  - On `ValueError` / `anthropic.APIError` (`service.py:313`) and generic `Exception` (`service.py:321`), `run_search()` returns `f"Search failed: {error_msg}"` and `f"An unexpected error occurred: {e}"` directly to the caller, leaking internal Python/PostgreSQL/SDK error details to end users.
- **Recommended Fix**:
  - Validate `date_override` (with `not_charged=True`) at the top of `run_search()` right after the anonymous length check, before calling `parse_user_query()`.
  - Return sanitized, user-safe error messages in the generic `except Exception` and `anthropic.APIError` handlers while keeping full `exc_info=True` detail in server logs.

### 11. `cap_binds` Can Report `False` When `accessible` Exceeds the Grouping `pool`
- **Location**: `search/engine/orchestration.py:216-226`
- **Category**: Search Invariant / UI Accuracy
- **Evidence / Failure Scenario**:
  - `pool = max(SEARCH_CANDIDATE_LIMIT, result_cap * 2)` (`200` when `result_cap=100`).
  - `grouped = _group_transitions(accessible[:pool])`, `results = _limit_with_pairs(grouped, result_cap)`, and `cap_binds = len(results) < len(grouped)`.
  - `_limit_with_pairs` counts each transition pair (2 items) as **1 card**. If `len(accessible) > pool` (e.g., 250 matches) and `accessible[:200]` contains 100 transition pairs (200 items = 100 cards), `_limit_with_pairs` keeps all 200 items, making `len(results) == len(grouped)` and `cap_binds = False` even though 50 accessible matches were dropped by `accessible[:pool]`.
- **Recommended Fix**:
  - Compute `cap_binds = (len(results) < len(grouped)) or (len(accessible) > pool)` (or track whether `accessible` was truncated prior to grouping).

### 12. `telemetry/insights.py` Query Amplification (~45+ Queries/Load), Index-Defeating `__date__gte`, N+1 in `feedback_reports`, and Unbounded RAM in `_sittings_in_window`
- **Location**: `telemetry/insights.py:189, 253-351, 436-447, 525-568, 768-785`
- **Category**: Database Performance / Scalability
- **Evidence / Failure Scenario**:
  - `_daily_counts()` (`insights.py:189`) filters `{field_name}__date__gte: window[0]`, generating `DATE(timestamp AT TIME ZONE ...) >= ...` in SQL, which **prevents B-tree index usage** on `timestamp`/`created_at`/`date_joined`.
  - `collect_metrics()` (`insights.py:253-351`) runs 22 separate queries (including 8 separate queries on `EngagementEvent` and 4 on `SearchHistory`) instead of conditional aggregation (`Count("id", filter=Q(...))`).
  - `export_counts()` (`insights.py:525-568`) executes ~16 separate JSONB `COUNT(*)` queries in nested Python loops.
  - `feedback_reports()` -> `_feedback_target_url()` (`insights.py:436-447`) executes `Regulation.objects.filter(reg_id=row.reg_id)` inside a loop over up to 50 rows (N+1).
  - `_sittings_in_window()` (`insights.py:768-785`) streams every `(user__email, first_fetched_at)` row in the 90-day window into a Python dict of lists instead of using a Postgres `LAG()` window function.
- **Recommended Fix**:
  - Replace `__date__gte` with a timezone-aware midnight `datetime` filter (`{field_name}__gte=start_dt`).
  - Consolidate `EngagementEvent` and `SearchHistory` metrics into grouped conditional-count queries; consolidate `export_counts` into one `GROUP BY` query.
  - Batch-fetch `Regulation` rows for `reg_id`s in `feedback_reports()`.
  - Compute `_sittings_in_window` via a Postgres `Window(Lag("first_fetched_at", partition_by=[F("user_id")], order_by=F("first_fetched_at").asc()))` query.

### 13. `purge_reading_records.py` Has 0% Test Coverage and No `--days` Lower-Bound Validation
- **Location**: `telemetry/management/commands/purge_reading_records.py:59-75`
- **Category**: Privacy / Retention Safety / Test Coverage
- **Evidence / Failure Scenario**:
  - Stage 0 confirmed `purge_reading_records.py` has **0% coverage** (25/25 statements missed).
  - `handle()` accepts any integer `--days` without validation: passing `--days 0` or `--days -1` with `--apply` silently deletes **every** `ProvisionFetch` row in the database (including active reading records from today).
- **Recommended Fix**:
  - Reject `days < 1` with `CommandError("--days must be at least 1.")`.
  - Add unit tests covering dry-run (default), `--apply`, exact cutoff boundary (`last_fetched_at` vs `first_fetched_at`), and invalid `--days`.

### 14. Synchronous `send_mail()` in `notify_api_throttle()` Without `EMAIL_TIMEOUT` Can Block API Requests
- **Location**: `telemetry/throttle_notice.py:90-113`, `code_chronicle/settings/base.py`
- **Category**: Reliability / Failure Isolation
- **Evidence / Failure Scenario**:
  - `notify_api_throttle()` runs synchronously inside `web.api.auth.apply_search_throttle()`. While exceptions are caught (`line 111`), `EMAIL_TIMEOUT` is not configured in `code_chronicle/settings/base.py` or `production.py` (defaulting to `None` / no socket timeout in Python's `smtplib`). A stalled SMTP server can hang a paying subscriber's API request indefinitely.
  - Minor check-then-act race: two concurrent throttled requests after UTC midnight can both see `_already_notified_today(user) == False`, writing two `API_THROTTLE` events and sending duplicate emails.
- **Recommended Fix**:
  - Set `EMAIL_TIMEOUT = 10` in `code_chronicle/settings/base.py` (and consider sending the notice in a background thread/task or via short timeout).

---

## P3 (Low)

### 15. Stage 0 Lint & Django Model Hygiene Items
- **Locations & Fixes**:
  - `search/llm/llm_parser.py:323, 327` (`B904`): Use `raise ParserUnavailableError(...) from err` (or `from None` on `AuthenticationError`).
  - `search/formatters/formatters.py:256` & `telemetry/insights.py:161` (`B905`): Add `strict=True` to `zip(tokens, roles, strict=True)` and `zip(self.days, self.values, self.cumulative, strict=True)`.
  - `core/models.py:1407-1408` (`DJ001`): `RegClause.strike_text` and `RegClause.sub_text` use `null=True, blank=True` on `TextField` (inconsistent with sibling `add_text`/`reg_clause_text`); migrate to `blank=True, default=""` if `None` vs `""` is not semantically distinct.
  - `core/models.py:257` (`DJ008`): Add `__str__` to `QueryCache`.
  - `core/models.py:2786`: Replace legacy `unique_together = ("organization", "user")` on `Membership` with `models.UniqueConstraint(fields=["organization", "user"], name="membership_org_user_unique")`.
  - `core/models.py:247, 262`: Drop redundant `db_index=True` alongside `unique=True` on `QueryPrompt.prompt_hash` and `QueryCache.query_hash`.
  - `core/models.py:101`: Add a `CheckConstraint` on `User.match_threshold` (`0.0 <= match_threshold <= 5.0`) to enforce the Python coercion bounds at the DB layer.

### 16. Minor Correctness, Performance, and Maintainability Items
- **`search/formatters/band.py:21`**: `isinstance(value, date)` returns a `datetime` unchanged (since `datetime` subclasses `date`), which causes `TypeError` when compared with `date` objects downstream; check `if isinstance(value, datetime): return value.date()` first.
- **`search/formatters/formatters.py:1464`**: Dead placeholder function `get_amendments_for_provision()` returning `[]` with zero callers — remove.
- **`search/formatters/formatters.py:134, 182, 1170-1195`**: `diff_html_content` runs `difflib.SequenceMatcher` ($O(N \times M)$ worst-case) with no size cap, and `merge_transition_compare_results` calls both `diff_html_content()` and `diff_is_empty()` back-to-back, tokenizing both HTML strings twice. Computing `text_unchanged` from the already-computed `opcodes` avoids the duplicate tokenization pass.
- **`search/llm/llm_parser.py:293-295, 371`**: `QueryCache.query_hash` is globally unique rather than `(query_hash, prompt)`. During rolling deploys with two prompt versions, both instances overwrite each other's cache row; keying uniqueness on `(query_hash, prompt)` eliminates thrash.
- **`telemetry/insights.py:695-705`**: `Cast(KeyTextTransform("delivered", "context"), IntegerField())` will raise Postgres `DataError` if any row ever stores a non-integer string in `delivered`/`recorded`. Guard with a regex filter (`__regex=r"^\d+$"`) or safe SQL cast.
- **Cyclomatic Complexity Hotspots (`C901 > 10`)**: `orchestration.py:_merge_provision_mapping_transitions` (22), `engine.py:score_versions` (21), `formatters.py:diff_html_content` (20) & `_render_side` (18), `service.py:run_search` (14), `core/provision_notes.py:normalize_loaded_notes` (11). Extracting per-branch helpers (especially separating reference matching, BM25F scoring, and fuzzy fallback in `score_versions`, and extracting intra-edition clause text resolution in `_merge_provision_mapping_transitions`) will bring all below 12.

---

## Checked & Clean

- **`core/` package purity & dependency direction**: Verified `core/models.py`, `core/provision_notes.py`, `core/code_names.py`, `core/regulation_citation.py`, and `core/admin.py` only import downward (`data/`, stdlib, Django, `djstripe`). Zero upward imports from `accounts/`, `telemetry/`, `corpus/`, `search/`, or `web/`.
- **No mutable default arguments or model field defaults**: Every `JSONField` in `core/models.py` uses callable `default=dict` or `default=list` (never `{}` or `[]`).
- **Regex ReDoS resistance**: Verified `SECTION_REF_RE`, `TABLE_REF_RE` (`search/llm/llm_parser.py`), `_WORD_RE`, `_OBJECTIVE_CODE_RE` (`data/query_keywords.py`), `_APPENDIX_REF_RE`, `_WORD_SPACE_RE` (`search/formatters/formatters.py`), and `HTML_TAG_RE` (`shared/html.py`) — no nested ambiguous quantifiers or catastrophic backtracking.
- **BM25F single-saturation & tier-split ordering invariants**: Verified `_bm25f_tf()` accumulates body + title normalized frequencies and saturates once via `_bm25_saturate()`, reducing identically to single-field BM25 when `title_keyword_counts` is empty. Verified `execute_search()` runs `score_versions(limit=None)` -> `_apply_part_boost()` -> `_split_by_access()` -> `match_threshold` on both sides -> `_group_transitions()` -> `_limit_with_pairs()`, keeping `close_match_count` and locked counts measured on the same threshold.
- **Telemetry write failure isolation**: Verified `telemetry/events.py:record_event`, `telemetry/reading_ledger.py:record_reads`, and `search/service.py` `SearchHistory` creation all catch and log exceptions without breaking user searches or page renders; `arrival_context()` never stores full referrer URLs or query strings.
- **Django 5.2 sliced `Prefetch` compatibility**: Verified `django==5.2.11` is installed, which natively supports sliced `Prefetch(..., queryset=...[:1])` (`orchestration.py:161`) via SQL window functions.
- **`_linkify_appendix_refs` XSS safety**: Verified `_APPENDIX_REF_RE` restricts `ref_id` strictly to `A-[\d.]+(?:\.\)?\(\d+(?:-\d+|(?:,\d+)*)\))?`, preventing quote/attribute breakout in `@click.prevent`.
- **Database constraints on `SavedPermit`, `ProvisionFetch`, `TransitionRule`**: Verified partial unique constraint (`one_selected_permit_per_user`), surface `CheckConstraint` (`provision_fetch_names_its_surface`), and XOR source `CheckConstraint` (`transition_rule_one_source`) are well-designed.
- **`data/part_applicability.py` & `data/search_limits.py`**: Clean, pure-Python, NaN-safe coercion (`coerce_match_threshold`, `coerce_building`), explicit half-open date windows, zero Django imports.

---

## Natural Split Seams (<800 lines)

### 1. `core/models.py` (2,903 lines) → `core/models/` Package
Convert `core/models.py` into a package `core/models/` whose `__init__.py` re-exports every model and helper so all existing `from core.models import ...` call sites and all 75 migrations remain 100% compatible without a single migration change:

| New Module | Approx. Lines | Contents |
|---|---:|---|
| `core/models/accounts.py` | ~350 | `UserManager`, `User`, `TermsAcceptance`, `ApiKey`, `SavedPermit` |
| `core/models/organizations.py` | ~320 | `Organization`, `Membership`, `Invite` |
| `core/models/search.py` | ~180 | `QueryPrompt`, `QueryCache`, `QUESTION_FIELDS`, `_with_question_key`, `question_keys`, `grouped_by_question`, `SearchHistory` |
| `core/models/telemetry.py` | ~480 | `EngagementEvent`, `EditionRequest`, `ProvisionFeedback`, `AuthEvent`, `ProvisionFetch`, `BackupRun` |
| `core/models/corpus.py` | ~760 | `natural_provision_key`, `Code`, `CodeEdition`, `ConsolidationManager`, `Consolidation`, `ProvinceCode`, `Regulation`, `RegClause`, `AssetManifestEntry`, `RegulationAsset`, `CorpusCurrency` |
| `core/models/provisions.py` | ~790 | `CodeEditionProvision`, `TextPart`, `CodeEditionProvisionVersion`, `TransitionRule`, `CodeEditionProvisionVersionRegClause`, `ProvisionVersionTable`, `ProvisionVersionAsset`, `ProvisionCrossReference`, `ProvisionCrossReferenceAlternate`, `ProvisionMapping`, `ProvisionDisposition`, `EditionTransition` |
| `core/models/__init__.py` | ~70 | Explicit `__all__` re-exporting all models and helpers. |

### 2. `search/formatters/formatters.py` (1,466 lines) → 4 Focused Modules in `search/formatters/`
| New Module | Approx. Lines | Contents |
|---|---:|---|
| `search/formatters/html_diff.py` | ~310 | `_WORD_SPACE_RE`, `_APPENDIX_REF_RE`, `_linkify_appendix_refs`, `highlight_terms`, `_tokenize_html_for_diff`, `diff_html_content`, `diff_similarity`, `_diff_words`, `diff_is_empty` |
| `search/formatters/explanations.py` | ~280 | `provenance_lines`, `_join_terms`, `_reference_label`, `_build_score_explanation`, `_describe_building`, `_build_part_explanation`, `_record_covers_provision`, `select_commencement_record`, `replacement_commencement` |
| `search/formatters/grouping.py` | ~470 | `code_order_key`, `_build_group_lookup_key`, `_in_force_title`, `_load_group_parents`, `_load_group_hierarchy`, `_build_grouped_result`, `group_formatted_results`, `_transition_pane_label`, `_transition_compare_url`, `merge_transition_compare_results`, `_nest_result_key`, `_nest_child_results` |
| `search/formatters/formatters.py` | ~360 | `_build_code_display_name`, `_format_single_result`, `_attach_cited_by`, `_attach_lineage`, `_attach_compare_pair`, `format_search_results` (re-exporting public helpers for back-compat; remove dead `get_amendments_for_provision`). |

### 3. `telemetry/insights.py` (891 lines) → 3 Focused Modules (or `telemetry/insights/` Package)
| New Module | Approx. Lines | Contents |
|---|---:|---|
| `telemetry/insights/metrics.py` | ~340 | `DEFAULT_WINDOW_DAYS`, `CHART_*`, `Bar`, `Metric`, `_window_days`, `_daily_counts`, `_build`, `_subscription_metric`, `collect_metrics`, `conversion_rates` |
| `telemetry/insights/queues.py` | ~280 | `edition_requests`, `_feedback_target_url`, `_feedback_dict`, `feedback_row`, `feedback_reports`, `export_counts`, `BACKUP_STALE_AFTER_HOURS`, `backup_state`, `top_queries` |
| `telemetry/insights/ledger.py` | ~270 | `ledger_health`, `SITTING_GAP`, `_sittings_in_window`, `_cold_arrivals_in_window`, `reading_coverage` |
| `telemetry/insights/__init__.py` | ~30 | Re-exports all public dashboard functions so `from telemetry.insights import ...` stays unchanged. |
