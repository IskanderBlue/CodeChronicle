# CCM Output Contract

What CodeChronicle expects from CodeChronicleMapping's pipeline output.
This is the interface between the two repos.

## Output: One JSON per Edition

CCM produces one consolidated JSON file per code edition. Example:
`OBC_1997.json`. This file contains everything CodeChronicle needs to
populate its provenance models for that edition.

## Top-Level Schema

```json
{
  "code": "OBC",
  "edition": "1997",
  "effective_date": "1998-04-06",
  "ineffective_date": "2006-12-31",
  "amendment_chain_complete": true,
  "bbox_format": "xywh_fraction_topleft",

  "regulations": [ ... ],
  "provisions": [ ... ],
  "provision_mappings": [ ... ],
  "provision_discontinuations": [ ... ],
  "mapping_coverage": [ ... ],
  "cross_references": [ ... ]
}
```

No `base_regulation` or `revoked_by` at the top level — these are
identified from the regulations array by `role: "base"` and by the next
edition's base regulation respectively.

### `bbox_format`

Coordinate system for **every** bbox in the file —
`versions[].page_images[]`, `versions[].tables[].images[]`, and
`regulations[].reg_clauses[].bbox` alike. Current and only supported value:

- `"xywh_fraction_topleft"` — each bbox is `{x, y, w, h}` where `x, y` is
  the **top-left corner** and `w, h` the size, all as **fractions (0–1)
  of the rendered image**, top-left origin (y grows downward). A box's
  CSS position is its value × 100% directly — no page size, no y-flip.

The frontend treats a missing `bbox_format` as this value (today only
the editions that actually carry non-empty bboxes declare it).

## `regulations[]`

All regulations for this edition (base + amendments), ordered by
effective date then filing date.

`source_doc` is the source file of the regulation: the gazette `.pdf` or the
e-Laws `<filing>.html`. It is never empty. The field was `source_pdf` before
2026-12-04.

Each entry has these keys: `reg_id`, `role`, `amends`, `filed_date`,
`effective_date`, `source_doc`, `source_url`, `source_kind`, `reg_clauses`,
`notes` and `commencement`. `source_kind` is a `Regulation.SourceKind` value.
`archive_org` is a scanned volume on archive.org: The Ontario Gazette, or the
Revised Regulations of Ontario. The value was `archive_gazette` before 2026-12-23.
`source_url` is not empty, except when `source_kind` is `archives_ontario`: that
print has no online copy, and `source_citation` names the archive item. `assets`
is optional: an entry has it only when the e-Laws filing has images. `load_edition` raises on an entry that breaks these rules.
The contract has no `source_pages` after 2026-12-04, because CCM never wrote
it.

`role` is one of three values:

- `base`: the regulation that enacts the edition.
- `revision`: a regulation that replaces the full text of the edition on its
  `effective_date`. R.R.O. 1990, Reg. 61 (`"RRO 61/1990"`) replaced O. Reg. 413/90
  on 1992-11-16.
- `amendment`: a regulation that changes a part of the text. `amends` is the base,
  or the last revision before the amendment.

A base and a revision have the full text, so `amends` is `null` and `reg_clauses`
has no clause.

```json
{
  "reg_id": "403/97",
  "role": "base",
  "amends": null,
  "filed_date": "1997-11-03",
  "effective_date": "1998-04-06",
  "source_doc": "ont_reg_1997_v2.pdf",
  "source_url": "https://archive.org/details/v2ontarioregulatio1997ontauoft",
  "source_kind": "archive_org",
  "reg_clauses": [],
  "notes": [],
  "commencement": []
}
```

```json
{
  "reg_id": "22/98",
  "role": "amendment",
  "amends": "403/97",
  "filed_date": "1998-01-27",
  "effective_date": "1998-04-06",
  "source_doc": "ont_reg_1998_v1.pdf",
  "source_url": "https://archive.org/details/v1ontarioregulatio1998ontauoft",
  "source_kind": "archive_org",
  "notes": [],
  "commencement": [],
  "reg_clauses": [
    {
      "reg_clause_id": "1.(1)",
      "parent_reg_clause": "1",
      "action": "revoke_and_substitute",
      "target_level": "article",
      "target_id": "1.1.3.2.",
      "target_division": "B",
      "reg_clause_text": "The definitions of 'Alternative measure'...",
      "strike_text": null,
      "sub_text": null,
      "page": 29,
      "bbox": {"x": 0.36, "y": 0.21, "w": 0.32, "h": 0.05}
    }
  ]
}
```

### `reg_clauses[].action` values

| Value | Meaning |
|-------|---------|
| `revoke_and_substitute` | Replace target entirely with payload |
| `amend_add` | Add content to/after target |
| `amend_strike_sub` | Find and replace text in target |
| `revoke` | Remove target |
| `renumber` | Re-id target (pairs with a `provision_mappings[]` entry) |

### `reg_clauses[].target_level` values

| Value | Meaning |
|-------|---------|
| `article` | Article (e.g., 1.1.3.2.) |
| `sentence` | Sentence within an article (e.g., 9.10.18.6.(1)) |
| `code_clause` | Clause within a sentence (e.g., 3.2.2.9.(1)(a)) |
| `subclause` | Subclause (e.g., 2.1.1.2.(1)(a)(ii)) |
| `subsection` | Subsection (e.g., 9.33.2.) |
| `section` | Section (e.g., 2.11.) |
| `part` | Part (e.g., 2) |
| `table` | Table (e.g., Table-2.5.1.1.) |

`table` is a valid target level for clauses because gazette directives
target tables directly. The clause resolves to the parent provision for
versioning — CodeChronicle handles this during ingestion.

### `reg_clauses[].target_division` (optional)

The division the target provision lives in, as a **bare letter** — `"A"`,
`"B"`, or `"C"` for OBC 2006+/NBC — matching the `provisions[].division`
format exactly. The same bare `target_id` (e.g. `1.1.3.2.`) can exist in
more than one division, so this is what pins the clause to the correct
provision without CodeChronicle having to recover it heuristically from the
through-model link at read time.

Empty string (the default) means **no single target division**: either a
division-less edition (OBC 1997) or a meta-amendment whose target is itself
a clause rather than a divisioned provision. Back-compatible — pre-existing
JSONs without the key ingest as `""`.

```json
{
  "reg_clause_id": "1.(1)",
  "target_level": "article",
  "target_id": "1.1.3.2.",
  "target_division": "B"
}
```

### `reg_clauses[].reg_clause_text`

The directive text from the gazette, verbatim. E.g.:

> "The definitions of 'Alternative measure', 'Private sewage disposal
> system' and 'Sewage system' in Article 1.1.3.2. of the Regulation are
> revoked and the following substituted"

### `reg_clauses[].target_reg` (optional)

Regulation slug (e.g. `"360/13"`) when the clause targets another
regulation's clauses rather than a base-code provision
(**meta-amendment**). Empty string (the default) means the target is a
base-code provision — this keeps the field fully back-compatible with
pre-impl-26 JSONs.

```json
{
  "reg_clause_id": "165",
  "target_reg": "360/13",
  "target_id": "5",
  "target_level": "section"
}
```

Meta-amendment clauses currently ship as **pointer-only** entries —
`action`, `reg_clause_text`, `strike_text`, and `sub_text` are absent.
Full text-mutation fields arrive in impl-27. Consumers must tolerate
clauses without `action`.

### `reg_clauses[].out_of_scope_reason` (optional)

Why the clause changes no provision. Such a clause has no `action` and no
target. The key is absent on each other clause. `load_edition` raises on a
value that is not in this table.

| Value | Meaning |
|-------|---------|
| `commencement` | The clause gives the date on which the regulation, or a part of the regulation, comes into force |
| `regulation-title` | The clause changes the title of the regulation (283/01 cl. 1) |
| `table-of-contents` | The clause changes the printed Table of Contents (22/98 cl. 2) |
| `other-regulation` | The clause changes a clause of another regulation (191/14 cl. 165) |

### `reg_clauses[].amended_by` (optional)

Back-pointers on a **target regulation's** clauses listing the
meta-amending clauses that touched them. Populated automatically from
forward-pointer clauses — callers don't emit this themselves.

```json
{
  "reg_clause_id": "5",
  "amended_by": [
    {
      "reg_id": "191/14",
      "reg_clause_id": "165",
      "action": "revoke",
      "effective_date": "2015-01-01"
    }
  ]
}
```

Until impl-27 lands, `amended_by` entries may appear on **stub
clauses** that carry only `reg_clause_id` + `amended_by` (no `action`,
no `target_*` of their own). Merge with the full clause entry when
both are present; otherwise render as a back-pointer-only row.

### `reg_clauses[].page`, `reg_clauses[].bbox`

Locate the clause on its gazette source page. The regulation detail view
shows the full page (`documents/{source_doc}/{page}.webp`) with an
overlay marking where the clause sits.

- `page`: 1-based page number in `source_doc`.
- `bbox`: `{x, y, w, h}` of the clause **body region** on that page, in
  the same `bbox_format` fraction system as the image bboxes (top-left
  origin, all 0–1; overlay position is value × 100% directly).

CodeChronicle stores the clause `bbox` verbatim in a `RegClause`
JSONField, so the encoding flows straight through — the regulation detail
view renders the amber overlay from these fractions. (No `id_bbox`: an
earlier draft proposed one but CCM does not emit it, matching the
image-bbox decision to use `bboxes[0]` as the anchor.)

## `provisions[]`

All provisions in the edition with their complete version chain.

Provision bboxes encompass the provision text plus any associated tables.

```json
{
  "provision_id": "1.1.3.2.",
  "level": "article",
  "division": "A",
  "parent_id": "1.1.3.",
  "appendix_of_id": null,

  "versions": [
    {
      "version": 0,
      "reg_clauses": [],
      "effective_date": "1998-04-06",
      "ineffective_date": "1998-04-06",
      "transition_provision_ref": null,

      "title": "Definitions",
      "html": "<p>In this Code,</p><p>...</p>",
      "page_images": [
        {"image": "documents/obc_1997_v2.pdf/42.webp", "bboxes": [{"x": 0.065, "y": 0.75, "w": 0.43, "h": 0.025}]}
      ],
      "keyword_counts": {"fire": 3, "safety": 1},
      "title_keyword_counts": {"definitions": 1},

      "tables": []
    },
    {
      "version": 1,
      "reg_clauses": [
        {"regulation": "22/98", "reg_clause_id": "1.(1)"}
      ],
      "effective_date": "1998-04-06",
      "ineffective_date": null,
      "transition_provision_ref": null,

      "title": "Definitions",
      "html": "<p>In this Code,</p><p>...amended...</p>",
      "page_images": [],
      "keyword_counts": {"fire": 3, "safety": 1, "sewage": 2},
      "title_keyword_counts": {"definitions": 1},
      "notes": [
        {"kind": "elaws-note", "text": "Note: On March 31, 2023, ... is revoked. (See: O. Reg. 434/22, s. 1 (2))"},
        {"kind": "elaws-html-substitution", "text": "html replaced with e-Laws snapshot value (effective 1998-04-06); text-equivalent fingerprint match."}
      ],

      "tables": []
    }
  ]
}
```

Note v0's `ineffective_date` equalling its `effective_date` — a
zero-width window. Emitted whenever the first amendment on a
provision falls on the same date as the base edition's effective
date (common: day-zero amendments filed simultaneously with the
base regulation). Preserves the "as-filed" snapshot without
claiming it was ever in force. Consumers that only want in-force
windows can filter `v.ineffective_date == v.effective_date`.

### `versions[].notes` (optional)

Editorial annotations and provenance notes that accumulated on the
source — pointers, not regulation text. Each entry is a tagged object
`{"kind": <NoteKind>, "text": str}` with an optional `"scope"` qualifier
(e.g. `"definition 'building'"`); the list is omitted or `[]` when a
version has none. **CCM owns the `kind` taxonomy** — it tags every note
with a fine-grained `NoteKind` at its emission site (CCM impl-139), not
by string-sniffing. CodeChronicle stores the list verbatim and maps
`kind` → display tier. Consumers MUST route by `kind`, never by parsing
the `text`.

The `text` is plain text, not HTML. A consumer must escape it: a note can
quote a tag or an entity (`<sup>`, `&nbsp;`), and the reader must see it.

An optional `"links"` list marks references in the `text` that the reader can
follow. An item can name another edition of the same code, which
`cross_references[]` cannot do:

```json
{
  "kind": "editor",
  "text": "As printed, … Table A-12 of the 1986 Building Code (O. Reg. 419/86) has the same spans in full.",
  "scope": "Table-A-10",
  "links": [
    {
      "start": 199, "end": 252,
      "edition": "1986", "provision_id": "9.23.4.1.", "division": "",
      "table_id": "Table-A-12",
      "version": 0, "effective_date": "1986-10-20"
    }
  ]
}
```

- `start` and `end` are character offsets into `text`. Two links do not overlap.
- `provision_id` with `division` is the provision to link. `table_id` is the
  table of that provision that the words name, or `""`.
- CCM checks that the target exists in the edition that it names, and raises at
  the build when it does not. The consumer can load the editions in any order:
  when the target is not loaded, the words stay plain text.
- The key is absent when a note has no link.

CCM emits **16 consumer-facing kinds** (its three Path-A-internal kinds —
`elaws-future-amendment`, `italics-drift`, `presentation-drift` — never
reach the consolidated edition). CodeChronicle (`core/provision_notes.py`)
maps them as:

| `kind` | meaning | CC display tier |
| --- | --- | --- |
| `elaws-note` | reader-facing e-Laws Pnote annotation (e.g. a scheduled revocation) | annotation (serif band) |
| `editor` | manual curator's editor's note | annotation (serif band) |
| `elaws-editorial-correction-accepted` | curator-accepted snapshot↔filing correction | annotation (serif band) |
| `unapplied-directive` | a strike/amend directive the applicator could **not** apply — text may be incomplete | integrity caveat (*may be incomplete*) |
| `revoke-target-missing` | a revoke whose target was absent from the prior version (structural anomaly) | integrity caveat (*structural anomaly*) |
| `elaws-html-substitution` | field replaced with the snapshot value (fingerprint match) | sourcing badge |
| `elaws-html-substitution-forced` | field deferred to the snapshot (Path B could not compute) | sourcing badge |
| `elaws-defer-difficult-directive` | formula/equation/image directive deferred to the snapshot | sourcing badge |
| `payload-heading-correction` | subsection-wrapper id normalised from source | record (collapsed) |
| `elaws-table-header-merge` | e-Laws merged-column-header table layout | record (collapsed) |
| `strike-text-override` | body strike matched via manual override | record (collapsed) |
| `strike-text-override-title` | title strike matched via manual override | record (collapsed) |
| `strike-case-insensitive` | strike matched case-insensitively | record (collapsed) |
| `amend-add-anchor-override` | amend-add anchor matched via manual override | record (collapsed) |

Two further consumer-facing kinds are **not** rendered — CodeChronicle
handles them at the load boundary:

| `kind` | CC handling |
| --- | --- |
| `snapshot-divergence` | **Rejected at ingest.** A ready edition must carry no unreviewed snapshot divergences; CC raises so the producer resolves/gates them upstream. |
| `pdf-rejoin` | **Dropped at ingest.** Base-extraction noise (line-end hyphenation rejoined); not worth surfacing or storing. |

> Upstream follow-up: because `snapshot-divergence` and `pdf-rejoin` are
> never consumer-rendered, the *effective* consumer-facing set is 14. The
> clean fix is CCM gating both at assembly (as it already internalised
> italics/presentation-drift); CC's raise/drop is the backstop.

An unrecognised future `kind` is rendered in the forensic `record` tier
rather than dropped. The bare-string form (`"elaws-note: …"`) is the
legacy pre-classification shape and is **rejected** at ingest.

### Appendix provision example

```json
{
  "provision_id": "A-1.1.3.2.(1)",
  "level": "sentence",
  "division": "A",
  "parent_id": "A-1.1.3.2.",
  "appendix_of_id": "1.1.3.2.",

  "versions": [
    {
      "version": 0,
      "reg_clauses": [],
      "effective_date": "1998-04-06",
      "ineffective_date": null,
      "transition_provision_ref": null,

      "title": "",
      "html": "<p>The OBC applies to both site-built and...</p>",
      "page_images": [
        {"image": "documents/obc_1997_appendix.pdf/12.webp", "bboxes": [{"x": 0.065, "y": 0.62, "w": 0.43, "h": 0.025}]}
      ],
      "keyword_counts": {},
      "title_keyword_counts": {},

      "tables": []
    }
  ]
}
```

**`appendix_of_id`**: The `provision_id` of the body provision this note
annotates. CodeChronicle resolves this to a `CodeEditionProvision` FK
during ingestion. Body provision and appendix provision must be in the
same edition.

Appendix provisions have their own version chains — they can be
independently amended. `parent_id` is the structural parent in the
appendix tree (e.g., `A-1.1.3.2.` for sentence `A-1.1.3.2.(1)`),
while `appendix_of_id` links across to the body tree.

### `provisions[].level` values

| Value | Meaning |
|-------|---------|
| `division` | Division |
| `part` | Part |
| `section` | Section |
| `subsection` | Subsection |
| `article` | Article |
| `sentence` | Sentence (appendix provisions, e.g. `A-1.1.1.1.(2)`) |
| `code_clause` | Clause (appendix provisions, e.g. `A-3.2.2.9.(1)(a)`) |

No `table` level — tables are content within provisions. `sentence` and
`code_clause` levels are used by appendix provisions only — body provisions
collapse sub-article IDs into the parent article.

### Version-level `action` is not stored

Versions do not carry a version-level `action` field. Where a kind-
of-change label is needed, it is **derived** from the version's
contributing clauses:

| Semantic | Derivation |
|----------|------------|
| "original" | `version == 0 AND reg_clauses == []` |
| "revised"  | A `revision` regulation has the `effective_date` of the version |
| "added"    | `version == 0 AND any clause has `action == "amend_add"` whose `directives[]` creates this provision id` |
| "revoked"  | Any contributing clause has `action == "revoke"` |
| "renumbered" (new id) | A `provision_mappings[]` entry points its `introduced_by.version` at this version |
| Other kinds (revoke_and_substitute, amend_strike_sub, amend_add content-only) | Inspect contributing clauses' actions directly |

Fine-grained amendment intent lives on `RegClause.action`,
which is where it belongs — per clause, not per version (a single
version can aggregate clauses of different kinds; see below).

### `changed` / `changed_unknown` (proposed 2026-12-26, no file has them yet)

What changed from one text to the next. Both are lists with any of `words`, `title`,
`tables` and `trivial`. `trivial` is a difference of form only: italics, punctuation, spaces,
hyphens, the labels of a table, and "(1)" on an Article with one Sentence.
They are on `versions[]` (the step from the version before it at the same number) and on `provision_mappings[]` (the step between editions, or a move).

- `changed: []` with `changed_unknown: []` says that nothing changed.
- `changed_unknown` names each value that CCM cannot compare, because a source lost it.
- No key: nobody compared the two texts, and the consumer says nothing.
- The first version of an edition, a version that a move brought (`introduced_by`), and
  a `replaced` row have no key. A new text after a revoked or "Reserved" one has no key,
  and a `not_processed` row has none.
- When `words` is in one of the lists, the other values are optional.
- The loader stops on another value, on a value in both lists, and on one key alone.

The full request is `CodeChronicleMapping/tasks/a-what-changed-in-each-version.md`.

### `versions[].reg_clauses[]`

The list of gazette clauses that contributed to this version, in
application order. Each entry references a clause on a regulation
elsewhere in `regulations[]`.

```json
"reg_clauses": [
  {"regulation": "22/98", "reg_clause_id": "18"},
  {"regulation": "122/98", "reg_clause_id": "2.(1)"},
  {"regulation": "122/98", "reg_clause_id": "2.(2)"}
]
```

- `version == 0` base originals emit `reg_clauses: []`.
- A version with the `effective_date` of a revision has the text of the revision.
  It emits `reg_clauses: []`. When an amendment was republished with the
  revision and changes the provision, the version emits the clauses of that
  amendment. The source of the version is the revision in both cases.
- `version == 0` amend-add-created provisions emit the single
  creating clause.
- Every other version emits one entry per clause that applied
  during this version's window.
- Application order is `(regulation.filed_date, reg_clause_id)` — the
  order in which the applicator actually processed them.

CodeChronicle resolves each `(regulation, reg_clause_id)` tuple to a
`RegClause` FK during ingestion and stores the list as an
M2M relation on `CodeEditionProvisionVersion`.

### `versions[].effective_date` / `ineffective_date`

**One `ProvisionVersion` per `(provision_id, effective_date)` pair.**
If ten clauses — from any number of regulations — act on one
provision on one date, they collapse into a single version carrying
all ten clause refs in `reg_clauses[]`. Version numbers are a strict
ascending sequence per provision: v0, v1, v2, …  No version-number
collisions, no same-date duplicates.

- `effective_date`: when this version comes into force.
- `ineffective_date`: when this version ceases to be in force. Null
  if this is the current version and the edition is still in force.
- `ineffective_date == effective_date` — a zero-width window — is
  legal and carries the "as-filed but superseded same day" case.
  Typical for v0 of a provision whose first amendment shares the
  base regulation's effective date.
- A transition rule does not change these dates. The window gives the text
  that applies by default. `transition_rules[]` gives the exceptions.

### `versions[].transition_provision_ref`

When this version creates a transition period (the previous version
continues to apply for some permits), this is a record pinning the
exact version of the Division C / Part 12 provision that defines the
transition terms:

```json
{
  "provision_id": "4.1.2.1.",
  "division": "C",
  "version": 0
}
```

- `provision_id`: bare provision id (no division prefix).
- `division`: division string ("" for division-less editions like
  OBC 1997).
- `version`: version index of the transition article in force at the
  linking version's `effective_date`.  CCM commits to this on the
  producer side (impl-57) so consumers don't have to make the
  judgment call.

CodeChronicle dereferences this triple directly to a
`CodeEditionProvisionVersion` row at ingest time and stores the FK on
the linking version.  Hard error if the triple doesn't resolve — the
new shape exists to remove ambiguity, so a missing referent is a real
bug, not a soft case.

Null when no transition applies.

> **Migration note (impl-57, 2026-05-04):** This field was previously
> named `transition_provision_id` and carried a bare provision id
> string.  CCM no longer emits the legacy field; CC's ingestor raises
> on encountering it (re-emit from CCM if you have an old JSON).

### `versions[].transition_rule_ids[]` (optional)

The `rule_id` of each transition rule that starts with this version. CCM
omits the key when no rule applies. A version can have more than one rule:
OBC 1997 Part 8 has `["12.1.2.1.", "12.1.2.2.", "12.1.2.3."]`.

The load stops if an id is not in `transition_rules[]`.

### `versions[].keyword_counts` / `versions[].title_keyword_counts`

Two term-frequency maps from CCM's tokenizer
(`chronicle_mapping.shared.keywords.extract_keyword_counts`):

- **`keyword_counts`** — the **union**: title + body text + table text
  (captions, cell text, notes). Truncated to the 1000 most frequent
  terms. This is what CC's candidate filter keys on
  (`keyword_counts__has_key`).
  When an editor's note of the version names a print misspelling and its
  correct word, both words are keywords. The text has one of the two words;
  the other word gets the same count (in `title_keyword_counts` too, when
  the title has the word). So a keyword can be absent from the text.
- **`title_keyword_counts`** — the **title alone**, same tokenizer.
  Always present, `{}` for an untitled version — never absent, so a
  consumer never has to read key-absence as a third state.

The title's terms therefore appear in *both* maps. CC recovers the
body-only counts by subtracting, and scores title and body as separately
weighted BM25F fields. Floor the subtraction at zero: because
`keyword_counts` is truncated at 1000 terms and `title_keyword_counts` is
not, a rare title word on a very long provision can be present in the
title map and absent from the union without either being wrong.

Both maps come from the same tokenizer by construction —
`title_keyword_counts` is stamped at CCM's write boundary
(`assembler/edition_writer._apply_title_keyword_counts`), the one point
every pipeline path converges on, rather than in the per-path version
constructors. That matters to the consumer: the subtraction above is only
meaningful if both sides tokenize a word the same way.

Why the split exists: once tokenized, a word in the provision's *title*
and the same word in a footnote are the same integer, so a merged bag
cannot tell "this provision is about maintenance inspections" from "it
mentions them once in passing". Ontario's drafting convention names each
provision after its subject, which makes the title close to a
hand-written topic label on every document in the corpus.

> **Migration note (2026-07-29):** `title_keyword_counts` is new.
> Editions loaded before it shipped have SQL `NULL` there; CC treats that
> as `{}`, which makes the title field contribute nothing and reduces its
> scorer *exactly* to the single-field BM25 it used before. An
> un-reloaded edition therefore ranks as it always did rather than
> ranking wrongly — reload to enable the title weighting.

### `versions[].page_images`

List of objects, each referencing a full page image plus a bbox defining
the provision's region on that page. Provisions that span columns or
pages have multiple entries in reading order.

```json
"page_images": [
  {
    "image": "documents/obc_1997_v3.pdf/143.webp",
    "bboxes": [
      {"x": 0.065, "y": 0.50, "w": 0.43, "h": 0.025},
      {"x": 0.52, "y": 0.04, "w": 0.45, "h": 0.40}
    ]
  }
]
```

- `image`: S3 path to the full page image (shared across provisions on
  the same page).
- `bboxes`: list of `{x, y, w, h}` regions on that page in **reading
  order**, in the `bbox_format` fraction system (top-left origin, all
  0–1; see the `bbox_format` section). `bboxes[0]` is the **start
  anchor** — the provision's first/identifier line; the frontend opens
  the focused view scrolled so `bboxes[0].y` sits at the top, putting
  the start at the top. Later entries are subsequent column/region
  blocks (a provision that flows across columns starts bottom-left,
  continues top-right). "View full page" overlays every bbox as a
  highlight (`left:x·100% top:y·100% width:w·100% height:h·100%`) on the
  uncropped page. CodeChronicle stores `page_images` verbatim, so the
  encoding flows straight through with no loader/model change.

> There is no separate `id_bbox`. CCM previously planned one (the
> printed identifier line, so the page could open on the number rather
> than the body); it was dropped because `bboxes[0]` already marks the
> start. For most provisions `bboxes[0]` is exactly the thin identifier
> line; the focused scroll therefore lands on it directly with no
> caption estimate.

Multiple entries in `page_images` handle provisions spanning pages.
Each entry is one page; bboxes within that entry are column regions.

Empty list when no page images exist (HTML-only amended provisions).

### `versions[].tables[]`

Tables belonging to this provision at this version.

```json
{
  "table_id": "Table-3.1.4.7.",
  "title": "Fire Resistance Ratings, kN/m²",
  "title_html": "Fire Resistance Ratings, kN/m<sup>2</sup>",
  "images": [
    {"image": "documents/obc_1997_v2.pdf/143.webp", "bboxes": [{"x": 0.065, "y": 0.13, "w": 0.92, "h": 0.83}]},
    {"image": "documents/obc_1997_v2.pdf/144.webp", "bboxes": [{"x": 0.065, "y": 0.04, "w": 0.92, "h": 0.75}]}
  ],
  "html": "",
  "notes": "Note (1): For buildings of...",
  "order": 0
}
```

- `title`: the title of the table as plain text. Use it for an HTML
  attribute, a text export and search. `""` when the table has no title.
- `title_html`: the same title for the page. The key is always present. The
  only tags are `<sup>`, `<sub>` and `<i>`; CCM escapes all other text, and its
  build stops on another tag. CCM does not write `<i>` yet. A provision title
  (`versions[].title`) has no HTML form.
- `images`: list of `{image, bboxes}` objects. Same format as
  `page_images` — full page image path + `{x, y, w, h}` fraction bboxes
  (`bbox_format`) for the table region, `bboxes[0]` the start anchor
  (the caption / first row), the frontend scrolling so `bboxes[0].y`
  sits at the top. For base tables these are source document pages; for
  amended tables the `image` path points to the pre-composited image
  (bbox covers the full composited image).
  May be an empty list when `html` is populated and no authoritative
  image form is available for this version. Like `page_images`, the
  encoding is stored verbatim — no `id_bbox` (dropped; `bboxes[0]` is
  the anchor).
- `html`: Structured table markup (e.g. `<table>...</table>`) sourced
  from e-Laws when a point-in-time HTML form exists for this version.
  Empty string when unavailable — the renderer falls back to `images`.
  Typically populated for base v0 of e-Laws-sourced editions and the
  latest consolidated version; historical amended versions usually
  stay image-only because e-Laws only publishes current consolidations.
- `notes`: Table notes as text. Notes that were amended have the
  amended text here. When `html` is populated, notes may already be
  embedded in the markup — in that case emit `notes: ""` to avoid
  double-rendering.
- `order`: Display order when a provision has multiple tables.

When a table is amended but its parent provision's text is unchanged,
the parent still gets a new version (with the same `html`) because the
table content changed.

## `transition_rules[]`

One record for each rule that lets an earlier text apply to work with an
earlier permit. The key is always present. It is `[]` when the edition has no
rule. CodeChronicle stores one `TransitionRule` row for each record.

- **The source** is exactly one of two keys:
  - `article_ref` (`{provision_id, division, version}`): an article of the
    code.
  - `reg_clause_ref` (`{regulation, reg_clause_id}`): a clause of an amending
    regulation. `article_ref` is then `null`. OBC 1986 has this form.
- **`cutoff_date`**, **`as_read_on`**: the day of the change, and the day on
  which the earlier text is read.
- **The conditions** are flat keys. An absent key means that the rule does not
  have the condition. The load stops on an empty condition and on a key that it
  does not know, so a file with older names cannot load as "no condition".
  - `permits`: a list of `building`, `demolition`, `plumbing`. Absent: the rule
    tests no permit.
  - `permit_issued_before`, `application_before`,
    `application_drawings_complete_before`: the first day that is too late.
  - `application_under_earlier_text`: always `true` when present.
  - `construction_start_months`: the time to start the work after the permit is
    issued.
  - `construction_start_by`: the last day in time, inclusive.
  - The earlier text applies when (the permit was issued in time, or the
    application meets each `application_*` key) and construction started in
    time.
- **`exceptions[]`** (always present): a later article that limits the rule for
  some provisions (OBC 2006 C 4.1.5.1.(3), glass in guards).
- **`title`**: `""` when the article that contains the rule has no title.
- **`scope`**: `whole_code`, `provisions`, `amending_regulation` or
  `other_law`.
- **`prior_kind`**: `same_edition`, `previous_edition` or `other_law`.
  `prior_law` names the earlier law, and is `""` for `same_edition`.
- **`targets[]`**, **`exclusions[]`**: the provisions that the rule names, and
  the divisions that the rule does not include.
- **`provision_quote`**: the text of the rule, verbatim.

CCM uses `subsection`, `amending_regulation` and `revoked_only` to link the
rules to the versions. CodeChronicle does not store these keys, because
`transition_rule_ids[]` already has the result.

## `provision_mappings[]`

Provision identity mappings — both intra-edition renumbers driven by
gazette directives and cross-edition identity carries. A single unified
array; the two cases are distinguished by whether the old/new editions
match, not by a separate payload shape.

Optional — only present when mapping data exists.

### Intra-edition renumber (introduced by a gazette clause)

```json
{
  "old_provision_id": "9.10.18.6.",
  "old_division": "",
  "old_edition": "1997",
  "new_provision_id": "9.10.18.7.",
  "new_division": "",
  "new_edition": "1997",
  "mapping_type": "renumbered",
  "introduced_by": {
    "provision_id": "9.10.18.7.",
    "division": "",
    "version": 1
  },
  "notes": ""
}
```

`introduced_by` is the **new-id version** that first materialises the
renumber (the version whose `action` is `"renumbered"`). Triple-resolved
by CodeChronicle through the version lookup built from `provisions[]`,
then attached as `ProvisionMapping.introduced_by_version`. This lets the
UI render the gazette clause text (`introduced_by_version.reg_clauses[].reg_clause_text`)
as the transition narrative for intra-edition pairs.

OBC 1997 has no Division A/B/C structure, so `division` is an empty
string in the example above. For Division-bearing editions (OBC 2006+,
NBC), populate `division` with the top-level Division name.

### Cross-edition identity carry

```json
{
  "old_provision_id": "9.10.18.6.",
  "old_division": "",
  "old_edition": "1997",
  "new_provision_id": "9.10.18.6.",
  "new_division": "B",
  "new_edition": "2006",
  "mapping_type": "renumbered",
  "introduced_by": null,
  "notes": "Renumbered when Division B introduced"
}
```

Cross-edition pairs have no introducing gazette clause (the new edition
is a wholesale re-enactment), so `introduced_by` is null. The UI falls
back to the new version's `transition_provision_ref` (a Division C /
Part 12 entry on the receiving edition) for the transition narrative.

> **Typing issue (2026-06-11).** The 2026-06 payloads emit a *total*
> cross-edition mapping and type identity carries `renumbered` — including
> 2,915 2006→2012 rows whose id **and** division are unchanged. A row
> whose endpoints share the number is a continuation, not a renumber;
> CodeChronicle words such rows "continues as … (same number)" regardless
> of `mapping_type`. Producer fix wanted: either emit only rows where
> identity actually changed, or keep total emission and type carries
> distinctly (e.g. `carried`).

### `mapping_type` values

| Value | Meaning |
|-------|---------|
| `renumbered` | Same content, different id (most common) |
| `split` | One provision becomes several |
| `merged` | Several provisions become one |
| `replaced` | Substantively replaced across the identity boundary |

### Resolution

CodeChronicle resolves `old_edition` + `old_provision_id` +
`old_division` and `new_edition` + `new_provision_id` + `new_division` to
`CodeEditionProvision` FKs during ingestion. `introduced_by` is resolved
via the `(provision_id, division, version)` triple to a
`CodeEditionProvisionVersion` FK on the new-id side.

### `new_provision_id: "not_processed"` sentinel rows (deprecated form)

Some 2006→2012 payloads carry pseudo-mapping rows with
`new_provision_id: "not_processed"` (`new_division: "SB-12"` or
`"SB-10"`) meaning the old provision's content was delegated to a
document outside the corpus (OBC 2006 Part 12 → Supplementary Standards
SB-12/SB-10). CodeChronicle accepts these — they are **never** ingested
as mapping rows; the loader converts them to disposition records with
`status: "not_processed"`, capturing `new_division` as the disposition's
`target_reference` (on these rows the field names the target *document*,
never a real division) — but the preferred emission is a
`provision_discontinuations[]` entry with that status. A pseudo-row in a
mapping array is shape abuse; one record type per meaning.

## `provision_discontinuations[]`

Per-provision disposition overrides for a covered transition. Optional —
only present when such records exist.

On a covered transition, *absence* of a mapping row already reads "no
successor" — CCM emits a total mapping, so every carried-forward
provision has a row (see `mapping_coverage`). These records say what
plain absence can't: a `discontinued` tombstone is an authoritative
verdict with provenance, valuable where a reader might assume continuity
(e.g. 2006 C `1.3.5.4.`, an edition-specific transition article whose
number is reused by an unrelated provision in 2012), and `not_processed`
marks content whose fate lies outside the corpus.

```json
{
  "old_provision_id": "1.3.5.4.",
  "old_division": "C",
  "old_edition": "2006",
  "new_edition": "2012",
  "status": "discontinued",
  "source": "cross-edition-verified",
  "reasoning": "Edition-specific transition article; not carried forward."
}
```

| `status` | Meaning | CC rendering |
|----------|---------|--------------|
| `discontinued` | Content ends at this transition | "Discontinued — no <edition> successor" |
| `not_processed` | Content's fate is outside the corpus (e.g. delegated to SB-12) | Alone: "Content moved to SB-12, not yet covered" when `target_reference` is known, else the generic not-yet-covered marker (deliberately **no** dedicated state). Alongside mapping rows: an extra out-of-corpus leg row after the links (see below) |

- `status` defaults to `"discontinued"` when omitted; unknown values are
  warn-skipped.
- `target_reference` (optional, for `not_processed`): where the content
  went — a document or provision reference outside the corpus (e.g.
  `"SB-10"`, or finer like `"SB-12 1.2.3.4."` if CCM can name it).
  Stored verbatim and named in the user-facing markers; omit when
  unknown. (Sentinel rows feed the same field from `new_division`.)
- `source` / `reasoning` are optional free-text provenance, stored
  verbatim.
- Resolution: `old_edition` + `old_provision_id` + `old_division` →
  `CodeEditionProvision` FK; `new_edition` → `CodeEdition` FK. Unique per
  (provision, new edition); warn-skip on unresolved references.

**Coexistence with mapping rows.** A `not_processed` disposition
alongside mapping rows toward the same new edition is **not** a
contradiction — it is one verdict with multiple legs, one of them
outside the corpus. Live instance: 2006 B `12.3.4.6.` split into 2012 B
`12.3.1.4.` (mapping row) *and* SB-10-delegated content (`not_processed`
sentinel). CodeChronicle renders the linked row(s) plus an
out-of-corpus leg marker ("Some content moved to SB-10, not yet
covered", from `target_reference`) so both successors show. The mirror-image case exists for
merges — a provision partly assembled from content outside the corpus —
but no emission shape expresses the backward leg today (dispositions
key on the *old* provision); define one with CCM if such a verdict ever
arises.

**Row + tombstone is a contradiction (producer requirement).** A
provision must not carry both a mapping row and a `discontinued`
tombstone toward the same new edition — a successor and "no successor"
genuinely conflict. CodeChronicle resolves it deterministically
(mapping rows outrank), but the double emission is a producer bug. One
live instance in the 2026-06 payloads, reported 2026-06-10: 1997
`9.23.9.6.` has BOTH a `renumbered` mapping row (→ 2006 `9.23.9.7.`)
and a discontinuation tombstone.

## `mapping_coverage[]`

Explicit declaration that a transition's provision mapping is **fully
represented** by this payload — including the legitimate case of zero
rows (nothing changed identity). Optional today; required once CCM emits
it (see below).

```json
"mapping_coverage": [
  {"old_edition": "2006", "new_edition": "2012"}
]
```

Why explicit rather than inferred from row existence: inference conflates
"not mapped yet" with "mapped, zero changes", and a partial or failed
load would silently read as covered. The declaration is what licenses
CodeChronicle's lineage resolver to treat the *absence* of a mapping row,
tombstone, and sentinel as a positive "no successor" assertion and call
the provision **discontinued** (CCM emits a total mapping, so every
carried-forward provision has a row). Without coverage, the same
situation honestly renders "transition not yet mapped".

- Ingested into `EditionTransition`; both editions must already be
  loaded (a declaration naming an unloaded edition is warn-skipped, so
  emit it from the *newer* edition's payload).
- Reload semantics: reloading an edition wipes coverage rows touching it
  (its mapping rows die with the provisions CASCADE, and a stale
  coverage claim over deleted rows would mint false "discontinued"
  verdicts). The payload re-declares whatever the load still covers.

> **Status (2026-07-23):** CCM emits `mapping_coverage` — the current
> OBC_2006 and OBC_2012 payloads each declare their incoming transition
> (verified against `data/outputs`). The manual-insert stopgap is
> retired; a reload restores coverage natively.

## `cross_references[]`

Resolved internal citations: one record per citation in a provision
version's body, already resolved to the target version(s) in force while
the citing version stood.

```json
{
  "from_provision_id": "3.2.2.10.", "from_division": "B", "from_version": 0,
  "surface_text": "Subsection 3.2.5.",
  "container": "body", "table_id": "", "start": 412, "end": 429,
  "to_provision_id": "3.2.5.", "to_division": "B",
  "targets": [
    {"version": 0, "effective_date": "2006-12-31", "ineffective_date": "2010-01-01"}
  ],
  "alternates": [],
  "note": ""
}
```

`to_provision_id` is **what the Code printed** — never a curator's silent
correction (that moved to `alternates[]`; see below). `alternates[]` is
**omitted when empty**, not `[]` — read it as `record.get("alternates", [])`.

Ingested into `ProvisionCrossReference`, one row per record; each alternate
into a child `ProvisionCrossReferenceAlternate` row.

### Position: `container` + `start` / `end`

- **`container`** — which emitted string the offsets index: `"body"` (the
  version's `html`), `"table"` (a `tables[].html`), or `"note"` (that
  table's `tables[].notes`). `table_id` names the table for the latter
  two, in the shipped `Table-4.1.8.6.` form; empty for `body`. The three
  are separately-emitted strings — an offset never indexes a
  concatenation.
- **`start` / `end`** — character offsets into that string, verbatim from
  the producer. CC does **no matching**: rendering is `html[start:end]`,
  wrapped. This is the settled shape (agreed 2026-07-23, CCM
  `tasks/cross-ref-consumer-gaps.md` §Decisions); it replaces an earlier
  `occurrence`-index proposal, which was a lossy compression of exactly
  this information.
- **A span may contain markup.** A citation printed across a block
  boundary spans `Section</p><p>9.38.`. That is not an error and nothing
  is dropped: `core.cross_refs` links one anchor per text run inside the
  span (a single `<a>` would nest a block element in an inline one), with
  the fan-out chips attached once, to the last run.
- **Pre-span payloads** (built before CCM shipped offsets) carry only
  `surface_text`. For those the load derives a position per container —
  n-th literal occurrence, longest surface first with claimed spans masked
  so `Sentence 3.7.4.3.` can't anchor onto `Sentence 3.7.4.3.(5)` — and
  stores it as `occurrence`. That path is a **fallback and lossy**: it
  cannot see the 176 of 11,454 records (1.5%; 170/0/6 across OBC
  1997/2006/2012) whose text straddles a block boundary, nor the handful
  of surfaces that also appear as *external* citations the detector
  excluded per-occurrence. Such records store `occurrence = null` —
  listed under "cites"/"cited by", not linked inline. The loader logs both
  counts; the path retires when the editions rebuild with spans.

### Everything else

- **`targets` is stored verbatim** — the producer resolved the slice with
  the whole edition's timeline in hand, so CC never re-derives it (the
  same discipline as `EditionTransition`'s `pair_key`).
- **Provision→provision only.** A `Table 9.10.14.4.` citation resolves to
  the provision that *owns* the table; `surface_text` keeps what was
  printed. Tables and notes are containers, never targets.
- **Curator corrections travel in `alternates[]`.** When a record carries a
  `note`, `to_provision_id` is still *what the Code printed*; the reading the
  curator believes was intended (if any) rides in `alternates[]`. Each element
  has the same three keys a primary link has — `to_provision_id`,
  `to_division`, `targets[]` — resolved and date-sliced by the producer, so
  the alternate's `targets` is stored **verbatim** exactly as the primary's is.
  There is no per-alternate note; the record's single `note` explains the pair.
  Placement is producer-derived, never re-derived by CC: if the printed id
  resolves it is the primary and the curator's reading is the alternate; if the
  printed id does not resolve, the curator's reading *is* the primary (no
  alternate); if neither resolves, the record ships an empty target with the
  `note` alone. `len(alternates) <= 1` today, but it is a list — ingest all of
  them. Each becomes a `ProvisionCrossReferenceAlternate` child; CC renders the
  printed target as the anchor and each alternate as a `.cross-ref-alt` chip
  whose tooltip carries the `note`.
- **No-link records** (`to_provision_id: ""`, `targets: []`, no `alternates`)
  are the residual case where the printed id was never enacted and no better
  reading could be established. Stored with a null FK; the surface text and
  `note` still render, unlinked.
- **Tables no longer resolve to a grandparent.** A citation to a table whose
  article the edition never enacted used to land on the table's grandparent
  provision with an empty `note` (reading as an ordinary link). The producer no
  longer walks a table id up the trunk; those records are now adjudicated and
  carry a `note` (and, where a better reading exists, an `alternates[]` entry).
  Nothing for CC to special-case — the targets simply got correct.
- **Rendering** differs by surface, because the two ask different
  questions. Search has a date, so each citation links the single target
  version in force on it. The permalink page pins a *version*, so a
  citation whose referent was amended mid-window fans out into one link
  per target version — the presentation the hierarchy nav already uses
  (`_permalink_nav_item.html`). 39% of OBC 2012 records are multi-target.
- Linkification runs **before** `highlight_terms`; the reverse order lets
  `<mark>` split a surface string out from under the fallback matcher.
- The **fan-in** ("cited by") is CC-derived from the same rows, filtered to
  citing versions whose in-force window overlaps the one on screen.

## `verification_coverage[]` — NOT ingested for e-Laws editions

CCM's provenance contract (`docs/cc-provenance-contract.md` in the CCM
repo) defines a `verification_coverage[]` wire key: per-edition spans
declaring which date ranges were cross-checked against an authoritative
consolidation. **CodeChronicle does not consume this key for e-Laws
editions and CCM need not emit it for them.**

Why: CC already owns the e-Laws attestation calendar as its
`Consolidation` table — one row per captured consolidation period,
built CC-side from each cached page's own date-range banner
(`scripts/build_elaws_consolidations.py`, loaded via
`manage.py load_consolidations`). A captured consolidation page is one
fact read two ways — the thing CC links to (source provenance) and the
thing the text was cross-checked against (confidence) — so a second,
shipped copy of the same calendar would only drift. Per-(provision,
query-date) confidence ranks are derived at read time from those rows
plus each version's `effective_date`/`ineffective_date`
(`core/verification.derive_status()`); nothing per-version is stored or
ingested. Design + rank vocabulary: `tasks/complete/verification-coverage.md`.

The wire key stays relevant for **periodic/PDF editions** (NBC, print
OBC), where there are no e-Laws snapshots for CC to self-build from:
their attestation points (reprint dates) would load into the same
`Consolidation` table as zero-range `[d, d]` rows, sourced from CCM.
Shape to be settled with CCM when acquisition unblocks — see
`tasks/n-periodic-consolidation-coverage.md`. Optionally, for e-Laws
editions CCM may still emit the key as a load-time cross-check (assert
its `[start, end]` envelope matches CC's consolidation rows) without CC
storing it.

## Image Pre-Rendering

CCM is responsible for producing all images referenced in `page_images`
and `tables[].images`. Image management (upload to S3) is handled by
CodeChronicle's deploy/ingest pipeline.

### Image specs

- Format: WebP
- Quality: 85
- Resolution: varies by content. Full gazette pages ~1600px wide.
  Tables and figures sized to their content.

### What CCM renders

| Content | Source | Output path |
|---------|--------|-------------|
| Full page images | Any PDF | `documents/{pdf_name}/{page}.webp` |
| Amended table composites | Base + amendment PDF | `amended/{code}/{edition}/{table_id}/{version}/{num}.webp` |

Full page images are shared — the same image is referenced by every
provision/table/clause on that page, each with its own bbox. No
duplication of page images.

Bboxes are provided per provision and per table in the JSON, as
`{x, y, w, h}` image fractions (`bbox_format`). The frontend opens the
focused view scrolled so `bboxes[0]` (the start anchor) sits at the top,
with a "View full page" toggle that highlights every bbox on the
uncropped image. No `id_bbox`: `bboxes[0]` is the start anchor.

### Gazette page images

Regulation browsing in CodeChronicle shows gazette pages for each clause.
These are source document pages referenced by `RegClause.page` +
the regulation's `source_doc`:

```
documents/{source_doc}/{page}.webp
```

CodeChronicle constructs the path from the regulation's `source_doc` and
the clause's `page` number.

## What CodeChronicle Does NOT Expect

- Raw PDF files (CodeChronicle serves images, not PDFs)
- Map JSON files (the map abstraction is gone)
- `transitions.json`-style transition data (transitions are version overlaps)
- Separate amendment JSON files (everything consolidated per edition)
- OCR text for tables (tables are images)
- Editions with incomplete amendment chains
- `verification_coverage[]` for e-Laws editions (CC self-builds that
  calendar from cached consolidation pages; see the section above)
