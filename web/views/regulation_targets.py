"""Clause-target display and linking for regulation detail views.

A clause can touch several provisions at once — it produced (contributed
to) a version of each.  Rather than collapse to one "best" target, we list
them ALL: one entry per distinct provision, each linking the earliest
version the clause produced of it.  The authoritative set comes from the
through model (``contributed_to_versions``), which carries provision,
division, and version number directly.

Fallback (``_fallback_targets``): some clauses have a stated ``target_id``
but no materialised contribution — notably base-regulation *enact* clauses,
whose v0 provisions aren't linked back to the base reg (a CCM data gap).
For those we still show the stated target, resolved to its provision and
the version in force on the regulation's effective date, so the label/link
never silently disappears.  ``target_id`` reduction is used only here.
"""

import re
from typing import Any

from django.db.models import Prefetch
from django.urls import reverse

from core.models import (
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    RegClause,
    Regulation,
    natural_provision_key,
)
from corpus.permalinks import provision_permalink_url
from data.regulation_citation import regulation_citation

_ITEM_RE = re.compile(r"\(Item \d+\)")
_PAREN_RE = re.compile(r"\([^)]*\)")
_TABLE_LETTER_RE = re.compile(r"[A-Z]\.$")


def _reduce_target_id(reg_clause: RegClause) -> str:
    """Reduce a target_id to the provision_id it lives in (drop sentence/
    clause parts, item numbers, and trailing table letters)."""
    tid = _ITEM_RE.sub("", reg_clause.target_id or "")
    tid = _PAREN_RE.sub("", tid).strip()
    if reg_clause.target_level in ("table", "table_item"):
        tid = _TABLE_LETTER_RE.sub("", tid).strip()
    return tid


def _stated_label(reg_clause: RegClause) -> str:
    """Human label from the clause's own ``target_level``/``target_id``.

    Used when no provision row backs the target — tables collapse to
    "Table <id>", everything else keeps "<Level> <id>".
    """
    tid = reg_clause.target_id or ""
    if reg_clause.target_level in ("table", "table_item"):
        return f"Table {_ITEM_RE.sub('', tid).strip()}".strip()
    if not reg_clause.target_level:
        return tid
    return f"{reg_clause.get_target_level_display()} {tid}".strip()


def _fallback_targets(
    reg_clause: RegClause,
    *,
    provisions_by_id: dict[str, list[CodeEditionProvision]] | None = None,
) -> list[dict[str, Any]]:
    """A single target from the stated ``target_id`` when none materialised.

    Resolves the reduced target_id to a provision in the clause's edition and
    links the version in force on the regulation's effective date (earliest
    if none is in force then).  Degrades to a label-only entry when the
    provision can't be found — never silently empty.
    """
    tid = _reduce_target_id(reg_clause)
    if not tid:
        return []
    target_div = reg_clause.target_division or ""
    if provisions_by_id is not None:
        candidates = provisions_by_id.get(tid, [])
        prov = next(
            (p for p in candidates if p.division == target_div),
            candidates[0] if candidates else None,
        )
    else:
        qs = CodeEditionProvision.objects.filter(
            edition=reg_clause.regulation.edition, provision_id=tid,
        ).order_by("pk")
        prov = qs.filter(division=target_div).first() or qs.first()
    versions = sorted(prov.versions.all(), key=lambda v: v.version) if prov else []
    if prov is None or not versions:
        return [{
            "label": _stated_label(reg_clause),
            "url": None,
            "level": reg_clause.target_level,
            "version": None,
            "title": "",
            "indent": 0,
        }]
    chosen = next(
        (v for v in versions if v.in_force_on(reg_clause.regulation.effective_date)),
        versions[0],
    )
    return [{
        "label": f"{prov.get_level_display()} {prov.provision_id}".strip(),
        "url": provision_permalink_url(
            prov.edition.code_name, prov.division, prov.provision_id, chosen.version
        ),
        "level": prov.level,
        "version": chosen.version,
        "title": chosen.title,
        "indent": 0,
    }]


def _reg_clause_self_address(reg_clause: RegClause) -> str:
    """The provision address a base regulation's reg_clause_id encodes — its home.

    A base reg's reg_clause_id *is* a provision reference: ``4.2.1.1(2)`` means
    Article 4.2.1.1., sentence (2).  Drop the sentence parenthetical and
    normalise the trailing dot.  Empty for ordinal amendment reg_clause_ids
    (``164``, ``138``), detected by the absence of an interior dot — those
    aren't provision addresses and must not be mistaken for a home article.
    """
    base = _PAREN_RE.sub("", reg_clause.reg_clause_id or "").strip()
    if "." not in base:
        return ""
    return base if base.endswith(".") else base + "."


def preload_clause_target_lookups(
    regulation: Regulation,
    reg_clauses: list[RegClause],
) -> tuple[dict[str, Regulation], dict[str, list[CodeEditionProvision]]]:
    """Batch-load regulation and fallback provision targets for a clause list.

    Mirrors ``_link_commencement_provisions``: one ``Regulation`` query for all
    regulation-level targets and one ``CodeEditionProvision`` query (with
    ``edition__code`` and ``versions`` warmed) for all fallback targets, so
    ``regulation_detail`` runs O(1) queries regardless of clause count.
    """
    reg_target_ids: set[str] = set()
    fallback_tids: set[str] = set()

    for reg_clause in reg_clauses:
        if reg_clause.target_level == "regulation":
            if reg_clause.target_id:
                reg_target_ids.add(reg_clause.target_id)
            continue
        versions = list(reg_clause.contributed_to_versions.all())
        needs_fallback = not versions
        if not needs_fallback:
            own_addr = _reg_clause_self_address(reg_clause)
            if own_addr and all(v.provision.provision_id == own_addr for v in versions):
                needs_fallback = True
        if needs_fallback:
            tid = _reduce_target_id(reg_clause)
            if tid:
                fallback_tids.add(tid)

    regulations_by_id: dict[str, Regulation] = {}
    if reg_target_ids:
        regulations_by_id = {
            reg.reg_id: reg
            for reg in Regulation.objects.filter(reg_id__in=reg_target_ids)
        }

    provisions_by_id: dict[str, list[CodeEditionProvision]] = {}
    if fallback_tids:
        for prov in (
            CodeEditionProvision.objects.filter(
                edition=regulation.edition,
                provision_id__in=fallback_tids,
            )
            .order_by("pk")
            .select_related("edition__code")
            .prefetch_related(
                Prefetch(
                    "versions",
                    queryset=CodeEditionProvisionVersion.objects.only(
                        "id",
                        "provision_id",
                        "version",
                        "title",
                        "effective_date",
                        "ineffective_date",
                    ),
                )
            )
        ):
            provisions_by_id.setdefault(prov.provision_id, []).append(prov)

    return regulations_by_id, provisions_by_id


def reg_clause_targets(
    reg_clause: RegClause,
    *,
    regulations_by_id: dict[str, Regulation] | None = None,
    provisions_by_id: dict[str, list[CodeEditionProvision]] | None = None,
) -> list[dict[str, Any]]:
    """Every provision a clause affects, as hierarchy-ordered permalinks.

    One entry per distinct provision (the earliest version this clause
    produced of it), sorted in natural order and tagged with an ``indent``
    so nested targets read under their ancestors.  ``version`` is None for a
    regulation-level target (a revocation links straight to the other
    regulation, which has no provision version).
    """
    # Regulation-level target (e.g. a revocation): no provision versions —
    # link to the other regulation directly.
    if reg_clause.target_level == "regulation":
        if regulations_by_id is not None:
            reg = regulations_by_id.get(reg_clause.target_id)
        else:
            reg = Regulation.objects.filter(reg_id=reg_clause.target_id).first()
        return [{
            "label": regulation_citation(reg_clause.target_id),
            "url": reverse("web:regulation_detail", args=[reg.pk]) if reg else None,
            "level": "regulation",
            "version": None,
            # A regulation target has no provision title; the label already
            # names the regulation, which is what that page is about.
            "title": "",
            "indent": 0,
        }]

    versions = list(reg_clause.contributed_to_versions.all())
    if not versions:
        return _fallback_targets(reg_clause, provisions_by_id=provisions_by_id)

    # Collapse to one version per provision — the earliest the clause produced
    # (v0 for a base enactment, v1+ for an amendment).  Keyed by provision pk.
    earliest: dict[int, CodeEditionProvisionVersion] = {}
    for v in versions:
        cur = earliest.get(v.provision_id)
        if cur is None or v.version < cur.version:
            earliest[v.provision_id] = v

    chosen = sorted(
        earliest.values(), key=lambda v: natural_provision_key(v.provision.provision_id)
    )

    # Drop the clause's own home article: a base reg's reg_clause_id is a provision
    # reference (e.g. 4.2.1.1(2) lives at Article 4.2.1.1.), and the
    # version→clause linkage records the clause against its own home version.
    # That home isn't a target — it's the clause's location, already shown as
    # the clause identifier.  Fall through to the declared target_id if dropping
    # it leaves nothing (a clause whose only contribution was its own home).
    own_addr = _reg_clause_self_address(reg_clause)
    if own_addr:
        chosen = [v for v in chosen if v.provision.provision_id != own_addr]
        if not chosen:
            return _fallback_targets(reg_clause, provisions_by_id=provisions_by_id)

    ids = [(v.provision.provision_id, v.provision.division) for v in chosen]

    targets: list[dict[str, Any]] = []
    for v in chosen:
        prov = v.provision
        # Indent depth: how many other targets are ancestors of this one
        # (same division, a strict dotted prefix of its provision_id).  Zero
        # when there's no nesting among the affected set — "hierarchy if
        # applicable" falls out for free.
        depth = sum(
            1
            for pid, div in ids
            if div == prov.division
            and pid != prov.provision_id
            and prov.provision_id.startswith(pid)
        )
        label = f"{prov.get_level_display()} {prov.provision_id}".strip()
        targets.append({
            "label": label,
            "url": provision_permalink_url(
                prov.edition.code_name, prov.division, prov.provision_id, v.version
            ),
            "level": prov.level,
            "version": v.version,
            # Each target is a provision other than the one being read, so the
            # link names it (tasks/c-lineage-anchor-text.md).  This version's
            # own title, not the provision's latest — the title can change
            # between versions.  Free: ``v`` is already in hand.
            "title": v.title,
            "indent": depth * 12,
        })
    return targets
