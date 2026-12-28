"""Helper views and builders for provision permalinks, deferred text, and print exhibits."""

from datetime import date
from typing import Any

from django.db.models import prefetch_related_objects
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from accounts.access import edition_allowed
from core.models import (
    CodeEditionProvision,
    CodeEditionProvisionVersion,
)
from corpus.citations import in_force_phrase
from corpus.cross_refs import annotate_versions
from corpus.permalinks import (
    provision_permalink_url,
    provision_text_url,
)
from corpus.printing.page_crops import build_crops
from corpus.printing.print_options import apply_tables_mode, resolve_tables_mode, toggle_query
from corpus.seo import (
    amending_regulations,
    base_regulation,
    exhibit_title,
    last_governed_day,
    provision_page_meta,
    site_origin,
)
from corpus.transition_rules import merge_notices
from telemetry.attribution import crown_years_for_provisions
from telemetry.reading_ledger import record_versions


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
        .in_force_on(query_date)
        .select_related("provision", "transition_provision__provision")
        .prefetch_related("tables", "contributing_reg_clauses__regulation")
        .order_by("provision_id", "version")
    )
    return list(versions)


def sibling_link(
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


def print_response(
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


def defers_text(request: HttpRequest, for_print: bool) -> bool:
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


def section_row(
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

    section = section_row(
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
