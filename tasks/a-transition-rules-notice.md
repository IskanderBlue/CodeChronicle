# Transition rules: notice-on-version display and `transition_rules[]` ingestion

Status: "check your permit" is built and not committed (2026-12-25). The first
notice is committed (`5ddde18`), and this build replaces it. Open work: see
"State of 2026-12-25".
Upstream CCM card: `CodeChronicleMapping/tasks/a-transition-rules.md`.
Upstream wire spec: `CodeChronicleMapping/docs/cc-provenance-contract.md` ("Top-level: `transition_rules[]` and `versions[].transition_rule_ids[]`").

## Design: check your permit (owner, 2026-12-24)

This design replaces the notice on the website. The release waits for a visit
to the Archives of Ontario.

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
- The check says only what a transition rule does. When no rule applies to the
  permit, the product shows nothing about the permit. A change with no rule asks
  nothing: the new version applies from its start.
- In the flowchart, the end without a rule says "No transition rule applies" (owner,
  2026-12-27). It names no version and no date. The date of the search gives the text.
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

### What the build does differently

- The panel takes the day of the application, the day of the issue, or both.
  The first design took one date. With an issue date only, the first question
  was about an application years before the issue.
- An issue date gives an answer at once. The panel says when the day of the
  application can change that answer, and lets the reader add it.
- The start of construction is a condition of the answer, with a link "It did
  not". It is not a question before the answer.
- The panel asks which permit the reader has when the rules of the provision
  test more than one kind.
- The browser keeps the permit (`sessionStorage`). The next provision that the
  reader opens gives its answer at once. A Django session would take an
  anonymous reader out of the nginx page cache.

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

What this changed for the build (all done):

- The loader reads the new fields, and stops on a key that it does not know.
- There are 29 rules. The new rule is OBC 2006 `C|1.3.1.3.(10)`.
- OBC 1997 12.1.2.1. does not stop on 1998-10-05. That day is the last day to
  start construction. 15 more versions have the rule.
- "The rule with the oldest `cutoff_date` decides" must run again in the earlier
  edition when `prior_kind` is `previous_edition`.
- Construction start is a step in the flowchart. With an issue date, the product
  calculates the last day. With only an application date, the product asks.
- Some provisions give a permit date in their own text (for example OBC 2006 B
  12.3.2.4.). The product does not find them. CodeChronicleMapping has to give
  them as data.

## State of 2026-12-25

**Built, not committed:**

- `corpus/permit_check.py`: the steps of a rule, the answer for a permit, the
  line and the flowchart. `corpus/transition_rules.py` keeps the words of a rule
  for the API.
- `web/views/permit_check.py` (`/permit-check/`), with
  `templates/partials/_permit_line.html`, `_permit_check.html` and
  `_permit_chart.html` (deleted 2026-12-26). The old notice templates are deleted.
- Migration `0072_transition_rule_conditions`, and the loader check for unknown
  keys.
- `/api/search` and `/api/provision` give the new conditions. The three old
  fields are gone.
- The exhibit prints the flowcharts after the text.

**The three points that were "proposed, not decided"** are built as proposed.
The owner has not confirmed them.

- The line shows when the words are different, when one of the texts has a
  table, or when the provision was not in the earlier text. 12,805 of 19,495
  versions have the line. Almost every article of OBC 1986 v0 has it, because we
  do not have the text of O. Reg. 583/83.

**Trial load** (local database `cc_trial`, files of CCM commit `0a7c8073`): the
five editions load with 29 rules. 250 random panels and five searches show no
error. The editions 1986, 1990 and 1997 need `--allow-unverified`. OBC 1990 has
7 notes that start with `UNCONFIRMED:`, and the pages show them. See
`b-reject-unconfirmed-editors-notes.md`.

**To test by hand:** [rob/transition-ui-searches.md](rob/transition-ui-searches.md).

**Waits for the owner:** the three proposed points; the line on OBC 1986; the
commit of this build and of "Git Safety" in `CLAUDE.md`.

**The new design is built (2026-12-25), and not committed.** All four steps of
the build order below are done. The full test suite passes.

- `corpus/permits.py`: the facts of a permit, with no database. One string holds
  the facts, in the browser, in the row and in each link.
- `corpus/permit_check.py`: `walk_permit` (the boxes and the result) and
  `answer_lines` (the sentence for each line, 3 seconds at most for a page).
- `web/views/permits.py`: the bar and the saved permits.
  `web/views/permit_check.py`: the panel and the lines. `static/js/permit.js`: the
  browser part.
- `SavedPermit`, migration `0073`. `accounts.access.FREE_SAVED_PERMITS` is 1.

Choices in the build that the owner did not confirm:

- A permit that is not saved stays in `localStorage`, thus also after the reader
  closes the browser. The permit must stay there during a signup.
- When an old limit can change the answer, the line says so: "unless the
  application was before 2010-04-01".
- A new answer removes each earlier fact that cannot also be true.

**The new design (owner, 2026-12-25).** It replaces the panel with date fields.
The reader clicks through the flowchart, one box at a time, and the answers
belong to a permit that the reader can save.

The flowchart:

- Each box has "Yes", "No" and "I don't know". The newest limit comes first, and
  the start of construction comes last. A box that cannot change the words does
  not show.
- After a box about the issue or the application, the reader can enter the exact
  date. The field allows only the days that agree with the answers. It opens at
  the deciding day. The product stores the date only after "Save".
- A box with "I don't know" is not asked again. It stays in the flowchart and in
  the bar, and a click there sets the answer.
- The questions go back in time until the first "No", because that settles each
  older limit. No limit is too old for a box (owner, 2026-12-26). An earlier form
  put aside each limit that was more than two years old, and it could give a wrong
  text.

Changes after the first test (owner, 2026-12-25), built:

- "Save" is in the panel and in the bar. The first answer in a flowchart starts
  the unsaved permit, and "New" only stops the use of the present permit.
- "Save" opens the name with its text selected. Enter, or a second click in the
  same place, completes the save.
- Each fact, the name and the list of permits open a modal, so the bar keeps its
  shape. "Cancel", a click outside and Escape change nothing.
- Each answer can change in the bar: "Yes", "No" or "I don't know". An exact date
  can go with "I don't know the date".
- The date button in the flowchart is "Use this date", because "Save" there
  saves the permit.
- An action looks like a button, not like a link. A control inside a sentence stays
  a link.
- **The line is one sentence:** "An [earlier text] [applies] to [your permit]."
  The first link opens the earlier text. The second opens the rule. The third
  opens the panel. A popover names the text, and names the rule with the reason.
  With more than one text or rule, the popover has all the links. Before the
  facts settle it, the words are "may apply".
- A line cannot ask. When only the time of the application is open, it says
  ", unless the application was before 2010-04-01", with the newest limit that
  matters. Without these words the sentence can be false.
- **There is one flowchart.** The boxes that the reader clicks are the flowchart.
  The accent is the way of the permit. Grey with dashes is each fact that is not
  known, and each way that is still possible.
- Each exit that the permit does not take is on the right. It names the text that
  applies there, or it is a fold: "Up to 4 more questions". A click opens those
  boxes in place (`/permit-check/branch/`), down to one text at each end. It does
  not change the permit.
- **The permit flowchart is a page** (`/permit-flowchart/`). The panel has a link to
  it. It needs a free account. The reader answers, opens folds and uses the permit
  bar there as in the panel: both use `_permit_walk.html` and `_permit_box.html`.
  Below the flowchart it has two toggles (the answers of the permit, the words of
  the rules) and the print button. Only the button counts as an export
  (`flowchart_pdf`).
- The address of that page holds the facts, the open folds and the toggles. A click
  loads only the inside of the page (`_permit_flow.html`), and the server gives the
  new address (`HX-Replace-Url`).
- On paper the controls are words (`.print-only`, `.print-hide`). Without the
  answers there is no result, no control for an answer, and each way names its text.
- A complete drawing of all the boxes at once has about 30 boxes for OBC 1997 and
  later, and 51 at most in the sample. It must ask for the start of construction
  first, and then for the oldest limit. This is possible for the exhibit. It is
  not built.
- The exhibit still prints one flowchart for each rule, because it can hold many
  provisions.
- **The bar is one row.** It has short words, and the modal has the full sentence.
  The facts that do not fit are behind "+2 more". On a phone the facts have their
  own row.

The permit bar, below the search box and on the provision pages:

- It shows each fact, also "before 2012-07-01" without an exact date, and the
  facts that are not known.
- It has a list to select a permit, "No permit", "New", "Rename" and "Delete".
  "Delete" is only in the bar. "Clear" in any other place only stops the use of
  the permit.
- The default name comes from the answers, for example
  `permit-issued-2012-06-20-const-within-6m`. It changes with the answers until
  the reader writes a name.
- The permit never changes the as-of date.

Saved permits:

- A new permit is "Unsaved permit" until the reader clicks "Save". After that,
  each answer is stored.
- An account has one selected permit, for all tabs and devices.
- A reader with no account has one unsaved permit, in the browser. "Save" asks
  for a login, and the permit moves to the account.
- **A free account can save one permit. "New" then leads to the pricing page.**
  Pro has no limit (owner, 2026-12-26).

Build order. The owner tests after each step:

1. Finish the flowchart that the reader clicks through, and repair the site.
2. Add the date fields and the bar, with the permit in the browser.
3. Add the saved permits: a table, names, select and delete.
4. Let the lines on the results answer by themselves. They load after the page,
   in one request.

Before the release: a permit name can hold an address or the name of a client.
Check the privacy policy, and `PRIVACY_VERSION`.

`tasks/rob/transition-ui-searches.md` has the tests by hand for the new design.
The owner answered its questions on 2026-12-26:

- The check always names the version that applies, also when its words are the
  same. A note says what changed: nothing, only the title, only trivial changes, or
  the editor's note of a republication. This replaces the older rule that a
  line shows only for different words.
- The line stays above the text. A heading with no text has no line.
- OBC 1986 keeps the line on each relevant provision.
- The print page of a provision names the rules in one sentence. The flowchart
  prints from its own page.

**The note about what changed (built 2026-12-26):** CCM says what changed, in the fields
`changed` and `changed_unknown` of a version and of a mapping row. CodeChronicle does not
compare the texts itself. The request to CCM is
`../CodeChronicleMapping/tasks/a-what-changed-in-each-version.md`.

- The permit check joins the lists of all the steps between the two texts
  (`corpus/lineage/text_change.py`). A step with no data gives no note.
- No file has the fields yet. Until CCM sends them and the editions load again, there is
  no note.
- The warning "may point to a different subject" is off for a step where CCM says that
  the words are the same.
- `trivial` is, for example, spacing, hyphens, italics, markers and table headers.
- The steps use only versions that were in force. See `a-moves-inside-an-edition.md`.

**Development database:** `code_chronicle` is at migration `0073` and has the
five editions with 29 rules (2026-12-25). Use it for the tests by hand.

**Limits:**

- The results CSV does not contain the rules.
- The product does not find a permit date in the text of a provision.

**Corrections to the text below:**

- OBC 1986 has 3 rules from amending regulations. They have
  `article_ref: null`, a `reg_clause_ref`, and the scope
  `amending_regulation`.
- Most versions have a rule: 18,837 of 19,495 in the trial load.

**Decisions (owner, 2026-12-24) for the first notice, which the line and the panel replace:**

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
