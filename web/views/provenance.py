"""Shared provenance, edition-root, and locked-edition helpers for views."""

from typing import Any

from django.db.models import Prefetch, prefetch_related_objects
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.access import edition_gate
from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    EngagementEvent,
    natural_provision_key,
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
from corpus.seo import TITLE_SUFFIX
from corpus.verification.verification import base_input, build_rail
from search.formatters.formatters import (
    provenance_lines,
    replacement_commencement,
    select_commencement_record,
)
from telemetry.events import record_event


def edition_roots(edition: CodeEdition) -> list[CodeEditionProvision]:
    """The top of one edition's structure, in reading order.

    A root is a provision with no parent.  What that *is* differs by edition
    and the difference is real, not a defect: OBC 2006 and 2012 carry a
    division-level provision (``A`` / ``B`` / ``C``) that owns the parts,
    while OBC 1997 has no division at all and its twelve parts are the roots.
    So this returns divisions for one edition and parts for another, and the
    ladder above it must not assume which.

    Provisions with a blank ``level`` are excluded.  Six of them exist in
    OBC 2012 Division B (``Table-1.3.1.2.``, ``3.2.4.22(13)`` and four more):
    no parent, no children, no level.  They are loose rows rather than a rung
    of the structure, and listing them beside A, B and C would say the corpus
    has nine divisions.  They are unreachable by navigation either way — a
    CCM question, not one this page can answer.
    """
    roots = (
        CodeEditionProvision.objects
        .filter(edition=edition, parent__isnull=True)
        .exclude(level="")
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
    )
    return sorted(roots, key=lambda p: (p.division, natural_provision_key(p.provision_id)))


def provenance_result(
    matched: CodeEditionProvision,
    target_version: CodeEditionProvisionVersion,
    code_name: str,
    division: str,
    provision_id: str,
    user: Any = None,
) -> dict[str, Any]:
    """The ``result`` shape the search provenance banner expects.

    Mirrors the subset of ``search.formatters.formatters._format_single_result`` the
    ``_provenance_banner.html`` partial reads — version, amending clause,
    base regulation, full chain, next version, and lineage rows — so the
    permalink can reuse the same banner.  ``band`` is None (no query date
    here), which the partial already treats as "no query-date rail /
    coverage cell".  ``user`` feeds the free-tier gate on lineage links.
    """
    # Each version of the chain reads the regulations of the edition and its
    # contributing reg clauses (apply_order-ordered through set).
    #
    # One provision object holds all of it.  ``target_version`` came from its own
    # query, so without the next line it loads a second copy of the provision,
    # and each property below reads the versions and the clauses again.
    target_version.provision = matched
    clauses = Prefetch(
        "codeeditionprovisionversionregclause_set",
        queryset=CodeEditionProvisionVersionRegClause.objects.select_related(
            "reg_clause__regulation"
        ),
    )
    prefetch_related_objects([matched], "edition__regulations")
    prefetch_related_objects([matched], Prefetch(
        "versions",
        queryset=CodeEditionProvisionVersion.objects.defer(
            "html", "page_images", "keyword_counts", "title_keyword_counts", "notes"
        ).prefetch_related(clauses),
    ))
    prefetch_related_objects([target_version], clauses)
    chain = sorted(matched.versions.all(), key=lambda v: v.version)
    # The provision's own base reg: edition base for a base original, the
    # introducing amendment for an amend-add-created provision (see
    # CodeEditionProvision.origin_regulation).
    base_regulation = matched.origin_regulation
    enacting_regulation = target_version.enacting_regulation
    is_added = target_version.is_added_origin
    reg_clause = target_version.source_reg_clause
    next_version = next(
        (v for v in chain if v.version > target_version.version), None
    )
    # The amendment chain, for the Reference citation.  It names the provision
    # itself with the shared pinpoint helper and prints these lines underneath.
    chain_lines = provenance_lines(
        version=target_version,
        most_recent_reg_clause=reg_clause,
        base_regulation=enacting_regulation,
        next_version=next_version,
        is_added=is_added,
    )
    next_reg_clause = next_version.source_reg_clause if next_version else None
    lineage = resolve_lineage([target_version])[target_version.pk]
    annotate_lineage_locks([lineage], edition_gate(user))
    annotate_lineage_titles([lineage])
    # Commencement proof for both band edges, mirroring
    # search.formatters.formatters._format_single_result: a base version's From falls back
    # to the base regulation's own schedule, and an edition-final version's
    # Until falls back to the replacing edition's base regulation.
    from_commencement = reg_clause.commencement if reg_clause else None
    if from_commencement is None and reg_clause is None and enacting_regulation is not None:
        from_commencement = select_commencement_record(
            enacting_regulation.commencement,
            provision_id,
            division,
            target_version.effective_date,
        )
    until_commencement = next_reg_clause.commencement if next_reg_clause else None
    until_commencement_date = next_version.effective_date if next_version else None
    if (
        until_commencement is None
        and next_version is None
        and target_version.ineffective_date is not None
    ):
        until_commencement = replacement_commencement(
            matched.edition,
            provision_id,
            division,
            target_version.ineffective_date,
        )
        until_commencement_date = (
            target_version.ineffective_date if until_commencement else None
        )
    annotate_lineage_comparisons(
        target_version, lineage.predecessors, lineage.successors,
    )
    # ``next_version`` is not in ``chain`` — the chain is what has happened,
    # and the next version has not yet.  It still deserves a compare link: "what
    # is about to change" is the same question as "what changed", asked early.
    annotate_chain_comparisons(
        target_version,
        [*chain, next_version] if next_version is not None else chain,
    )
    return {
        "version": target_version,
        "reg_clause": reg_clause,
        "is_base": reg_clause is None and target_version.revision is None,
        "is_added": is_added,
        "base_regulation": base_regulation,
        "next_version": next_version,
        "lineage_predecessors": lineage.predecessors,
        "lineage_successors": lineage.successors,
        # The comparison "Compare versions" opens.  Same ladder the search
        # results use, over the keys just above — never a second definition
        # of what a prepared pair is.  ``annotate_lineage_comparisons`` runs
        # just before the return, so the lineage rows carry their own
        # cross-edition comparisons too.
        "compare_pair": prepared_pair(
            version=target_version,
            chain=chain or [target_version],
            predecessors=lineage.predecessors,
            successors=lineage.successors,
        ),
        "from_commencement": from_commencement,
        "until_commencement": until_commencement,
        "until_commencement_date": until_commencement_date,
        "amendment_chain": chain,
        "provenance_lines": chain_lines,
        # Attestation rail. The permalink has no user query date, so it reads the
        # rail at this version's own commencement (the direct replacement for the
        # old "as it read [date]" line) — verification status at its From. The base
        # regulation is added as the enactment origin.
        "rail": build_rail(
            target_version,
            target_version.effective_date,
            timezone.localdate(),
            base=base_input(enacting_regulation),
        ),
        # Provision identity, so the banner can build per-version permalinks
        # (same keys the search formatter supplies: code_edition/division/id).
        "code_edition": code_name,
        "division": division,
        "id": provision_id,
    }


def locked_edition_response(
    request: HttpRequest, edition: CodeEdition, *, surface: str
) -> HttpResponse:
    """A 403 teaser page for content outside the user's free-tier scope.

    Gating happens *after* the object lookup so the page can name the
    edition; a free user following a cross-edition link sees what exists
    and how to unlock it, never a bare 403 or a silent 404.

    Records a ``locked_content_view`` on the way out.  This is the single
    choke point for the three gated page views, so every refusal is captured
    here rather than at each call site — a new gated view gets the signal by
    using this helper.  ``surface`` says which view refused; the caller must
    pass it since the helper can't tell.

    The page carries a **generic** social card.  It names the edition and says
    the edition is Pro content, and it names no provision, so a forwarded link
    cannot promise a text it will not deliver.  The first design emitted no
    card at all, which read worse than an upsell: a link with no card arrives
    in Slack as a bare URL, which looks broken, and looking broken is the
    failure the card exists to prevent.
    """
    edition_name = f"{edition.code.code} {edition.edition_id}".strip()
    record_event(
        request,
        event_type=EngagementEvent.EventType.LOCKED_CONTENT_VIEW,
        object_type="CodeEdition",
        object_id=edition.pk,
        search_id=request.GET.get("search_id"),
        context={
            "surface": surface,
            "code_edition": edition.code_name,
            "path": request.path,
        },
    )
    return render(
        request,
        "locked_edition.html",
        {
            "edition": edition,
            "edition_display_name": edition_name,
            "meta_title": f"{edition_name} — Pro content{TITLE_SUFFIX}",
            "social_title": f"{edition_name} is Pro content on CodeChronicle",
            "meta_description": (
                f"{edition_name} is part of the Pro plan. The free plan covers "
                "the Ontario Building Code 2006 in full, with its amendment "
                "history."
            ),
        },
        status=403,
    )
