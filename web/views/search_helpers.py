"""Building-control, URL-push, example-query, and teaser helpers for search views."""

import json
from typing import Any
from urllib.parse import urlencode

from django.http import HttpResponse
from django.urls import reverse

from core.models import CodeEdition
from corpus.code_names import edition_display_name
from data.part_applicability import (
    AREA_UNITS,
    DEFAULT_AREA_UNIT,
    MAX_STOREYS,
    OCCUPANCIES,
    OCCUPANCY_SHORT,
    SQFT_PER_M2,
    Building,
    coerce_building,
    size_relevance_intervals,
    size_thresholds,
)
from search.engine.orchestration import identity_preview
from telemetry.attribution import crown_years_for_editions
from web.api.schemas import flatten

#: computed from these two and would be a conversion of the reader's figure
#: rather than the figure, which is not what an address a person reads should
#: name.  Written once so the form, the address and the seed agree.
BUILDING_FIELDS = ("occupancy", "storeys", "area", "area_unit")


def _size_relevance() -> list[dict[str, Any]]:
    """When a measurement can decide, shaped for the control's json_script.

    The control watches the AS-OF picker and asks for a size only where a size
    changes the answer on that day.  The edition windows come from the corpus
    rather than from a constant, so an edition that is not loaded contributes
    no interval and the control never offers a field about an edition the
    reader cannot reach.
    """
    windows = {
        edition_id: (start, end)
        for edition_id, start, end in CodeEdition.objects.values_list(
            "edition_id", "effective_date", "ineffective_date"
        )
    }
    return [
        {
            "from": window.start.isoformat() if window.start else None,
            "until": window.end.isoformat() if window.end else None,
            "sized": sorted(window.sized),
        }
        for window in size_relevance_intervals(windows)
    ]


def building_control_context() -> dict[str, Any]:
    """Everything the BUILDING control needs, for the views that render it.

    One builder rather than the dict written twice: the search page renders
    the form, and anything else that grows a copy of it should get the same
    keys without keeping them in step by hand.

    Deliberately NOT part of the results-partial context.  The control lives
    in the search form, which the htmx results swap never re-renders, so a
    copy there would be four dead keys and a ``CodeEdition`` query on every
    search.
    """
    return {
        "occupancy_choices": OCCUPANCIES,
        "area_units": AREA_UNITS,
        "max_storeys": MAX_STOREYS,
        "size_thresholds": size_thresholds(),
        # Everything the Alpine component cannot read off the form itself.
        # One blob, through json_script, the way the relevance control's
        # ``cc-datum-data`` works — an attribute cannot carry JSON without
        # closing on its own quotes, and a Python ``None`` inlined into
        # JavaScript is a ReferenceError.
        "building_data": {
            "windows": _size_relevance(),
            "labels": OCCUPANCY_SHORT,
            "sqftPerM2": SQFT_PER_M2,
        },
    }


def building_from(source: Any) -> Building:
    """The building the reader told us about, validated.

    ``source`` is ``request.POST`` or ``request.GET`` — the control posts these
    names, and a shared or bookmarked address carries the same ones.
    """
    return coerce_building(
        source.get("occupancy"),
        source.get("storeys"),
        source.get("area"),
        source.get("area_unit") or DEFAULT_AREA_UNIT,
    )


def announce_parsed_occupancy(
    response: HttpResponse, *, reader_chose: bool, building: Building
) -> HttpResponse:
    """Tell the form which occupancy the parser read out of the query.

    The BUILDING modal asks for a size only once an occupancy is named, and a
    reader who typed "house" has named one — in words the parser understood,
    not in the dropdown.  Without this the size fields never appear for them,
    so the boost only ever moves an assembly, care or high-hazard query, where
    the occupancy alone decides.

    **It fires only when the reader chose nothing.**  A stated occupancy is
    the reader's own answer and is never overwritten; the whole contract of
    the "Read it from my query" option runs reader-over-model, and this is the
    model filling a blank, in the one direction it is allowed to.

    ``reader_chose`` is the *coerced* answer, not the raw post, so
    ``coerce_building`` stays the single authority on what counts as a stated
    occupancy — a value it rejects must not silently suppress the reading.

    Sent as ``HX-Trigger`` rather than rendered into the results partial,
    because the field it updates lives in the search form — outside the
    swapped fragment, and outside its Alpine scope.
    """
    if reader_chose:
        return response
    occupancy = building.get("occupancy")
    if occupancy:
        response["HX-Trigger"] = json.dumps(
            {"cc-occupancy-read": {"occupancy": occupancy}}
        )
    return response


def push_search_url(
    response: HttpResponse,
    query: str,
    day: str | None,
    *,
    replace: bool,
    building: Building | None = None,
) -> HttpResponse:
    """Put the search that just ran into the address bar.

    The results arrive by ``hx-post``, so without this the address stays
    ``/search/`` and a reload throws the search away.  The header rewrites it
    to the ``?q=``/``?d=`` form the page already understands, and that page
    auto-runs a seeded query — so a reload, a bookmark and a link a reader
    sends somebody all reproduce the search.

    It happens **here** rather than in the browser because the address must
    name the search that ran.  The AS-OF picker overrides whatever date the
    parser reads out of the query text, so ``day`` is the picker's value; a
    script copying the form could name a date the search did not use.

    **A new search earns a history entry; re-measuring one does not.**  The
    relevance-floor control re-posts through this same view by itself, without
    the reader touching the form, so an entry per drag would make Back a list
    of knob positions rather than a list of questions.  The building is the
    other case: it lives in the search form, so changing it means pressing
    Search, and the address that results differs from the one before it —
    somewhere real for Back to return to.  ``replace`` tells the two apart,
    and the caller decides it from the post itself rather than by comparing
    addresses, which the server cannot see.

    ``day`` is omitted when empty.  A seeded page with no ``?d=`` searches at
    the corpus default, which is the date this search used.

    ``building`` rides along for the same reason ``day`` does: it changes the
    order of the answer, so an address without it reproduces the words and not
    the page.  It carries the reader's own facts in the reader's own words and
    the reader's own units — ``occupancy=residential&storeys=4&area=1500&
    area_unit=sqft``.  Never the group letter ``C`` and never the converted
    ``area_m2``: one is an internal token and the other is our arithmetic on
    their figure, and neither is what they typed.
    """
    params = {"q": query}
    if day:
        params["d"] = day
    # A plain dict for the loop: BUILDING_FIELDS reads keys by name, and a
    # TypedDict cannot be subscripted by a variable.
    stated: dict[str, object] = dict(building or {})
    for field in BUILDING_FIELDS:
        value = stated.get(field)
        if value is not None:
            params[field] = str(value)
    header = "HX-Replace-Url" if replace else "HX-Push-Url"
    response[header] = f"{reverse('web:search')}?{urlencode(params)}"
    return response


# One-click example queries shown in the empty search state. Curated, not
# data-driven: each must return a real result with its FIRST hit in a
# supported edition (OBC 2006 — 1997 isn't supported yet), and the set spans
# the search modes — natural-language keywords and a bare article reference
# (exercises extract_section_references).  Every chip carries a ``date`` — it
# sets the AS-OF picker on click (the picker always overrides the date the LLM
# reads from the text), and an undated chip would search today, which falls
# outside every loaded edition's window and returns nothing.
#
# The reference chip does double duty: C 1.10.2.4. at 2014-07-01 is one of only
# three provisions whose OBC 2006 and 2012 versions are in force at the same
# time (2014-01-01 .. 2016-01-01), so the reference path returns both and the
# result is a transition_compare card — the diff view one click from an empty
# page.  Article 3.1.8.1. used to hold this slot; it was picked arbitrarily as
# "any article reference" (tasks/complete/intro-explanation-page.md) and had no
# reason to stay once a reference could demonstrate two things at once.
#
# Caveat: the free tier is scoped to OBC 2006 (accounts.access), so it sees only the
# 2006 half and gets a plain single result — the compare card renders for Pro.
# Do NOT re-point the keyword chips at a transition; the pair ranks 14/15 for
# "maintenance inspection", below the 10-card cut, which is why the old claim
# that that chip produced a card was wrong.
EXAMPLE_QUERIES = [
    {"query": "fire separation between dwelling units, Ontario, 2010", "date": "2010-06-01"},
    {"query": "guards and handrails for a stairway", "date": "2010-06-01"},
    {
        "query": "when must a maintenance inspection be conducted, Ontario, 2014",
        "date": "2014-07-01",
    },
    {"query": "1.10.2.4.", "date": "2014-07-01"},
]



def result_keys(cards: list[dict[str, Any]]) -> list[tuple[str, str, str, int]]:
    """Ledger keys for the result cards that carry a body.

    A card with no ``html_content`` delivered nothing to copy — a container
    heading, or a locked row where the gate did its job — and recording it
    would inflate coverage with text the reader never received.
    """
    keys: list[tuple[str, str, str, int]] = []
    for card in flatten(cards):
        if not (card.get("html_content") or "").strip():
            continue
        edition = str(card.get("code_edition") or card.get("code") or "")
        version = card.get("version")
        provision_id = str(card.get("id") or "")
        if not edition or not provision_id or version is None:
            continue
        keys.append((
            edition, str(card.get("division") or ""), provision_id, version.version,
        ))
    return keys


def teaser_context(result: dict[str, Any]) -> dict[str, Any]:
    """Context for a search that ran but whose text is withheld.

    The visitor has spent the day's full-result allowance.  Rather than a page
    that says only "limit reached", they get the shape of the answer: how many
    provisions matched, in which editions, and what those provisions are
    called.  That is enough to tell them the corpus holds their answer, which
    is the one thing a generic wall can never say — and it is the honest basis
    for asking them to make an account.

    Identity rows come from ``identity_preview``, the same function that builds
    the free-tier locked list, so the two teasers cannot drift apart on screen.
    """
    results = result.get("results") or []
    locked_editions = result.get("locked_editions") or {}
    accessible = result.get("accessible_match_count", 0)
    # Bound once and reused below.  It was called three times for the three
    # figures it feeds, and this adds a fourth reader (the acknowledgement).
    preview = identity_preview(results)
    display_names: dict[str, str] = {}

    def _display(code_name: str) -> str:
        if code_name not in display_names:
            display_names[code_name] = edition_display_name(code_name)
        return display_names[code_name]

    return {
        "success": True,
        "teaser_only": True,
        "results": [],
        "teaser_rows": [
            {**row, "edition_name": _display(row["code_edition"])}
            for row in preview
        ],
        # A teaser withholds the body and still prints titles, which are
        # legislative text, so the acknowledgement is owed here too.  The
        # editions named are the ones this page actually shows.
        "crown_years": crown_years_for_editions(
            [row["code_edition"] for row in preview] + list(locked_editions)
        ),
        # Counts the whole match set, not the previewed slice — the preview is
        # capped and the count is not, so they are different numbers and the
        # template says so with the "and N more" tail.
        "teaser_match_count": accessible + sum(locked_editions.values()),
        "teaser_has_locked_editions": bool(locked_editions),
        "teaser_row_remainder": max(0, accessible - len(preview)),
        "teaser_edition_counts": [
            {"name": edition_display_name(code), "count": count}
            for code, count in sorted(_teaser_edition_counts(results, locked_editions).items())
        ],
        "query_date": result.get("parsed_params", {}).get("date"),
        "keywords": result.get("parsed_params", {}).get("keywords", []),
        # Lets an edition request filed from this page join back to the query
        # that prompted it — "they asked for X after searching Y" is a stronger
        # signal than either fact alone.
        "search_id": result.get("search_history_id"),
        "signup_url": "/accounts/signup/",
        "login_url": "/accounts/login/",
    }


def _teaser_edition_counts(
    results: list[dict[str, Any]], locked_editions: dict[str, int]
) -> dict[str, int]:
    """Per-edition match counts across both sides of the tier split.

    The rate-limit teaser is not a tier teaser: the visitor is blocked by the
    day's allowance, not by their plan, so an edition they *could* have read
    and one they could not are withheld for the same reason right now and
    belong in one list.
    """
    counts: dict[str, int] = dict(locked_editions)
    for row in results:
        name = row.get("code_edition", "")
        if name:
            counts[name] = counts.get(name, 0) + 1
    return counts
