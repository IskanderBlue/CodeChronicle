"""Direct API endpoint for comparing two provision versions (``GET /api/compare``).

Wraps :mod:`corpus.lineage.compare` and the shared HTML differ so API callers
and MCP clients get the same earlier-to-later ordering, pairing basis, and
redline-floor rules as the ``/compare/`` web page.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ninja import Router, Schema

from accounts.access import edition_allowed
from corpus.lineage.compare import (
    REDLINE_FLOOR,
    PreparedPair,
    pairing_basis,
    parse_version_ref,
    resolve_version_ref,
    version_ref,
)
from search.formatters.formatters import diff_html_content, diff_is_empty, diff_similarity
from web.api.auth import require_api_key
from web.api.provisions import provision_out, record_fetch
from web.api.schemas import ProvisionOut

compare_router = Router(tags=["compare"])

COMPARE_HELP = {
    "docs_url": "/api/docs",
    "keys_url": "/settings/#api",
    "upgrade_url": "/pricing/#api-mcp",
}


class CompareErrorResponse(Schema):
    """Standard error envelope for ``/api/compare``."""

    success: bool
    data: dict[str, Any] | None = None
    results: list[Any] = []
    error: str
    meta: dict[str, str] | None = None


class PairingBasisOut(Schema):
    """Why the two compared versions are paired."""

    state: str
    verb: str = ""
    reversed: bool = False


class CompareDataOut(Schema):
    """Comparison payload for two provision versions."""

    earlier: ProvisionOut
    later: ProvisionOut
    earlier_diff_html: str | None = None
    later_diff_html: str | None = None
    redline: bool
    text_unchanged: bool
    similarity: float
    cross_edition: bool
    basis: PairingBasisOut
    compare_url: str


class CompareMetaOut(Schema):
    """Normalised version references for the compared pair."""

    a: str
    b: str


class CompareResponse(Schema):
    """Envelope for ``GET /api/compare``."""

    success: bool
    data: CompareDataOut
    error: str | None = None
    meta: CompareMetaOut


@compare_router.get(
    "/compare",
    response={
        200: CompareResponse,
        400: CompareErrorResponse,
        401: CompareErrorResponse,
        403: CompareErrorResponse,
        404: CompareErrorResponse,
    },
)
def api_compare_versions(
    request: Any,
    a: str,
    b: str,
    force_redline: bool = False,
) -> Any:
    """Compare two provision versions by permalink reference.

    Pass two version references such as ``OBC_2006/B/3.2.6.8./v0`` and
    ``OBC_2006/B/3.2.6.4./v1``.  The pair is ordered earlier-to-later before
    diffing.  Both texts are recorded in the account's reading ledger.
    """
    denied = require_api_key(request)
    if denied:
        return denied

    ref_a = parse_version_ref(a)
    ref_b = parse_version_ref(b)
    if ref_a is None or ref_b is None:
        return 400, {
            "success": False,
            "data": None,
            "error": (
                "Both 'a' and 'b' must be version references such as "
                "'OBC_2006/B/3.2.6.8./v0'."
            ),
            "meta": COMPARE_HELP,
        }

    version_a = resolve_version_ref(ref_a)
    if version_a is None:
        return 404, {
            "success": False,
            "data": None,
            "error": f"{ref_a.provision_id} v{ref_a.version} is not in {ref_a.code_edition}.",
            "meta": COMPARE_HELP,
        }

    version_b = resolve_version_ref(ref_b)
    if version_b is None:
        return 404, {
            "success": False,
            "data": None,
            "error": f"{ref_b.provision_id} v{ref_b.version} is not in {ref_b.code_edition}.",
            "meta": COMPARE_HELP,
        }

    if version_a.pk == version_b.pk:
        return 400, {
            "success": False,
            "data": None,
            "error": "A comparison needs two different versions.",
            "meta": COMPARE_HELP,
        }

    for version in (version_a, version_b):
        code_name = version.provision.edition.code_name
        if not edition_allowed(request.user, code_name):
            return 403, {
                "success": False,
                "data": None,
                "error": f"{code_name} is not included in this plan.",
                "meta": COMPARE_HELP,
            }

    earlier, later = sorted(
        (version_a, version_b),
        key=lambda v: (v.effective_date or date.min, v.version),
    )

    record_fetch(request.user, earlier)
    record_fetch(request.user, later)

    basis = pairing_basis(earlier, later)
    similarity = diff_similarity(earlier.html, later.html)
    redline = force_redline or similarity >= REDLINE_FLOOR
    old_diff, new_diff = (
        diff_html_content(earlier.html, later.html) if redline else (None, None)
    )
    earlier_ref = version_ref(earlier)
    later_ref = version_ref(later)

    return {
        "success": True,
        "data": {
            "earlier": provision_out(earlier),
            "later": provision_out(later),
            "earlier_diff_html": old_diff,
            "later_diff_html": new_diff,
            "redline": redline,
            "text_unchanged": diff_is_empty(earlier.html, later.html),
            "similarity": round(similarity, 4),
            "cross_edition": earlier.provision.edition_id != later.provision.edition_id,
            "basis": {
                "state": basis.state,
                "verb": basis.verb,
                "reversed": basis.reversed_,
            },
            "compare_url": PreparedPair(earlier_ref, later_ref).url,
        },
        "error": None,
        "meta": {
            "a": earlier_ref.path,
            "b": later_ref.path,
        },
    }
