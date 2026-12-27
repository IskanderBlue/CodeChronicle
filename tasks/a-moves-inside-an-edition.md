# Follow a rule that moved inside an edition

Status (2026-12-27): **parts 1 and 2 are built, and the moves of OBC 1997, 2006 and 2012
are loaded in the development database.** They are not in production. The
CCM session `task-cleanup` wrote the card from a read of the code.
Upstream CCM cards: `CodeChronicleMapping/tasks/a-transition-rule-conditions.md` (the
data) and `CodeChronicleMapping/tasks/a-llm-page-read.md` (how the moves are found).

**Next step:** the release. Load the three editions in production with the code. Without
the moves, the link to the earlier text can open a rule about another subject.

**The check of the load (2026-12-27):**

- 175 moves loaded: 35 in OBC 1997, 24 in OBC 2006 and 116 in OBC 2012.
- The table below and the table in "Tests" are correct on the real data.
- Each move has a version in force on the day before it. The second rule of
  `version_before_move` is deleted, because no file needs it.
- In 27 moves, all in OBC 2012 on 2015-01-01, two regulations act on the same day. Each link opens
  the correct subject.
- The OBC 1986 and 1990 files do not have the fields `changed` and `changed_unknown` yet.

## Moves on the first day of an edition (2026-12-26, built)

**The rule (owner):** a mapping between editions leads to the text in force at the end of the first day of the new
edition. A v0 that was replaced on that day never applied to anyone, so it is not the target.

**The case:** OBC 1997 as filed had two Articles 9.23.9.5., "Ceiling in Table A2" and "Header Joists". O. Reg. 22/98,
cl. 25(2) moved "Header Joists" to 9.23.9.6., and 9.23.9.6. to 9.23.9.9. each one number up, on the first day.

**What CCM sends:** the rows between the editions already contain the moves of the first day (1990 9.23.9.5. to 1997
9.23.9.6., 9.23.9.6. to 9.23.9.7., and so on). CCM does not send those moves as rows inside the edition, because then
each move counts two times. The as-filed versions stay in `versions[]`. A later move inside an edition does not change.

**The rule is wider (owner, 2026-12-26): only versions that were in force count**, also in the middle and at the end
of an edition. The history links and the permit check use `in_force` in `corpus/lineage/subject_walk.py`.

- Middle: OBC 2012 C 3.1.1.1. v2 was cancelled, so the walk goes from v3 to v1. CCM compares v3 with v1 too.
- End: OBC 2006 C 1.10.2.3. v1 was due on 2016-01-01, after the edition ended. The link from OBC 2012 opens v0.

**"Compare" does not follow this rule (owner, 2026-12-26).** It can compare any two texts, also one that was never in
force.

**What changed here:**

1. `_link` in `corpus/lineage/provision_lineage.py`: a forward link between editions opens the first version that
   was in force, not `vmin`. When no version was in force, use `vmin`.
2. `walk_back_to_day` in `corpus/lineage/subject_walk.py`: at the first version in force, go to the mappings between
   the editions. Do not go to the version before it.
3. `resolve_lineage`: the rows between editions belong to the first version in force and the versions after it. The
   page of an earlier version that was never in force shows no link to another edition.
4. The two fields `changed` and `changed_unknown` of such a row compare with the first version in force.

| The version that is open | Direction | Correct result |
|---|---|---|
| 1990 9.23.9.5. (Header Joists) | forward | 1997 9.23.9.6. v1 (Header Joists) |
| 1990 9.23.9.6. (Trimmer Joists) | forward | 1997 9.23.9.7. v1 (Trimmer Joists) |
| 1997 9.23.9.6. v1 (Header Joists) | back, and a day before 1998-04-06 | 1990 9.23.9.5. |
| 1997 9.23.9.7. v1 (Trimmer Joists) | back, and a day before 1998-04-06 | 1990 9.23.9.6. |
| 1997 9.23.9.5. v0 (Ceiling in Table A2) | back, and a day before 1998-04-06 | no earlier text |
| 1997 9.23.9.6. v0 (Trimmer Joists, never in force) | both | no link to another edition |

## The problem

An amendment can give an Article number to another subject. O. Reg. 205/08 did this in
OBC 2006 Division B on 2010-04-01:

| Article | Before | After |
|---|---|---|
| 3.2.6.4. | Sprinklered Buildings | Emergency Operation of Elevators |
| 3.2.6.8. | Emergency Operation of Elevators | Voice communication system |

The earlier text of the new 3.2.6.4. is the old **3.2.6.8.**, not the old 3.2.6.4.

Today the data has only five moves inside an edition, all in OBC 1997 9.23.9. CCM will
add the moves of all the amending regulations. There will be splits, merges and rules
that ended, not only new numbers.

## What CCM sends

The format is **final** (2026-12-25). It is in
`CodeChronicleMapping/docs/cc-provenance-contract.md`, "`mapping_type`" and "Moves inside
an edition". No edition file has it yet: CCM did not run a build, and an edition gets its
moves only when all its amending regulations are read. CCM reads OBC 2012 first, then
OBC 2006 and OBC 1997.

- **A move:** a `provision_mappings` row with the same edition on both sides,
  `introduced_by`, and `what_moved` (new; free text, on each `split` and `merged` row).
- **`replaced`:** the number was in use for another subject, and the new subject has no
  earlier text. **Do not follow this row.** The verbs of today ("replaced by",
  "replaces") are wrong for this meaning.
- **An end:** a `provision_discontinuations` entry with the same edition on both sides
  and `introduced_by` (new here), the version that starts when the old text ends.
- **Complete or not:** `mapping_coverage` has an entry with the same edition on both
  sides. Without it, a missing row means "no data".
- **How to find the earlier text of a version** is in the contract, in three steps.
- **The types are exclusive now, also between editions.** 328 verdicts changed, almost
  all to `merged`: a provision that keeps its number is `merged` when another one joined
  it. `_plan_direction` and the verbs must show this in clear words.

## Part 1. The history links

File: `corpus/lineage/provision_lineage.py`, `resolve_lineage`.

- **The link to the old text opens the wrong version.** In `_link`, a backward link takes
  `vmax`, the last version of the old provision. For a move inside an edition, take the
  version in force on the day before the `introduced_by` version starts.
- **The links do not look at the version that the reader has open.** The function works
  from provisions, so the new 3.2.6.4. also shows the links of the old subject. Give the
  function the version. Show the move that brought the subject to this version, and the
  move that ended its stay at this number.
- **A move inside an edition hides the other states.** `_plan_direction` returns
  `LINKED` when there is any row. Then the page does not say that the rule was
  discontinued in the next edition, or that it was new in this one.
- **A rule that ended inside an edition has no marker.** `ProvisionDisposition` has only
  `new_edition`, and the function reads it only for the next edition.
- **The database can keep only one row for each pair.** `provision_mapping_unique` is on
  (old, new), and `load_edition` uses `ignore_conflicts=True`. A second move between the
  same two numbers is lost with no message. Add `introduced_by_version` to the
  constraint (a migration), and make the loader stop on a conflict.
- **`load_edition` only warns** when it does not find the `introduced_by` version, and it
  stores the row with no version. The link then opens the wrong text. Make it stop.

The same function serves the rail, the permalink page, the viewer and
`corpus/lineage/compare.py` (two calls). Check each of them.

Also check `_merge_provision_mapping_transitions` in `search/engine/orchestration.py`:

- It pairs two results when any mapping row joins their provisions. It does not check
  that the two versions are the two sides of the move.
- It takes the words of the regulation only from a clause with the action `renumber`.
  Most moves come from a clause that revokes and substitutes, so the words are empty.

## Part 2. The earlier text in "check your permit"

File: `corpus/permit_check.py`, `_Sources.earlier` (not committed yet; the thread that
builds `a-transition-rules-notice.md` owns it).

- **`same_edition`:** the function first looks for the same number on `as_read_on`. It
  uses the mappings only when that number had no text on that day. For a reused number,
  the first look finds the wrong subject.
- **`previous_edition`:** the function takes the predecessor in the earlier edition and
  its text on `as_read_on`. If the rule moved inside one of the two editions, the number
  can be wrong for that day.

**Proposal: one function that follows the subject back to a day.** Parts 1 and 2 use it.

1. Start with the version that the reader has open.
2. If the version was in force on the day, stop. This is the text.
3. If a move came in with this version (a row that is not `replaced`), go to each old
   provision of the move, in the version just before the move.
4. If the only row is `replaced`, or the version before has no text, stop. There is no earlier text, and the page
   says so.
5. If not, go to the version before it at the same number.
6. At the first version in force of an edition, use the mappings from the edition before it.
   They join the last version of the old edition to that version.
7. Do steps 2 to 6 again for each branch.

A split or a merge can give more than one text. `_kept_texts` already gives a list, so
the panel can show each of them. The digest of the words and the line on a search page
must use the same function.

The batch query `_load_sources` loads only the direct predecessors. It must also load
the chain: OBC 1997 2.4.5.2. moved to 2.4.5.5. on 2005-07-01, and 2.4.5.5. went to
OBC 2006 C 1.3.5.5. Keep the number of queries fixed for a page of results.

## Tests

Use fixtures with these cases. Each one is from a real regulation.

| Case | The version that is open | The correct earlier text |
|---|---|---|
| Reused number | 2006 B 3.2.6.4. from 2010-04-01 (elevators) | B 3.2.6.8. on 2010-03-31 |
| Split, and one part keeps the number | 2006 B 3.2.2.44. from 2010-04-01 | B 3.2.2.43. on 2010-03-31 |
| Merge | 2006 B 3.2.6.2. from 2010-04-01 | B 3.2.6.2., 3.2.6.4. and 3.2.6.6. on 2010-03-31 |
| Rule that ended | 2006 B 3.2.6.3. until 2010-03-31 (areas of refuge) | It has no successor. The new 3.2.6.3. (connected buildings) comes from B 3.2.6.7. |
| Chain over two editions | 2006 C 1.3.5.5. v0, for a day before 2005-07-01 | 1997 2.4.5.2. |
| No move | any Article that an amendment only changes | the same number |

Also test that the history links of the old 3.2.6.4. and of the new 3.2.6.4. are
different, and that a second move between the same two numbers loads.

## Order

1. CCM: the format, and the verdicts for O. Reg. 205/08, 305/03 and 158/93 (done).
2. Here: the migration and the loader, then the function, then parts 1 and 2.
3. CCM: the other 63 regulations, and a build of each edition when its regulations are read.
4. A trial load of the first edition with its moves.
