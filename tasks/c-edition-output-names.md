# Use "edition output" for the file that CCM makes for an edition

## Terms

CCM (`../CodeChronicleMapping`) keeps the approved terms in
`docs/glossary.md`. The terms of this card:

- **edition:** one base regulation and its amendments.
- **edition output:** the file that CCM makes for one edition,
  `data/outputs/<CODE>_<year>.json`. It holds every version of every tracked
  provision of the edition, with the provenance of each version.
- **consolidation:** a text that the King's Printer publishes, with all the
  amendments and editorial corrections that are current at that time.

Do not write "consolidated edition" or "consolidated JSON" for the edition
output. The word "consolidated" belongs to a consolidation. "Edition JSON" is
also correct.

CCM changes its own names in `tasks/c-edition-output-names.md` of that
repository.

## Problem

CodeChronicle calls the edition output a "consolidated edition JSON".
Counts on 2026-11-20, without `.tmp/`:

| Words | Files | Lines |
|---|---|---|
| "consolidated edition" | 9 | 15 |
| "consolidated JSON" | 1 | 1 |

The live files:

- `CLAUDE.md` (the `load_edition` command)
- `corpus/management/commands/load_edition.py` (docstrings, help text and
  error messages)

The other matches are in `tasks/complete/` and in the migration
`core/migrations/0015_provision_mapping_rename.py`.

## Work

1. Change each use in the live files to "edition output". Change
   "consolidated edition JSON" to "edition JSON".
2. Keep "edition JSON".
3. Keep the files in `tasks/complete/` and the migrations as they are. They
   are a record of the past.
4. Read each use of "consolidation" and "consolidated". Keep a use that means
   a consolidation, for example in `tasks/n-periodic-consolidation-coverage.md`.
5. Do not change a JSON key of the contract with CCM.

## Done when

- No live file uses "consolidated edition" or "consolidated JSON" for the
  edition output.
- The tests pass.
