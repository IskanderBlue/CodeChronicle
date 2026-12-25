# Periodic (PDF/print) edition consolidation coverage

**Gated on new ingestion:** a periodic edition — NBC, print OBC (pre-1997),
or any edition with no e-Laws snapshots — entering the corpus. Blocked
upstream on CCM acquiring the consolidation PDFs/reprints; until then,
non-e-Laws editions have no `Consolidation` rows and every date on them
derives `unconfirmed`.

## What this is

The verification-coverage feature (attestation rail, 5-rank confidence
derivation) is fully built and live for e-Laws editions — design, decisions,
and implementation record in `tasks/complete/verification-coverage.md`. For
e-Laws editions CC self-builds the attestation calendar from each cached
consolidation page's own banner; the CCM `verification_coverage[]` wire key
is deliberately **not** ingested for them (recorded in
`tasks/complete/provenance/ccm-output-contract.md`).

Periodic editions are the case the wire key exists for: CC cannot self-build
their calendar (no e-Laws snapshots), so their attestation points — reprint
dates — must arrive from CCM.

## When a periodic edition lands

1. **Settle the wire shape with CCM** — `verification_coverage[]` narrowed to
   periodic editions; each reprint becomes a zero-range `[d, d]` attestation
   point (the machinery already treats `start == end` as a point; a
   change-straddling reprint is where rank 3 actually occurs).
2. **Generalize `Consolidation` rows** for non-e-Laws sources — a
   `kind`/`source` column distinguishing an e-Laws URL from a PDF/reprint
   reference (decision 5 in the completed card anticipated this; the base-reg
   `kind="base"` row noted there is an optional tidy-up at the same time).
3. **Load path** — ingest the wire key into `Consolidation` at `load_edition`
   time for periodic editions only; e-Laws editions keep the
   `load_consolidations` self-build. Optional: for e-Laws editions, assert
   CCM's emitted envelope matches CC's rows (drift check, no storage).
4. **No derivation changes expected** — `derive_status()` /
   `rail_geometry()` are interval-geometry-driven and already handle
   zero-range points, gaps (bracketed ranks 2–3), and open tails.

## Known reprints of OBC 1986 and OBC 1990 (searched 2026-12-24)

The Buildings Branch published office consolidations of both codes. The
search found catalogue records only, and no online copy. No record gives an
"as of" date.

| Code | Publication | Record | Use |
|---|---|---|---|
| OBC 1986 | *The building code: containing the Building Code Act and O. Reg. 419/86*, Toronto, Buildings Branch, **1988**, viii + 517 pages. "Office consolidation" is on the back of the title page. | [Open Library OL22069545M](https://openlibrary.org/books/OL22069545M/The_building_code), from a Laurentian University record; the notes give "cn 89080258" | **Get this one.** It is useful if it includes O. Reg. 183/88 (effective 1988-05-20). |
| OBC 1986 | The same title, 1986 | [Google Books](https://books.google.com/books/about/The_Building_Code.html?id=X4MCzQEACAAJ) | Not useful. It has the year of the base code, so it probably has no amendment. |
| OBC 1990 | *Ontario Building Code 1990: containing the Building Code Act and O. Reg. 413/90*, Toronto, Ministry of Housing, 1990 | [Open Library OL20422531M](https://openlibrary.org/books/OL20422531M/Ontario_Building_Code_1990), [Vancouver Public Library](https://link.vpl.ca/portal/Ontario-building-code-1990--containing-the/G8q1DQ72pm4/) | Not useful as published in 1990. See the exception below. |

**The exception for OBC 1990.** The records describe a loose-leaf book "with
irregular updates". The year 1990 can thus be the year of the first issue
only. A copy that has the later update pages is useful. A copy with no
updates is not.

### How to get the 1988 book

1. Ask the Laurentian University library if it holds the book. The Open
   Library record comes from that library, but the record does not prove that
   the library has a copy now.
2. Ask the Archives of Ontario library at the visit of
   `CodeChronicleMapping/tasks/n-archives-verify-unconfirmed-413-90.md`.
3. Ask first for photographs of the title page, the back of the title page,
   and the list of amendments. These pages show the "as of" date.
4. Get the full scan only if the book includes O. Reg. 183/88 or a later
   amendment.
5. Ask if there is a printing after 1989-04-03. A printing of that date can
   include all four amendments of OBC 1986 (183/88, 581/88, 114/89, 115/89).

### Where the search looked

- Internet Archive: a search for titles with "Ontario Building Code" gave no
  edition from 1983 to 1997. Two wider searches failed, so this result is not
  final.
- [CodeNews](https://www.codenews.ca/OBC/OBC.html): it links the office
  consolidation of 1975 only.
