"""Search-related views."""

from datetime import date

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from core.models import EngagementEvent
from corpus.code_names import edition_display_name
from corpus.seo import TITLE_SUFFIX
from data.part_applicability import (
    AREA_UNITS,
    OCCUPANCY_SHORT,
)
from data.search_limits import (
    CLOSE_MATCH_THRESHOLD,
    SCORE_BUCKET_WIDTH,
    SEARCH_RESULT_CAP,
)
from search.prefs import resolve_match_threshold
from search.service import run_search
from shared.ip import extract_client_ip
from telemetry.attribution import (
    crown_years_for_editions,
    crown_years_for_provisions,
    merge_years,
)
from telemetry.events import record_event
from telemetry.reading_ledger import record_reads
from web.api.schemas import flatten
from web.failed_searches import record_outcome
from web.views.viewer import (
    in_force_versions,
    viewer_section_content,
)

__all__ = [
    "BUILDING_FIELDS",
    "EXAMPLE_QUERIES",
    "building_from",
    "in_force_versions",
    "search_page",
    "search_results",
    "viewer_section_content",
]

#: What the building control posts, and what the address carries.  The
#: reader's own number and unit, not the derived metric value: ``area_m2`` is
from web.views.search_helpers import (
    BUILDING_FIELDS,
    EXAMPLE_QUERIES,
    announce_parsed_occupancy,
    building_control_context,
    building_from,
    push_search_url,
    result_keys,
    teaser_context,
)


def search_page(request: HttpRequest) -> HttpResponse:
    """Main search page — the product surface, at ``/search/``.

    ``/`` is the public landing page (``web.views.landing``); it redirects a
    signed-in reader here, so this stays one click from the masthead.
    """
    initial_query = request.GET.get("q", "")
    # ``?d=`` seeds the AS-OF picker.  The picker is the date the search
    # actually uses (it overrides whatever the parser reads out of the query
    # text), so a link that carries only ``?q=`` runs a query saying "1999" at
    # the default AS-OF date and returns a later edition.  Validated here, and
    # ignored when malformed, so a hand-edited URL cannot put junk in the
    # field.
    # Kept as a ``date``, not the raw string: the template runs it through the
    # ``date`` filter alongside the corpus default, and that filter returns an
    # empty string for a str input — which would silently blank the field.
    initial_date: date | None = None
    raw_date = request.GET.get("d", "")
    if raw_date:
        try:
            initial_date = date.fromisoformat(raw_date)
        except ValueError:
            initial_date = None
    return render(
        request,
        "search.html",
        {
            # The tab label and the social card, from one pair of strings.
            # The tab wants the short form; a forwarded link wants a sentence
            # that says what the page does, so the two differ on purpose and
            # each is written once.
            "meta_title": f"Search{TITLE_SUFFIX}",
            "social_title": "Search the Ontario Building Code by date",
            "meta_description": (
                "Ask a question in plain language, pick a date, and read the "
                "provisions that were in force on that date."
            ),
            "initial_query": initial_query,
            "initial_date": initial_date,
            # Seeds the auto-run with the building the address names, so a
            # history click, a bookmark and a forwarded link reproduce the
            # *order* of the results and not only the words.  Validated by the
            # same function the post uses, so a hand-edited address cannot
            # seed a value the control could not draw.
            "initial_building": building_from(request.GET),
            "example_queries": EXAMPLE_QUERIES,
            # The BUILDING control, which lives in the search form so a reader
            # meets it before the first search rather than hunting for it.
            **building_control_context(),
        },
    )


@require_POST
def search_results(request: HttpRequest) -> HttpResponse:
    """HTMX search results view."""
    query = request.POST.get("query", "")
    date_override = request.POST.get("date")
    province_override = request.POST.get("province")

    # The relevance-floor control posts back through this same view, so moving
    # the line re-runs the query rather than needing a second endpoint.
    match_threshold = resolve_match_threshold(request)

    # What the reader has told us about their building.  Ranking only: it
    # prefers the part the code says governs such a building, and none of it
    # reaches the scored keywords.
    building = building_from(request.POST)
    # Whether the reader named an occupancy themselves.  Read here because
    # ``building`` is reassigned below to the *effective* one, which carries
    # the parser's reading too and so can never answer this question.
    reader_chose_occupancy = bool(building.get("occupancy"))

    # A new search, or a re-measure of the one already on screen.  Only the
    # relevance-floor control can tell us: its field lives in the results
    # partial, and it re-posts without the reader touching the form.  The
    # building fields deliberately do NOT count — they sit in the search form
    # now, so every search posts them and testing for their presence would
    # make every search look like a re-measure and stop writing history
    # entries altogether.  A reader who changes the building and presses
    # Search has run a search, and the address they land on differs, so an
    # entry there is a real place for Back to return to.
    refining = "match_threshold" in request.POST

    # Extract IP for anonymous tracking
    ip = extract_client_ip(request.META)

    result = run_search(
        query,
        user=request.user if request.user.is_authenticated else None,
        ip_address=ip if not request.user.is_authenticated else None,
        date_override=date_override or None,
        province_override=province_override or None,
        match_threshold=match_threshold,
        building=building,
    )
    if not request.user.is_authenticated:
        record_outcome(ip, query, date_override or "", result)

    if not result["success"]:
        return render(
            request,
            "partials/search_results_partial.html",
            {
                "success": False,
                "error": result["error"],
                # Present -> render the date-specific validation message and
                # echo the bad value back to the user (see the partial).
                "invalid_date": result.get("invalid_date"),
            },
        )

    # What the search actually ranked by — the reader's corrections *and* the
    # parser's own reading of the query, which is what the address must name
    # and what the control must draw.  Read back out of the parse rather than
    # from the post, or a first search whose occupancy the model supplied
    # would rank one way and hand out a link that ranks another.
    building = building_from(result.get("parsed_params") or {})

    # Band 2 of the anonymous allowance (web.middleware): the search ran, but
    # the text is withheld.  Returns before the full context is built — the
    # teaser needs six values, and threading a "hide everything" flag through
    # the ninety-line context below would put the withholding decision in the
    # template, where every future key would have to remember it.
    if getattr(request, "search_teaser_only", False):
        # The address is pushed here too.  The search ran; only the text was
        # withheld.  A reader who signs in and reloads gets their own search
        # answered, rather than having to remember and retype it.
        teaser = render(
            request, "partials/search_results_partial.html", teaser_context(result)
        )
        push_search_url(
            teaser, query, date_override, replace=refining, building=building
        )
        return announce_parsed_occupancy(
            teaser, reader_chose=reader_chose_occupancy, building=building
        )

    # The search turned up results this user's tier can't open.  Recorded as an
    # *impression* (surface="search_results") rather than an attempt: the locked
    # editions render as a count, not as clickable rows, so this is the only
    # place most free users ever meet the gate — the other locked_content_view
    # surfaces need a permalink or a cross-edition link to reach.  One row per
    # search, carrying the per-edition counts, attributed to the search itself
    # so a later report can join demand (query) to what was withheld.
    locked_editions = result.get("locked_editions") or {}

    # What to call the things being counted.  Two nouns, not one, because the
    # two counts can be measured differently in the same render: under the
    # weak-match fallback the shown results are explicitly *not* close, while
    # the locked count on the other side of the gate still cleared the floor.
    # Calling both "close matches" there would contradict the fallback notice
    # sitting between them.
    floor_active = bool(result.get("match_threshold"))
    shown_is_close = floor_active and not result.get("weak_matches_only")
    shown_noun, shown_noun_suffix = (
        ("close match", "es") if shown_is_close else ("result", "s")
    )
    locked_noun, locked_noun_suffix = (
        ("close match", "es") if floor_active else ("result", "s")
    )

    # The header reads "N OF M" only when the render cap actually holds
    # something back.  Below the cap nothing is hidden, so claiming "43 OF 85"
    # would invite the reader to hunt for 42 results that were never withheld —
    # that form used to mean page-size truncation, which no longer exists.
    matched = result.get("accessible_match_count", 0)
    cap_binds = bool(result.get("cap_binds"))

    if locked_editions:
        record_event(
            request,
            event_type=EngagementEvent.EventType.LOCKED_CONTENT_VIEW,
            object_type="CodeEdition",
            search_id=result.get("search_history_id"),
            context={
                "surface": "search_results",
                "locked_editions": locked_editions,
                "locked_count": sum(locked_editions.values()),
                "shown_count": len(result["results"]),
            },
        )

    # The reading ledger.  A results page is not a map: every card carries the
    # provision's body, up to ``SEARCH_RESULT_CAP`` of them in one response, so
    # a search is one of the larger text deliveries in the product and has to
    # be recorded as one.
    #
    # ``flatten`` because the page's grouping shapes are presentation, not
    # identity: a parent-and-children card prints the parent's number over the
    # top child's text, and recording it as the parent would file the wrong
    # provision.  Its parts go in instead, and both sides of a transition pair
    # go in, because both texts were delivered.
    record_reads(request, result_keys(result.get("results") or []))

    display_names: dict[str, str] = {}

    def _display(code_name: str) -> str:
        if code_name not in display_names:
            display_names[code_name] = edition_display_name(code_name)
        return display_names[code_name]

    response = render(
        request,
        "partials/search_results_partial.html",
        {
            "success": True,
            "results": result["results"],
            # Echoed back so the CSV form can re-post the search that produced
            # this list.  The raw query, not the parsed parameters: the export
            # re-runs the pipeline rather than exporting a snapshot, so it must
            # be handed the same input, and the relevance floor is read from
            # the reader's own stored preference at the other end.
            "export_query": query,
            "export_date": date_override or "",
            "export_province": province_override or "",
            # The regulations that enacted the text on this page.  Taken from
            # the version behind each card, not from its edition: a provision
            # amended in 2024 sits in OBC 2012, and naming 2012 would credit
            # the wrong instrument by twelve years.
            #
            # The locked previews are a different case — they print titles for
            # editions this reader cannot open, and the card set carries no
            # version for them, so those fall back to the edition year.
            "crown_years": merge_years(
                crown_years_for_provisions(
                    card.get("provision") for card in flatten(result["results"])
                ),
                crown_years_for_editions(locked_editions or {}),
            ),
            "meta": {"applicable_codes": result["applicable_codes"]},
            # Same editions as meta.applicable_codes, as prose. The meta key
            # keeps the raw code_names because the JSON API publishes them;
            # the page renders these.
            "applicable_code_names": [
                _display(code) for code in result["applicable_codes"]
            ],
            "query_date": result.get("parsed_params", {}).get("date"),
            "keywords": result.get("parsed_params", {}).get("keywords", []),
            # What the search ranked by, as a reading.  The control itself
            # is in the search form, which this swap does not re-render, so
            # none of its inputs belong in this context.
            "building": building,
            "building_label": OCCUPANCY_SHORT.get(building.get("occupancy", "")),
            # The reader's own figure in the reader's own unit, resolved here
            # so the chip needs no unit map of its own.  Not ``area_m2``: that
            # is our conversion of what they typed, and the control, the
            # address and this reading should all show the same number.
            "building_area": (
                f"{building['area']:g} {AREA_UNITS[building['area_unit']]}"
                if building.get("area") else ""
            ),
            # One sentence, written once, so the hover and the modal cannot
            # drift apart — same rule as ``match_threshold_help`` above.
            #
            # It does NOT promise that the list is unchanged.  The boost is
            # applied before the relevance floor, so a demoted result whose
            # score falls under the reader's line does leave the page.  That
            # ordering is deliberate — the floor and the ranking must be
            # measured the same way — so the copy has to be honest about it
            # rather than the pipeline being bent to fit a slogan.
            "building_help": (
                "The code applies different parts to different buildings. "
                "This is the building we ranked for: the part that governs it "
                "is scored higher, and the parts that do not are scored lower. "
                "Change it in the search bar above."
            ),
            # Threaded into the viewer's section-content request so a
            # provision drill-in attributes back to this search.
            "search_id": result.get("search_history_id"),
            # Limitation notices detected from the query: a jurisdiction we
            # don't cover yet (results still shown for Ontario), or an
            # explicitly-named date outside coverage (no results — see partial).
            "not_covered_province": result.get("not_covered_province"),
            "date_out_of_range": result.get("date_out_of_range"),
            # Free-tier teaser, resolved to prose here rather than in the
            # template: the raw code_name ("OBC_2012") is an internal join key
            # and must not reach the page.
            "locked_edition_counts": [
                {"name": _display(code), "count": count}
                for code, count in sorted(locked_editions.items())
            ],
            "locked_count": sum(locked_editions.values()),
            "locked_preview": [
                {**row, "edition_name": _display(row["code_edition"])}
                for row in result.get("locked_preview") or []
            ],
            # Drives the "and N more" tail under the preview list.
            "locked_preview_remainder": max(
                0, sum(locked_editions.values()) - len(result.get("locked_preview") or [])
            ),
            "accessible_match_count": matched,
            # Only true when the render cap held something back; the header
            # switches to "N OF M" and explains itself on hover just here.
            "cap_binds": cap_binds,
            # Deliberately does not call the left-hand number "the N strongest
            # matches": it counts cards, and the formatter nests child
            # provisions under a parent card, so cards and matches are not the
            # same unit. Says what each number is instead of equating them.
            "cap_help": (
                f"This search matched {matched}, and one search renders at "
                f"most {SEARCH_RESULT_CAP} cards — the weakest are left off. "
                "Raise where close matches start, or narrow the search, to "
                "get a list you can read all of."
            ) if cap_binds else "",
            # Relevance-floor control. The reader drags a line across the
            # query's own score distribution rather than picking a named tier,
            # because a fixed cutoff isn't a fixed idea of closeness — 0.8
            # returns 20 results on one query and 1 on another. Everything the
            # control needs to redraw itself locally rides in one JSON blob.
            "match_threshold": result.get("match_threshold"),
            "weak_matches_only": result.get("weak_matches_only", False),
            "datum": {
                "buckets": result.get("score_buckets") or [],
                "width": result.get("score_bucket_width") or SCORE_BUCKET_WIDTH,
                "threshold": result.get("match_threshold"),
                "default": CLOSE_MATCH_THRESHOLD,
                # The server's exact count above the line at the resting
                # threshold. The control estimates from buckets while dragging,
                # but at rest it must agree to the unit. Deliberately *not*
                # accessible_match_count: when the weak-match fallback fires
                # that number is the whole list, and the control would claim
                # hundreds kept while drawing every bar as dropped.
                "keptExact": result.get("close_match_count", 0),
            },
            "shown_noun": shown_noun,
            "shown_noun_suffix": shown_noun_suffix,
            "locked_noun": locked_noun,
            "locked_noun_suffix": locked_noun_suffix,
            # One sentence, defined once: it names the active floor, so it
            # can't drift from the control beside it.
            "match_threshold_help": (
                f"Close matches score at least {result.get('match_threshold')}; "
                "every result prints its own score. Everything counted here, "
                "including the Pro total, is measured from that line. "
                "Click to move it."
            ),
        },
    )
    push_search_url(
        response, query, date_override, replace=refining, building=building
    )
    return announce_parsed_occupancy(
        response, reader_chose=reader_chose_occupancy, building=building
    )
