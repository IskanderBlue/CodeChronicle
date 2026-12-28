"""Provision permalink, deferred-text fragment, and print-exhibit views."""

from datetime import date
from typing import Any

from django.contrib.auth.views import redirect_to_login
from django.db.models import Prefetch, prefetch_related_objects
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from accounts.access import edition_allowed, edition_gate
from core.models import (
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EngagementEvent,
    natural_provision_key,
)
from corpus.citations import in_force_phrase
from corpus.cross_refs import annotate_versions, cited_by
from corpus.permalinks import (
    edition_contents_url,
    provision_permalink_url,
    provision_print_url,
    provision_text_url,
)
from corpus.permit_check import annotate_permit_lines
from corpus.printing.page_crops import build_crops
from corpus.printing.print_options import apply_tables_mode, resolve_tables_mode, toggle_query
from corpus.seo import (
    amending_regulations,
    base_regulation,
    exhibit_title,
    last_governed_day,
    provision_jsonld,
    provision_page_meta,
    site_origin,
)
from corpus.subtrees import contents_view, related_links, walk_subtree
from corpus.transition_rules import merge_notices
from telemetry.attribution import crown_years_for_provisions
from telemetry.events import arrival_context, record_event
from telemetry.reading_ledger import record_versions
from web.http_cache import corpus_conditional
from web.views.provenance import (
    edition_roots,
    locked_edition_response,
    provenance_result,
)
from web.views.viewer import in_force_versions


def _sibling_link(
    provision: CodeEditionProvision, day: date, code_name: str
) -> dict[str, Any]:
    """Link to a sibling provision as it reads on ``day`` (the pinned date).

    A pager (prev/next) points at one version, not many, so pick the
    sibling version in force on the pinned version's effective date; fall
    back to the earliest version when nothing is in force then (e.g. the
    sibling didn't exist yet).

    Shaped exactly like :func:`corpus.subtrees.related_links` — a ``versions`` list holding
    one entry — so all four nav groups (pager, parent, children) render
    through one partial and align on one grid.  A pager row that built its
    own markup was how the ids stopped lining up.
    """
    versions = sorted(provision.versions.all(), key=lambda v: v.version)
    chosen = next((v for v in versions if v.in_force_on(day)), versions[0])
    return {
        "provision_id": provision.provision_id,
        # The pager names a sibling — a different provision — so the link
        # text carries its title (tasks/c-lineage-anchor-text.md).
        "title": chosen.title,
        "versions": [{
            "version": chosen.version,
            "title": chosen.title,
            "effective_date": chosen.effective_date,
            "last_day": last_governed_day(chosen.ineffective_date),
            "never_in_force": chosen.never_in_force,
            "url": provision_permalink_url(
                code_name, provision.division, provision.provision_id, chosen.version
            ),
        }],
    }


def _print_response(
    request: HttpRequest,
    *,
    matched: CodeEditionProvision,
    target_version: CodeEditionProvisionVersion,
    sections: list[dict[str, Any]],
    code_name: str,
    division: str,
    provision_id: str,
    version: int,
    contents_ctx: dict[str, Any],
) -> HttpResponse:
    """Render the subtree as an exhibit.

    Everything the header states is sourced, never guessed: the window comes
    from :func:`corpus.citations.in_force_phrase` (which closes an open version
    at the edition's end and states the last day actually governed), and the
    instruments come from :mod:`corpus.seo`, which already refuses to fall back
    to the edition's base regulation when CCM shipped no contributing clause.

    The crops are attached to the version and table rows here rather than
    computed in a template filter, so the geometry stays in one testable place
    and the shared content partials only place what they are handed.
    """
    edition = matched.edition
    version_rows = [v for s in sections for v in s["active_versions"]]
    # Prefetch, then mutate the prefetched rows.  Without this,
    # ``version.tables.all()`` in the content partial issues a fresh query and
    # returns fresh instances — the crops attached to the objects here would
    # be attached to objects nobody renders, and every table would print as an
    # empty frame.
    prefetch_related_objects(version_rows, "tables")
    for version_row in version_rows:
        version_row.crops = build_crops(version_row.page_images)
        for table in version_row.tables.all():
            table.crops = build_crops(table.images)

    # A scanned page already shows its tables, so repeating them as their own
    # figures prints the same table twice.  Suppressed by default for an
    # image-rendered version, and still the reader's call — see
    # corpus.printing.print_options.
    tables_mode = resolve_tables_mode(request.GET.get("tables"))
    tables_separate = apply_tables_mode(version_rows, tables_mode)

    rules = merge_notices(v.permit_line.rules for v in version_rows if v.permit_line)

    return render(request, "regulation/provision_print.html", {
        "print_mode": True,
        "tables_separate": tables_separate,
        # Whether the page decided, or the reader did.  The control explains
        # itself only in the first case: a reader who asked for this state
        # does not need to be told why it holds.
        "tables_by_default": tables_mode is None,
        "tables_toggle_query": toggle_query(request.GET, tables_separate),
        "edition": edition,
        "code_display_name": f"{edition.code.code} {edition.edition_id}".strip(),
        "division": division,
        "provision_id": provision_id,
        "provision_title": target_version.title,
        "version_number": version,
        "window_phrase": in_force_phrase(target_version, edition),
        "base_reg": base_regulation(target_version),
        "amending_regs": amending_regulations(target_version),
        "retrieved": timezone.localdate(),
        "site_origin": site_origin(request),
        "version_path": provision_permalink_url(
            code_name, division, provision_id, version
        ),
        "sections": sections,
        # Paper has no clicks, so the exhibit names the rules.  The flowchart
        # has its own page, which prints.
        "permit_rules": [rule for rule in rules if rule.rule.permits],
        # A rule that tests no permit is about earlier work.
        "work_rules": [rule for rule in rules if not rule.rule.permits],
        # The regulations that enacted the text on this sheet, not the
        # edition's base year -- an amendment is its own instrument.
        "crown_years": crown_years_for_provisions(
            {row.provision for row in version_rows}
        ),
        # An exhibit of an oversized provision is its own text plus what it
        # contains, for the same reason the page is: the printed alternative
        # is 1,339 provisions, and the guarantee this export makes is that
        # paper shows what the page shows.
        **contents_ctx,
        "active_provision_id": provision_id,
        "transition_active": False,
        **provision_page_meta(matched, target_version),
        # After the spread, deliberately: the reading page's title is right
        # for a tab and wrong for a saved file, and this page is a file.
        "meta_title": exhibit_title(
            f"{edition.code.code} {edition.edition_id} "
            f"{'Div ' + division + ' ' if division else ''}"
            f"{provision_id} v{version}",
            timezone.localdate(),
        ),
    })


def _defers_text(request: HttpRequest, for_print: bool) -> bool:
    """Whether this response hands over headings and fetches the bodies later.

    Two conditions, and both are about the record rather than about reading
    comfort:

    * **Signed in.** An anonymous response is stored at the edge and never
      reaches Django, so deferring for an anonymous reader would multiply the
      requests without recording one of them.  Anonymous rendering is also
      what crawlers see, and the cost work in ``CONTENTS_THRESHOLD`` was
      measured against it.
    * **Not the exhibit.** A printed page has no later.
    """
    return request.user.is_authenticated and not for_print


def _section_row(
    prov: CodeEditionProvision,
    prov_versions: list[CodeEditionProvisionVersion],
    *,
    code_name: str,
    is_active: bool,
    is_container: bool,
    defer_text: bool,
) -> dict[str, Any]:
    """One row of the ``sections`` list the viewer partials render.

    Shared by the permalink page, its print branch and ``provision_text``.
    The fragment must describe a provision exactly as the whole-subtree render
    would, or a lazily-loaded body differs from the printed one — which is the
    same guarantee ``for_print`` makes, now with a second code path to hold it
    against.
    """
    return {
        "provision_id": prov.provision_id,
        # No fallback to the provision id.  The id is printed beside the
        # title, so falling back rendered "Part 2 — Part 2".  An untitled
        # provision has no title; the template omits the dash.
        "title": prov_versions[-1].title if prov_versions else "",
        # Whether anything sits under this provision.  A container has no
        # text of its own — every part, section and division in this
        # corpus has an empty body — so it must not be reported as text we
        # failed to supply.
        "is_container": is_container,
        # Its own permalink.  Nothing above article level carries text, so
        # a container page *is* its links — and the rail's "Subprovisions"
        # names only the direct children, which left every deeper
        # provision on the page unreachable without going back up.  The
        # matched provision links nowhere: it is already here.
        "url": (
            ""
            if is_active or not prov_versions
            else provision_permalink_url(
                code_name, prov.division, prov.provision_id,
                prov_versions[-1].version,
            )
        ),
        "division": prov.division,
        "active_versions": prov_versions,
        "is_active": is_active,
        # Only a row that has a version can be deferred; a row with nothing in
        # force renders its one line here and costs no request.
        "defer_text": defer_text and bool(prov_versions),
        # Where the body comes from when it is deferred.  Empty when there is
        # no version to name, which is exactly when nothing is deferred.
        "text_url": (
            provision_text_url(
                code_name, prov.division, prov.provision_id,
                prov_versions[-1].version,
            )
            if prov_versions else ""
        ),
    }


def provision_text(
    request: HttpRequest,
    code_edition: str,
    division: str,
    provision_id: str,
    version: int,
) -> HttpResponse:
    """One provision version's body.  HTMX fragment.

    The website's ``/api/provision``.  It exists so that text leaves this
    product one provision at a time and every departure is countable; see item
    3 of ``tasks/complete/reading-ledger-for-the-website.md``.

    Signed-in readers only.  Nothing anonymous links here — an anonymous
    permalink renders its whole subtree inline — so answering an anonymous
    request would open a second, unrecorded way to sweep the corpus for no
    feature at all.  It answers **403** rather than redirecting to the login
    page, because htmx swaps nothing on a non-2xx: an expired session leaves
    the heading in place instead of pasting a sign-in form into the body slot.

    Cross-references resolve at this version's own effective date, which is
    also what ``provision_permalink`` does for the version its URL names.  On
    a permalink the *descendants* instead inherit the matched version's date,
    so the two differ wherever a descendant came into force earlier — 28 of
    9,822 descendant rows, measured 21 August 2026.  It changes which version
    a citation links to, never the text.
    """
    if not request.user.is_authenticated:
        return HttpResponseForbidden("Sign in to read this provision.")

    code, _, edition_id = code_edition.partition("_")
    target = get_object_or_404(
        CodeEditionProvisionVersion.objects
        .select_related("provision__edition__code")
        .prefetch_related("tables"),
        provision__edition__code__code=code,
        provision__edition__edition_id=edition_id,
        provision__division=division,
        provision__provision_id=provision_id,
        version=version,
    )
    prov = target.provision
    # The gate, before any text is read.  A key changes how an account asks,
    # never what it may read — and the same holds for a fragment URL.
    if not edition_allowed(request.user, prov.edition.code_name):
        return HttpResponseForbidden("This edition is not in your plan.")

    code_name = prov.edition.code_name
    # Within-edition citations, linked inline.  Without this the deferred body
    # renders its cross-references as plain text while the inline one links
    # them, so the same provision reads differently depending on how it
    # arrived.
    annotate_versions(
        [target], code_name, on_date=target.effective_date, fan_out=True,
    )

    section = _section_row(
        prov,
        [target],
        code_name=code_name,
        is_active=False,
        is_container=CodeEditionProvision.objects.filter(
            parent_id=prov.pk, edition=prov.edition, division=division
        ).exists(),
        defer_text=False,
    )

    # The ledger, after the gate and before the response is built.  This is the
    # row the page render no longer writes.
    record_versions(request, [target])

    return render(
        request, "partials/_viewer_section_body.html", {"section": section}
    )


@corpus_conditional
def provision_permalink(
    request: HttpRequest,
    code_edition: str,
    division: str,
    provision_id: str,
    version: int,
    for_print: bool = False,
) -> HttpResponse:
    """A standalone view of one provision *at a specific version*.

    Targeted by regulation-clause links: ``version`` is the version that
    clause produced (v0 for a base regulation, v1+ for amendments).  There's
    no query date in this context, so the in-force / coverage chrome is
    omitted; the matched provision is pinned to the linked version and its
    descendants are shown as they read on that version's effective date.

    ``for_print`` (set by the ``/print/`` route) renders the same provision as
    an exhibit: same subtree, same partials, no navigation, page images cropped
    to the provision.  One view rather than two, because the guarantee this
    export makes is that a printed provision cannot show something the page
    does not — and two assemblies of the same subtree is exactly how that
    guarantee would quietly stop being true.
    """
    code, _, edition_id = code_edition.partition("_")
    matched = get_object_or_404(
        CodeEditionProvision.objects.select_related("edition__code", "parent"),
        edition__code__code=code,
        edition__edition_id=edition_id,
        division=division,
        provision_id=provision_id,
    )
    if not edition_allowed(request.user, matched.edition.code_name):
        return locked_edition_response(request, matched.edition, surface="permalink")
    target_version = get_object_or_404(
        CodeEditionProvisionVersion, provision=matched, version=version,
    )
    anchor_date = target_version.effective_date
    code_name = matched.edition.code_name

    if for_print and not request.user.is_authenticated:
        # The citation string is open to everybody — it carries our URL into
        # somebody else's document, which is the point of it.  The exhibit is
        # work product, and it is the natural moment to ask for an account.
        return redirect_to_login(request.get_full_path())

    # Hierarchical navigation: up to the parent, down to the direct children.
    # Each neighbour links to every version whose in-force window overlaps the
    # pinned version's, so a long-lived parent can point at several child
    # versions (and vice-versa).
    # The exhibit has no navigation — there is nowhere to click on paper — so
    # the nav queries are skipped rather than computed and dropped.
    nav_versions_prefetch = Prefetch(
        "versions",
        queryset=CodeEditionProvisionVersion.objects.only(
            "id", "provision_id", "version", "title", "effective_date", "ineffective_date",
        ),
    )
    nav_up: list[dict[str, Any]] = []
    if matched.parent_id and not for_print:
        parent = (
            CodeEditionProvision.objects
            .prefetch_related(nav_versions_prefetch)
            .get(pk=matched.parent_id)
        )
        nav_up.append(related_links(parent, target_version, code_name))
    nav_down: list[dict[str, Any]] = []
    if not for_print:
        child_provisions = (
            CodeEditionProvision.objects
            .filter(parent_id=matched.pk, edition=matched.edition, division=division)
            .prefetch_related(nav_versions_prefetch)
        )
        nav_down = [
            related_links(child, target_version, code_name)
            for child in sorted(
                child_provisions, key=lambda p: natural_provision_key(p.provision_id)
            )
        ]

    # Sibling pager: previous / next provision under the same parent, in
    # natural order, each shown as it reads on the pinned date.
    #
    # A root has no parent, and its siblings are the edition's other roots —
    # Division A beside B beside C, or Part 1 beside Part 2 in an edition with
    # no divisions.  Note the division filter is dropped there, deliberately:
    # everywhere else in the tree ``division`` scopes the query, but at the
    # root crossing divisions is the whole point of the row.
    nav_prev: dict[str, Any] | None = None
    nav_next: dict[str, Any] | None = None
    if not for_print:
        if matched.parent_id:
            siblings = sorted(
                CodeEditionProvision.objects
                .filter(
                    parent_id=matched.parent_id,
                    edition=matched.edition,
                    division=division,
                )
                .prefetch_related(nav_versions_prefetch),
                key=lambda p: natural_provision_key(p.provision_id),
            )
        else:
            siblings = edition_roots(matched.edition)
        pks = [p.pk for p in siblings]
        if matched.pk in pks:
            idx = pks.index(matched.pk)
            if idx > 0:
                nav_prev = _sibling_link(siblings[idx - 1], anchor_date, code_name)
            if idx < len(siblings) - 1:
                nav_next = _sibling_link(siblings[idx + 1], anchor_date, code_name)

    # Subtree: matched provision + all descendants (same edition/division),
    # unless that is more than a reader would ever scroll — see
    # ``corpus.subtrees.CONTENTS_THRESHOLD``.  The search overlay walks the same
    # way from a different root, which is why the walk is not written here.
    all_provisions, oversized = walk_subtree(
        matched, edition=matched.edition, division=division
    )

    # Too big to read: the page shows this provision's own text and a table of
    # contents for what is under it.  Nothing becomes unreachable — every
    # child is still linked, one hop further on.  The search overlay shows the
    # same block from the same builder, so a reader who meets the contents of
    # Part 9 there and again here meets one list.
    contents_ctx: dict[str, Any] = {
        "contents": [], "contents_total": 0, "contents_noun": "",
    }
    if oversized:
        all_provisions = [matched]
        contents_ctx = contents_view(matched, target_version, code_name, division)
        # The "Subprovisions" nav lists the same children as links.  Two lists
        # of one thing on one page is worse than either alone, and the
        # contents rows say more.
        nav_down = []

    # Descendants: the version in force on the linked version's effective
    # date.  The matched provision itself is pinned to exactly the linked
    # version (so a zero-duration base v0 still shows, which the date-based
    # in-force filter would otherwise drop).
    active = in_force_versions(all_provisions, anchor_date)
    by_provision: dict[int, list[CodeEditionProvisionVersion]] = {}
    for v in active:
        by_provision.setdefault(v.provision_id, []).append(v)

    by_provision[matched.pk] = [target_version]

    # Within-edition citations, linked inline.  This page pins a version rather
    # than a date, so a citation whose referent was amended mid-window fans out
    # into one link per target version — the presentation the hierarchy nav
    # already uses for a multi-version neighbour (_permalink_nav_item.html).
    annotate_versions(
        [v for versions in by_provision.values() for v in versions],
        code_name,
        on_date=anchor_date,
        fan_out=True,
    )

    # There is no in-place comparison here any more.  ``?compare=<version>``
    # rendered a second side-by-side diff on this page: the same feature as
    # ``/compare/`` but unable to cross an edition, without the redline floor,
    # and behind a URL that named a permalink with a modifier rather than
    # naming a comparison.  The rail's per-row ``compare`` links now go to
    # ``/compare/``.
    # Which of these provisions contain another one, so an empty body can be
    # told apart from a missing one.
    parent_pks = {p.parent_id for p in all_provisions if p.parent_id}

    # Deferred bodies.  A signed-in reader gets the matched provision's text
    # and the *headings* of everything under it; each body arrives through
    # ``provision_text`` as it is scrolled to.  See ``_defers_text``.
    defer_text = _defers_text(request, for_print)

    sections: list[dict[str, Any]] = []
    for prov in sorted(all_provisions, key=lambda p: natural_provision_key(p.provision_id)):
        sections.append(_section_row(
            prov,
            by_provision.get(prov.pk, []),
            code_name=code_name,
            is_active=prov.pk == matched.pk,
            is_container=(
                prov.pk in parent_pks
                or (bool(contents_ctx["contents"]) and prov.pk == matched.pk)
            ),
            # The provision the URL names is never deferred.  It is what the
            # reader asked for, and a page that answers a request for one
            # provision with a spinner is not a page.
            defer_text=defer_text and prov.pk != matched.pk,
        ))

    # The reading ledger.  Written from the versions this page actually
    # rendered, not from ``matched`` — the request names one provision and the
    # response can carry forty, and recording the name would report an account
    # served the whole corpus as holding about 2% of it.
    #
    # A deferred section delivered no text, so it records none; ``provision_text``
    # records its own when it answers.  That split is the point of item 3 of
    # ``tasks/complete/reading-ledger-for-the-website.md``: the ledger can only be as
    # granular as delivery is.
    #
    # The print branch never defers — it renders the whole subtree in one pass
    # with no ``CONTENTS_THRESHOLD``, and is the cheapest way to take text out
    # of the product.  A ledger with a hole where bulk delivery is easiest is
    # worse than none: it reads as a clean account.
    delivered, recorded = record_versions(
        request,
        [v for section in sections if not section["defer_text"]
         for v in section["active_versions"]],
    )

    # Engagement.  A print request is an *export*, not a view: recording both
    # would double-count the same reader in the view totals and make the export
    # counts unreadable against them.
    #
    # Written *after* the ledger, not before, because of ``delivered`` and
    # ``recorded`` below — and the page has to be assembled before either
    # number exists.  Nothing between the gate above and here returns, so the
    # move costs no event; a request that raises on the way now records
    # nothing, which is right, since a 500 delivered no reading.
    ledger_counts = {
        # What this response handed over, and what reached the ledger.  A page
        # that delivers forty texts and records three is not a silent day, so
        # ``ledger_health``'s day-level test passes it.  These two numbers make
        # a partial failure visible per request; ``record_versions`` explains
        # why they come from two different functions.
        "delivered": delivered,
        "recorded": recorded,
    }
    if for_print:
        record_event(
            request,
            event_type=EngagementEvent.EventType.EXPORT,
            object_type="CodeEditionProvisionVersion",
            object_id=target_version.pk,
            search_id=request.GET.get("search_id"),
            context={
                "kind": "provision_pdf",
                "division": division,
                "provision_id": provision_id,
                "code_edition": code_name,
                # The exhibit is the cheapest bulk delivery in the product: it
                # never defers and ignores CONTENTS_THRESHOLD.  It is the last
                # surface that should be missing from the watch.
                **ledger_counts,
            },
        )
    else:
        record_event(
            request,
            event_type=EngagementEvent.EventType.PROVISION_VERSION_VIEW,
            object_type="CodeEditionProvisionVersion",
            object_id=target_version.pk,
            search_id=request.GET.get("search_id"),
            context={
                "code": matched.edition.code.code,
                "edition_id": matched.edition.edition_id,
                "division": division,
                "provision_id": provision_id,
                "version": version,
                "surface": "permalink",
                # Followed to, or arrived at cold.  A reader follows links; a
                # script composes URLs.  See ``telemetry.events.arrival_context``.
                **arrival_context(request),
                **ledger_counts,
            },
        )

    provenance = None if for_print else provenance_result(
        matched, target_version, code_name, division, provision_id, request.user
    )
    annotate_permit_lines(
        (v for section in sections for v in section["active_versions"]),
        edition_gate(request.user),
    )

    if for_print:
        return _print_response(
            request,
            matched=matched,
            target_version=target_version,
            sections=sections,
            code_name=code_name,
            division=division,
            provision_id=provision_id,
            version=version,
            contents_ctx=contents_ctx,
        )

    return render(request, "regulation/provision_permalink.html", {
        "edition": matched.edition,
        "code_display_name": (
            f"{matched.edition.code.code} {matched.edition.edition_id}".strip()
        ),
        "division": division,
        "provision_id": provision_id,
        "version_number": version,
        "effective_date": anchor_date,
        "never_in_force": target_version.never_in_force,
        "nav_up": nav_up,
        "nav_down": nav_down,
        **contents_ctx,
        "nav_prev": nav_prev,
        "nav_next": nav_next,
        # The top of the ladder, reachable from any depth. "Within" climbs one
        # parent at a time and stops at a root, which left a reader inside
        # Division B with no way out of it; this row is the way out, and from
        # there the editions sit side by side.
        "nav_edition": {
            "label": f"{matched.edition.code.code} {matched.edition.edition_id}".strip(),
            "url": edition_contents_url(code_name),
        },
        "provenance": provenance,
        "sections": sections,
        # Every regulation that enacted text shown here, base and amending
        # alike.  A consolidated provision is not the work of one instrument.
        "crown_years": crown_years_for_provisions(
            {v.provision for section in sections for v in section["active_versions"]}
        ),
        "active_provision_id": provision_id,
        "transition_active": False,
        # Fan-in: the provisions that pointed *here* while this version stood.
        # Not in the printed code — only a whole-edition index can answer it.
        "cited_by": cited_by(target_version, matched, code_name),
        # The exhibit, linked from the foot of the page as well as from the
        # Cite menu.  Inside the menu it was two clicks and a lazy load deep,
        # which is a strange place to keep one of the four measured exports —
        # /compare/ has offered the same link in the open all along.
        "print_url": provision_print_url(code_name, division, provision_id, version),
        "print_needs_sign_in": not request.user.is_authenticated,
        # Search-engine metadata: a per-page title, description and canonical
        # URL. Built in corpus.seo rather than in the template because the
        # canonical rule is shared with the sitemap and must not be restated.
        **provision_page_meta(matched, target_version),
        # The schema.org/Legislation block. Built here rather than merged into
        # provision_page_meta because it needs the request's origin to make its
        # URLs absolute, and that helper deliberately knows nothing of the
        # request. base.html prints it only where it is set, so the locked
        # teaser above carries no block without a tier test of its own.
        "jsonld": provision_jsonld(
            matched, target_version, origin=site_origin(request)
        ),
    })
