"""
Format search results for frontend display.
"""

from collections.abc import Mapping
from datetime import date
from typing import Any, Dict, Iterable, List

from accounts.access import edition_gate
from core.models import CodeEditionProvision, ProvisionCrossReference
from corpus.code_names import format_code_display_name, get_code_display_name
from corpus.cross_refs import (
    annotate_tables,
    cited_by_map,
    cites,
    in_container,
    linkify,
)
from corpus.lineage.compare import (
    annotate_chain_comparisons,
    annotate_lineage_comparisons,
    prepared_pair,
)
from corpus.lineage.provision_lineage import (
    annotate_lineage_locks,
    annotate_lineage_titles,
    resolve_lineage,
)
from corpus.permit_check import annotate_permit_lines
from corpus.provision_levels import CONTAINER_LEVELS
from corpus.verification.verification import base_input, build_rail, consolidations_for
from search.formatters.band import parse_iso_date
from search.formatters.explanations import (
    build_part_explanation,
    build_score_explanation,
    provenance_lines,
    replacement_commencement,
    select_commencement_record,
)
from search.formatters.grouping import (
    code_order_key,
    group_formatted_results,
    in_force_title,
    load_group_hierarchy,
    merge_transition_compare_results,
    nest_child_results,
)
from search.formatters.html_diff import (
    diff_html_content,
    diff_is_empty,
    diff_similarity,
    highlight_terms,
    linkify_appendix_refs,
)

# Back-compat aliases for unit tests accessing these helpers on this module.
_build_part_explanation = build_part_explanation
_build_score_explanation = build_score_explanation
_in_force_title = in_force_title
_linkify_appendix_refs = linkify_appendix_refs
_load_group_hierarchy = load_group_hierarchy
_nest_child_results = nest_child_results

__all__ = [
    "CONTAINER_LEVELS",
    "build_part_explanation",
    "build_score_explanation",
    "code_order_key",
    "diff_html_content",
    "diff_is_empty",
    "diff_similarity",
    "format_search_results",
    "get_amendments_for_provision",
    "group_formatted_results",
    "highlight_terms",
    "in_force_title",
    "linkify_appendix_refs",
    "merge_transition_compare_results",
    "nest_child_results",
    "provenance_lines",
    "replacement_commencement",
    "select_commencement_record",
]


def _build_code_display_name(code_edition: str) -> str:
    """Turn 'OBC_2024' into 'Ontario Building Code 2024'."""
    parts = code_edition.split("_", 1)
    prefix = parts[0]
    year = parts[1] if len(parts) > 1 else ""
    display = get_code_display_name(prefix)
    return f"{display} {year}".strip()


def _resolve_code_display_name(
    provision: CodeEditionProvision,
    code_edition: str,
    code_display_memo: Dict[str, str] | None = None,
) -> str:
    """Resolve ``code_edition``'s display name without per-result DB queries.

    Reads ``provision.edition.code.display_name`` directly when those relations
    are already loaded (the ``select_related("provision__edition__code")`` path),
    and memoizes per ``code_edition`` across the result set.  Falls back to
    :func:`_build_code_display_name` when the relation wasn't preloaded or
    doesn't match ``code_edition``.
    """
    if code_display_memo is not None and code_edition in code_display_memo:
        return code_display_memo[code_edition]

    prefix, _, year = code_edition.partition("_")
    edition = provision._state.fields_cache.get("edition")
    code = edition._state.fields_cache.get("code") if edition is not None else None
    if code is not None and code.code == prefix:
        display = format_code_display_name(prefix, code.display_name)
        resolved = f"{display} {year}".strip()
    else:
        resolved = _build_code_display_name(code_edition)

    if code_display_memo is not None:
        code_display_memo[code_edition] = resolved
    return resolved


def _format_single_result(
    result: Dict[str, Any],
    query_date: date | None = None,
    terms: Iterable[str] | None = None,
    replacement_memo: Dict[int, Any] | None = None,
    consolidation_memo: Dict[int, Any] | None = None,
    building: Mapping[str, Any] | None = None,
    code_display_memo: Dict[str, str] | None = None,
) -> Dict[str, Any]:
    code_edition = result.get("code_edition", "Unknown")
    # Both required, not fetched with a default.  A result is built by walking
    # versions (``search.engine.engine``), which sets these two keys in one dict
    # literal, and a version's provision is a non-null FK.  A provision with no
    # version is a load failure ``load_edition`` refuses.  So neither is a case
    # to render around.
    provision = result["provision"]
    version = result["version"]
    parent_id = provision.parent.provision_id if provision.parent else ""

    # Derive provenance from prefetched relationships.
    # The provision's own base reg — the edition base for a base original,
    # but the introducing amendment for an amend-add-created provision (see
    # CodeEditionProvision.origin_regulation). Reads the prefetched v0 + its
    # contributing clause, falling back to prefetched edition.regulations.
    base_regulation = provision.origin_regulation
    # The text that the amendments of this version start from: the last complete
    # revision, or the origin.
    enacting_regulation = version.enacting_regulation
    # Full version chain: from prefetched provision.versions
    all_versions = list(provision.versions.all())
    # Appendix notes: from prefetched provision.appendix_entries__versions.
    # Pick the latest version in Python rather than calling .order_by("-version").first(),
    # which discards the prefetch cache and fires a query per appendix entry.
    appendix_notes = []
    for ap in provision.appendix_entries.all():
        ap_versions = list(ap.versions.all())
        latest = max(ap_versions, key=lambda v: v.version, default=None)
        appendix_notes.append({
            "id": ap.provision_id,
            "title": latest.title if latest else "",
            "html": latest.html if latest else "",
        })

    contributing_reg_clauses = list(version.contributing_reg_clauses.all())

    # Next-version-not-in-force: orchestration prefetches into
    # provision.next_versions (to_attr).
    next_version = None
    if hasattr(provision, "next_versions"):
        nexts = getattr(provision, "next_versions", []) or []
        next_version = nexts[0] if nexts else None
    # Fallback: pick the next version from the full chain when the
    # to_attr prefetch wasn't applied (e.g. test setups not going
    # through orchestration).
    if next_version is None and all_versions:
        for v in all_versions:
            if v.version > version.version:
                next_version = v
                break

    transition_provision_version = version.transition_provision

    # The representative "amended by" clause is the last one applied to this
    # version, ordered by the through model's apply_order (see
    # CodeEditionProvisionVersion.last_contributing_reg_clause). Using that
    # property keeps the header, amendment chain, and next-version rows
    # consistent — a plain contributing_reg_clauses[-1] is non-deterministic.
    # A complete revision has no clause: its full text made this version.
    revision = version.revision
    most_recent_reg_clause = (
        None if revision else version.last_contributing_reg_clause or result.get("reg_clause")
    )

    # A v0 created by an amend-add clause was *added* (enacted) by that reg, not
    # amended — so its base reg IS the producing clause's reg, and surfaces label
    # it "added" rather than "amended" (band chip, copy text).
    is_added = version.is_added_origin

    # Attestation rail: derive_status + geometry. The base regulation is added
    # as the enactment origin (and, for the base version, its first attestation).
    # The edition's consolidation calendar is identical for every result of an
    # edition, so fetch it once and memoize across the result set.
    cons = None
    if consolidation_memo is not None:
        cons = consolidation_memo.get(provision.edition_id)
        if cons is None:
            cons = consolidations_for(provision.edition_id)
            consolidation_memo[provision.edition_id] = cons
    rail = build_rail(
        version, query_date, date.today(),
        base=base_input(enacting_regulation), consolidations=cons,
    )

    # Within-edition citations, linked to the target as it read on the query
    # date (this surface HAS a date, unlike the version-pinned permalink, so
    # each citation resolves to a single version rather than fanning out).
    # Runs BEFORE highlight_terms: highlighting inserts <mark> mid-text and
    # would split a citation's surface string out from under the matcher.
    cross_ref_records = list(version.cross_references.all())
    cross_ref_cites: list[dict[str, Any]] = []
    html_content = result.get("html_content")
    if cross_ref_records:
        cross_ref_cites = cites(cross_ref_records, code_edition, on_date=query_date)
        if html_content:
            html_content = linkify(
                html_content,
                in_container(cross_ref_records, ProvisionCrossReference.Container.BODY),
                code_edition, on_date=query_date,
            )
        # Tables carry their own citation spans (separate emitted strings).
        annotate_tables(
            result.get("tables") or [], cross_ref_records, code_edition,
            on_date=query_date,
        )
    if html_content and appendix_notes:
        html_content = linkify_appendix_refs(html_content)
    if html_content and terms:
        html_content = highlight_terms(html_content, terms)

    # Commencement provenance for the band's two edges, so every version can
    # show why it started AND ended — amended or not.
    #
    # From: the producing clause's resolved entry; a base version (no clause)
    # falls back to the base regulation's own commencement schedule, picking
    # the record for this provision (staggered schedules pin later dates onto
    # specific provisions).
    #
    # Until: this version ends exactly when the NEXT version comes into force,
    # so the proof is the next version's clause entry.  An edition-final
    # version (no next version, ineffective) ends because the next edition's
    # base regulation replaced it — that schedule carries the record.
    provision_ref = str(result.get("id", ""))
    division_ref = result.get("division", "")
    from_commencement = most_recent_reg_clause.commencement if most_recent_reg_clause else None
    if from_commencement is None and most_recent_reg_clause is None and enacting_regulation:
        from_commencement = select_commencement_record(
            enacting_regulation.commencement,
            provision_ref,
            division_ref,
            version.effective_date,
        )
    next_reg_clause = next_version.source_reg_clause if next_version else None
    until_commencement = next_reg_clause.commencement if next_reg_clause else None
    until_commencement_date = next_version.effective_date if next_version else None
    if (
        until_commencement is None
        and next_version is None
        and version.ineffective_date is not None
    ):
        until_commencement = replacement_commencement(
            provision.edition,
            provision_ref,
            division_ref,
            version.ineffective_date,
            replacement_memo,
        )
        until_commencement_date = version.ineffective_date if until_commencement else None

    return {
        "id": result.get("id"),
        "title": result.get("title", "No title"),
        "code": code_edition,
        "code_display_name": _resolve_code_display_name(
            provision, code_edition, code_display_memo
        ),
        "code_edition": code_edition,
        "parent_id": parent_id,
        "source_date": result.get("source_date"),
        "score": result.get("score", 0),
        "match_type": result.get("match_type"),
        "matched_terms": result.get("matched_terms") or [],
        "matched_terms_indirect": result.get("matched_terms_indirect") or [],
        # Term chips reinforce keyword matches; for reference matches the
        # sentence already names the provision/table, so chips are redundant.
        "show_matched_terms": result.get("match_type") in ("exact", "synonym", "fuzzy"),
        "score_explanation": build_score_explanation(
            result.get("match_type"),
            result.get("matched_terms") or [],
            result.get("matched_terms_indirect") or [],
        ),
        # Why the result moved, when the reader named a building.  A second
        # sentence rather than a clause on the first: one answers "why did
        # this match", the other "why is it here", and a search that named no
        # building has only the first.
        "part_explanation": build_part_explanation(result, building),
        "html_content": html_content,
        # List form of the same citations — the only cross-reference affordance
        # on a version rendered as page images (no html to link into).
        "cross_ref_cites": cross_ref_cites,
        "page_images": result.get("page_images") or [],
        "tables": result.get("tables") or [],
        "group_type": None,
        "result_type": None,
        "transition_context": result.get("transition_context"),
        "division": result.get("division", ""),
        # Single-clause back-compat for existing templates; most_recent_reg_clause
        # carries the same value via the contributing_reg_clauses[-1] selection.
        "reg_clause": most_recent_reg_clause,
        "most_recent_reg_clause": most_recent_reg_clause,
        "contributing_reg_clauses": contributing_reg_clauses,
        "is_base": result.get("is_base", True) and revision is None,
        # v0 enacted by an amend-add clause: the band chip reads "· added" (not
        # "· amended") and the copy text "Added by".
        "is_added": is_added,
        # Structural heading node (part/section/subsection/division): never
        # carries body text, so the document block suppresses the
        # "Content not yet available" notice rather than implying a data gap.
        "is_structural": provision.level in CONTAINER_LEVELS,
        "version": version,
        "provision": provision,
        "base_regulation": base_regulation,
        "next_version": next_version,
        "from_commencement": from_commencement,
        "until_commencement": until_commencement,
        "until_commencement_date": until_commencement_date,
        "amendment_chain": all_versions,
        "appendix_notes": appendix_notes,
        "transition_provision_version": transition_provision_version,
        # Attestation rail — the per-(provision, query-date) verification status
        # (rank + geometry), rendered by _attestation_rail.html in place of the
        # consolidation line. None when there's no rail to draw (never-in-force /
        # no query date), in which case the band omits the include.
        "rail": rail,
    }


def _attach_cited_by(formatted: List[Dict[str, Any]]) -> None:
    """Stamp the within-edition fan-in onto every result, in one query.

    Same batching rationale as :func:`_attach_lineage`, and the same placement
    on the still-flat list so transition panes and nested children see the key.
    Restricted per result to the citing versions in force alongside the version
    shown (``corpus.cross_refs.cited_by_map``).
    """
    versions = [r["version"] for r in formatted]
    fan_in = cited_by_map(versions)
    for result in formatted:
        result["cited_by"] = fan_in.get(result["version"].pk, [])


def _attach_lineage(formatted: List[Dict[str, Any]], user: Any = None) -> None:
    """Stamp lineage rows onto every result, one batched resolver call.

    Runs on the still-flat list, BEFORE grouping/pairing/nesting: transition
    panes and nested children keep references to these same dicts, so every
    rail render site (result rail, compare panes, banner) sees the keys
    without walking the grouped structure.  Kept as separate keys next to
    ``amendment_chain`` — never spliced into it (that list means "versions
    of this provision in this edition"; lineage entries carry their own
    edition/division/id and prebuilt URLs).
    """
    lineage = resolve_lineage([r["version"] for r in formatted])
    annotate_lineage_locks(lineage.values(), edition_gate(user))
    annotate_lineage_titles(lineage.values())
    for result in formatted:
        lin = lineage.get(result["version"].pk)
        result["lineage_predecessors"] = lin.predecessors if lin else None
        result["lineage_successors"] = lin.successors if lin else None
        _attach_compare_pair(result)


def _attach_compare_pair(result: Dict[str, Any]) -> None:
    """Stamp the comparison the "Compare versions" control opens.

    Runs inside ``_attach_lineage`` because it needs the keys that function
    has just written, and because the ladder is pure over data already on the
    result — the version, this edition's chain, and the two lineage
    directions.  So a page of results costs no query beyond the batched
    lineage resolve that was happening anyway.

    ``None`` when this version has no other version anywhere; the template
    then renders no control rather than one that fails on click.
    """
    version = result["version"]
    chain = result.get("amendment_chain") or [version]
    annotate_lineage_comparisons(
        version,
        result.get("lineage_predecessors"),
        result.get("lineage_successors"),
    )
    annotate_chain_comparisons(version, chain)
    result["compare_pair"] = prepared_pair(
        version=version,
        chain=chain,
        predecessors=result.get("lineage_predecessors"),
        successors=result.get("lineage_successors"),
    )


def format_search_results(
    results: List[Dict[str, Any]],
    query_date: date | str | None = None,
    terms: Iterable[str] | None = None,
    user: Any = None,
    building: Mapping[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """Transform raw search results into a format suitable for the frontend.

    ``query_date`` (a ``date`` or ISO string) drives the attestation rail's
    verification status (the query tick + coverage); omit it and the rail is
    suppressed.  ``terms`` (parsed query keywords) are highlighted in the
    provision body; omit or pass empty to skip highlighting.  ``user`` feeds the
    free-tier gate on lineage links (None reads as anonymous — most restrictive).
    ``building`` is what the search ranked for; it names the building in each
    moved result's explanation, and omitting it only drops that sentence.
    """
    parsed_query_date = parse_iso_date(query_date)
    # Shared per-call memos, both keyed by edition (not recomputed per result):
    # edition-final results resolve their replacing edition's base-reg
    # commencement once (replacement_memo), and the attestation rail reads each
    # edition's consolidation calendar once (consolidation_memo).
    replacement_memo: Dict[int, Any] = {}
    consolidation_memo: Dict[int, Any] = {}
    code_display_memo: Dict[str, str] = {}
    formatted = [
        _format_single_result(
            result,
            parsed_query_date,
            terms,
            replacement_memo,
            consolidation_memo,
            building,
            code_display_memo,
        )
        for result in results
    ]
    _attach_lineage(formatted, user)
    annotate_permit_lines([r["version"] for r in formatted], edition_gate(user))
    _attach_cited_by(formatted)
    formatted.sort(key=lambda item: item.get("score", 0), reverse=True)
    hierarchy = _load_group_hierarchy(formatted, parsed_query_date)
    grouped = group_formatted_results(
        formatted, hierarchy_by_group=hierarchy, query_date=parsed_query_date
    )
    merged = merge_transition_compare_results(grouped)
    return nest_child_results(merged)


def get_amendments_for_provision(provision_id: str, code_edition: str) -> List[Dict[str, Any]]:
    """Placeholder for amendment chain lookup. Will be populated from regulation data."""
    return []
