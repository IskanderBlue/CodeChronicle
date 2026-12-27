"""Load regulations, clauses, commencement provenance, and filing assets."""

import json
from typing import Any

from coloured_logger import Logger
from django.core.management.base import CommandError

from core.models import CodeEdition, RegClause, Regulation, RegulationAsset
from corpus.loader.validation import (
    asset_fields,
    check_regulation,
    out_of_scope_reason,
    parse_loader_date,
    require_loader_date,
)

logger = Logger(__name__)


def load_regulations(
    edition: CodeEdition, regulations: list[dict[str, Any]]
) -> dict[str, Regulation]:
    """Create ``Regulation`` rows for ``edition`` and wire ``amends`` FKs."""
    reg_lookup: dict[str, Regulation] = {}

    for reg_data in regulations:
        check_regulation(reg_data)
        reg_id = reg_data["reg_id"]
        reg = Regulation.objects.create(
            reg_id=reg_id,
            edition=edition,
            role=reg_data["role"],
            filed_date=parse_loader_date(reg_data["filed_date"]),
            effective_date=require_loader_date(
                reg_data["effective_date"], f"{reg_id}.effective_date",
            ),
            source_doc=reg_data["source_doc"],
            source_url=reg_data["source_url"],
            source_kind=reg_data["source_kind"],
            source_citation=reg_data.get("source_citation", ""),
            commencement=reg_data["commencement"],
        )
        reg_lookup[reg_id] = reg

    # Second pass: set amends FK
    for reg_data in regulations:
        amends_id = reg_data["amends"]
        if amends_id is None:
            continue
        if amends_id not in reg_lookup:
            raise CommandError(
                f"Regulation {reg_data['reg_id']!r} amends {amends_id!r}, "
                f"which is not a regulation of this edition."
            )
        reg = reg_lookup[reg_data["reg_id"]]
        reg.amends = reg_lookup[amends_id]
        reg.save(update_fields=["amends"])

    return reg_lookup


def load_reg_clauses(
    reg_lookup: dict[str, Regulation],
    regulations: list[dict[str, Any]],
) -> dict[tuple[str, str], RegClause]:
    """Build ``RegClause`` rows from each regulation's ``reg_clauses[]``.

    Meta-amendment back-pointer stubs (clauses carrying only
    ``reg_clause_id`` + ``amended_by``, no ``action``/``target_*``) and
    full clauses for the same ``(regulation, reg_clause_id)`` are merged
    into one row to satisfy the unique constraint.  The full clause
    wins on the populated fields; ``amended_by`` from the stub is
    preserved when the full clause lacks it.
    """
    merged: dict[tuple[str, str], dict[str, Any]] = {}

    for reg_data in regulations:
        reg_id = reg_data["reg_id"]
        for cl_data in reg_data.get("reg_clauses", []):
            reg_clause_id = cl_data["reg_clause_id"]
            key = (reg_id, reg_clause_id)
            existing = merged.get(key)
            if existing is None:
                merged[key] = dict(cl_data)
                continue
            # Merge: prefer non-empty fields from whichever entry has them.
            for field, value in cl_data.items():
                cur = existing.get(field)
                if cur in (None, "", []) and value not in (None, "", []):
                    existing[field] = value
            # amended_by is a list — concatenate if both have it.
            stub_ab = cl_data.get("amended_by")
            full_ab = existing.get("amended_by")
            if stub_ab and full_ab and stub_ab is not full_ab:
                seen = {json.dumps(e, sort_keys=True) for e in full_ab}
                for entry in stub_ab:
                    if json.dumps(entry, sort_keys=True) not in seen:
                        full_ab.append(entry)
                existing["amended_by"] = full_ab

    commencement_by_reg_clause = _resolve_reg_clause_commencement(regulations)

    reg_clause_lookup: dict[tuple[str, str], RegClause] = {}
    reg_clauses_to_create: list[RegClause] = []
    for (reg_id, reg_clause_id), cl_data in merged.items():
        reg_clause = RegClause(
            regulation=reg_lookup[reg_id],
            reg_clause_id=reg_clause_id,
            parent_reg_clause=cl_data.get("parent_reg_clause", ""),
            action=cl_data.get("action", ""),
            target_level=cl_data.get("target_level", ""),
            target_id=cl_data.get("target_id", ""),
            target_division=cl_data.get("target_division", ""),
            target_reg=cl_data.get("target_reg", ""),
            effective_date=parse_loader_date(cl_data.get("effective_date")),
            reg_clause_text=cl_data.get("reg_clause_text", ""),
            strike_text=cl_data.get("strike_text"),
            sub_text=cl_data.get("sub_text"),
            add_text=cl_data.get("add_text", ""),
            add_anchor=cl_data.get("add_anchor", ""),
            directives=cl_data.get("directives"),
            commencement=commencement_by_reg_clause.get((reg_id, reg_clause_id)),
            out_of_scope_reason=out_of_scope_reason(reg_id, cl_data),
            amended_by=cl_data.get("amended_by"),
            page=cl_data.get("page"),
            bbox=cl_data.get("bbox"),
            overlay=cl_data.get("overlay"),
        )
        reg_clauses_to_create.append(reg_clause)
        reg_clause_lookup[(reg_id, reg_clause_id)] = reg_clause

    if reg_clauses_to_create:
        RegClause.objects.bulk_create(reg_clauses_to_create)

    return reg_clause_lookup


def _resolve_reg_clause_commencement(
    regulations: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Map each ``(reg_id, reg_clause_id)`` to the commencement entry that set
    its ``effective_date`` — the clause-side companion the contract added
    as ``resolved_reg_clauses`` (CCM provenance contract).

    A regulation's ``commencement`` schedule is a default entry plus
    deferred entries; each deferred entry names the clause ids it governs
    in ``resolved_reg_clauses``.  We invert that to clause -> entry, with the
    default entry covering any clause no deferred entry claims (its
    ``effective_date`` is then the regulation's blanket date).  CCM now
    normalises ``resolved_reg_clauses`` to the same form as ``reg_clause_id``, so
    the ids match directly.  One that matches no clause is warned, not
    silently dropped — it would signal a regression in that normalisation.
    """
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for reg_data in regulations:
        reg_id = reg_data["reg_id"]
        entries = reg_data.get("commencement") or []
        if not entries:
            continue
        default_entry = next(
            (e for e in entries if e.get("is_default")), None
        )
        reg_clause_ids = {
            cl["reg_clause_id"] for cl in reg_data.get("reg_clauses", [])
        }

        claimed: set[str] = set()
        for entry in entries:
            for rc in entry.get("resolved_reg_clauses") or []:
                if rc not in reg_clause_ids:
                    logger.warning(
                        "Reg %s commencement entry %r: resolved_reg_clauses id "
                        "%r matches no reg_clause_id", reg_id, entry.get("reg_clause"), rc,
                    )
                    continue
                out[(reg_id, rc)] = entry
                claimed.add(rc)

        # Clauses no deferred entry claims fall under the default entry.
        if default_entry is not None:
            for cid in reg_clause_ids:
                if cid not in claimed:
                    out.setdefault((reg_id, cid), default_entry)

    return out


def load_regulation_assets(
    reg_lookup: dict[str, Regulation],
    regulations: list[dict[str, Any]],
) -> int:
    """Persist ``regulations[].assets[]`` manifest entries.

    The bytes themselves are mirrored by ``sync_images`` — this step
    only writes the manifest so the FK ``regulation.assets`` is
    populated for ingest-time verification and for later
    serving/auditing.

    This is the *source-filing* set.  It is not what a reader needs; see
    :func:`corpus.loader.provisions.load_version_assets` for the set the served
    HTML names.
    """
    assets_to_create: list[RegulationAsset] = []
    for reg_data in regulations:
        reg_id = reg_data["reg_id"]
        regulation = reg_lookup.get(reg_id)
        if regulation is None:
            continue
        for asset_data in reg_data.get("assets", []) or []:
            fields = asset_fields(asset_data)
            if fields is None:
                continue
            assets_to_create.append(
                RegulationAsset(regulation=regulation, **fields)
            )

    if assets_to_create:
        RegulationAsset.objects.bulk_create(assets_to_create)

    return len(assets_to_create)
