"""Provision lineage: predecessor/successor resolution across edition boundaries.

Resolves, for each provision, where it came from (predecessors in the
previous edition, or an intra-edition renumber) and where it went
(successors in the next edition) — the data behind the lineage rows on the
provenance rail and the viewer (``tasks/provision-lineage.md``).

Data contract (confirmed):

- ``ProvisionMapping`` rows are only ever emitted between *adjacent*
  editions — no chaining or multi-hop resolution anywhere.
- CCM emits a **total** cross-edition mapping: every carried-forward
  provision gets a row (identity carries arrive typed ``renumbered``; see
  the contract doc's typing-issue note).  On a **covered** transition (an
  ``EditionTransition`` row exists), every provision is accounted for by
  a row, a tombstone, or a sentinel — so absence of all three reads as
  discontinued.
- **Number equality proves nothing** (Iskander, 2026-06-11): the same
  bare provision number does not consistently map to the same provision
  across editions, so links come from mapping rows ONLY — there is no
  same-id fallback, on covered or uncovered transitions alike.

Per provision, per direction, exactly one of five states:

- ``linked`` — mapping row(s).  Multiple links only for split/merged.
  A ``not_processed`` disposition coexisting with forward rows is NOT a
  contradiction: it is one verdict with an extra leg whose content left
  the corpus (2006 B 12.3.4.6. split into 2012 B 12.3.1.4. *and*
  SB-10-delegated content) — surfaced via ``outside_corpus``.
- ``discontinued`` — covered transition, no row.  Forward,
  ``ProvisionDisposition`` records refine the marker: an explicit
  tombstone stays ``discontinued``; a ``not_processed`` disposition
  (content delegated outside the corpus) reads as ``no_data_yet``, not
  as a fifth state.
- ``no_data_yet`` — a neighbouring edition exists in reality but the
  transition isn't mapped (includes editions beyond the corpus window:
  the corpus edge is just an uncovered transition, not "nothing exists").
- ``endpoint`` — no neighbouring edition exists in reality: first edition
  ever (``Code.first_edition_date``) / still-current edition (newest loaded
  edition open-ended, the same distinction ``CorpusCurrency.refresh`` draws).
- ``never_in_force`` — the version ended before the first one of its provision
  that was in force.  A mapping row leads to and from versions that were in
  force, so it says nothing about this one, and the templates show no row.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import TypeAlias

from django.db.models import Exists, OuterRef, Q
from django.urls import reverse

from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EditionTransition,
    ProvisionDisposition,
    ProvisionMapping,
)
from corpus.lineage.subject_walk import in_force, version_before_move
from corpus.permalinks import provision_permalink_url
from data.regulation_citation import regulation_citation

# Direction states (template-comparable strings).
LINKED = "linked"
DISCONTINUED = "discontinued"
NO_DATA_YET = "no_data_yet"
ENDPOINT = "endpoint"
NEVER_IN_FORCE = "never_in_force"

# Disposition status → direction state.  ``not_processed`` means the
# content's fate is outside our corpus, which is exactly what the
# "not yet covered" marker says — no fifth state.
_DISPOSITION_STATE: dict[str, str] = {
    ProvisionDisposition.Status.DISCONTINUED: DISCONTINUED,
    ProvisionDisposition.Status.NOT_PROCESSED: NO_DATA_YET,
}

# Row verbs per mapping type and direction, precomputed onto each link so
# every render site (rail, permalink, viewer) words the rows identically and
# the templates stay branch-free.  The same-id continuation ("" mapping
# type) reads as "continues"; templates add "(same number)" off ``same_id``.
_FORWARD_VERBS: dict[str, str] = {
    ProvisionMapping.MappingType.RENUMBERED: "renumbered to",
    ProvisionMapping.MappingType.SPLIT: "split into",
    ProvisionMapping.MappingType.MERGED: "merged into",
    ProvisionMapping.MappingType.REPLACED: "number reused by",
    "": "continues as",
}
_BACKWARD_VERBS: dict[str, str] = {
    ProvisionMapping.MappingType.RENUMBERED: "renumbered from",
    ProvisionMapping.MappingType.SPLIT: "split from",
    ProvisionMapping.MappingType.MERGED: "merged from",
    ProvisionMapping.MappingType.REPLACED: "reuses number of",
    "": "continues from",
}


@dataclass
class LineageLink:
    """One predecessor/successor link, ready to render."""

    provision: CodeEditionProvision
    edition: CodeEdition
    url: str
    #: Version the URL points at — successor → its first version in force;
    #: predecessor → its last version in force (the one that handed off);
    #: intra-edition renumber successor → ``introduced_by_version``.
    version: int
    #: ``ProvisionMapping.MappingType`` value; ``""`` for a same-id
    #: continuation (no mapping row on a covered transition).
    mapping_type: str
    #: The target shares the bare provision number — via the same-id
    #: fallback *or* an identity-carry mapping row.  These get the
    #: "continues as/from" verbs; ``mapping_type`` tells the mechanisms apart.
    same_id: bool
    #: Intra-edition renumber row (both endpoints in this edition).
    same_edition: bool
    #: Direction-aware row phrase ("renumbered to" / "split from" / …).
    verb: str = ""
    #: Free-tier gate verdict — the target edition is outside the viewing
    #: user's scope, so render a locked upsell link, never the raw URL.
    #: Stamped by :func:`annotate_lineage_locks`, not the resolver (the
    #: resolver is user-agnostic).
    locked: bool = False
    #: ``/compare/`` URL pairing this target with the version the reader is
    #: on.  Stamped by ``corpus.lineage.compare.annotate_lineage_comparisons``, for the
    #: same reason ``locked`` is stamped rather than resolved: the resolver
    #: works from provisions and does not know which version is being read.
    #: Empty on a locked link — that row already upsells, and a second
    #: pricing link beside the first is noise.
    compare_url: str = ""
    #: The target's title, for the link text — a lineage link names a
    #: *different* provision, so the link says what that page is about
    #: (``tasks/c-lineage-anchor-text.md``).  Stamped by
    #: :func:`annotate_lineage_titles`, for the same reason ``locked`` is
    #: stamped: the title is a per-version field and this dataclass carries a
    #: version *number*.  Empty for an untitled version; every render site
    #: falls back to the id on its own.
    title: str = ""
    #: Free-text summary from CCM describing what part of the rule moved (on
    #: ``split`` and ``merged`` rows).  Rendered in a popover on the link.
    what_moved: str = ""
    #: ``True`` for a ``replaced`` mapping row — the number was reused for a
    #: different subject and is NOT a continuation.  Still rendered as a
    #: clickable link so the reader can inspect the other subject, with
    #: distinct styling and a popover stating it is not a continuation.
    is_replaced: bool = False
    #: The day of a move inside the edition; ``None`` for a link to another one.
    moved_on: date | None = None


@dataclass
class LineageDirection:
    """One direction (predecessor or successor) of a provision's lineage."""

    state: str
    links: list[LineageLink] = field(default_factory=list)
    #: The adjacent edition the marker rows talk about ("transition to
    #: OBC 2024 not yet mapped"); ``None`` at an endpoint.
    edition: CodeEdition | None = None
    #: A ``not_processed`` disposition coexists with the mapping rows: the
    #: verdict has an additional leg whose content left the corpus (e.g. a
    #: split where one leg went to a supplementary standard).  Templates
    #: render an extra non-link leg row after the links.
    outside_corpus: bool = False
    #: Where the out-of-corpus content went, when the disposition names it
    #: ("SB-10"); "" when unknown.  Set alongside ``outside_corpus`` AND on
    #: a ``not_processed``-only ``no_data_yet`` direction, so the markers
    #: can read "…moved to SB-10, not yet covered" instead of the generic
    #: wording.
    outside_reference: str = ""
    #: ``True`` when the rule was discontinued *inside* the current edition
    #: (an intra-edition ``ProvisionDisposition``), rather than at the next
    #: edition boundary.
    same_edition_discontinued: bool = False
    #: Citation of the amending regulation/clause that discontinued this rule
    #: inside the edition (e.g. ``"O. Reg. 205/08, s. 12"``), when known.
    discontinued_by_label: str = ""
    #: Link to the amending regulation detail page, when known.
    discontinued_by_url: str = ""
    #: Effective date of the intra-edition discontinuation, when known.
    discontinued_on: date | None = None


@dataclass
class Lineage:
    predecessors: LineageDirection
    successors: LineageDirection


#: Per-direction resolution plan from the first pass:
#: (state, mapping rows, adjacent edition, intra-edition disposition if any).
_Plan: TypeAlias = tuple[
    str, list[ProvisionMapping], CodeEdition | None, ProvisionDisposition | None
]


def _amendment_citation(
    version: CodeEditionProvisionVersion | None,
) -> tuple[str, str, date | None]:
    """Return ``(label, url, effective_date)`` for the amendment introducing ``version``."""
    if version is None:
        return "", "", None
    reg_clause = version.source_reg_clause
    reg = version.source_regulation
    if reg is None:
        return "", "", version.effective_date
    label = regulation_citation(reg.reg_id)
    if reg_clause is not None and reg_clause.reg_clause_id:
        label = f"{label}, s. {reg_clause.reg_clause_id}"
    url = reverse("web:regulation_detail", args=[reg.pk])
    return label, url, version.effective_date


def resolve_lineage(
    targets: Iterable[CodeEditionProvisionVersion | CodeEditionProvision],
) -> dict[int, Lineage]:
    """Resolve lineage for a batch of versions (or provisions) in a fixed number of queries.

    Returns ``{target.pk: Lineage}``.  When given ``CodeEditionProvisionVersion``
    instances, each version is scoped to its subject's stay at that provision
    number: backward links show the intra-edition move that brought the subject
    to this number (or the cross-edition predecessor if it started at v0);
    forward links show the intra-edition move or discontinuation that ended its
    stay (or the cross-edition successor if it lasted to the end of the edition).

    When given bare ``CodeEditionProvision`` instances (legacy callers/tests),
    each provision is resolved at its latest version.
    """
    target_list = list(targets)
    if not target_list:
        return {}

    version_targets: dict[int, CodeEditionProvisionVersion] = {}
    prov_only_pks: set[int] = set()
    provisions_by_pk: dict[int, CodeEditionProvision] = {}
    for item in target_list:
        if isinstance(item, CodeEditionProvisionVersion):
            version_targets[item.pk] = item
            provisions_by_pk[item.provision_id] = item.provision
        else:
            prov_only_pks.add(item.pk)
            provisions_by_pk[item.pk] = item

    edition_pks = {p.edition_id for p in provisions_by_pk.values()}
    code_ids = set(
        CodeEdition.objects.filter(pk__in=edition_pks).values_list("code_id", flat=True)
    )

    # All real editions of the involved codes, in chain order — adjacency is
    # position in this list.  Restricted to editions that actually carry
    # provisions: the shared code_editions table also holds search-metadata-
    # only editions (OBC_2012_v05, OBC_2024, …) with no provision data.
    editions_by_code: dict[int, list[CodeEdition]] = defaultdict(list)
    editions_by_pk: dict[int, CodeEdition] = {}
    for edition in (
        CodeEdition.objects.filter(
            Exists(CodeEditionProvision.objects.filter(edition_id=OuterRef("pk"))),
            code_id__in=code_ids,
        )
        .select_related("code")
        .order_by("effective_date", "year", "edition_id")
    ):
        editions_by_code[edition.code_id].append(edition)
        editions_by_pk[edition.pk] = edition

    neighbours: dict[int, tuple[CodeEdition | None, CodeEdition | None]] = {}
    for chain in editions_by_code.values():
        for i, edition in enumerate(chain):
            prev_ed = chain[i - 1] if i > 0 else None
            next_ed = chain[i + 1] if i < len(chain) - 1 else None
            neighbours[edition.pk] = (prev_ed, next_ed)

    covered: set[tuple[int, int]] = set(
        EditionTransition.objects.filter(
            old_edition__code_id__in=code_ids
        ).values_list("old_edition_id", "new_edition_id")
    )

    pred_intra: dict[int, list[ProvisionMapping]] = defaultdict(list)
    pred_cross: dict[int, list[ProvisionMapping]] = defaultdict(list)
    succ_intra: dict[int, list[ProvisionMapping]] = defaultdict(list)
    succ_cross: dict[int, list[ProvisionMapping]] = defaultdict(list)
    related_prov_pks: set[int] = set(provisions_by_pk)
    for mapping in (
        ProvisionMapping.objects.filter(
            Q(old_provision_id__in=provisions_by_pk)
            | Q(new_provision_id__in=provisions_by_pk)
        )
        .select_related("old_provision", "new_provision", "introduced_by_version")
    ):
        same_ed = mapping.old_provision.edition_id == mapping.new_provision.edition_id
        if mapping.old_provision_id in provisions_by_pk:
            (succ_intra if same_ed else succ_cross)[mapping.old_provision_id].append(mapping)
            related_prov_pks.add(mapping.new_provision_id)
        if mapping.new_provision_id in provisions_by_pk:
            (pred_intra if same_ed else pred_cross)[mapping.new_provision_id].append(mapping)
            related_prov_pks.add(mapping.old_provision_id)

    # Dispositions (both cross-edition and intra-edition), one query for the batch.
    cross_dispositions: dict[tuple[int, int], tuple[str, str]] = {}
    intra_dispositions: dict[int, list[ProvisionDisposition]] = defaultdict(list)
    for disp in (
        ProvisionDisposition.objects.filter(provision_id__in=set(provisions_by_pk))
        .select_related(
            "provision",
            "introduced_by_version",
        )
        .prefetch_related(
            "introduced_by_version__contributing_reg_clauses__regulation",
        )
    ):
        if disp.provision.edition_id == disp.new_edition_id:
            intra_dispositions[disp.provision_id].append(disp)
        else:
            cross_dispositions[(disp.provision_id, disp.new_edition_id)] = (
                disp.status,
                disp.target_reference,
            )

    # Version chains for every involved provision (targets + link endpoints), one query.
    chains: dict[int, list[CodeEditionProvisionVersion]] = defaultdict(list)
    for ver in (
        CodeEditionProvisionVersion.objects.filter(provision_id__in=related_prov_pks)
        .only("id", "provision_id", "version", "effective_date", "ineffective_date", "revoked")
        .order_by("version")
    ):
        chains[ver.provision_id].append(ver)

    def _cross_plan(
        prov: CodeEditionProvision, rows: list[ProvisionMapping], *, forward: bool
    ) -> _Plan:
        edition = editions_by_pk[prov.edition_id]
        prev_ed, next_ed = neighbours[edition.pk]
        adjacent = next_ed if forward else prev_ed
        if rows:
            return (LINKED, rows, adjacent, None)
        if adjacent is None:
            if forward:
                state = ENDPOINT if edition.ineffective_date is None else NO_DATA_YET
            else:
                first = edition.code.first_edition_date
                state = ENDPOINT if first and edition.effective_date == first else NO_DATA_YET
            return (state, [], None, None)
        key = (edition.pk, adjacent.pk) if forward else (adjacent.pk, edition.pk)
        if key not in covered:
            return (NO_DATA_YET, [], adjacent, None)
        return (DISCONTINUED, [], adjacent, None)

    def _applied_to_nobody(
        prov: CodeEditionProvision, version: CodeEditionProvisionVersion | None
    ) -> bool:
        """The version ended before the first one of its provision in force."""
        governed = in_force(chains.get(prov.pk, ()))
        return bool(version and governed and version.version < governed[0].version)

    def _ended_here(
        prov: CodeEditionProvision, version: CodeEditionProvisionVersion
    ) -> bool:
        """The version only records that the text ended, or left this number.

        It starts on the day of that event, and not before it.  A row that comes
        in with the version says that the number has a new subject.
        """
        return version.revoked or (
            any(
                d.introduced_by_version_id == version.pk
                for d in intra_dispositions.get(prov.pk, ())
            )
            and not any(
                r.introduced_by_version_id == version.pk for r in pred_intra.get(prov.pk, ())
            )
        )

    def _plan_backward(
        prov: CodeEditionProvision, version: CodeEditionProvisionVersion | None
    ) -> _Plan:
        edition = editions_by_pk[prov.edition_id]
        if _applied_to_nobody(prov, version):
            return (NEVER_IN_FORCE, [], None, None)
        intra_rows = [
            r for r in pred_intra.get(prov.pk, ())
            if r.introduced_by_version is not None
            and (version is None or r.introduced_by_version.version <= version.version)
        ]
        if intra_rows:
            arr_version = max(r.introduced_by_version.version for r in intra_rows)  # type: ignore[union-attr]
            at_arr = [
                r for r in intra_rows
                if r.introduced_by_version is not None
                and r.introduced_by_version.version == arr_version
            ]
            return (LINKED, at_arr, edition, None)
        return _cross_plan(prov, pred_cross.get(prov.pk, []), forward=False)

    def _plan_forward(
        prov: CodeEditionProvision, version: CodeEditionProvisionVersion | None
    ) -> _Plan:
        edition = editions_by_pk[prov.edition_id]
        if _applied_to_nobody(prov, version):
            return (NEVER_IN_FORCE, [], None, None)
        if version is not None:
            since = version.effective_date
            if _ended_here(prov, version):
                since -= timedelta(days=1)
            out_maps = [
                r for r in succ_intra.get(prov.pk, ())
                if r.introduced_by_version is not None
                and r.introduced_by_version.effective_date > since
            ]
            out_disps = [
                d for d in intra_dispositions.get(prov.pk, ())
                if d.introduced_by_version is not None
                and d.introduced_by_version.effective_date > since
            ]
        else:
            out_maps = [
                r for r in succ_intra.get(prov.pk, ())
                if r.introduced_by_version is not None
            ]
            out_disps = [
                d for d in intra_dispositions.get(prov.pk, ())
                if d.introduced_by_version is not None
            ]

        event_dates = [
            r.introduced_by_version.effective_date  # type: ignore[union-attr]
            for r in out_maps
        ] + [
            d.introduced_by_version.effective_date  # type: ignore[union-attr]
            for d in out_disps
        ]
        if event_dates:
            earliest = min(event_dates)
            maps_at = [
                r for r in out_maps
                if r.introduced_by_version is not None
                and r.introduced_by_version.effective_date == earliest
            ]
            disps_at = [
                d for d in out_disps
                if d.introduced_by_version is not None
                and d.introduced_by_version.effective_date == earliest
            ]
            if disps_at:
                return (DISCONTINUED, maps_at, edition, disps_at[0])
            return (LINKED, maps_at, edition, None)
        return _cross_plan(prov, succ_cross.get(prov.pk, []), forward=True)

    def _link(
        target: CodeEditionProvision,
        *,
        forward: bool,
        mapping: ProvisionMapping | None,
    ) -> LineageLink:
        edition = editions_by_pk[target.edition_id]
        target_chain = chains.get(target.pk, ())
        governed = in_force(target_chain) or target_chain
        first = governed[0].version if governed else 0
        last = governed[-1].version if governed else 0
        same_edition = bool(
            mapping and mapping.old_provision.edition_id == mapping.new_provision.edition_id
        )
        if not forward:
            if same_edition and mapping and mapping.introduced_by_version is not None:
                prev_v = version_before_move(
                    target_chain, mapping.introduced_by_version.effective_date
                )
                version = prev_v.version if prev_v is not None else last
            else:
                version = last
        elif same_edition and mapping and mapping.introduced_by_version is not None:
            version = mapping.introduced_by_version.version
        else:
            version = first
        mapping_type = mapping.mapping_type if mapping else ""
        same_id = mapping is None or (
            mapping.old_provision.provision_id == mapping.new_provision.provision_id
        )
        is_replaced = mapping_type == ProvisionMapping.MappingType.REPLACED
        verbs = _FORWARD_VERBS if forward else _BACKWARD_VERBS
        verb = verbs.get(mapping_type, verbs[""])
        if same_id and mapping_type == ProvisionMapping.MappingType.RENUMBERED:
            verb = verbs[""]
        return LineageLink(
            provision=target,
            edition=edition,
            url=provision_permalink_url(
                edition.code_name, target.division, target.provision_id, version
            ),
            version=version,
            mapping_type=mapping_type,
            same_id=same_id,
            same_edition=same_edition,
            verb=verb,
            what_moved=mapping.what_moved if mapping else "",
            is_replaced=is_replaced,
            moved_on=(
                mapping.introduced_by_version.effective_date
                if same_edition and mapping and mapping.introduced_by_version else None
            ),
        )

    def _build_direction(
        prov: CodeEditionProvision, plan: _Plan, *, forward: bool
    ) -> LineageDirection:
        state, rows, adjacent, intra_disp = plan
        links = [
            _link(
                row.new_provision if forward else row.old_provision,
                forward=forward,
                mapping=row,
            )
            for row in rows
        ]
        # Non-replaced links first, then replaced links, sorted by division/id.
        links.sort(key=lambda li: (li.is_replaced, li.provision.division, li.provision.provision_id))

        if intra_disp is not None:
            label, url, disc_date = _amendment_citation(intra_disp.introduced_by_version)
            return LineageDirection(
                state=DISCONTINUED,
                links=links,
                edition=adjacent,
                same_edition_discontinued=True,
                discontinued_by_label=label,
                discontinued_by_url=url,
                discontinued_on=disc_date,
            )

        if links:
            disposition = (
                cross_dispositions.get((prov.pk, adjacent.pk))
                if forward and adjacent is not None and adjacent.pk != prov.edition_id
                else None
            )
            outside_corpus = bool(
                disposition
                and disposition[0] == ProvisionDisposition.Status.NOT_PROCESSED
            )
            return LineageDirection(
                state=LINKED,
                links=links,
                edition=adjacent,
                outside_corpus=outside_corpus,
                outside_reference=disposition[1] if outside_corpus and disposition else "",
            )

        outside_reference = ""
        if forward and state == DISCONTINUED and adjacent is not None:
            disposition = cross_dispositions.get((prov.pk, adjacent.pk))
            if disposition is not None:
                status, reference = disposition
                state = _DISPOSITION_STATE.get(status, NO_DATA_YET)
                if status == ProvisionDisposition.Status.NOT_PROCESSED:
                    outside_reference = reference
        return LineageDirection(
            state=state, edition=adjacent, outside_reference=outside_reference
        )

    result: dict[int, Lineage] = {}
    for pk, ver in version_targets.items():
        prov = ver.provision
        pred_plan = _plan_backward(prov, ver)
        succ_plan = _plan_forward(prov, ver)
        result[pk] = Lineage(
            predecessors=_build_direction(prov, pred_plan, forward=False),
            successors=_build_direction(prov, succ_plan, forward=True),
        )
    for pk in prov_only_pks:
        prov = provisions_by_pk[pk]
        prov_chain = chains.get(pk, ())
        latest = prov_chain[-1] if prov_chain else None
        pred_plan = _plan_backward(prov, latest)
        succ_plan = _plan_forward(prov, latest)
        result[pk] = Lineage(
            predecessors=_build_direction(prov, pred_plan, forward=False),
            successors=_build_direction(prov, succ_plan, forward=True),
        )
    return result


def annotate_lineage_locks(
    lineages: Iterable[Lineage],
    may_read: Callable[[str], bool],
) -> None:
    """Stamp the free-tier gate verdict on every link, in place.

    Lineage links are inherently cross-edition, so a link's target can sit
    outside the viewing user's scope even when the source provision is in
    scope.  Locked links render as an upsell to pricing, never a raw URL
    that 403s after click-through (the permalink view's teaser is only the
    backstop).  Inert (everything unlocked) while gating is disabled.
    """
    for lineage in lineages:
        for direction in (lineage.predecessors, lineage.successors):
            for link in direction.links:
                link.locked = not may_read(link.edition.code_name)


def annotate_lineage_titles(lineages: Iterable[Lineage]) -> None:
    """Stamp each link's target title on it, in place.

    A lineage link names a provision *other* than the one being read, so its
    text says what the target page is about (``tasks/c-lineage-anchor-text.md``).
    The resolver cannot supply it: the resolver works from provisions and
    carries a version *number*, while the title is a per-version field.

    The title comes from the version the link points at, never the target's
    latest — an amendment can retitle a provision, and a link that names the
    page differently from the page's own heading is the failure this rule
    exists to stop.  One query for every link on the page, in the manner of
    :func:`annotate_lineage_locks`.
    """
    links = [
        link
        for lineage in lineages
        for direction in (lineage.predecessors, lineage.successors)
        for link in direction.links
    ]
    if not links:
        return
    titles = {
        (provision_pk, version): title
        for provision_pk, version, title in (
            CodeEditionProvisionVersion.objects
            .filter(provision_id__in={link.provision.pk for link in links})
            .values_list("provision_id", "version", "title")
        )
        if title
    }
    for link in links:
        link.title = titles.get((link.provision.pk, link.version), "")
