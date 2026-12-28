"""Code-viewer / edition-browser HTMX partial views."""

from datetime import date
from typing import Any

from django.db.models import F, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from accounts.access import edition_allowed, edition_gate
from core.models import (
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EngagementEvent,
)
from corpus.code_names import get_code_display_name
from corpus.permit_check import annotate_permit_lines
from corpus.subtrees import contents_view, walk_subtree
from search.formatters.formatters import code_order_key, highlight_terms
from telemetry.events import record_event
from telemetry.reading_ledger import record_versions


def _query_value(request: HttpRequest, key: str) -> str:
    value = request.GET.get(key)
    return value if isinstance(value, str) else ""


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
