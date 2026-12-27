"""Stage modules for loading a CCM consolidated edition JSON into provenance models.

``corpus.management.commands.load_edition`` orchestrates these stages in a
single transaction:

1. ``validation`` — date parsing and CCM payload contract checks.
2. ``regulations`` — regulations, clauses, commencement provenance, filing assets.
3. ``provisions`` — provisions, versions, clause links, tables, version assets,
   transition provisions, transition rules, and version counts.
4. ``lineage`` — provision mappings, dispositions, and mapping coverage.
5. ``cross_refs`` — internal cross-references and curator alternates.
"""
