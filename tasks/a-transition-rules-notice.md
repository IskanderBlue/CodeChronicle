# Transition rules: notice-on-version display and `transition_rules[]` ingestion

Status: the first notice is built and not committed. The next design, "check
your permit", is possible: CCM answered on 2026-12-25 (see "The CCM answer").
CCM has not written the edition files again with the new fields yet. CCM card:
`CodeChronicleMapping/tasks/a-transition-rule-conditions.md`.
Upstream CCM card: `CodeChronicleMapping/tasks/a-transition-rules.md`.
Upstream wire spec: `CodeChronicleMapping/docs/cc-provenance-contract.md` ("Top-level: `transition_rules[]` and `versions[].transition_rule_ids[]`").

## Design: check your permit (owner, 2026-12-24)

This design replaces the notice on the website. **Do not build it before CCM
answers.** The release waits for a visit to the Archives of Ontario.

### Why

The product must tell the reader which text applies to the project. A quotation
of the regulation leaves that work to the reader. Also, the notice on the search
page is below the results, so most readers do not see it.

### The flow

1. **The search keeps one as-of date.** There is no permit field in the search
   bar.
2. **The line.** An article with a relevant transition rule says so: "This text
   changed on 2017-01-01. An earlier permit may use the earlier text. Check your
   permit."
3. **The question.** A click opens a panel: "Which date do you have? Applied
   for / Issued / Neither". The first two open a date picker.
4. **The answer.** There are three results:
   - The earlier text applies. Show that text, the reason and the other
     conditions (for example, construction starts within 6 months).
   - The present text applies. Say that the permit is from after the change.
   - The date does not settle it. Show the present text and the flowchart, open
     at the step that is not known.
5. **"Neither"** shows the present text with the regulation and the flowchart.

### The flowchart

The code makes the flowchart from the fields of the rule. The example is OBC
2006 C 4.1.1.1.:

```
Was the permit issued before 2006-12-31?
  Yes -> Did construction start within 6 months after the issue?
           Yes -> OBC 1997 text
           No  -> OBC 2006 text
  No  -> Were the drawings substantially complete before 2006-12-31,
         and was the application made before 2007-03-31?
           Yes -> the same 6-month question
           No  -> OBC 2006 text
```

### Rules for the build

- One function gives the steps. The same steps answer the date question and
  draw the flowchart, so the two cannot disagree.
- When more than one rule holds, the rule with the oldest `cutoff_date` decides.
  The text that a later rule keeps already contains the older rule.
- An issue date does not prove the application date. A permit issued after a
  change can have an earlier application.
- The answer states the date that it used.
- Glass in guards (`exceptions[]`) is one more step, not a special sentence.
- A change that no rule covers gives "no rule covers this change". The product
  does not guess.
- A rule with no permit condition (OBC 1997 12.1.2.1. to 12.1.2.3.) shows the
  quotation and asks nothing.
- An earlier text in a locked edition shows its identity and the link to Pro.
- The panel loads on a click, like the citation panel. A read page is in a
  shared cache, so the page itself does not change with the permit.
- The exhibit has no clicks. It prints the flowchart.

### Proposed, not decided

- The line shows only when the earlier text is different. If not, almost every
  article of OBC 2012 has the line.
- The product asks for the date one time and uses it for every article of the
  search. The reader can change it.
- The line sits below the in-force dates of the article.

### What it needs

- From CCM: the fields that say if a rule tests the application or the issue.
  See the next section.

### The CCM answer (2026-12-25)

The CCM session says that the owner approved these fields. They replace the
proposed `routes[]`. The contract is
`CodeChronicleMapping/docs/cc-provenance-contract.md`, "The conditions". The
expected values are in `CodeChronicleMapping/tests/test_transition_conditions.py`.

- **Removed:** `application_deadline`, `period_kind`, `period_end`.
- **New:** `permits`, `permit_issued_before`, `application_before`,
  `application_drawings_complete_before`, `application_under_earlier_text`,
  `construction_start_by`. `construction_start_months` stays.
- An absent field means that the rule does not have the condition. There are no
  nulls.
- The earlier text applies when (the permit was issued in time, or the
  application meets each `application_*` field) and construction started in
  time.
- Each `*_before` date is the first day that is too late.
  `construction_start_by` is the last day in time.

What this changes for the build:

- **The loader reads the removed fields as required keys.** It stops on the
  first new file. Change the loader, the model, the notice and the API before
  the next load. CCM asks that the loader reject a key that it does not know.
- There are 29 rules. The new rule is OBC 2006 `C|1.3.1.3.(10)`.
- OBC 1997 12.1.2.1. does not stop on 1998-10-05. That day is the last day to
  start construction. 15 more versions have the rule.
- "The rule with the oldest `cutoff_date` decides" must run again in the earlier
  edition when `prior_kind` is `previous_edition`.
- Construction start is a step in the flowchart. With an issue date, the product
  calculates the last day. With only an application date, the product asks.
- Some provisions give a permit date in their own text (for example OBC 2006 B
  12.3.2.4.). When no rule covers a change, also tell the reader to look for
  permit dates in the text.

## State of 2026-12-24

**Done, not committed:** Work items 1 to 5. All tests, ruff and mypy pass.

- `corpus/transition_rules.py` decides which rules apply and writes each
  sentence. `notices_for` uses one query for the rules, and one more for the
  version chains when the caller has none.
- `templates/partials/_transition_rules.html` is the notice. The search page
  and the search cards include it. The permalink, the exhibit and the overlay
  include it through `_viewer_section_content.html`.
- `/api/search` gives each rule one time, and `transition_rule_ids` on each
  result. It does not give the quotation. `/api/provision` gives the quotation.
- The table `transition_rules` is in the exclusion list of `backup_userdata`.

**The trial load** (2026-12-25): the five files written on 2026-12-24, with the
old fields, load into a separate database, `cc_trial`. The development data did
not change.

- 28 rules load. Each rule is on at least one version, and 18,837 of 19,495
  versions have a rule. Each of these versions gets its notice.
- 329 pages and searches in all five editions answer 200. Each local image file
  exists.
- OBC 1986, 1990 and 1997 have `verified: false`, so the load needs
  `--allow-unverified`.
- OBC 1990 has 7 notes that start with `UNCONFIRMED:`. They load, and the pages
  show them. See `b-reject-unconfirmed-editors-notes.md`.
- **Do the trial again** when CCM writes the files with the new fields.

What is new in these files:

- OBC 1990 gets 5 rules, and OBC 1986 gets a fourth rule (2.7.1.1.). These
  rules have an empty `title`. The notice then shows the citation only.
- `application_deadline` is exclusive. The value for `183/88 s. 95` changes to
  1988-08-21, and its `construction_start_months` changes from 3 to 6.
- `other_law` also covers Regulation 901 (plumbing), not only the
  Environmental Protection Act.

**Limits:**

- CCM does not say if a rule names an issued permit or a permit application.
  The summary covers both, and the quotation gives the exact condition.
- The results CSV does not contain the rules.

**Corrections to the text below:**

- OBC 1986 has 3 rules from amending regulations. They have
  `article_ref: null`, a `reg_clause_ref`, and the scope
  `amending_regulation`.
- Most versions have a rule: 18,837 of 19,495 in the trial load.

**Decisions (owner, 2026-12-24):**

- The place of a rule follows its relevance. A rule that applies to every
  provision on the page, or to every search result, shows one time. Any other
  rule shows on the provisions that it applies to. The scope of the rule does
  not decide this (`place_rules`).
- A rule that names a part of a provision ("Sentence 8.6.2.2.(5)") stays on that
  provision. A heading with no text and no rule does not count (built, not a
  decision of the owner).
- A search shows only the rules that apply on the search date. It has no list
  for other permit dates.
- The newest rule is first.
- The line always shows when the rule applies. The time between the query
  date and the change does not hide the line.

- A search shows the relevant rules, in the website and in `/api/search`.
- The notice sits below the main text, not above it. On the search page the
  line sits below the results. A narrower rule sits below the text of its
  provision.

**Notes on the CCM change.** The design above replaces the notice, so do not
improve the notice more:

- A version names each applicable rule, newest first. One OBC 2012 version can
  have 7 rules. The loader does not change.
- With two or more narrow rules, the closed line does not say which Sentences
  the rules name.
- OBC 2006 B 3.1.20.1. and B 3.3.4.7. get an exception for glass in guards
  (O. Reg. 159/12). Each rule now has the key `exceptions[]`; the CCM contract
  gives its shape. The loader ignores the key now, so the notice does not show
  the limit. The loader, the notice and the API must read it.

**Proposed, not decided:**

- The removal of `_group_transitions()` waits. A reader does not see it.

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
       `period_kind == "fixed"` and `version.effective_date <= query_date <=
       period_end` (the last day is in the period).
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
