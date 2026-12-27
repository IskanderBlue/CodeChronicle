"""
Result ordering, parent-child grouping, transition-compare merging, and nesting.
"""

import logging
import re
from datetime import date
from typing import Any, Dict, Iterable, List, Tuple

from django.db.models import Prefetch, Q

from core.models import CodeEditionProvision, CodeEditionProvisionVersion
from corpus.lineage.compare import PreparedPair, version_ref
from search.formatters.html_diff import diff_html_content, diff_is_empty

# Keep the original logger name so monitoring and tests capturing
# ``search.formatters.formatters`` errors continue to see group-label anomalies.
logger = logging.getLogger("search.formatters.formatters")


def code_order_key(value: str) -> Tuple[Any, ...]:
    parts = re.split(r"(\d+)", value or "")
    key: list[Any] = []
    for part in parts:
        if not part:
            continue
        key.append(int(part) if part.isdigit() else part.lower())
    return tuple(key)


def _build_group_lookup_key(result: Dict[str, Any]) -> tuple[str, str, str] | None:
    parent_id = result.get("parent_id")
    code = result.get("code")
    if not parent_id or not code:
        return None
    division = result.get("division", "")
    return str(code), str(parent_id), str(division)


def in_force_title(
    versions: list[CodeEditionProvisionVersion],
    query_date: date | None,
    fallback_id: str,
    *,
    log_label: str,
) -> str:
    """Title of the version in force on ``query_date`` (for a group label).

    Group labels must read as the provision did on the queried date, not as
    it ends up — otherwise a provision that is later *revoked* shows its
    "Revoked: …" sentinel title even when the query lands while it was
    substantively in force (see ``order_by("-version")`` regression).

    Falls back to the latest version when there's no as-of date, or when
    *nothing* is in force on the date — the second case is a data anomaly for
    a provision search just surfaced, so it's logged as an error.  Zero-width
    "as-filed but superseded same day" versions (``ineffective == effective``)
    are skipped, mirroring the in-force search filter.
    """
    latest = max(versions, key=lambda v: v.version)
    if query_date is None:
        return latest.title or fallback_id
    in_force = next(
        (
            v
            for v in versions
            if v.effective_date <= query_date
            and (v.ineffective_date is None or query_date < v.ineffective_date)
            and v.ineffective_date != v.effective_date
        ),
        None,
    )
    if in_force is None:
        logger.error(
            "Group label: no version of %s in force on %s; "
            "falling back to latest (v%s) title.",
            log_label,
            query_date.isoformat(),
            latest.version,
        )
        return latest.title or fallback_id
    return in_force.title or fallback_id


def _load_group_parents(
    group_keys: Iterable[tuple[str, str, str]],
) -> Dict[tuple[str, str, str], CodeEditionProvision]:
    """The parent of each group, with its children and their titles.

    One batch for all the groups.  A query for each child made about 340 of the
    457 queries of one search, and each query is a trip to the database host.
    """
    wanted = Q()
    for code_edition, parent_id, division in group_keys:
        system_code, _, edition_id = code_edition.partition("_")
        wanted |= Q(
            edition__code__code=system_code, edition__edition_id=edition_id,
            provision_id=parent_id, **({"division": division} if division else {}),
        )
    if not wanted:
        return {}
    # A title needs no text, so the texts stay in the database.
    titles = CodeEditionProvisionVersion.objects.only(
        "provision_id", "version", "title", "effective_date", "ineffective_date"
    )
    parents: Dict[tuple[str, str, str], CodeEditionProvision] = {}
    for parent in (
        CodeEditionProvision.objects.filter(wanted).order_by("pk")
        .select_related("edition__code")
        .prefetch_related(
            Prefetch("versions", titles), "children", Prefetch("children__versions", titles)
        )
    ):
        for division in (parent.division, ""):
            parents.setdefault(
                (parent.edition.code_name, parent.provision_id, division), parent
            )
    return parents


def load_group_hierarchy(
    formatted_results: Iterable[Dict[str, Any]],
    query_date: date | None = None,
) -> Dict[tuple[str, str, str], Dict[str, Any]]:
    group_keys = {
        key for result in formatted_results if (key := _build_group_lookup_key(result)) is not None
    }
    hierarchy: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    parents = _load_group_parents(group_keys)

    for code_edition, parent_id, division in group_keys:
        parent_prov = parents.get((code_edition, parent_id, division))
        # Title the group as the parent read on the query date — not its
        # latest (possibly "Revoked: …") version. See in_force_title.
        parent_title = parent_id
        if parent_prov:
            parent_title = in_force_title(
                list(parent_prov.versions.all()),
                query_date,
                parent_id,
                log_label=f"{code_edition} {division} {parent_id}".strip(),
            )

        child_provs = [
            child for child in parent_prov.children.all()
            if not division or child.division == division
        ] if parent_prov else []

        child_nodes = []
        for child in child_provs:
            child_nodes.append({
                "node_id": child.provision_id,
                "title": in_force_title(
                    list(child.versions.all()),
                    query_date,
                    child.provision_id,
                    log_label=f"{code_edition} {division} {child.provision_id}".strip(),
                ),
                "page": None,
                "page_end": None,
            })
        child_nodes.sort(key=lambda item: code_order_key(str(item.get("node_id") or "")))

        hierarchy[(code_edition, parent_id, division)] = {
            "parent_title": parent_title,
            "children": child_nodes,
        }

    return hierarchy


def _build_grouped_result(
    matched_results: List[Dict[str, Any]],
    hierarchy: Dict[str, Any],
    group_key: tuple[str, str, str],
) -> Dict[str, Any] | None:
    if len(matched_results) <= 1:
        return None

    child_nodes = hierarchy.get("children") or []
    child_total_count = len(child_nodes)
    if child_total_count <= 1:
        return None

    matched_by_id = {str(item.get("id")): item for item in matched_results if item.get("id")}
    child_match_count = sum(
        1 for child in child_nodes if str(child.get("node_id")) in matched_by_id
    )
    if child_match_count <= 1:
        return None
    if (child_match_count / child_total_count) <= 0.8:
        return None

    top_scoring_child = max(
        matched_results,
        key=lambda item: (item.get("score", 0), -matched_results.index(item)),
    )
    parent_id = group_key[1]
    children = []
    for child in child_nodes:
        child_id = str(child.get("node_id"))
        matched = matched_by_id.get(child_id)
        children.append(
            {
                "id": child_id,
                "title": child.get("title") or child_id,
                "page": (matched or child).get("page"),
                "page_end": (matched or child).get("page_end"),
                "score": (matched or {}).get("score", 0),
                "is_match": matched is not None,
                "is_top_scoring": child_id == top_scoring_child.get("id"),
                # Full formatted result for matched children so the template can
                # accordion each open to its own content (provenance + body +
                # justification) — grouping is a UI aide, not a content drop.
                # Unmatched "context" children weren't search hits, so they have
                # no formatted body and stay label-only.
                "result": matched,
            }
        )

    grouped = dict(top_scoring_child)
    grouped.update(
        {
            "id": parent_id,
            "title": hierarchy.get("parent_title") or parent_id,
            "group_type": "parent_children",
            "parent_id": parent_id,
            "children": children,
            "top_scoring_child_id": top_scoring_child.get("id"),
            "active_child": {
                "id": top_scoring_child.get("id"),
                "title": top_scoring_child.get("title"),
            },
            "child_match_count": child_match_count,
            "child_total_count": child_total_count,
            "matched_child_ids": [item.get("id") for item in matched_results if item.get("id")],
        }
    )
    return grouped


def group_formatted_results(
    formatted_results: List[Dict[str, Any]],
    hierarchy_by_group: Dict[tuple[str, str, str], Dict[str, Any]] | None = None,
    query_date: date | None = None,
) -> List[Dict[str, Any]]:
    if hierarchy_by_group is None:
        hierarchy_by_group = load_group_hierarchy(formatted_results, query_date)

    matched_results_by_group: Dict[tuple[str, str, str], List[Dict[str, Any]]] = {}
    for result in formatted_results:
        key = _build_group_lookup_key(result)
        if key is None:
            continue
        matched_results_by_group.setdefault(key, []).append(result)

    grouped_results_by_key: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for key, matched_results in matched_results_by_group.items():
        grouped = _build_grouped_result(matched_results, hierarchy_by_group.get(key, {}), key)
        if grouped is not None:
            grouped_results_by_key[key] = grouped

    collapsed_keys: set[tuple[str, str, str]] = set()
    output: List[Dict[str, Any]] = []
    for result in formatted_results:
        key = _build_group_lookup_key(result)
        if key in grouped_results_by_key:
            if key in collapsed_keys:
                continue
            output.append(grouped_results_by_key[key])
            collapsed_keys.add(key)
            continue
        # A provision that matches on its own AND is the parent of a built group
        # is already represented by that group card (id == parent_id).  Don't
        # leave it as a second standalone row — that duplicates the parent and
        # collides on the accordion key (code + id).  Instead absorb its match
        # onto the group as ``parent_result`` so the group can still surface the
        # parent provision's own title/provenance/content (it isn't lost, just
        # not a separate row).
        identity = (
            str(result.get("code") or ""),
            str(result.get("id") or ""),
            str(result.get("division") or ""),
        )
        if identity in grouped_results_by_key:
            group = grouped_results_by_key[identity]
            group["parent_result"] = result
            # The group card header shows the *parent's* score (the child it was
            # cloned from lent its score); each child keeps its own in its
            # accordion.  Phase-3 groups already carry the parent's score.
            group["score"] = result.get("score", group.get("score", 0))
            continue
        output.append(result)

    return output


def _transition_pane_label(version: Dict[str, Any]) -> str:
    """Name one pane of a transition-compare card by its introducing regulation.

    Falls back to the edition display name when the version has no contributing
    clause — a base-enactment version, whose enacting instrument the CCM payload
    does not carry.
    """
    reg_clause = version.get("reg_clause")
    regulation = getattr(reg_clause, "regulation", None) if reg_clause is not None else None
    reg_id = getattr(regulation, "reg_id", None)
    return str(reg_id or version.get("code_display_name") or "")


def _transition_compare_url(
    old_version: Dict[str, Any],
    new_version: Dict[str, Any],
) -> str:
    """The /compare/ link for the pair this card already holds.

    The card's inline panes and this link answer the same question two ways:
    the panes show both texts in the results list, the page shows them with the
    redline floor, the pairing basis and a URL to send somebody.  The pair is
    the card's own two versions, so no ladder runs here.

    Never gated: both editions have already passed the tier check, or neither
    pane would be on screen.

    Empty when either side carries no version object, which is what the
    template tests before rendering the link.
    """
    earlier = old_version.get("version")
    later = new_version.get("version")
    if earlier is None or later is None:
        return ""
    return PreparedPair(version_ref(earlier), version_ref(later)).url


def merge_transition_compare_results(
    formatted_results: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Collapse each transition pair into a single ``transition_compare`` card.

    Orchestration (``_group_transitions`` / ``_merge_provision_mapping_transitions``)
    is the authority on *which* two results form a pair — it stamps both members
    with a shared ``pair_key`` and an ``is_primary`` flag (True on the newer
    member).  We group on that token rather than re-deriving the pairing from
    ``id``/edition, so pairs whose members carry different provision ids
    (cross- or intra-edition renumbers) group correctly instead of colliding.
    """
    # Pass 1: bucket paired members by their upstream pair_key, split by role.
    pairs: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for result in formatted_results:
        transition_context = result.get("transition_context")
        if not transition_context or result.get("group_type") == "parent_children":
            continue
        pair_key = transition_context.get("pair_key")
        if not pair_key:
            continue
        role = "new" if transition_context.get("is_primary") else "old"
        pairs.setdefault(pair_key, {})[role] = result

    # Pass 2: emit one card per complete pair, at the first member's position.
    consumed_keys: set[str] = set()
    output: List[Dict[str, Any]] = []
    for result in formatted_results:
        transition_context = result.get("transition_context")
        if not transition_context or result.get("group_type") == "parent_children":
            output.append(result)
            continue

        pair_key = transition_context.get("pair_key")
        members = pairs.get(pair_key, {}) if pair_key else {}
        new_version = members.get("new")
        old_version = members.get("old")
        # Unpaired (only one member surfaced) or degenerate (both roles point at
        # the same result) -> render plainly rather than compare-to-self.
        if not new_version or not old_version or new_version is old_version:
            output.append(result)
            continue
        if pair_key in consumed_keys:
            continue

        consumed_keys.add(pair_key)
        # Pane labels.  Each version normally names its introducing regulation,
        # but one clause can produce both members — a cascading renumber amends
        # a run of articles in a single directive, so both panes resolve to the
        # same reg_id and the label stops telling them apart.  When that happens
        # lead with each pane's own provision id, which is what actually differs.
        old_label = _transition_pane_label(old_version)
        new_label = _transition_pane_label(new_version)
        if old_label == new_label:
            old_label = f"{old_version.get('id') or ''} · {old_label}".strip(" ·")
            new_label = f"{new_version.get('id') or ''} · {new_label}".strip(" ·")
        old_version["pane_label"] = old_label
        new_version["pane_label"] = new_label
        has_renderable_content = bool(
            old_version.get("html_content")
            or old_version.get("page_images")
            or new_version.get("html_content")
            or new_version.get("page_images")
        )
        old_diff, new_diff = diff_html_content(
            old_version.get("html_content"),
            new_version.get("html_content"),
        )
        if old_diff is not None:
            old_version["diff_html"] = old_diff
        if new_diff is not None:
            new_version["diff_html"] = new_diff
        # Explain the pair using whichever version actually earned the score.
        top_version = max(
            (old_version, new_version), key=lambda v: v.get("score", 0)
        )
        output.append(
            {
                "id": result.get("id"),
                "title": new_version.get("title")
                or old_version.get("title")
                or result.get("title"),
                "code": new_version.get("code")
                or old_version.get("code")
                or result.get("code"),
                "code_display_name": new_version.get("code_display_name")
                or result.get("code_display_name"),
                "score": max(new_version.get("score", 0), old_version.get("score", 0)),
                "match_type": top_version.get("match_type"),
                "matched_terms": top_version.get("matched_terms") or [],
                "matched_terms_indirect": top_version.get("matched_terms_indirect") or [],
                "show_matched_terms": top_version.get("show_matched_terms", False),
                "score_explanation": top_version.get("score_explanation"),
                "result_type": "transition_compare",
                "transition_context": transition_context,
                "has_renderable_content": has_renderable_content,
                # A transition pair whose text did not change is a real and
                # common outcome — the provision was renumbered, or carried
                # forward verbatim.  Say so, rather than leaving the reader to
                # prove the absence by reading both panes.
                "text_unchanged": diff_is_empty(
                    old_version.get("html_content"),
                    new_version.get("html_content"),
                ),
                "compare_url": _transition_compare_url(old_version, new_version),
                "versions": [old_version, new_version],
            }
        )

    return output


def _nest_result_key(
    result: Dict[str, Any],
) -> tuple[str, str, str]:
    """Build a (code, id, division) key that scopes nesting per edition."""
    return (
        str(result.get("code") or ""),
        str(result.get("id") or ""),
        str(result.get("division") or ""),
    )


def nest_child_results(
    results: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Group child results under their parent when both appear in the result list.

    Unlike the >80% Phase 2 grouping which fills in context siblings, this only
    includes children that were actually returned by the search.

    Keys are scoped by (code, map_code, id, division) so that identically-numbered
    sections across different editions (OBC vs NBC, or transition pairs) never
    collide.
    """
    # Full composite key → result
    results_by_key: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for result in results:
        key = _nest_result_key(result)
        if key[1]:  # has an id
            results_by_key[key] = result

    # Collect children per parent (only when the parent itself is also a result)
    children_by_parent: Dict[tuple[str, str, str], List[Dict[str, Any]]] = {}
    for result in results:
        parent_id = result.get("parent_id")
        if not parent_id:
            continue
        result_id = str(result.get("id") or "")
        if str(parent_id) == result_id:
            continue
        if result.get("group_type") == "parent_children":
            continue
        parent_key = (
            str(result.get("code") or ""),
            str(parent_id),
            str(result.get("division") or ""),
        )
        if parent_key not in results_by_key:
            continue
        parent = results_by_key[parent_key]
        if parent.get("group_type") == "parent_children":
            continue
        children_by_parent.setdefault(parent_key, []).append(result)

    # Convert each parent + children set into a grouped card
    absorbed_child_keys: set[tuple[str, str, str]] = set()
    for parent_key, children in children_by_parent.items():
        parent = results_by_key[parent_key]
        # Snapshot the parent's own match before we mutate it into the group
        # card, so the template can still surface the parent provision (its
        # title/provenance/content) — parity with the Phase-2 ``parent_result``.
        parent_self = dict(parent)
        top_child = max(children, key=lambda c: (c.get("score", 0),))
        child_entries = []
        for child in sorted(children, key=lambda c: code_order_key(str(c.get("id", "")))):
            child_id = str(child.get("id", ""))
            child_entries.append({
                "id": child_id,
                "title": child.get("title") or child_id,
                "page": child.get("page"),
                "page_end": child.get("page_end"),
                "score": child.get("score", 0),
                "is_match": True,
                "is_top_scoring": child_id == str(top_child.get("id", "")),
                # Full formatted child so the template accordions it open to its
                # own content — parity with Phase-2 grouping.
                "result": child,
            })
            absorbed_child_keys.add(_nest_result_key(child))

        parent["group_type"] = "parent_children"
        parent["children"] = child_entries
        parent["parent_result"] = parent_self
        parent["top_scoring_child_id"] = str(top_child.get("id", ""))
        parent["active_child"] = {
            "id": top_child.get("id"),
            "title": top_child.get("title"),
        }
        parent["child_match_count"] = len(children)
        parent["child_total_count"] = len(children)
        parent["matched_child_ids"] = [str(c.get("id", "")) for c in children]
        # The card keeps the parent's own score (header) — its content is no
        # longer rendered at card level, so nothing is carried from the child;
        # each child shows its own body and score in its accordion.

    return [r for r in results if _nest_result_key(r) not in absorbed_child_keys]
