"""The permit check: which text applies to a permit.

A provision with a relevant transition rule shows one line, and the line opens
this panel.  The reader clicks through the flowchart, one box at a time.
``corpus.permit_check`` owns the rules, and ``web.views.permits`` owns the
permit; this view reads the request and builds the links.
"""

from dataclasses import replace
from typing import Any
from urllib.parse import urlencode

from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from accounts.access import edition_gate
from core.models import CodeEditionProvisionVersion
from corpus.citations import in_force_phrase
from corpus.lineage.compare import parse_version_ref, resolve_version_refs, version_ref
from corpus.permalinks import provision_permalink_url, provision_text_url
from corpus.permit_check import (
    PermitWalk,
    RuleLoader,
    answer_lines,
    branch_for,
    open_folds,
    permits_of,
    walk_permit,
    without_answers,
)
from corpus.permits import KINDS, in_order
from corpus.seo import exhibit_title, site_origin
from corpus.transition_rules import edition_label
from data.search_limits import SEARCH_RESULT_CAP
from telemetry.attribution import crown_years_for_provisions
from web.views.exports import version_from_request
from web.views.permits import CurrentPermit, current_permit, save_context
from web.views.regulation import locked_edition_response


def _open_version(request: HttpRequest) -> CodeEditionProvisionVersion | HttpResponse:
    """The version that ``v`` names, or the answer that refuses it."""
    version = version_from_request(request)
    if version is None:
        return HttpResponseBadRequest("Unknown provision version.")
    edition = version.provision.edition
    if not edition_gate(request.user)(edition.code_name):
        return locked_edition_response(request, edition, surface="permit_check")
    return version


@never_cache
@require_GET
def permit_check(request: HttpRequest) -> HttpResponse:
    """The panel.  HTMX fragment: the boxes so far, and the next one or the result."""
    version = _open_version(request)
    if isinstance(version, HttpResponse):
        return version

    loader = RuleLoader([version], edition_gate(request.user))
    context = _walk_context(request, version, current_permit(request, request.GET), loader)
    if context["walk"] and request.user.is_authenticated:
        _add_text_urls(context["walk"])
    return context["current"].announce(render(request, "partials/_permit_check.html", {
        **context,
        # A rule that tests no permit is not part of the answer.  Its words are.
        "other_rules": [
            notice for notice in loader.notices([version]).get(version.pk, [])
            if not notice.rule.permits
        ],
    }))


def _walk_context(
    request: HttpRequest,
    version: CodeEditionProvisionVersion,
    current: CurrentPermit,
    loader: RuleLoader,
) -> dict[str, Any]:
    """The flowchart, for the panel and for its own page."""
    kinds = permits_of(version, loader)
    if not current.permit.kind and len(kinds) == 1:
        current = replace(current, permit=replace(current.permit, kind=kinds[0]))
    kind, ref = current.permit.kind, version_ref(version).path
    return {
        "current": current,
        "version": version,
        "provision": version.provision,
        "version_ref": ref,
        "asks_permit": bool(kinds),
        "permit": current.permit,
        "permit_query": current.query,
        "saved": current.saved,
        "changed": current.changed,
        **save_context(request, current.saved),
        # One kind that agrees with the permit is no question.
        "kinds": in_order({*kinds, kind} - {""}) if kinds and kinds != [kind] else [],
        "walk": walk_permit(version, current.permit, loader) if kinds and kind else None,
        "branch_query": branch_query(ref, kind),
    }


def branch_query(ref: str, kind: str) -> str:
    """The start of a link that opens a fold.  The fold adds ``b``, its answers."""
    return urlencode({"v": ref, "kind": kind}, safe="/")


@never_cache
@require_GET
def permit_branch(request: HttpRequest) -> HttpResponse:
    """The boxes behind a fold of the flowchart.  HTMX fragment.

    It shows a way that the permit does not take, so it stores nothing.
    """
    kind = request.GET.get("kind", "")
    if kind not in KINDS:
        return HttpResponseBadRequest("Unknown kind of permit.")
    version = _open_version(request)
    if isinstance(version, HttpResponse):
        return version
    box = branch_for(
        version, kind, request.GET.get("b", ""),
        RuleLoader([version], edition_gate(request.user)),
    )
    return render(request, "partials/_permit_box.html", {
        "box": box, "branch_query": branch_query(request.GET["v"], kind),
    })


@never_cache
@require_GET
def permit_flowchart(request: HttpRequest) -> HttpResponse:
    """The page of the permit flowchart, for the screen and for paper.

    ``fold`` names each open fold.  ``answers=off`` leaves out the permit: the
    boxes stay, and each way names its text.  ``rules=off`` leaves out the words
    of the rules.  A click on an answer loads only the inside of the page.  To open
    the page is not an export: the print button records
    that (``web.views.exports.record_export``).
    """
    version = _open_version(request)
    if isinstance(version, HttpResponse):
        return version
    provision, edition = version.provision, version.provision.edition
    if not request.user.is_authenticated:
        # The same line as the other exhibits: work product needs an account.
        return redirect_to_login(request.get_full_path())

    current = current_permit(request, request.GET)
    if current.saved and not save_context(request, current.saved)["saved_name"]:
        # A link from somebody else: its permit is not a row of this account.
        current = replace(current, saved=None)
    loader = RuleLoader([version], edition_gate(request.user))
    context = _walk_context(request, version, current, loader)
    current, walk = context["current"], context["walk"]
    has_answers = not current.permit.is_empty
    hidden = {
        name for name in ("answers", "rules") if request.GET.get(name) == "off"
    }
    ways = request.GET.getlist("fold")
    if walk:
        open_folds(walk, ways, version, current.permit.kind, loader)
        if has_answers and "answers" in hidden:
            without_answers(walk)

    def _query(off: set[str]) -> str:
        """The page as it is now, with these parts hidden."""
        return "&".join([
            urlencode({"v": context["version_ref"]}, safe="/"), current.query,
            urlencode([(name, "off") for name in sorted(off)] + [("fold", w) for w in ways]),
        ]).rstrip("&")

    label = edition_label(edition)
    division = f"Div {provision.division} " if provision.division else ""
    part = "HX-Request" in request.headers
    template = "partials/_permit_flow.html" if part else "permit_flowchart.html"
    response = render(request, template, {
        **context,
        "print_mode": True,
        "code_display_name": label,
        "window_phrase": in_force_phrase(version, edition),
        "hide_answers": "answers" in hidden,
        "answers_toggle_query": _query(hidden ^ {"answers"}) if has_answers else "",
        "rules": "rules" not in hidden,
        "rules_toggle_query": _query(hidden ^ {"rules"}),
        "retrieved": timezone.localdate(),
        "site_origin": site_origin(request),
        "version_path": provision_permalink_url(
            edition.code_name, provision.division, provision.provision_id, version.version),
        # The page also quotes the articles that contain the rules.
        "crown_years": crown_years_for_provisions({
            provision,
            *(n.rule.article.provision for n in (walk.rules if walk else ()) if n.rule.article),
        }),
        "meta_title": exhibit_title(
            f"{label} {division}{provision.provision_id} v{version.version} permit flowchart",
            timezone.localdate(),
        ),
    })
    if part:
        # The address follows the answers, so a reload shows the same page.
        response["HX-Replace-Url"] = f"{request.path}?{_query(hidden)}"
    return current.announce(response)


def _add_text_urls(walk: PermitWalk) -> None:
    """The route that serves one text: it has the gate and the reading ledger."""
    for text in (
        text for outcome in walk.outcomes
        for kept in outcome.check.kept for text in kept.texts
    ):
        if text.version and text.url:
            earlier = text.version.provision
            text.text_url = provision_text_url(
                earlier.edition.code_name, earlier.division,
                earlier.provision_id, text.version.version,
            )


@csrf_exempt
@never_cache
@require_POST
def permit_lines(request: HttpRequest) -> JsonResponse:
    """The answer for each line of a page: ``{version reference: HTML}``.

    Empty HTML: no rule applies to the permit, so the page hides the line.  A
    version that is not here keeps its line, because a rule can still apply.

    A POST because the list of a full page of results is too long for a URL.
    It changes nothing, so it needs no CSRF token, and an anonymous reader gets
    no cookie.
    """
    permit = current_permit(request, request.POST).permit
    refs = [parse_version_ref(value) for value in request.POST.getlist("v")[:SEARCH_RESULT_CAP]]
    if permit.is_empty:
        return JsonResponse({})
    may_read = edition_gate(request.user)
    versions = {
        ref.path: version
        for ref, version in resolve_version_refs(ref for ref in refs if ref).items()
        if may_read(version.provision.edition.code_name)
    }
    answers = answer_lines(list(versions.values()), permit, may_read)
    return JsonResponse({
        value: "" if answer.no_rule_applies
        else render_to_string("partials/_permit_answer.html", {"answer": answer})
        for value, version in versions.items()
        if (answer := answers.get(version.pk)) and (answer.check.kept or answer.no_rule_applies)
    })
