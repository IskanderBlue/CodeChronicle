"""Proof article #2: how a permit transition goes wrong — and how to follow it.

Walks one real permit through OBC 2006 Division B 3.2.6.4. / 3.2.6.8. (O. Reg.
205/08 renumbering on 2010-04-01 under transition rule C 4.1.3.1.) and a second
example where a later transition rule overrides an earlier one for part of an
Article (OBC 2006 Division B 3.3.4.7., glass in guards, under C 4.1.5.1.(3)).

Every text is in OBC 2006 (the free-tier edition), rendered live from the
corpus using the same shipping partials as the product itself.  No form and no
CSRF token on this page, so ``@corpus_conditional`` keeps it cacheable.
"""

from datetime import date
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse

from accounts.access import edition_allowed, edition_gate
from core.models import CodeEditionProvisionVersion
from corpus.cross_refs import annotate_versions
from corpus.lineage.compare import REDLINE_FLOOR, PreparedPair, version_ref
from corpus.permalinks import provision_permalink_url
from corpus.permit_check import RuleLoader, walk_permit
from corpus.permits import BUILDING, Permit
from corpus.seo import article_jsonld, last_governed_day, site_origin
from data.guard_height_article import Ref
from data.permit_transition_article import (
    ELEVATOR_EARLIER_RULE,
    ELEVATOR_TRANSITION_RULE,
    ELEVATOR_WRONG_SUBJECT,
    GLASS_GUARD_AFTER,
    GLASS_GUARD_BEFORE,
    GLASS_GUARD_TRANSITION_RULE,
    RENUMBERED_326_ARTICLES,
)
from search.formatters.formatters import diff_html_content, diff_similarity
from web.http_cache import corpus_conditional
from web.views.compare import comparison_side
from web.views.landing import PERMIT_SPECIMEN, PERMIT_SPECIMEN_FACTS
from web.views.permit_check import branch_query
from web.views.regulation import provenance_result

PERMIT_TRANSITION_META_TITLE = (
    "How an Ontario Building Code transition rule goes wrong — and how to follow it"
)
PERMIT_TRANSITION_META_DESCRIPTION = (
    "When O. Reg. 205/08 renumbered seven OBC 2006 articles on 2010-04-01, "
    "searching on the permit issue date or opening the earlier version of the "
    "same article number gave the wrong rule. A worked example with C 4.1.3.1. "
    "and glass in guards under C 4.1.5.1.(3)."
)

PERMIT_TRANSITION_PUBLISHED = date(2026, 12, 28)
PERMIT_TRANSITION_MODIFIED = date(2026, 12, 28)


def _fetch_obc_version(ref: Ref) -> CodeEditionProvisionVersion | None:
    edition_id, division, provision_id, number = ref
    return (
        CodeEditionProvisionVersion.objects.select_related("provision__edition__code")
        .filter(
            provision__edition__code__code="OBC",
            provision__edition__edition_id=edition_id,
            provision__division=division,
            provision__provision_id=provision_id,
            version=number,
        )
        .first()
    )


def _load_article_versions() -> dict[Ref, CodeEditionProvisionVersion]:
    refs = {
        PERMIT_SPECIMEN,
        ELEVATOR_WRONG_SUBJECT,
        ELEVATOR_EARLIER_RULE,
        ELEVATOR_TRANSITION_RULE,
        GLASS_GUARD_BEFORE,
        GLASS_GUARD_AFTER,
        GLASS_GUARD_TRANSITION_RULE,
    }
    loaded: dict[Ref, CodeEditionProvisionVersion] = {}
    for ref in refs:
        version = _fetch_obc_version(ref)
        if version is None:
            continue
        annotate_versions(
            [version],
            version.provision.edition.code_name,
            on_date=version.effective_date,
        )
        loaded[ref] = version
    return loaded


def _provision_card(
    version: CodeEditionProvisionVersion, user: Any
) -> dict[str, Any]:
    provision = version.provision
    code_name = provision.edition.code_name
    return {
        "provenance": provenance_result(
            provision,
            version,
            code_name,
            provision.division,
            provision.provision_id,
            user,
        ),
        "version": version,
        "edition_year": provision.edition.year,
        "division": provision.division,
        "provision_id": provision.provision_id,
        "last_day": last_governed_day(version.ineffective_date),
        "url": provision_permalink_url(
            code_name, provision.division, provision.provision_id, version.version
        ),
        "locked": not edition_allowed(user, code_name),
    }


def _comparison_block(
    earlier: CodeEditionProvisionVersion,
    later: CodeEditionProvisionVersion,
    user: Any,
) -> dict[str, Any]:
    similarity = diff_similarity(earlier.html, later.html)
    redline = similarity >= REDLINE_FLOOR
    old_diff, new_diff = (None, None)
    if redline:
        old_diff, new_diff = diff_html_content(
            earlier.linked_html or earlier.html,
            later.linked_html or later.html,
        )
    side_a = comparison_side(earlier, "A")
    side_b = comparison_side(later, "B")
    return {
        "date": later.effective_date,
        "side_a": side_a,
        "side_b": side_b,
        "sides": [side_a, side_b],
        "old_diff": old_diff,
        "new_diff": new_diff,
        "redline": redline,
        "similarity_pct": round(similarity * 100),
        "compare_url": PreparedPair(version_ref(earlier), version_ref(later)).url,
        "locked": any(
            not edition_allowed(user, version.provision.edition.code_name)
            for version in (earlier, later)
        ),
    }


def _renumbered_rows() -> list[dict[str, Any]]:
    """Before/after titles and permalinks for the 7 renumbered 3.2.6.x articles."""
    versions = list(
        CodeEditionProvisionVersion.objects.select_related("provision__edition__code")
        .filter(
            provision__edition__code__code="OBC",
            provision__edition__edition_id="2006",
            provision__division="B",
            provision__provision_id__in=RENUMBERED_326_ARTICLES,
            version__in=(0, 1),
        )
        .only(
            "version",
            "title",
            "effective_date",
            "provision__division",
            "provision__provision_id",
            "provision__edition__edition_id",
            "provision__edition__code__code",
        )
    )
    by_key = {(v.provision.provision_id, v.version): v for v in versions}
    rows: list[dict[str, Any]] = []
    for pid in RENUMBERED_326_ARTICLES:
        v0 = by_key.get((pid, 0))
        v1 = by_key.get((pid, 1))
        if v0 is None or v1 is None:
            continue
        code_name = v0.provision.edition.code_name
        rows.append(
            {
                "provision_id": pid,
                "before_title": v0.title,
                "before_url": provision_permalink_url(code_name, "B", pid, v0.version),
                "after_title": v1.title,
                "after_url": provision_permalink_url(code_name, "B", pid, v1.version),
            }
        )
    return rows


def _elevator_flowchart(
    version: CodeEditionProvisionVersion | None, user: Any
) -> dict[str, Any]:
    if version is None:
        return {}
    permit = Permit.read(BUILDING, PERMIT_SPECIMEN_FACTS)
    walk = walk_permit(version, permit, RuleLoader([version], edition_gate(user)))
    if not walk.shows_result:
        return {}
    provision = version.provision
    return {
        "walk": walk,
        "permit": permit,
        "branch_query": branch_query(version_ref(version).path, permit.kind),
        "title": version.title,
        "cite": provision.provision_id,
        "url": provision_permalink_url(
            provision.edition.code_name,
            provision.division,
            provision.provision_id,
            version.version,
        ),
    }


@corpus_conditional
def permit_transition(request: HttpRequest) -> HttpResponse:
    """Proof article #2: how a transition rule and renumbering interact."""
    loaded = _load_article_versions()
    v_new = loaded.get(PERMIT_SPECIMEN)
    v_wrong = loaded.get(ELEVATOR_WRONG_SUBJECT)
    v_correct = loaded.get(ELEVATOR_EARLIER_RULE)
    v_rule_4131 = loaded.get(ELEVATOR_TRANSITION_RULE)
    v_glass_old = loaded.get(GLASS_GUARD_BEFORE)
    v_glass_new = loaded.get(GLASS_GUARD_AFTER)
    v_rule_4151 = loaded.get(GLASS_GUARD_TRANSITION_RULE)

    wrong_subject_pair = (
        _comparison_block(v_wrong, v_new, request.user)
        if v_wrong and v_new
        else None
    )
    renumbered_pair = (
        _comparison_block(v_correct, v_new, request.user)
        if v_correct and v_new
        else None
    )
    glass_guard_pair = (
        _comparison_block(v_glass_old, v_glass_new, request.user)
        if v_glass_old and v_glass_new
        else None
    )

    path = reverse("web:permit_transition")
    return render(
        request,
        "permit_transition.html",
        {
            "flowchart": _elevator_flowchart(v_new, request.user),
            "wrong_subject_pair": wrong_subject_pair,
            "renumbered_pair": renumbered_pair,
            "rule_4131": (
                _provision_card(v_rule_4131, request.user) if v_rule_4131 else None
            ),
            "renumbered_rows": _renumbered_rows(),
            "glass_guard_pair": glass_guard_pair,
            "rule_4151": (
                _provision_card(v_rule_4151, request.user) if v_rule_4151 else None
            ),
            "retrieved": date.today(),
            "meta_title": PERMIT_TRANSITION_META_TITLE,
            "meta_description": PERMIT_TRANSITION_META_DESCRIPTION,
            "canonical_path": path,
            "jsonld": article_jsonld(
                headline=PERMIT_TRANSITION_META_TITLE,
                description=PERMIT_TRANSITION_META_DESCRIPTION,
                path=path,
                origin=site_origin(request),
                published=PERMIT_TRANSITION_PUBLISHED,
                modified=PERMIT_TRANSITION_MODIFIED,
            ),
        },
    )
