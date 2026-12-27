# Stage 1 — Corpus & Loaders Audit

*Auditor: Corpus & Loaders Auditor (Wave 2)*
*Scope: `corpus/` (core logic, `lineage/`, `verification/`, `printing/`, `management/commands/`) and `scripts/`*

---

## P0 (Critical)

*None found.*

---

## P1 (High)

### 1. Corrupted asset uploaded and R2 `sha256` metadata poisoned on hash mismatch
- **Location**: `corpus/management/commands/sync_images.py:296-312`
- **Category**: Data Integrity / Asset Mirroring
- **Evidence / Failure Scenario**:
  When syncing `laws/images/` with a manifest `expected_sha`, `handle()` uploads `src` **before** verifying its hash, and passes `expected_sha` (not the actual hash of `src`) as the object's `sha256` metadata:
  ```python
  action = self._decide(backend, src, key, expected_sha)
  if action == "copy":
      backend.put(src, key, sha256=expected_sha or _sha256_of_file(src))
      copied += 1
      if expected_sha:
          if backend.verify(src, key, expected_sha):
              verified += 1
          else:
              mismatches.add(key)
  ```
  If `src` is corrupted or stale (`actual_sha != expected_sha`):
  1. `backend.put()` publishes the bad bytes to R2/disk **and stamps R2 user metadata `sha256 = expected_sha`**.
  2. On the very next run (even with `--strict-manifest`), `_decide()` calls `backend.head(key)`, reads back the forged `stored_sha == expected_sha`, returns `"skip"`, and lines 309–311 increment `verified += 1` without re-hashing. The corrupted asset is permanently invisible to future runs and passes `--strict-manifest`.
- **Recommended Fix**:
  Compute `actual_sha = _sha256_of_file(src)` **before** calling `backend.put()`. If `expected_sha` is set and `actual_sha != expected_sha`, record `mismatches.add(key)` and skip `backend.put()` (do not publish corrupted bytes, and never stamp `expected_sha` as metadata when `actual_sha` differs). Always pass `sha256=actual_sha` to `backend.put()`.

---

## P2 (Medium)

### 2. Unbounded `WITH RECURSIVE` CTE without cycle guard in `descendant_count`
- **Location**: `corpus/subtrees.py:111-125` (paired with `corpus/management/commands/load_edition.py:895-925`)
- **Category**: SQL Safety / DoS Resilience
- **Evidence / Failure Scenario**:
  `descendant_count()` runs a raw `WITH RECURSIVE` CTE over `CodeEditionProvision.parent_id`:
  ```python
  table = CodeEditionProvision._meta.db_table
  with connection.cursor() as cursor:
      cursor.execute(
          f"""
          WITH RECURSIVE descendants AS (
              SELECT id FROM {table} WHERE id = %s
              UNION ALL
              SELECT child.id
              FROM {table} child
              JOIN descendants ON child.parent_id = descendants.id
              WHERE child.edition_id = %s AND child.division = %s
          )
          SELECT count(*) - 1 FROM descendants
          """,
          [provision.pk, provision.edition_id, division],
      )
  ```
  - **SQL injection**: Safe — all three values are parameterized and `table` is Django's model metadata (`CodeEditionProvision._meta.db_table`), not user input (though `connection.ops.quote_name(table)` should be used for identifier quoting).
  - **Cycle / DoS risk**: Neither the CTE nor `load_edition._load_provisions()` guards against `parent_id` cycles (e.g., self-parenting `A -> A` or `A -> B -> A`). If a bad CCM payload introduces a cycle, `walk_subtree()` loops until `len(provisions) > 40`, returns `oversized=True`, and the view then calls `contents_view()` → `descendant_count()`, which loops infinitely in PostgreSQL until statement timeout or temp-disk exhaustion.
- **Recommended Fix**:
  1. Quote the table identifier via `connection.ops.quote_name(table)` and add PostgreSQL cycle protection (`CYCLE id SET is_cycle USING path` with `WHERE NOT is_cycle`, or an explicit `depth < 32` + `NOT child.id = ANY(path)` guard).
  2. In `load_edition._load_provisions()`, validate acyclicity of `parent_id` (and reject self-parenting) before `bulk_update`.

### 3. Unvalidated / overlapping producer cross-reference spans can corrupt rendered HTML
- **Location**: `corpus/cross_refs.py:338-341, 350-355` and `corpus/management/commands/load_edition.py:1479-1482`
- **Category**: Rendering Correctness / Fail-Loudly
- **Evidence / Failure Scenario**:
  `load_edition._load_cross_references()` stores producer-supplied `start`/`end` offsets verbatim without validating `start < end <= len(html)` or checking for overlapping spans within a `(from_version, container, table_id)`. At render time, `linkify()` splices all edits right-to-left:
  ```python
  out = html
  for start, end, replacement in sorted(edits, reverse=True):
      out = out[:start] + replacement + out[end:]
  ```
  If two records in the same container have overlapping spans (e.g., `(10, 25)` and `(15, 20)`), slicing right-to-left inserts one `<a>...</a>` into the interior of the other and then overwrites part of the inserted tag, producing broken HTML. (Fallback `locate_surfaces()` prevents overlaps via `claimed`, but producer spans bypass it.)
- **Recommended Fix**:
  1. In `load_edition._load_cross_references()`, validate that every producer span satisfies `0 <= start < end <= len(html)` and that spans within each `(from_key, container, table_id)` are pairwise non-overlapping (fail loudly with `CommandError` on malformed spans).
  2. In `corpus/cross_refs.py:_record_runs()`, also guard `record.start >= record.end` and defensively skip overlapping runs in `linkify()`.

### 4. `_R2Backend.put()` omits `ContentType` on R2 uploads
- **Location**: `corpus/management/commands/sync_images.py:138-140`
- **Category**: Media / R2 Upload Safety
- **Evidence / Failure Scenario**:
  ```python
  def put(self, src: Path, key: str, sha256: str | None) -> None:
      extra = {"Metadata": {SHA_METADATA_KEY: sha256}} if sha256 else {}
      self.client.upload_file(str(src), self.bucket, key, ExtraArgs=extra or None)
  ```
  `boto3.client("s3").upload_file()` does not infer `ContentType` automatically; R2 stores objects with `application/octet-stream` unless `ExtraArgs["ContentType"]` is provided (or the edge Worker explicitly overrides `Content-Type` by extension). If the Worker passes through R2's `httpMetadata.contentType`, browsers may refuse to render `.webp`/`.svg`/`.jpg` assets or trigger downloads.
- **Recommended Fix**:
  Infer `content_type` via `mimetypes.guess_type(src.name)[0]` (falling back to manifest `content_type` for `laws/images/` where available) and include `"ContentType": content_type` in `ExtraArgs`.

### 5. Unmemoized exponential tree walk in `permit_check._one_text()`
- **Location**: `corpus/permit_check.py:1188-1201`
- **Category**: Performance / CPU DoS Bound
- **Evidence / Failure Scenario**:
  While `_ends()` memoizes by `(version.pk, facts.gist)`, `_one_text()` (called from `answer_lines()`) runs a separate unmemoized binary recursion over `check_permit()`:
  ```python
  def _texts(facts: Facts) -> Iterator[frozenset[tuple[str, ...]]]:
      check = check_permit(version, facts, loader)
      step = check.question
      if step is None:
          yield _texts_that_apply(version, check, facts, loader)
          return
      for answer in (True, False):
          yield from _texts(replace(facts, answers={**facts.answers, step.key: answer}))
  ```
  `answer_lines()` enforces a 3-second budget (`_LINES_SECONDS = 3.0`) only in the outer `for version in versions:` loop (line 1164), not inside `_one_text()`. A provision with many independent rules/questions whose branches all collapse to the same text must exhaust all `2^N` leaves without memoization before returning `True`, potentially exceeding the 3-second worker budget on a single version.
- **Recommended Fix**:
  Pass the `stop` deadline (or a `visited: set[Hashable]` keyed on `facts.gist`) into `_one_text()` so duplicate states are pruned and the time budget is checked inside the recursion.

### 6. N+1 database queries in `load_edition._load_provision_mappings` and `_load_provision_dispositions`
- **Location**: `corpus/management/commands/load_edition.py:1317-1328, 1621-1630`
- **Category**: Loader Performance / Operational Reliability
- **Evidence / Failure Scenario**:
  Both methods issue two `CodeEditionProvision.objects.filter(...).first()` (or `CodeEdition.objects.filter(...).first()`) queries **inside the loop** for every row in `provision_mappings` and `provision_discontinuations`. For an edition with thousands of cross-edition mappings, this executes thousands of serial round-trips inside `transaction.atomic()` (contributing to the docstring's "ten-minute load" over remote PostgreSQL).
- **Recommended Fix**:
  Collect the referenced `edition_id`s up front and prefetch `CodeEditionProvision` rows for those editions in a single query into a `dict[(edition_id, division, provision_id), CodeEditionProvision]`, reducing thousands of queries to 1–2.

### 7. Silent drop of unresolved `parent_id` / `appendix_of_id` in `load_edition._load_provisions`
- **Location**: `corpus/management/commands/load_edition.py:905-922`
- **Category**: Fail-Loudly / Data Integrity
- **Evidence / Failure Scenario**:
  If a provision in CCM JSON specifies a non-empty `parent_id` or `appendix_of_id` that does not exist in `prov_lookup`, `_load_provisions()` silently leaves `prov.parent = None` / `prov.appendix_of = None` with no error or warning, violating the repository's fail-loudly rule and silently detaching provisions from the hierarchy tree.
- **Recommended Fix**:
  Raise `CommandError` (or at minimum log a loud warning and fail unless explicitly allowed) when a non-empty `parent_id` or `appendix_of_id` fails to resolve.

### 8. `resolve_lineage` extreme cyclomatic complexity (C901=42) & mixed-target PK collision
- **Location**: `corpus/lineage/provision_lineage.py:219-546`
- **Category**: Maintainability / Latent Bug Risk
- **Evidence / Failure Scenario**:
  - `resolve_lineage()` is 327 lines long with **7 nested closures** (`_cross_plan`, `_applied_to_nobody`, `_ended_here`, `_plan_backward`, `_plan_forward`, `_link`, `_build_direction`), C901=42, and 3 `# type: ignore[union-attr]` suppressions for `introduced_by_version` narrowing.
  - Because `targets` accepts `Iterable[CodeEditionProvisionVersion | CodeEditionProvision]` and keys the return dict by `pk` (lines 530–545), passing both a version and a provision that happen to share an integer PK would silently overwrite `result[pk]`.
- **Recommended Fix**:
  Extract the 7 nested closures into a private `_LineageResolver` class (holding the prefetched lookup tables as attributes) or small module-level helpers, and either split into `resolve_version_lineage()` / `resolve_provision_lineage()` or reject mixed target types.

### 9. Silent partial regeneration in `scripts/extract_keywords.py`
- **Location**: `scripts/extract_keywords.py:49-62`
- **Category**: Fail-Loudly / Build Script Hygiene
- **Evidence / Failure Scenario**:
  `extract_keywords()` wraps each map file load in `except Exception as e: logger.error(...)` and proceeds to overwrite `data/keywords.py` with whatever files succeeded. A corrupted or unreadable edition JSON silently drops that edition's unique keywords from `VALID_KEYWORDS`.
- **Recommended Fix**:
  Let file/JSON errors fail the script loudly (non-zero exit) instead of overwriting `data/keywords.py` with partial output, and refuse to write if `map_files` is empty.

---

## P3 (Low)

### 10. Runtime `assert` statements (`S101`) — one unbacked by a DB constraint
- **Location**: `corpus/transition_rules.py:67, 117` and `corpus/lineage/compare.py:448`
- **Category**: Static Analysis (`S101`) / `python -O` Safety
- **Evidence / Failure Scenario**:
  - `corpus/transition_rules.py:67`: `if issued is None: assert applied is not None # load_edition checks it`. Unlike line 117 (which is backed by the `transition_rule_one_source` DB `CheckConstraint`), this invariant is only enforced in `load_edition._check_rule_keys()`. Under `python -O`, an out-of-band/admin-edited row with `permits=["building"]` and both dates null would crash with `AttributeError: 'NoneType' object has no attribute 'isoformat'`.
  - `corpus/transition_rules.py:117` and `corpus/lineage/compare.py:448`: Safe under `python -O` (backed by DB `CheckConstraint` and `.filter(introduced_by_version__isnull=False)` respectively), used solely for mypy narrowing.
- **Recommended Fix**:
  Replace `transition_rules.py:67` and `117` with explicit `if ... is None: raise ValueError(...)` guards, and replace `compare.py:448` with `if row.introduced_by_version is None: continue`.

### 11. Asset signing path normalization & key-separation defense-in-depth
- **Location**: `corpus/asset_signing.py:55-99, 102-120`
- **Category**: Security / Defense-in-Depth
- **Evidence / Failure Scenario**:
  - `asset_token()` and `needs_token()` only strip leading `/` (`asset_key.lstrip("/")`). They do not reject `..`, `//`, `\`, `?`, or `#` segments. While `asset_key` comes from CCM JSON rather than end users, a path with `//` or `..` would produce a token that disagrees with a normalizing HTTP proxy/Worker (causing 403s) or misclassify `needs_token()`.
  - `check_asset_signing_key()` verifies `ASSET_SIGNING_KEY` is non-empty in production, but does not warn if `ASSET_SIGNING_KEY == SECRET_KEY` (which would defeat key separation if misconfigured).
- **Recommended Fix**:
  Reject or normalize `..`/`//`/`\`/`?`/`#` in `asset_url()`/`asset_token()`, and add a deploy check warning/error if `not settings.DEBUG and key == settings.SECRET_KEY`.

### 12. Unvalidated `--date` argument in `notify_edition_requests.py`
- **Location**: `corpus/management/commands/notify_edition_requests.py:227-229`
- **Category**: Operational Safety / Email Links
- **Evidence / Failure Scenario**:
  `--date` is embedded into `/search/?q=...&d=...` without validating ISO format (`date.fromisoformat()`), so a typo (e.g. `--date 1999-13-01`) would email a broken search URL to every matching requester. Also note there is no per-email send throttle or `unsubscribed` model field (acceptable for small manual batches per docstring, but worth tracking if volume grows).
- **Recommended Fix**:
  Validate `options["date"].strip()` with `date.fromisoformat()` in `_search_url()` and raise `CommandError` on invalid input.

### 13. Test coverage gaps & high complexity in `sync_images.py`, `refresh_corpus_currency.py`, `verification.py`, `subject_walk.py`
- **Location**:
  - `corpus/management/commands/sync_images.py:204` (77% cov, 38 missed stmts; `handle` C901=25)
  - `corpus/management/commands/refresh_corpus_currency.py:1-25` (0% cov, 8 stmts — runs on every production boot via `scripts/entrypoint.sh:16`)
  - `corpus/verification/verification.py:121, 351` (`derive_status` C901=18, `rail_geometry` C901=18)
  - `corpus/lineage/subject_walk.py:63` (`walk_back_to_day` C901=18)
- **Category**: Test Coverage / Maintainability
- **Evidence / Failure Scenario**:
  Untested R2 backend/mismatch paths in `sync_images.py` allowed Finding #1 (metadata poisoning) to go undetected. `refresh_corpus_currency` is executed on every container boot (`entrypoint.sh:16`) with zero test coverage.
- **Recommended Fix**:
  Add unit tests covering `sync_images` R2 backend (mocked `boto3` client) including hash mismatch + rerun idempotency, and a smoke test for `refresh_corpus_currency`. Extract helpers from `sync_images.handle()` (manifest building, prefix resolution, sync loop) to drop C901 below 10.

### 14. Minor stale docstring in `load_edition.py` and overlapping-link edge case in `note_links.py`
- **Location**: `corpus/management/commands/load_edition.py:5, 382-389` and `corpus/note_links.py:29-33`
- **Category**: Documentation / Edge Case
- **Evidence / Failure Scenario**:
  - `load_edition.py` states that loading an edition deletes its `Consolidation` rows via `CASCADE`, but `_load_edition()` uses `CodeEdition.objects.update_or_create()` and never deletes `CodeEdition`, so `Consolidation` rows are only absent on a fresh DB (still good to call `load_consolidations`).
  - `note_links.py:linked_note_text()` slices `text[cursor:link["start"]]` without guarding overlapping `links[]` spans (`link["start"] < cursor` duplicates text).
- **Recommended Fix**:
  Update the docstring in `load_edition.py` to reflect actual behavior, and guard `if link["start"] < cursor: continue` in `note_links.py`.

---

## Checked & Clean

- **`corpus/printing/page_crops.py` & `print_options.py`**: No `pymupdf`/`fitz` or server-side PDF/image processing exists in the codebase. `page_crops.py` performs pure CSS-percentage clamping over `[0, 1]` bbox dicts, safely skipping zero/negative-area bboxes and avoiding division-by-zero (`widest = max(..., default=1.0)`). Zero resource-leak, path-traversal, or memory-DoS surface.
- **`corpus/asset_signing.py` (cryptography & expiry)**: Uses HMAC-SHA256 truncated to 128 bits (`32` hex chars), constant-time verification via `hmac.compare_digest`, and enforces `ASSET_SIGNING_KEY` in production via Django system check `core.E001` (verified active in Stage 0). Non-expiring tokens are an intentional, well-documented design choice compatible with `web.http_cache` 304s and printed exhibits.
- **`corpus/management/commands/load_edition.py` (atomicity & gates)**: Each edition loads inside a single `transaction.atomic()` block (cannot leave a half-loaded edition), rejects `snapshots/` paths, rejects deprecated `edition_mappings`/`transition_provision_id`, enforces `amendment_chain_complete=true` and `verified=true` by default, rejects versionless provisions and 3+ concurrent in-force overlaps, and strictly validates regulation/transition-rule schemas. `--all` loads oldest-first and clearly reports partial progress on failure.
- **`corpus/management/commands/load_consolidations.py`**: Atomic per-run replacement inside `transaction.atomic()`, skips unloaded editions cleanly with warning, idempotent.
- **`corpus/management/commands/notify_edition_requests.py` (dry-run & dedup)**: Safe dry-run default (`--send` required), explicit human selection (`--match` or `--ids` required), refuses to build links against `example.com`, deduplicates by lowercased email, stamps `notified_about` immediately after each successful send so retries don't double-send, and includes a clear unsubscribe line.
- **`corpus/management/commands/make_social_card.py`**: Dev-only Pillow script, fails loudly on missing vendored fonts or vertical overflow, no untrusted input.
- **`corpus/citations.py`, `corpus/permits.py`, `corpus/permalinks.py`, `corpus/sitemaps.py`**: Clean, well-bounded (`MAX_LENGTH = 2000` in `permits.py`, `DISTINCT ON` + `.only()` in `sitemaps.py` scoped to `free_tier_code_names()`, proper half-open interval handling in `citations.py`).
- **`scripts/build_elaws_consolidations.py`, `scripts/run_mypy.py`, `scripts/entrypoint.sh`, `scripts/migrate-as-owner.sh`**: Clean; `migrate-as-owner.sh` properly reads credentials from stdin rather than argv, and `run_mypy.py` uses list-form `subprocess.call` without `shell=True`.

---

## Natural Split Seams (<800 lines)

### 1. `corpus/management/commands/load_edition.py` (1,777 lines → 5 modules, all <450 lines)
Extract the pure ingestion helpers into a `corpus/loaders/` package, keeping `load_edition.py` as a thin CLI/transaction orchestrator:
- **`corpus/loaders/validation.py` (~260 lines)**: Date parsers (`_parse_date`, `_require_date`), `_text_change`, `_check_rule_keys`, `_check_regulation`, `_out_of_scope_reason`, `_asset_fields`, `_max_concurrent_in_force`, `_check_every_provision_has_a_version`, `_check_in_force_overlaps` (plus parent-cycle & cross-ref span validators).
- **`corpus/loaders/regulations.py` (~300 lines)**: `_load_edition`, `_load_regulations`, `_load_reg_clauses`, `_resolve_reg_clause_commencement`, `_load_assets`.
- **`corpus/loaders/provisions.py` (~380 lines)**: `_load_provisions`, `_load_versions`, `_load_version_reg_clause_links`, `_load_tables`, `_load_version_assets`, `_resolve_transition_provisions`, `_load_transition_rules`, `_update_version_counts`.
- **`corpus/loaders/relations.py` (~450 lines)**: `_load_provision_mappings`, `_load_provision_dispositions`, `_load_mapping_coverage`, `_container_html`, `_load_cross_references`.
- **`corpus/management/commands/load_edition.py` (~250 lines)**: `Command` argument parsing, `_all_edition_files`, `_load_file` (`transaction.atomic()` orchestration), `_restore_consolidations`, summary logging.

### 2. `corpus/permit_check.py` (1,511 lines → 4 modules, all <520 lines)
Split along the module's existing section banners into a `corpus/permit/` package (re-exporting public symbols from `corpus/permit_check.py` so existing callers need zero import changes):
- **`corpus/permit/rules.py` (~350 lines)**: Rule-to-step compilation and single-permit evaluation (`Step`, `Walk`, `EarlierText`, `RuleUse`, `Kept`, `Check`, `steps_for`, `_exceptions`, `_covers`, `walk`, `check_permit`, `_same_rules_together`, `permits_of`).
- **`corpus/permit/sources.py` (~260 lines)**: Batch DB prefetching and earlier-text lookup (`_Sources`, `RuleLoader`, `_load_sources`, `_earlier_text`, `_kept_texts`, `_why_missing`).
- **`corpus/permit/flowchart.py` (~520 lines)**: Interactive flowchart & outcome tree (`Exit`, `EndLine`, `Side`, `Box`, `Outcome`, `PermitWalk`, `_End`, `_Drawing`, `branch_for`, `walk_permit`, `open_folds`, `without_answers`, `_ends`, `_find_ends`, `_outcomes`, `_in_force`, `_end_lines`, `_because`).
- **`corpus/permit/lines.py` (~220 lines)**: Article-level summary lines & time-bounded batch answering (`PermitLine`, `LineAnswer`, `annotate_permit_lines`, `answer_lines`, `_one_text`, `_open_limits`, `_limits`, `_keeps_another`, `_shared_difference`).
