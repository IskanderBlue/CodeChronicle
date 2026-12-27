"""
Transition pairing and pair-aware result trimming for search orchestration.
"""

import re
from collections import defaultdict
from datetime import timedelta
from html import unescape
from typing import Any

from django.db.models import Q
from django.urls import reverse

from core.models import ProvisionMapping, RegClause
from data.regulation_citation import regulation_citation
from shared.html import HTML_TAG_RE

TRANSITION_CLAUSE_TRUNCATE = 320

#: The end of a block separates two words; the end of an inline tag does not.
_BLOCK_END_RE = re.compile(r"</(?:p|div|td|th|tr|li|h\d)>", re.IGNORECASE)


def _version_num(result: dict[str, Any]) -> int:
    """Extract version number from a result dict."""
    version = result.get("version")
    if version is not None and hasattr(version, "version"):
        return version.version
    return 0


def truncate_clause_text(
    text: str, limit: int = TRANSITION_CLAUSE_TRUNCATE, *, is_html: bool = True
) -> tuple[str, bool]:
    """The words of an amending clause, cut at a word boundary when they are long.

    A clause from e-Laws is HTML, and a cut inside a tag breaks the page.  So the
    result is plain text, and the template escapes it.  Plain-text fallbacks
    (``what_moved``) pass ``is_html=False`` so angle brackets such as ``< 600 m²``
    are kept verbatim.
    """
    if is_html:
        spaced = _BLOCK_END_RE.sub(" ", text)
        stripped = " ".join(unescape(HTML_TAG_RE.sub("", spaced)).split())
    else:
        stripped = " ".join(text.split())
    if len(stripped) <= limit:
        return stripped, False
    cut = stripped[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{cut}\u2026", True


def group_transitions(
    results: list[dict[str, Any]],
    *,
    defer_transition_text: bool = False,
) -> list[dict[str, Any]]:
    """Group results where a provision has 2+ in-force versions (transition).

    During a transition period, the same provision has overlapping
    effective_date/ineffective_date ranges, so both versions appear in
    results. Group them so the formatter can build a transition compare view.
    """
    # Key on the edition too: this branch is for one provision's overlapping
    # versions, and version numbers only order within an edition. A same-id
    # provision in two editions (e.g. OBC 2006 C 1.10.2.4. ↔ 2012 C 1.10.2.4.,
    # both v0 during the inspection transition) must instead fall through to
    # the ProvisionMapping branch, where the mapping row says which side is
    # old and which is new — version numbers tie across editions and would
    # leave old/new to input order.
    by_provision: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for result in results:
        key = (
            result.get("id", ""),
            result.get("division", ""),
            result.get("code_edition", ""),
        )
        by_provision[key].append(result)

    output: list[dict[str, Any]] = []
    for key, group in by_provision.items():
        if len(group) == 1:
            output.append(group[0])
            continue

        # Multiple versions = transition. Sort by version number descending.
        group.sort(key=lambda r: _version_num(r), reverse=True)
        newer = group[0]
        older = group[1]

        # Build transition context from the newer version's transition_provision FK
        transition_text = ""
        newer_version = newer.get("version")
        if (
            not defer_transition_text
            and newer_version
            and newer_version.transition_provision
        ):
            transition_text = newer_version.transition_provision.html

        # Both members share a pair_key (the provision identity that
        # ``by_provision`` grouped on) so the formatter can re-unite them;
        # is_primary marks the newer version as the "new" side.
        pair_key = f"overlap:{key[0]}:{key[1]}:{key[2]}"
        newer["transition_context"] = {
            "pair_key": pair_key,
            "is_primary": True,
            "transition_text": transition_text,
        }
        older["transition_context"] = {
            "pair_key": pair_key,
            "is_primary": False,
            "transition_text": transition_text,
        }
        output.append(newer)
        output.append(older)

    # Cross- and intra-edition transitions via ProvisionMapping
    output = merge_provision_mapping_transitions(
        output, defer_transition_text=defer_transition_text
    )

    return output


def merge_provision_mapping_transitions(
    results: list[dict[str, Any]],
    *,
    defer_transition_text: bool = False,
) -> list[dict[str, Any]]:
    """Check for old↔new provision pairs via ProvisionMapping.

    If provision A maps to provision B, and both appear in results
    (without an existing transition_context), group them as a transition
    pair.  ``replaced`` rows are never paired (different subjects), and
    intra-edition rows only pair when the two results are actually the two
    sides of that move (``new_version == introduced_by_version`` and
    ``old_version`` was in force on the day before the move).

    For intra-edition pairs the transition prose comes from the gazette
    clause that triggered the move — preferring an ``action == "renumber"``
    clause when present, and otherwise the ``introduced_by_version``'s
    amending clause (truncated when long, with a click-through link to the
    full regulation).
    """
    # Build lookup: provision PK -> result (only ungrouped results)
    ungrouped = [r for r in results if not r.get("transition_context")]
    if not ungrouped:
        return results

    provision_pks = [
        r["provision"].pk for r in ungrouped if r.get("provision")
    ]
    if not provision_pks:
        return results

    mappings = ProvisionMapping.objects.filter(
        Q(old_provision_id__in=provision_pks) | Q(new_provision_id__in=provision_pks)
    ).exclude(
        mapping_type=ProvisionMapping.MappingType.REPLACED,
    ).select_related(
        "old_provision__edition",
        "new_provision__edition",
        "introduced_by_version",
    ).prefetch_related(
        "introduced_by_version__contributing_reg_clauses__regulation",
    )

    if not mappings:
        return results

    by_pk: dict[int, dict[str, Any]] = {}
    for r in ungrouped:
        prov = r.get("provision")
        if prov:
            by_pk[prov.pk] = r

    paired_pks: set[int] = set()
    for mapping in mappings:
        old_pk = mapping.old_provision_id
        new_pk = mapping.new_provision_id
        old_result = by_pk.get(old_pk)
        new_result = by_pk.get(new_pk)
        if not old_result or not new_result:
            continue
        if old_pk in paired_pks or new_pk in paired_pks:
            continue

        same_edition = (
            mapping.old_provision.edition_id == mapping.new_provision.edition_id
        )
        old_version = old_result.get("version")
        new_version = new_result.get("version")

        if same_edition:
            intro = mapping.introduced_by_version
            if intro is None or old_version is None or new_version is None:
                continue
            if new_version.pk != intro.pk:
                continue
            day_before = intro.effective_date - timedelta(days=1)
            if not old_version.in_force_on(day_before):
                continue

        transition_text = ""
        transition_truncated = False
        transition_reg_url = ""
        transition_reg_label = ""
        if same_edition and mapping.introduced_by_version is not None:
            clauses = list(
                mapping.introduced_by_version.contributing_reg_clauses.all()
            )
            chosen_clause = next(
                (c for c in clauses if c.action == RegClause.Action.RENUMBER),
                clauses[0] if clauses else None,
            )
            if chosen_clause is not None:
                if chosen_clause.reg_clause_text:
                    transition_text, transition_truncated = truncate_clause_text(
                        chosen_clause.reg_clause_text, is_html=True
                    )
                elif mapping.what_moved:
                    transition_text, transition_truncated = truncate_clause_text(
                        mapping.what_moved, is_html=False
                    )
                if chosen_clause.regulation_id:
                    reg_label = regulation_citation(chosen_clause.regulation.reg_id)
                    if chosen_clause.reg_clause_id:
                        reg_label = f"{reg_label}, s. {chosen_clause.reg_clause_id}"
                    transition_reg_label = reg_label
                    transition_reg_url = reverse(
                        "web:regulation_detail", args=[chosen_clause.regulation_id]
                    )
            elif mapping.what_moved:
                transition_text, transition_truncated = truncate_clause_text(
                    mapping.what_moved, is_html=False
                )
        else:
            if (
                not defer_transition_text
                and new_version
                and hasattr(new_version, "transition_provision")
            ):
                tp = new_version.transition_provision
                if tp:
                    transition_text = tp.html

        # The mapping row uniquely identifies the pair; both members share it
        # so the formatter re-unites them even across a renumber (different
        # provision ids) or within one edition (same_edition).
        pair_key = f"map:{mapping.pk}"
        shared_ctx = {
            "pair_key": pair_key,
            "transition_text": transition_text,
            "transition_truncated": transition_truncated,
            "transition_reg_url": transition_reg_url,
            "transition_reg_label": transition_reg_label,
            "same_edition": same_edition,
            "mapping_type": mapping.mapping_type,
        }
        new_result["transition_context"] = {**shared_ctx, "is_primary": True}
        old_result["transition_context"] = {**shared_ctx, "is_primary": False}
        paired_pks.add(old_pk)
        paired_pks.add(new_pk)

    return results


def limit_with_pairs(
    results: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Trim to ``limit`` cards, counting a transition pair as a single card.

    Both members of a pair render as one compare card, so charging them two
    slots would let a transition crowd out an unrelated result.  A member whose
    partner is already admitted rides in free — and the scan continues past the
    slot cap looking for exactly those partners, since nothing guarantees the
    two sit adjacent in score order.

    Admitting a pair by its higher-scoring member (the one that reaches the cap
    first) is what keeps this stable: the lower-scoring member is never the
    reason a pair is admitted, so the cutoff behaves the same as it would for a
    single result at that rank.
    """
    kept: list[dict[str, Any]] = []
    admitted_pairs: set[str] = set()
    cards = 0

    for result in results:
        pair_key = (result.get("transition_context") or {}).get("pair_key")
        if pair_key and pair_key in admitted_pairs:
            kept.append(result)
            continue
        if cards >= limit:
            continue
        cards += 1
        kept.append(result)
        if pair_key:
            admitted_pairs.add(pair_key)

    return kept
