"""Code-viewer / edition-browser HTMX partial views."""

from datetime import date
from typing import Any

from django.db.models import F, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from accounts.access import edition_allowed, edition_gate
from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EngagementEvent,
)
from corpus.code_names import format_code_display_name, get_code_display_name
from corpus.lineage.provision_lineage import (
    LineageDirection,
    annotate_lineage_locks,
    annotate_lineage_titles,
    resolve_lineage,
)
from corpus.permit_check import annotate_permit_lines
from corpus.subtrees import contents_view, walk_subtree
from search.formatters.formatters import code_order_key, highlight_terms
from telemetry.events import record_event
from telemetry.reading_ledger import record_versions


def _query_value(request: HttpRequest, key: str) -> str:
    value = request.GET.get(key)
    return value if isinstance(value, str) else ""


def _lineage_nav_direction(direction: LineageDirection) -> dict[str, Any]:
    """Shape one lineage direction for the viewer nav partial.

    Linked rows become in-viewer load buttons, so each entry carries the
    ``data-edition-result`` payload fields (id/title/code/
    code_display_name/division — query_date/query_code are re-stamped by
    the click handler); marker states pass through as ``state`` +
    ``edition_label``.
    """
    links = []
    for link in direction.links:
        target = link.provision
        links.append({
            "verb": link.verb,
            "same_id": link.same_id,
            "same_edition": link.same_edition,
            "locked": link.locked,
            "what_moved": link.what_moved,
            "is_replaced": link.is_replaced,
            "edition_label": f"{link.edition.code.code} {link.edition.edition_id}",
            "id": target.provision_id,
            "title": link.title or target.provision_id,
            "code": link.edition.code_name,
            "code_display_name": (
                f"{format_code_display_name(link.edition.code.code, link.edition.code.display_name)} "
                f"{link.edition.edition_id}"
            ).strip(),
            "division": target.division,
        })
    return {
        "state": direction.state,
        "edition_label": (
            f"{direction.edition.code.code} {direction.edition.edition_id}"
            if direction.edition else ""
        ),
        "links": links,
        "outside_corpus": direction.outside_corpus,
        "outside_reference": direction.outside_reference,
        "same_edition_discontinued": direction.same_edition_discontinued,
        "discontinued_by_label": direction.discontinued_by_label,
        "discontinued_by_url": direction.discontinued_by_url,
    }


def viewer_edition_nav(request: HttpRequest) -> HttpResponse:
    """HTMX partial: provision lineage rows for the client-side viewer overlay.

    The old prev/next-edition buttons guessed a same-id equivalent in the
    adjacent edition; these rows come from the lineage resolver instead
    (mapping rows > dispositions > same-id fallback on covered transitions
    — ``corpus.lineage.provision_lineage``).  Linked rows keep the in-viewer load
    behaviour via the ``data-edition-result`` payload; rows whose target
    edition is outside the user's free-tier scope render as a locked
    upsell to pricing (teaser, not omission).
    """
    code = _query_value(request, "code")
    # Accept new-style ``provision_id`` and legacy ``node_id`` for the
    # rollout window; the underlying value is the same.
    node_id = (
        _query_value(request, "provision_id")
        or _query_value(request, "node_id")
    )
    query_date = _query_value(request, "query_date")
    query_code = _query_value(request, "query_code")
    division = _query_value(request, "division")

    if code and not edition_allowed(request.user, code):
        return render(
            request,
            "partials/_viewer_edition_nav.html",
            {
                "predecessors": None,
                "successors": None,
                "query_date": query_date,
                "query_code": query_code,
            },
        )

    matched = None
    if code and "_" in code and node_id:
        system_code, edition_id = code.split("_", 1)
        matched = (
            CodeEditionProvision.objects
            .filter(
                edition__code__code=system_code,
                edition__edition_id=edition_id,
                division=division or "",
                provision_id=node_id,
            )
            .first()
        )

    predecessors = None
    successors = None
    if matched is not None:
        base_versions = matched.versions.select_related(
            "provision__edition__code"
        ).only(
            "id",
            "provision_id",
            "version",
            "effective_date",
            "ineffective_date",
            "revoked",
            "provision__id",
            "provision__provision_id",
            "provision__division",
            "provision__edition__id",
            "provision__edition__edition_id",
            "provision__edition__code__id",
            "provision__edition__code__code",
        )
        target_ver = None
        if query_date:
            try:
                parsed_day = date.fromisoformat(query_date)
                target_ver = (
                    base_versions.filter(effective_date__lte=parsed_day)
                    .filter(
                        Q(ineffective_date__isnull=True)
                        | Q(ineffective_date__gt=parsed_day)
                    )
                    .order_by("version")
                    .first()
                )
            except ValueError:
                target_ver = None
        if target_ver is None:
            target_ver = base_versions.order_by("-version").first()
        lineage_target = target_ver if target_ver is not None else matched
        lineage = resolve_lineage([lineage_target])[lineage_target.pk]
        annotate_lineage_locks([lineage], edition_gate(request.user))
        # Titles come from the annotator, which reads each link's *own*
        # version rather than the target's latest.  This view used to take
        # the latest title; a title can change between versions, so the two
        # disagree, and the link must name the page it opens.
        annotate_lineage_titles([lineage])
        predecessors = _lineage_nav_direction(lineage.predecessors)
        successors = _lineage_nav_direction(lineage.successors)

    return render(
        request,
        "partials/_viewer_edition_nav.html",
        {
            "predecessors": predecessors,
            "successors": successors,
            "query_date": query_date,
            "query_code": query_code,
        },
    )


def viewer_edition_dates(request: HttpRequest) -> HttpResponse:
    """HTMX partial: edition date range and lingering validity for browse context."""
    code = _query_value(request, "code")
    query_date = _query_value(request, "query_date")

    edition_info: dict[str, Any] = {}
    if code and "_" in code:
        system_code, edition_id = code.split("_", 1)
        edition = (
            CodeEdition.objects.select_related("code")
            .filter(code__code=system_code, edition_id=edition_id)
            .first()
        )
        if edition:
            edition_info["effective_date"] = edition.effective_date.isoformat()
            edition_info["ineffective_date"] = (
                edition.ineffective_date.isoformat()
                if edition.ineffective_date else None
            )
            edition_info["code_name"] = code
            edition_info["code_display_name"] = (
                f"{format_code_display_name(edition.code.code, edition.code.display_name)} "
                f"{edition.edition_id}"
            ).strip()

            # Lingering-validity / transitions: any edition of the same
            # code whose in-force window overlaps this edition's.  Per
            # the new provenance schema, transitions are version
            # overlaps — we surface the edition-level overlap here and
            # let the search view render per-provision transition prose
            # from CodeEditionProvisionVersion.transition_provision.
            transitions = []
            this_start = edition.effective_date
            this_end = edition.ineffective_date
            overlapping = (
                CodeEdition.objects.select_related("code")
                .filter(code=edition.code)
                .exclude(pk=edition.pk)
                .filter(effective_date__lt=(this_end or date.max))
                .filter(
                    Q(ineffective_date__isnull=True)
                    | Q(ineffective_date__gt=this_start)
                )
                # Stable order so the rendered transitions list doesn't
                # reshuffle between identical requests (DB heap order otherwise).
                .order_by("effective_date", "edition_id")
            )
            for other in overlapping:
                other_start = max(this_start, other.effective_date)
                other_end_candidates = [d for d in (this_end, other.ineffective_date) if d]
                other_end = min(other_end_candidates) if other_end_candidates else None
                transitions.append({
                    "old_edition": (
                        code if this_start <= other.effective_date else other.code_name
                    ),
                    "new_edition": (
                        other.code_name if this_start <= other.effective_date else code
                    ),
                    "overlap_start": other_start.isoformat(),
                    "overlap_end": other_end.isoformat() if other_end else None,
                    "transition_type": "edition overlap",
                })
            edition_info["transitions"] = transitions

    return render(
        request,
        "partials/_viewer_edition_dates.html",
        {"edition": edition_info, "query_date": query_date},
    )


def _parse_query_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def in_force_versions(
    provisions: Any, query_date: date,
) -> list[CodeEditionProvisionVersion]:
    """Return the in-force versions for each provision at ``query_date``.

    Filters out the contract's zero-width "as-filed but superseded same
    day" emissions (``ineffective_date == effective_date``) — those are
    legal in the JSON but never apply.
    """
    versions = (
        CodeEditionProvisionVersion.objects
        .filter(provision__in=provisions)
        .filter(effective_date__lte=query_date)
        .filter(
            Q(ineffective_date__isnull=True)
            | Q(ineffective_date__gt=query_date)
        )
        .exclude(ineffective_date=F("effective_date"))
        .select_related("provision", "transition_provision__provision")
        .prefetch_related("tables", "contributing_reg_clauses__regulation")
        .order_by("provision_id", "version")
    )
    return list(versions)


def viewer_section_content(request: HttpRequest) -> HttpResponse:
    """HTMX partial: provision content for the viewer overlay.

    Reads the provenance schema: emits the in-force
    ``CodeEditionProvisionVersion`` rows for the provision's parent
    subtree at ``query_date``.  URL parameters: ``code`` (e.g. "OBC"),
    ``edition_id`` (e.g. "1997"), ``division``, ``provision_id``,
    ``query_date`` (default: today).
    """
    code = _query_value(request, "code")
    edition_id = _query_value(request, "edition_id")
    division = _query_value(request, "division")
    provision_id = _query_value(request, "provision_id")
    query_date = _parse_query_date(_query_value(request, "query_date")) or date.today()
    match_terms = [t for t in _query_value(request, "keywords").split(",") if t.strip()]

    empty_ctx = {
        "sections": [],
        "active_provision_id": provision_id,
        "transition_active": False,
    }
    if not code or not edition_id or not provision_id:
        return render(request, "partials/_viewer_section_content.html", empty_ctx)

    # Free-tier gate: provision content from an edition outside the user's
    # scope renders as a locked teaser instead of the text.  The refusal is
    # recorded as a locked_content_view — the user asked for this provision by
    # name and was turned away, which is the conversion signal, not a non-event.
    # Guarded on HX-Request for the same reason the view capture below is: only
    # a genuine drill-in counts, not a crawler or a refreshed URL.
    if not edition_allowed(request.user, f"{code}_{edition_id}"):
        if request.headers.get("HX-Request"):
            record_event(
                request,
                event_type=EngagementEvent.EventType.LOCKED_CONTENT_VIEW,
                object_type="CodeEditionProvision",
                search_id=request.GET.get("search_id"),
                context={
                    "surface": "search_viewer",
                    "code_edition": f"{code}_{edition_id}",
                    "provision_id": provision_id,
                    "division": division,
                },
            )
        return render(
            request,
            "partials/_viewer_section_content.html",
            {
                **empty_ctx,
                "locked_edition_name": f"{get_code_display_name(code)} {edition_id}".strip(),
            },
        )

    matched = (
        CodeEditionProvision.objects
        .select_related("parent", "edition__code")
        .filter(
            edition__code__code=code,
            edition__edition_id=edition_id,
            division=division or "",
            provision_id=provision_id,
        )
        .first()
    )
    if matched is None:
        return render(request, "partials/_viewer_section_content.html", empty_ctx)

    # Subtree root: the provision's parent so we render siblings + descendants.
    # When the provision is top-level, render itself + descendants.
    #
    # Bounded, like the permalink and by the same number.  This walk used to
    # have no limit at all, and a search result is not always a leaf article:
    # the candidate query does not exclude a version with an empty body, and
    # BM25F scores the title as its own field, so a part or a section can be
    # the match.  Its parent's subtree is then the 1,339-provision, 1.9 MB
    # render that ``CONTENTS_THRESHOLD`` exists to prevent — delivered inline,
    # with every body highlighted, on the one surface that had no cap.
    #
    # The context narrows before the panel changes character.  The parent is
    # here to give the match its siblings, but the reader searched for one
    # provision and must still be shown it, so the overlay gives up the
    # siblings first.  Only when the match's *own* subtree is too big does the
    # panel become a table of contents — the permalink's behaviour, from the
    # permalink's builder, so a reader who meets the contents of Part 9 here
    # and again on its own page meets one list.
    #
    # ``subtree_root`` moves with the walk.  The section list below descends
    # from it, and a root naming a provision no longer in ``all_provisions``
    # renders an empty panel.
    subtree_root = matched.parent or matched
    all_provisions, oversized = walk_subtree(
        subtree_root, edition=matched.edition, division=matched.division
    )
    if oversized and subtree_root.pk != matched.pk:
        subtree_root = matched
        all_provisions, oversized = walk_subtree(
            matched, edition=matched.edition, division=matched.division
        )
    if oversized:
        subtree_root = matched
        all_provisions = [matched]

    versions = in_force_versions(all_provisions, query_date)

    # Highlight the parsed query keywords in each in-force version body
    # (parity with the results-card highlight in search.formatters.formatters). Mutates the
    # in-memory html field only — these instances are never saved.
    if match_terms:
        for v in versions:
            if v.html:
                v.html = highlight_terms(v.html, match_terms)

    # Group versions by provision pk.
    by_provision: dict[int, list[CodeEditionProvisionVersion]] = {}
    for v in versions:
        by_provision.setdefault(v.provision_id, []).append(v)

    # Too big to show: the panel lists what is inside instead, through the
    # same builder and the same partial the permalink uses.  Built here rather
    # than beside the walk because the rows are scoped to the versions
    # overlapping the one on screen, which is not known until the in-force
    # filter above has run.  A match with nothing in force on this date has no
    # such version, and then the panel says only that.
    contents_ctx: dict[str, Any] = {
        "contents": [], "contents_total": 0, "contents_noun": "",
    }
    if oversized and by_provision.get(matched.pk):
        contents_ctx = contents_view(
            matched,
            by_provision[matched.pk][-1],
            matched.edition.code_name,
            matched.division,
        )

    # The reading ledger.  This partial renders the matched provision *and*
    # every descendant as a flat visible list, so it is a bulk text delivery
    # exactly like a permalink and is recorded the same way.  Unguarded by
    # HX-Request, unlike the engagement event below: that event measures a
    # deliberate click, while this records what left the server, and text
    # delivered to a refreshed URL left the server just the same.
    delivered, recorded = record_versions(request, versions)

    # Engagement: the user drilled into this provision from search results.
    # Pin the event to the version in force on the query date (the last one
    # grouped for the matched provision), attributed to the originating search
    # via ``search_id`` threaded through from the results partial.  Non-fatal.
    #
    # Only count genuine HTMX drill-ins.  This partial is always loaded via
    # htmx; a request without the ``HX-Request`` header is a crawler, a link
    # prefetch, or a direct/refreshed URL hit — counting those inflates the
    # click-through metric with views the user never initiated.
    if request.headers.get("HX-Request") == "true":
        matched_active = by_provision.get(matched.pk, [])
        record_event(
            request,
            event_type=EngagementEvent.EventType.PROVISION_VERSION_VIEW,
            object_type="CodeEditionProvisionVersion",
            object_id=matched_active[-1].pk if matched_active else None,
            search_id=_query_value(request, "search_id"),
            context={
                "code": code,
                "edition_id": edition_id,
                "division": matched.division,
                "provision_id": matched.provision_id,
                "query_date": query_date.isoformat(),
                "surface": "search_viewer",
                # What this response handed over, and what reached the ledger.
                # ``ledger_health`` compares whole days, so a page that
                # delivers forty texts and records three passes it; these two
                # make that visible per request.  This surface needs the check
                # most — it is the one that still renders a subtree inline.
                #
                # Recorded on the HX-guarded event while the ledger write above
                # is unguarded, so a non-HTMX request writes ledger rows that
                # no event describes.  The check reads events, so those are
                # invisible to it rather than counted as a shortfall.
                "delivered": delivered,
                "recorded": recorded,
            },
        )

    # Build depth-first ordered list rooted at subtree_root.
    children_by_parent: dict[int | None, list[CodeEditionProvision]] = {}
    for prov in all_provisions:
        children_by_parent.setdefault(prov.parent_id, []).append(prov)
    for group in children_by_parent.values():
        group.sort(key=lambda p: code_order_key(p.provision_id))

    sections: list[dict[str, Any]] = []
    transition_active = False

    def _walk(parent_pk: int | None) -> None:
        nonlocal transition_active
        for prov in children_by_parent.get(parent_pk, []):
            active_for_prov = by_provision.get(prov.pk, [])
            if len(active_for_prov) > 1:
                transition_active = True
            sections.append({
                "provision_id": prov.provision_id,
                "title": (
                    active_for_prov[-1].title
                    if active_for_prov else prov.provision_id
                ),
                "division": prov.division,
                "active_versions": active_for_prov,
                "is_active": prov.pk == matched.pk,
            })
            _walk(prov.pk)

    _walk(subtree_root.parent_id)
    # If the subtree_root itself wasn't picked up (top-level case), include it.
    if not any(s["provision_id"] == subtree_root.provision_id for s in sections):
        active_for_root = by_provision.get(subtree_root.pk, [])
        if len(active_for_root) > 1:
            transition_active = True
        sections.insert(0, {
            "provision_id": subtree_root.provision_id,
            "title": (
                active_for_root[-1].title
                if active_for_root else subtree_root.provision_id
            ),
            "division": subtree_root.division,
            "active_versions": active_for_root,
            "is_active": subtree_root.pk == matched.pk,
        })

    annotate_permit_lines(
        (v for section in sections for v in section["active_versions"]),
        edition_gate(request.user),
    )
    return render(
        request,
        "partials/_viewer_section_content.html",
        {
            "sections": sections,
            "active_provision_id": provision_id,
            "transition_active": transition_active,
            "query_date": query_date.isoformat(),
            **contents_ctx,
        },
    )
