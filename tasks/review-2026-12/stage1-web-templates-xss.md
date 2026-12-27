# Stage 1 — Web, API & Templates/XSS Audit

*Audited slice: `web/urls.py`, `web/views/` (excluding `billing.py`, `teams.py`, `api_keys.py`), `web/api/`, `web/http_cache.py`, `web/middleware.py`, `web/templatetags/`, `corpus/seo.py`, `corpus/note_links.py`, `static/js/permit.js`, and all 22 `|safe` + inline JS/`innerHTML` sites in `templates/`.*

---

## P0 (Critical)

None found.

---

## P1 (High)

### 1. Missing Free-Tier Gate on `viewer_edition_nav`
- **Location**: `web/views/search.py:428-496` (`viewer_edition_nav`)
- **Category**: Access Control / Pro-Gating Parity
- **Evidence / Failure Scenario**: Unlike `viewer_section_content` (`web/views/search.py:579`), `provision_permalink`, `provision_text`, `regulation_detail`, `edition_contents`, `edition_chain`, `compare_versions`, `citation_panel`, `permit_check`, and `/api/provision`, `viewer_edition_nav` never checks `edition_allowed(request.user, code)` on the requested source edition. An anonymous or free-tier user can request `/viewer/edition-nav/?code=OBC_2012&division=B&provision_id=3.2.5.7.` (or `OBC_1997`) directly and receive the full lineage graph (`predecessors`/`successors` state, `outside_reference`, `discontinued_by_label`, `discontinued_by_url`, and all target links with titles and `what_moved` prose; only target links pointing to locked editions are flagged `locked`, while links into OBC 2006 or same-edition `discontinued_by_url` render unlocked). This leaks Pro-edition existence, discontinuation metadata, and cross-edition mapping structure outside `accounts/access.py`.
- **Recommended Fix**: Check `if code and not edition_allowed(request.user, code):` before querying `CodeEditionProvision`, returning an empty or locked-teaser fragment consistent with `viewer_section_content`.

---

## P2 (Medium)

### 2. Raw Database Exception Details Leaked in `/api/health` and `/api/codes`
- **Location**: `web/api/views.py:187-194` (`health_check`), `web/api/views.py:165-171` (`list_codes`)
- **Category**: Security / Error Leakage
- **Evidence / Failure Scenario**:
  - `health_check` (`/api/health`, unauthenticated) catches `Exception as exc` and returns `503, {"status": "error", "database": "unavailable", "detail": str(exc)}`. On a Postgres/Neon connection or auth error, `str(exc)` can expose internal hostnames, ports, database names, role names, or driver diagnostics to any unauthenticated caller.
  - `list_codes` (`/api/codes`) similarly catches `Exception as exc` and interpolates `{exc}` into the `error` field of the 503 response.
- **Recommended Fix**: Log the exception server-side (`logger.exception(...)`) and return a static message (e.g., `"detail": "database unavailable"` / `"error": "Code metadata is temporarily unavailable."`) without interpolating `exc`.

### 3. N+1 Database Queries in `regulation_detail` Clause Target Resolution
- **Location**: `web/views/regulation.py:818-825` (`regulation_detail`), `web/views/regulation.py:138-168` (`_fallback_targets`), `web/views/regulation.py:194-205` (`_reg_clause_targets`)
- **Category**: Performance / N+1 Queries
- **Evidence / Failure Scenario**: `regulation_detail` iterates over every `reg_clause` and calls `_reg_clause_targets(reg_clause)`. For every base-regulation enact clause where `contributed_to_versions` is empty (a known CCM data gap noted in the docstring), `_fallback_targets` executes 2–3 unbatched queries per clause (`CodeEditionProvision.objects.filter(...).first()` and `prov.versions.all()`). Every `target_level == "regulation"` clause also executes an unbatched `Regulation.objects.filter(reg_id=...).first()`. On a base regulation with hundreds or thousands of enact clauses (e.g., O. Reg. 350/06 or O. Reg. 332/12), this generates hundreds to thousands of sequential DB queries per uncached request (and signed-in requests bypass `@corpus_conditional`/nginx caching).
- **Recommended Fix**: Batch-resolve fallback `target_id`s with one `CodeEditionProvision.objects.filter(edition=regulation.edition, provision_id__in=...).prefetch_related("versions")` query and regulation-level `target_id`s with one `Regulation.objects.filter(reg_id__in=...)` query before the loop — matching the pattern already used in `_link_commencement_provisions` (`web/views/regulation.py:706-750`).

### 4. `results_csv` Export Omits `building` Ranking Parameters and Diverges from Screen
- **Location**: `web/views/exports.py:216-237` (`results_csv`), `templates/partials/search_results_partial.html:162-168`
- **Category**: Functional / Input Parity
- **Evidence / Failure Scenario**: `results_csv` re-runs `run_search()` to guarantee the CSV matches the screen, but the CSV form in `search_results_partial.html` only posts `query`, `date`, and `province` — omitting `occupancy`, `storeys`, `area`, and `area_unit` — and `results_csv` does not pass `building` to `run_search()`. Because `building` boosts/demotes parts *before* `match_threshold` is applied (`web/views/search.py:1098-1103`), a searcher who ranked for a specific building receives a different ordering and potentially different rows in the CSV than on screen.
- **Recommended Fix**: Include the effective `building` fields (`occupancy`, `storeys`, `area`, `area_unit`) as hidden inputs in the CSV form in `search_results_partial.html`, parse them via `_building_from(request.POST)` in `results_csv`, and pass `building=building` to `run_search()`.

### 5. Unhandled `UnicodeDecodeError` in `/api/search` Body Parsing
- **Location**: `web/api/views.py:224-228` (`_extract_search_params_from_request`)
- **Category**: Input Validation / Ninja API Quality
- **Evidence / Failure Scenario**: `_extract_search_params_from_request` calls `request.body.decode("utf-8").strip()` outside any `try/except`. Sending non-UTF-8 bytes in the body of `POST /api/search` raises an unhandled `UnicodeDecodeError` (500) instead of returning a structured 400 `ApiErrorResponse`.
- **Recommended Fix**: Catch `UnicodeDecodeError` alongside `json.JSONDecodeError` and return a 400 `ApiErrorResponse`.

### 6. Ninja API Envelope Drift vs. Documented Contract
- **Location**: `web/api/views.py:57-115, 290, 323, 381, 419`
- **Category**: API Consistency
- **Evidence / Failure Scenario**:
  - `AGENTS.md` specifies `{"success": bool, "data": {...}, "error": str|null, "meta": {...}}`, whereas `web/api/views.py` uses `results` (not `data`) on `/api/codes`, `/api/search`, `/api/history`, and `/api/provision`, and omits `meta` from `CodesResponse`, `HistoryResponse`, `EventResponse`, and the `not result["success"]` branch of `/api/search` (`web/api/views.py:290`, which also returns HTTP 200 with `success: False` on invalid dates or search failures).
  - Error returns in `get_provision` (`web/api/views.py:478-524`) omit `"results": []` (relying on the Pydantic schema default), whereas `require_api_key` and `apply_search_throttle` include it explicitly.
- **Recommended Fix**: Update `AGENTS.md` to document the `results`-based envelope (if intentional), standardize `meta` presence across schemas, and return HTTP 400 from `/api/search` when `not result["success"]` is caused by invalid caller input (e.g., invalid `date`).

---

## P3 (Low)

### 7. N+1 Queries in `landing._resolve_examples`
- **Location**: `web/views/landing.py:216-265` (`_resolve_examples`)
- **Category**: Performance
- **Evidence / Failure Scenario**: Iterates over all 11 entries in `DIFFERENCE_CLASSES` and issues 2 queries per entry (`CodeEditionProvision.objects.filter(...).first()` and `CodeEditionProvisionVersion.objects.filter(...).exists()`), totaling 22 sequential queries per uncached `/about/` (signed-in) or cache-miss `/` load.
- **Recommended Fix**: Batch-fetch the 11 exemplar `(edition_id, division, provision_id, version)` pairs in a single `CodeEditionProvisionVersion` query using a combined `Q` filter.

### 8. Missing Explicit `Cache-Control: private, no-store` on `provision_text`
- **Location**: `web/views/regulation.py:1066-1120` (`provision_text`)
- **Category**: Caching / Defense-in-Depth
- **Evidence / Failure Scenario**: `provision_text` serves authenticated, tier-gated provision bodies as HTMX fragments without `@never_cache` or `Cache-Control: private, no-store` (unlike `permit_check`, `permit_bar`, and `@corpus_conditional` for signed-in users). `SessionMiddleware` currently adds `Vary: Cookie`, so shared caches won't leak it, but browser caches can retain gated fragments across sign-out or plan changes.
- **Recommended Fix**: Add `@never_cache` (or `response["Cache-Control"] = "private, no-store"`) to `provision_text`.

### 9. Minor Defensive Polish
- **`web/views/regulation.py:1395-1404` (`edition_contents`)**: `newest = versions[-1]` raises `IndexError` if a root provision has no versions (e.g., partial dev load); guard with `if not versions: continue`.
- **`web/views/search.py:567` (`viewer_section_content`)**: `match_terms` from `request.GET.get("keywords")` has no cap on term count before compiling an alternation regex; cap (e.g., `[:50]`) to bound work on crafted URLs.
- **`web/views/history.py:55`**: `setattr(s, "search_count", ...)` (Stage 0 `B010`) — minor style smell; harmless functionally.

---

## Checked & Clean

- **All 22 `|safe` template sites & 3 `mark_safe` Python sites**:
  - `corpus/seo.py:450` (`_serialize`): `_SCRIPT_ESCAPES = {ord(">"): "\\u003E", ord("<"): "\\u003C", ord("&"): "\\u0026"}` matches Django's `json_script` escaping; prevents `</script>` breakout inside `<script type="application/ld+json">`.
  - `corpus/note_links.py:35` and `web/templatetags/permit_tags.py:26`: Both escape all text via `escape()`/`conditional_escape()` and `format_html()` before `mark_safe()`.
  - `settings.html:122`, `password_change.html:53`: `field.help_text|safe` comes solely from Django's built-in password validators (`ChangePasswordForm`).
  - `landing.html:932`, `_result_document_block.html` (7 sites), `_result_expanded.html:95`, `provenance/*` (5 files), `regulation/detail.html` (3 sites): All trace exclusively to trusted CCM corpus HTML/tables/notes/clauses, server-side `diff_html_content`, `corpus.cross_refs.linkify`, and `highlight_terms` (which uses `re.escape(t)` and only wraps existing corpus text nodes in `<mark>`). No user input, feedback text, or LLM output reaches `|safe` unescaped.
- **Inline JS / `innerHTML` / `hx-on::`**:
  - `templates/search.html`, `_search_form.html:60`, `search_results_partial.html:245`: `innerHTML` is only used to copy static `#loading-tpl` or clear containers (`""`).
  - `static/js/permit.js:206`: `innerHTML` writes server-rendered HTML from `permit_lines` (`_permit_answer.html`), which auto-escapes all values and uses `mono_refs` (escaped).
  - Alpine inline expressions in `search_results_partial.html`, `_result_expanded.html`, and `_viewer_lineage_link.html` consistently use `|escapejs`; `datum` and `building_data` use `|json_script`.
- **CSRF & Open Redirects**:
  - All mutating HTMX/form endpoints (`search_results`, `edition_request`, `report_problem`, `feedback_status`, `results_csv`, `record_export`, `save_permit`, `select_permit`, `change_permit`, `delete_permit`) enforce CSRF via `{% csrf_token %}` or inherited `hx-headers='{"X-CSRFToken": "{{ csrf_token }}"}'` (`insights.html:166`, `_permit_bar.html:6`). The one `@csrf_exempt` route (`permit_lines`, `web/views/permit_check.py:224`) is read-only and returns JSON.
  - `reacceptance.py:_safe_next` validates `next` with `url_has_allowed_host_and_scheme(..., allowed_hosts={request.get_host()}, require_https=request.is_secure())`. All other redirects use `reverse()` or `redirect_to_login(request.get_full_path())`.
- **Pro-Gating & Caching Parity (other than `viewer_edition_nav`)**:
  - `provision_permalink`, `provision_print`, `provision_text`, `regulation_detail`, `edition_contents`, `edition_chain`, `compare_versions`, `compare_print`, `citation_panel`, `record_export`, `permit_check`, `permit_branch`, `permit_flowchart`, `permit_lines`, `viewer_section_content`, and `/api/provision` all enforce `accounts.access.edition_allowed` / `edition_gate`.
  - `@corpus_conditional` (`web/http_cache.py`) properly disables `Last-Modified` / public caching for authenticated users (`private, no-store`) and `for_print` routes, and `PublicCacheVary` only strips `Vary: Cookie` on `public` responses without `Set-Cookie`.
  - `/api/search`, `/api/codes`, `/api/history`, `/api/provision` all enforce `require_api_key` (with `secrets.compare_digest` and `api_access_allowed` checking `is_active` + `has_active_subscription`); `/api/event` whitelists `BEACON_EVENT_TYPES`, caps context to 4,000 chars, and rate-limits per IP range.

---

## Natural Split Seams for Oversized Views (<800 lines)

1. **`web/views/regulation.py` (1,535 lines; `provision_permalink` C901=15)**
   - **`web/views/provenance.py` (~200 lines)**: Move shared cross-view helpers `provenance_result` and `locked_edition_response` here (eliminating imports from `web.views.regulation` in `landing.py`, `guard_height.py`, `compare.py`, `exports.py`, and `permit_check.py`).
   - **`web/views/regulation_detail.py` (~350 lines)**: `regulation_detail`, `edition_chain`, clause-target resolvers (`_reduce_target_id`..`_reg_clause_targets`), and commencement schedule builders (`_commencement_schedule`..`_parse_iso_date`).
   - **`web/views/provision.py` (~500 lines)**: `provision_permalink`, `provision_text`, `edition_contents`, `_print_response`, `_defers_text`, `_section_row`, and root/sibling nav helpers. Extracting `_build_permalink_nav(...)` and `_record_permalink_telemetry(...)` drops `provision_permalink` C901 from 15 to <8.

2. **`web/views/search.py` (1,181 lines; `viewer_section_content` C901=20)**
   - **`web/views/viewer.py` (~350 lines)**: `viewer_edition_nav`, `viewer_edition_dates`, `viewer_section_content`, `in_force_versions`, `_lineage_nav_direction`, `_parse_query_date`. Extracting `_resolve_viewer_subtree(matched)` and `_build_viewer_sections(...)` drops `viewer_section_content` C901 from 20 to <8.
   - **`web/views/search.py` (~450 lines)**: `search_page`, `search_results`, `EXAMPLE_QUERIES`, building-control helpers, `_push_search_url`, `_result_keys`, and teaser helpers.
