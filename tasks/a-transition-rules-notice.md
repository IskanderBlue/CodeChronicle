# Transition rules: notice-on-version display and `transition_rules[]` ingestion

Status: ready for implementation once rebuilt CCM edition JSONs are uploaded (created 2026-12-01).
Upstream CCM card: `CodeChronicleMapping/tasks/a-transition-rules.md`.
Upstream wire spec: `CodeChronicleMapping/docs/cc-provenance-contract.md` ("Top-level: `transition_rules[]` and `versions[].transition_rule_ids[]`").

## Why

Previously, all three shipped OBC edition JSONs (`OBC_1997.json`,
`OBC_2006.json`, `OBC_2012.json`) carried `0` non-null
`transition_provision_ref` values, and CodeChronicle's old transition UI
(`_group_transitions` + `_transition_view.html`) assumed CCM would extend the
older version's `ineffective_date` to create an artificial overlapping date
window.

Extending `ineffective_date` does not match Ontario Building Code law:
- Almost all OBC transition rules have **no fixed calendar end date** — a
  permit application submitted before `cutoff_date` can remain in review for
  months/years (OBC Div C `1.3.1.3.(6)` suspends the 10–30 day review clock for
  incomplete applications or applicable-law holds), construction then has 6
  months after permit issuance to commence, `2006 C|4.1.4.1.` has no 6-month
  limit at all, and `1997 12.1.2.2.` / `12.1.2.3.` last *"until the order has
  been complied with"* / *"until the appeal is determined"*.
- Consecutive OBC transition dates are only 6 months apart (`2006-12-31 →
  2007-07-01`, `2012-01-01 → 2012-07-01`, `2017-01-01 → 2017-07-01 →
  2018-01-01`), so any artificial overlap longer than 6 months creates 3
  concurrent versions and trips `load_edition._check_in_force_overlaps`.

## Settled design (owner, 2026-12-01)

1. **Keep `effective_date` / `ineffective_date` strictly non-overlapping.**
   Every version's window remains the exact default-in-force period.
2. **Attach transition metadata to the new version commencing on `cutoff_date`.**
   CCM now emits at the write boundary (`edition_writer.py` →
   `assembler/transitions.py`):
   - Top-level `transition_rules[]` (one structured record per live transition
     article in the edition: 7 in OBC 1997, 5 in OBC 2006, 7 in OBC 2012).
   - `versions[].transition_provision_ref` (`{provision_id, division, version}`
     or `null`) — unchanged wire shape, pinning the primary transition article
     version. **Existing `load_edition.py` already ingests this with zero
     errors on upload today.**
   - `versions[].transition_rule_ids[]` (omitted when unlinked) — list of
     `rule_id`s joining to top-level `transition_rules[]` (allows OBC 1997
     Part 8 sewage provisions to carry all three co-governing EPA articles:
     `["12.1.2.1.", "12.1.2.2.", "12.1.2.3."]`).
3. **One uniform notice pattern across same-edition, cross-edition, and
   other-law transitions.** Every search card and permalink page *already*
   carries `amendment_chain` (same-edition prior versions + `/compare/`),
   `lineage_predecessors` (previous-edition mapped predecessor(s) + `/compare/`
   + tier gate), and `compare_pair`. The transition notice explains the
   grandfathering rule and lets the reader jump directly into those existing
   previous-version / compare surfaces.

## Payload shape from CCM

Each element of top-level `transition_rules[]`:

```json
{
  "rule_id": "C|4.1.3.1.",
  "article_ref": {"provision_id": "4.1.3.1.", "division": "C", "version": 1},
  "subsection": "4.1.3",
  "title": "Transition Rule",
  "cutoff_date": "2017-01-01",
  "as_read_on": "2016-12-31",
  "application_deadline": null,
  "period_kind": "indefinite",
  "period_end": null,
  "construction_start_months": 6,
  "scope": "provisions",
  "prior_kind": "same_edition",
  "prior_law": "",
  "targets": [
    {
      "provision_id": "1.3.1.2.",
      "division": "B",
      "match": "exact",
      "qualifier": "Item 337 of Table 1.3.1.2."
    },
    {
      "provision_id": "8.6.2.2.",
      "division": "B",
      "match": "exact",
      "qualifier": "Sentence 8.6.2.2.(5)"
    }
  ],
  "exclusions": [],
  "provision_quote": "(1) Subject to Sentence (2), Item 337 of Table 1.3.1.2. ..."
}
```

Key fields CodeChronicle uses:
- `period_kind`: `"fixed"` (has a hard calendar `period_end`, e.g. OBC 1997
  `12.1.2.1.` ending `"1998-10-05"`) vs `"indefinite"` (`period_end: null`,
  permit-issuance-dependent or until order complied / appeal determined).
- `cutoff_date` and `as_read_on`: e.g. *"for construction with a permit
  applied for before `cutoff_date`, the text as it read on `as_read_on` may
  continue to apply"*.
- `application_deadline`: optional ISO date for pre-2010 substantially
  completed drawings clauses (e.g. `1998-07-06`, `2001-11-05`, `2007-03-31`).
- `construction_start_months`: `6` when the rule requires commencement within
  6 months of permit issuance, `null` when absent (e.g. `2006 C|4.1.4.1.`,
  `1997 12.1.2.1.`–`12.1.2.3.`).
- `prior_kind` / `prior_law`:
  - `"same_edition"` (`prior_law: ""`) → link to previous version in
    `amendment_chain` and `/compare/`.
  - `"previous_edition"` (`prior_law`: `"O. Reg. 350/06"`, `"O. Reg. 403/97"`,
    `"Regulation 61 of R.R.O. 1990"`) → link to `lineage_predecessors` and
    `/compare/` (already handles `no_data_yet` when OBC 1990 is not loaded and
    free-tier locks).
  - `"other_law"` (`prior_law`: `"Environmental Protection Act, ss. 74 to 79,
    81, 82.1, 83 and 176(6)"` / `"Environmental Protection Act, Part VIII (s.
    139)"`) → cite the external statute as of `as_read_on`; no prior OBC
    version link.
- `targets[].qualifier`: when non-empty on a `"provisions"` rule, display what
  part of the article is grandfathered (e.g. *"Table 2.6.3.2. (CAN/CSA B66-M90
  row)"*, *"Item 337 of Table 1.3.1.2."*, *"Sentence 8.6.2.2.(5)"*).

## Work in CodeChronicle

1. **Contract update (`tasks/complete/provenance/ccm-output-contract.md`):**
   - Document top-level `transition_rules[]` and per-version
     `transition_rule_ids[]`.
   - Remove the obsolete sentence under `versions[].effective_date /
     ineffective_date` stating *"During a transition period, the old version's
     `ineffective_date` is extended to the overlap end."*
2. **Model & loader (`core/models.py`, `corpus/management/commands/load_edition.py`):**
   - Persist `transition_rules` on `CodeEdition` (JSONField or `TransitionRule`
     model keyed by `(edition, rule_id)`) and `transition_rule_ids` on
     `CodeEditionProvisionVersion` (JSONField, default `list`), keeping the
     existing `transition_provision` FK resolved from `transition_provision_ref`.
   - Assert every `rule_id` in `versions[].transition_rule_ids[]` resolves to an
     entry in `transition_rules[]` (fail loud at load time).
3. **Provenance surface (search cards + provision permalinks):**
   - Resolve the governing transition rule(s) for `version` in both
     `search/formatters/formatters.py` (which already attaches
     `transition_provision_version`) and `web/views/regulation.py`
     (`provenance_result()`).
   - Visibility rule:
     - On search results with a `query_date`: show a rule when `period_kind ==
       "indefinite"` and `query_date >= version.effective_date`, or when
       `period_kind == "fixed"` and `version.effective_date <= query_date <
       period_end`.
     - On a version permalink (no `query_date`): always show any transition
       rule(s) attached to that version.
   - Render a concise, collapsible **"Transition rule"** notice in
     `templates/partials/_provenance_band.html` or `_provenance_rail.html`:
     - Plain-language summary: *"Permits applied for before `<cutoff_date>`
       (or drawings completed before `<cutoff_date>` with application before
       `<application_deadline>`) may remain governed by `<prior text>` as it
       read on `<as_read_on>`"* (plus qualifier if scoped to a row/sentence,
       and `period_end` if fixed / *"subject to construction commencing within
       N months of permit issuance"* if applicable).
     - Direct link to the prior text (previous version in `amendment_chain` for
       `same_edition`, `lineage_predecessors` for `previous_edition`, or
       external citation for `other_law`) + `/compare/` where in-corpus.
     - Expandable verbatim quote (`provision_quote`) and permalink to the
       transition article (`article_ref`).
4. **Direct API (`web/api/schemas.py`):**
   - Expose structured transition rule summary (or `transition_rule_ids` /
     `transition_provision_ref`) on `/api/provision` and `/api/search` if
     appropriate.
5. **Tests & cleanup:**
   - Add loader tests for `transition_rules[]` + `transition_rule_ids[]`
     (including multi-rule OBC 1997 Part 8 and dangling-rule-id rejection).
   - Add formatter/view tests covering `same_edition`, `previous_edition`
     (both mapped `2006→2012` and unmapped `1990→1997`), `other_law` (EPA
     fixed + indefinite), and `fixed` period expiry after `period_end`.
   - Revisit whether `_group_transitions()` overlap pairing in
     `search/engine/orchestration.py` is still needed once no edition emits
     overlapping versions (preserve `_merge_provision_mapping_transitions` if
     used for intra-edition renumbers).
