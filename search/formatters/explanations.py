"""
Plain-English result explanations, provenance lines, and commencement records.
"""

from collections.abc import Mapping
from datetime import date
from typing import Any, Dict, Sequence

from core.models import CodeEdition, EditionTransition, Regulation
from data.part_applicability import AREA_UNITS, OCCUPANCY_SHORT
from data.regulation_citation import regulation_citation
from search.engine.engine import ref_parts


def provenance_lines(
    *,
    version: Any,
    most_recent_reg_clause: Any,
    base_regulation: Any,
    next_version: Any,
    is_added: bool = False,
) -> list[str]:
    """The amendment chain, one line each: base, what amended it, what is next::

        Base: O. Reg. 403/97
        Amended by: O. Reg. 22/98, cl. 1.(1) (1998-04-06)
        Next amendment: O. Reg. 152/99 (1999-04-01) -- not in force at query date

    The in-force date sits with whatever regulation is currently *operative*:
    the amending clause when the provision has been amended, otherwise the base
    regulation. The base reg is always shown for provenance, labelled ``Base:``
    (undated unless it is itself the operative one).

    The chain only, with no heading above it.  The Reference citation
    (:mod:`corpus.citations`) is the one surface that prints it, and it names the
    provision with the same pinpoint helper the other citation formats use —
    so the chain is written once here and the provision is named once there.
    This function used to be the tail of ``_build_copy_text``, whose own
    heading said ``Div A, S 1.1.2.4.`` for an Article; that heading is gone
    rather than fixed, because the citation module already had a correct one.

    Dates here stay ISO on purpose.  They sit beside regulation numbers and
    clause ids in a block a reader scans as a record; the long-form spelling
    belongs to the prose formats, which are pasted into sentences.
    """
    lines: list[str] = []
    in_force = (
        version.effective_date.isoformat() if version.effective_date else None
    )
    in_force_suffix = f" ({in_force})" if in_force else ""

    if is_added and most_recent_reg_clause and most_recent_reg_clause.regulation:
        # Added (amend-add-created v0): the producing clause's reg IS this
        # provision's base, so a single dated "Added by" line — not Base +
        # Amended-by, which would print the same reg twice.
        reg = most_recent_reg_clause.regulation
        lines.append(
            f"Added by: {regulation_citation(reg.reg_id)}, "
            f"cl. {most_recent_reg_clause.reg_clause_id}{in_force_suffix}"
        )
    elif most_recent_reg_clause and most_recent_reg_clause.regulation:
        # Amended: the current text was put in force by this clause, so the
        # in-force date belongs on the "Amended by" line (not the regulation's
        # own filing date, which is a different event). The base reg is still
        # shown for provenance, labelled and undated — it isn't operative now.
        if base_regulation:
            lines.append(f"Base: {regulation_citation(base_regulation.reg_id)}")
        reg = most_recent_reg_clause.regulation
        lines.append(
            f"Amended by: {regulation_citation(reg.reg_id)}, "
            f"cl. {most_recent_reg_clause.reg_clause_id}{in_force_suffix}"
        )
    elif base_regulation:
        # Unamended: the base regulation is what's currently in force, so the
        # in-force date sits with it.
        lines.append(f"Base: {regulation_citation(base_regulation.reg_id)}{in_force_suffix}")
    elif in_force:
        # No linked regulation (e.g. a base-enactment gap): the date has no
        # operative reg to attach to, so it stands alone.
        lines.append(f"In force: {in_force}")
    if next_version:
        # Earliest-filed contributing clause (apply_order==0), not the
        # heap-order contributing_reg_clauses.all()[0] — see
        # CodeEditionProvisionVersion.first_contributing_reg_clause.
        first_reg_clause = next_version.first_contributing_reg_clause
        reg = next_version.revision or (first_reg_clause and first_reg_clause.regulation)
        if reg:
            date_part = (
                f" ({next_version.effective_date.isoformat()})"
                if next_version.effective_date else ""
            )
            label = "Next revision" if next_version.revision else "Next amendment"
            lines.append(
                f"{label}: {regulation_citation(reg.reg_id)}{date_part} "
                "-- not in force at query date"
            )
    return lines


def _join_terms(terms: Sequence[str]) -> str:
    """Join terms readably: 'a' · 'a and b' · 'a, b, and c'."""
    items = [t for t in terms if t]
    if not items:
        return "your search"
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _reference_label(ref: str) -> str:
    """Human label for a matched reference: 'table-3.1.4.7' -> 'Table 3.1.4.7'."""
    is_table, segs = ref_parts(ref)
    core = ".".join(segs)
    return f"Table {core}" if is_table else core


def build_score_explanation(
    match_type: str | None,
    matched_terms: Sequence[str],
    matched_terms_indirect: Sequence[str] = (),
) -> str:
    """One plain-English sentence explaining why a result matched.

    Driven by the engine's ``match_type`` so the card can say *why* a provision
    ranked rather than show an opaque score the user can't calibrate.  Keyword
    results distinguish *direct* hits (terms the user typed) from *indirect*
    ones (LLM-added variants and synonyms), so the sentence never claims the
    user searched for a word they didn't type.
    """
    direct = list(matched_terms or [])
    indirect = list(matched_terms_indirect or [])
    first = direct[0] if direct else ""
    if match_type == "exact_id":
        return f"You referenced {_reference_label(first)} — this is that provision."
    if match_type == "ancestor_id":
        return f"A sub-provision of {_reference_label(first)}, which you referenced."
    if match_type == "table_ref":
        return f"Contains {_reference_label(first)}, the table you referenced."
    if match_type == "fuzzy":
        return f"Close approximate match on {_join_terms(direct or indirect)}."
    if match_type in ("exact", "synonym"):
        if direct and indirect:
            return (
                f"Directly matched your search for {_join_terms(direct)}; "
                f"indirectly matched {_join_terms(indirect)}."
            )
        if direct:
            return f"Directly matched your search for {_join_terms(direct)}."
        if indirect:
            return f"Indirectly matched {_join_terms(indirect)} (synonym of your search)."
    return "Matched your search."


def _describe_building(building: Mapping[str, Any]) -> str:
    """The reader's building, as a noun phrase.

    Their own figure in their own unit, not the converted ``area_m2``: the
    control, the address and this sentence should all show the number they
    typed, or the explanation is arithmetic they did not do.
    """
    label = OCCUPANCY_SHORT.get(str(building.get("occupancy", "")), "")
    if not label:
        return ""
    article = "an" if label[:1] in "aeiou" else "a"
    sizes = []
    storeys = building.get("storeys")
    if storeys:
        sizes.append(f"{storeys} storey" + ("" if storeys == 1 else "s"))
    if building.get("area"):
        unit = AREA_UNITS.get(str(building.get("area_unit", "")), "")
        sizes.append(f"{building['area']:g} {unit}".strip())
    measured = f" of {' and '.join(sizes)}" if sizes else ""
    return f"{article} {label} building{measured}"


def build_part_explanation(
    result: Mapping[str, Any], building: Mapping[str, Any] | None
) -> str:
    """Why this result moved, and by how much.

    Returned only for a result the code's own applicability test decided.  A
    re-ordering the reader cannot check is worse than none — so the sentence
    names the multiplier, the part, the building it was measured against, and
    the article that says so.

    Empty for an ``unknown`` verdict, which is every result of a search that
    named no building, and every provision the applicability articles do not
    gate.
    """
    verdict = result.get("part_verdict")
    part = result.get("part_number")
    if verdict not in ("applies", "excluded") or not part:
        return ""
    described = _describe_building(building or {})
    if not described:
        return ""
    # Two decimals always: "×0.8" beside "×1.35" reads as a different kind
    # of number, and the pair is meant to be compared.
    factor = f"{float(result.get('part_factor') or 1):.2f}"
    direction = "Ranked up" if verdict == "applies" else "Ranked down"
    governs = "governs" if verdict == "applies" else "does not govern"
    source = result.get("part_source") or ""
    cite = f" ({source})" if source else ""
    return (
        f"{direction} ×{factor} — Part {part} {governs} "
        f"{described}{cite}."
    )


def _record_covers_provision(
    record: Dict[str, Any], provision_id: str, division: str
) -> bool:
    """Does a commencement record's ``resolved_provisions`` name this provision?

    Refs arrive as ``"<ref>|<division>"`` with the ref at whatever granularity
    the commencement clause resolved — a sentence (``1.10.2.3.(2)``), a whole
    article (``1.10.2.4.``) — and with an inconsistent trailing dot
    (``4.2.1.1.(1).|C`` vs ``1.10.2.3.(2)|C``).  Reduce the ref to its dotted
    address and prefix-match, so a record resolving a sentence also covers its
    article and a record resolving an article covers its containers.
    """
    target = provision_id.rstrip(".")
    if not target:
        return False
    for raw in record.get("resolved_provisions") or []:
        ref, _, ref_division = raw.partition("|")
        if ref_division != (division or ""):
            continue
        address = ref.split("(", 1)[0].rstrip(".")
        if address == target or address.startswith(target + "."):
            return True
    return False


def select_commencement_record(
    records: Any,
    provision_id: str,
    division: str,
    on_date: date | None,
) -> Dict[str, Any] | None:
    """The commencement record that explains why ``on_date`` is the date.

    A record can only explain a date it actually sets, so candidates are
    filtered to ``effective_date == on_date`` first — a schedule that doesn't
    mention the date yields None rather than a plausible-but-wrong popup.
    Among candidates, one naming this provision wins (staggered schedules pin
    later dates onto specific provisions), then the default record, then a
    sole survivor.
    """
    if not records or on_date is None:
        return None
    iso = on_date.isoformat()
    candidates = [r for r in records if r.get("effective_date") == iso]
    for record in candidates:
        if _record_covers_provision(record, provision_id, division):
            return record
    for record in candidates:
        if record.get("is_default"):
            return record
    return candidates[0] if len(candidates) == 1 else None


def replacement_commencement(
    edition: CodeEdition,
    provision_id: str,
    division: str,
    on_date: date | None,
    records_memo: Dict[int, Any] | None = None,
) -> Dict[str, Any] | None:
    """Why an edition-final version ends: the NEXT edition's base regulation.

    A provision's last version has no next version to prove its end — the
    edition itself was replaced.  ``EditionTransition`` names the replacing
    edition (it isn't derivable from the version chain), and that edition's
    base regulation's commencement schedule carries the record for the
    takeover date.  The same date guard as ``select_commencement_record``
    applies, so staggered old-edition endings (e.g. a 2016 ineffective date
    inside a 2014 replacement) simply yield no record rather than a wrong one.

    ``records_memo`` (old-edition pk → base-reg commencement records) lets a
    results page resolve many provisions with one lookup per edition.
    """
    if records_memo is not None and edition.pk in records_memo:
        records = records_memo[edition.pk]
    else:
        transition = (
            EditionTransition.objects.filter(old_edition=edition)
            .order_by("new_edition__effective_date")
            .first()
        )
        base = (
            Regulation.objects.filter(
                edition=transition.new_edition_id, role=Regulation.Role.BASE
            ).first()
            if transition is not None
            else None
        )
        records = base.commencement if base is not None else None
        if records_memo is not None:
            records_memo[edition.pk] = records
    return select_commencement_record(records, provision_id, division, on_date)
