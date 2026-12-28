"""
Django Ninja API endpoints for CodeChronicle.

``/api/search``, ``/api/codes`` and ``/api/history`` need an API key, held by
an account with an active Pro subscription (``web.api.auth``).  ``/api/health`` and
``/api/event`` are open — the first so a monitor can reach it, the second
because it is the website's own engagement beacon.

Nothing in the website calls the three key-only endpoints, so a browser cookie
buys nothing here and is not accepted.
"""

import json
import logging
import time
from datetime import date

from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from ninja import NinjaAPI, Schema
from ninja.errors import ValidationError
from ninja.parser import Parser

from accounts.access import edition_allowed
from core.models import CodeEdition, EngagementEvent, SearchHistory
from corpus.transition_rules import merge_notices, notices_for
from search.service import PROVINCE_NAMES, run_search
from shared.cache_lock import cache_increment_with_ttl
from shared.dates import parse_iso_date
from shared.ip import extract_client_ip, visitor_range
from telemetry.events import record_event
from web.api.auth import (
    ApiAuthError,
    api_key_auth,
    apply_search_throttle,
    release_search_throttle,
)
from web.api.provisions import find_provision, provision_out, record_fetch, version_in_force
from web.api.schemas import (
    ProvisionMetaOut,
    ProvisionOut,
    ResultOut,
    SearchMetaOut,
    TransitionRuleOut,
    flatten,
    result_out,
    transition_rule_out,
)

logger = logging.getLogger(__name__)

class _FlexibleBodyParser(Parser):
    """Parse JSON bodies normally, falling back to form data or empty dict.

    Keeps OpenAPI ``SearchRequest`` accurate while remaining backward-compatible
    with form-encoded POSTs and returning a clean 400 ``ApiErrorResponse`` on
    malformed JSON / invalid UTF-8 instead of Ninja's generic error payload.
    """

    def parse_body(self, request: HttpRequest) -> dict[str, object]:
        content_type = (request.content_type or "").lower()
        if content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            return {k: v for k, v in request.POST.items()}
        if not request.body:
            return {}
        try:
            raw_body = request.body.decode("utf-8").strip()
            if not raw_body:
                return {}
            parsed = json.loads(raw_body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}


api = NinjaAPI(
    title="CodeChronicle API",
    version="0.1.0",
    parser=_FlexibleBodyParser(),
    description=(
        "Historical Canadian Building Code search. "
        "Authenticate with an API key issued from your CodeChronicle settings "
        "page, sent as `Authorization: Bearer <key>`. An active Pro "
        "subscription is required. `/health` needs no key."
    ),
)


@api.exception_handler(ApiAuthError)
def _handle_api_auth_error(request: HttpRequest, exc: ApiAuthError) -> HttpResponse:
    return api.create_response(request, exc.payload, status=exc.status)


@api.exception_handler(ValidationError)
def _handle_validation_error(request: HttpRequest, exc: ValidationError) -> HttpResponse:
    parts = []
    for err in exc.errors:
        loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
        msg = err.get("msg", "Invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    message = "; ".join(parts) if parts else "Invalid request payload."
    return api.create_response(
        request,
        {
            "success": False,
            "results": [],
            "error": message,
            "meta": None,
        },
        status=422,
    )


class ApiErrorResponse(Schema):
    """Every refusal, in the same envelope as an answer.

    ``results`` is always empty and is kept so one client can read a refusal
    and an answer with the same code.  ``meta`` carries the links a caller
    acts on (where the docs are, where keys are made, where to subscribe),
    which is why it is not the search's ``meta``.
    """

    success: bool
    results: list[ResultOut] = []
    error: str
    meta: dict[str, str] | None = None


class CodeRow(Schema):
    id: str
    code: str
    edition_id: str
    year: int
    name: str


class CodesResponse(Schema):
    success: bool
    results: list[CodeRow]
    error: str | None = None


class SearchRequest(Schema):
    """Request body for ``POST /api/search``."""

    query: str = ""
    date: str | None = None
    province: str | None = None


class SearchResponse(Schema):
    """One entry per matched provision, most relevant first."""

    success: bool
    results: list[ResultOut]
    #: Each transition rule that applies to a result, one time.
    transition_rules: list[TransitionRuleOut] = []
    error: str | None = None
    meta: SearchMetaOut | None = None


class HealthResponse(Schema):
    status: str
    database: str
    detail: str | None = None


class HistoryItem(Schema):
    query: str
    timestamp: str
    result_count: int


class HistoryResponse(Schema):
    success: bool
    results: list[HistoryItem]
    error: str | None = None


class EventPayload(Schema):
    event_type: str
    object_type: str = ""
    object_id: int | None = None
    search_id: int | None = None
    context: dict = {}


#: The event types the website's own script sends (``ccPostEvent`` in
#: ``templates/search.html``).  The server records every other type itself, and
#: some of those rows carry decisions: an ``api_throttle`` row stops the
#: operator notice for the rest of the day.  So no caller may write one.
BEACON_EVENT_TYPES = frozenset({
    EngagementEvent.EventType.RESULT_LINK_CLICK.value,
    EngagementEvent.EventType.PROVISION_VERSION_VIEW.value,
})

#: Largest ``context`` a beacon may send, as JSON text.  The longest real one
#: holds a link address and a 60-character label.
BEACON_CONTEXT_MAX_CHARS = 4000

#: Events one address may send in an hour.  Generous, because an office can
#: share one address.  A lost event costs nothing to the reader.
BEACON_EVENTS_PER_HOUR = 300


class EventResponse(Schema):
    success: bool
    error: str | None = None


#: Where a caller goes when a provision is not there or not theirs.  The list
#: of editions is the useful answer to both: it says what this account can ask
#: for, which is what a wrong edition key and a locked edition both need.
_NOT_FOUND_HELP = {"editions_url": "/api/codes", "docs_url": "/api/docs"}


def _load_code_rows_from_db() -> list[dict[str, str | int]]:
    """Primary source for code listings."""
    editions = CodeEdition.objects.select_related("code").all()
    rows: list[dict[str, str | int]] = []
    for edition in editions:
        rows.append(
            {
                "id": edition.code_name,
                "code": edition.code.code,
                "edition_id": edition.edition_id,
                "year": edition.year,
                "name": f"{edition.code.code} {edition.year}".strip(),
            }
        )

    rows.sort(key=lambda row: str(row["name"]))
    return rows


@api.get(
    "/codes",
    auth=api_key_auth,
    response={200: CodesResponse, 401: ApiErrorResponse, 403: ApiErrorResponse, 503: ApiErrorResponse},
)
def list_codes(request):
    """List known code editions from DB-backed metadata."""
    try:
        rows = _load_code_rows_from_db()
    except Exception:
        logger.exception("Failed to load code metadata from database")
        return 503, {
            "success": False,
            "results": [],
            "error": "Code metadata is temporarily unavailable.",
        }

    if not rows:
        return 503, {
            "success": False,
            "results": [],
            "error": "Code metadata is unavailable from the database.",
        }

    return {"success": True, "results": rows, "error": None}


@api.get("/health", response={200: HealthResponse, 503: HealthResponse})
def health_check(request):
    """Health check endpoint."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("Health check database query failed")
        return 503, {
            "status": "error",
            "database": "unavailable",
            "detail": "database unavailable",
        }

    return {"status": "ok", "database": "ok"}


def _normalize_province(value: str | None) -> str | None:
    """Uppercase a province override; drop anything not a known code.

    ``date`` gets no such treatment here on purpose — ``run_search``
    validates it and returns a correctable message, whereas a silently
    dropped override would fall back to the LLM-parsed date.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    code = value.strip().upper()
    return code if code in PROVINCE_NAMES else None


def _extract_search_params_from_request(request) -> dict[str, str | None]:
    """
    Extract query, date, and province from form-encoded or JSON bodies.

    Returns a dict with keys ``query``, ``date``, and ``province``.
    ``query`` is an empty string when absent; the other two are ``None``.
    ``province`` is normalized to a known upper-case two-letter code or
    ``None``.
    """
    params: dict[str, str | None] = {"query": "", "date": None, "province": None}

    # Form-encoded body takes priority (matches UI behaviour)
    form_query = request.POST.get("query")
    if isinstance(form_query, str) and form_query.strip():
        params["query"] = form_query.strip()
        params["date"] = request.POST.get("date") or None
        params["province"] = _normalize_province(request.POST.get("province"))
        return params

    if not request.body:
        return params

    try:
        raw_body = request.body.decode("utf-8").strip()
        if not raw_body:
            return params
        body = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return params

    if not isinstance(body, dict):
        return params

    query = body.get("query")
    if isinstance(query, str):
        params["query"] = query.strip()

    date = body.get("date")
    if isinstance(date, str) and date.strip():
        params["date"] = date.strip()

    params["province"] = _normalize_province(body.get("province"))

    return params


@api.post(
    "/search",
    auth=api_key_auth,
    response={
        200: SearchResponse,
        400: ApiErrorResponse,
        401: ApiErrorResponse,
        403: ApiErrorResponse,
        422: ApiErrorResponse,
        429: ApiErrorResponse,
        500: ApiErrorResponse,
        503: ApiErrorResponse,
    },
)
def search(request: HttpRequest, response: HttpResponse, payload: SearchRequest | None = None):
    """
    Search building codes with natural language query.

    Optional JSON body fields:
      - ``date`` (YYYY-MM-DD): overrides the LLM-parsed construction date.
      - ``province`` (two-letter code, e.g. "ON"): overrides the LLM-parsed province.

    Past the daily allowance, a search that comes too soon after the last one
    gets a 429. Wait for the number of seconds in the ``Retry-After`` header,
    then send the search again.
    """
    # Only the search carries a daily allowance: it costs a language-model
    # parse.  Past the allowance a search that comes too soon is told to try
    # again in a few seconds.
    too_soon = apply_search_throttle(request, response)
    if too_soon:
        return too_soon

    try:
        query = (payload.query if payload else "").strip()
        date_override = (payload.date or "").strip() or None if payload else None
        province_override = _normalize_province(payload.province if payload else None)
        if not query:
            return 400, {
                "success": False,
                "results": [],
                "error": "Query is required.",
                "meta": None,
            }

        ip = extract_client_ip(request.META)

        result = run_search(
            query,
            user=request.user if request.user.is_authenticated else None,
            ip_address=ip if not request.user.is_authenticated else None,
            date_override=date_override,
            province_override=province_override,
            # Stamps the history row, which is both what the daily ceiling counts
            # and what makes a run of automated searches recognisable as one.
            source=SearchHistory.Source.API,
        )
    finally:
        release_search_throttle(request)

    if not result["success"]:
        error_kind = result.get("error_kind")
        if result.get("unavailable") or error_kind == "unavailable":
            status = 503
        elif result.get("invalid_date") or error_kind == "validation":
            status = 400
        else:
            status = 500
        return status, {
            "success": False,
            "results": [],
            "error": result["error"],
            "meta": None,
        }

    # The page's cards come apart into one entry per matched provision, and
    # each is projected onto ``ResultOut``.  Both steps live in ``web.api.schemas``
    # so ``/api/docs`` describes exactly what a caller receives.
    cards = flatten(result["results"])
    rules = notices_for([card["version"] for card in cards])
    rows = [result_out(card, rules.get(card["version"].pk, ())) for card in cards]
    parsed = result["parsed_params"] or {}
    return {
        "success": True,
        "results": rows,
        "transition_rules": [
            transition_rule_out(notice)
            for notice in merge_notices(rules.values())
        ],
        "error": None,
        # What ran, not what was asked: an explicit ``date`` or ``province``
        # in the request overrides the parser, and a caller that cannot see
        # which date was used cannot check the answer.
        "meta": {
            "query": query,
            "date": date_override or parsed.get("date"),
            "province": province_override or parsed.get("province") or "",
            "keywords": parsed.get("keywords") or [],
            "editions_searched": result["applicable_codes"],
            "result_count": len(rows),
        },
    }


@api.get(
    "/history",
    auth=api_key_auth,
    response={200: HistoryResponse, 401: ApiErrorResponse, 403: ApiErrorResponse},
)
def get_search_history(request):
    """Return user's recent searches."""
    history = (
        SearchHistory.objects.filter(user=request.user)
        .only("query", "timestamp", "result_count")
        .order_by("-timestamp")[:20]
    )

    results = [
        {
            "query": h.query,
            "timestamp": h.timestamp.isoformat(),
            "result_count": h.result_count,
        }
        for h in history
    ]

    return {"success": True, "results": results, "error": None}


def _beacon_allowance_spent(request: HttpRequest) -> bool:
    """Count this event against its address, and say whether it is one too many.

    The hour is part of the key, so a count ends with its hour and needs no
    reset.  The increment is locked across gunicorn workers and writes a fixed
    TTL covering the remainder of the current hour.
    """
    now = time.time()
    hour = int(now // 3600)
    remaining_seconds = max(1, int((hour + 1) * 3600 - now))
    ip = extract_client_ip(request.META)
    key = f"beacon:{visitor_range(ip)[0] if ip else 'unknown'}:{hour}"
    return cache_increment_with_ttl(key, timeout=remaining_seconds) > BEACON_EVENTS_PER_HOUR


@api.post(
    "/event",
    response={200: EventResponse, 400: EventResponse, 429: EventResponse},
)
def record_engagement(request, payload: EventPayload):
    """Beacon endpoint for client-fired engagement events.

    Covers result interactions that have no server round-trip of their own —
    following an external source link, a PDF download — and attributes them to
    the originating search via ``search_id``.  Deliberately **not** gated by
    ``require_api_key``: tracking applies to all users, anonymous
    included.  It executes no search, so ``RateLimitMiddleware`` (which only
    guards ``/search-results/``) leaves it untouched.

    An open endpoint that writes a row needs its own limits: the event types,
    the size of ``context``, and the number of events from one address.
    """
    if payload.event_type not in BEACON_EVENT_TYPES:
        return 400, {"success": False, "error": "This event_type is not accepted."}
    if len(json.dumps(payload.context)) > BEACON_CONTEXT_MAX_CHARS:
        return 400, {"success": False, "error": "The context is too large."}
    if _beacon_allowance_spent(request):
        return 429, {"success": False, "error": "Too many events from this address."}

    record_event(
        request,
        event_type=payload.event_type,
        object_type=payload.object_type,
        object_id=payload.object_id,
        search_id=payload.search_id,
        context=payload.context,
    )
    return {"success": True, "error": None}


class ProvisionResponse(Schema):
    """One provision version, with its text."""

    success: bool
    #: A list of one, so a caller reads a provision and a search with the same
    #: code. Empty on a refusal.
    results: list[ProvisionOut] = []
    error: str | None = None
    meta: ProvisionMetaOut | None = None


@api.get(
    "/provision",
    auth=api_key_auth,
    response={
        200: ProvisionResponse,
        400: ApiErrorResponse,
        401: ApiErrorResponse,
        403: ApiErrorResponse,
        404: ApiErrorResponse,
    },
)
def get_provision(
    request,
    edition: str,
    id: str,
    division: str = "",
    on: str = "",
    version: int | None = None,
):
    """Fetch one provision, as it read on a date.

    The arguments are the fields a search result already carries, so a caller
    loops over results and asks for the ones worth reading without composing
    anything. They are query parameters rather than path segments because a
    division-less edition has an empty division, and an empty path segment is
    not a path.

    Name **either** ``on`` (a date, and the usual way to ask — "what did this
    say when the building was built") **or** ``version`` (an exact version
    number, for pinning a citation). Naming neither reads as today.

    This is the only endpoint that serves provision text, and every text it
    serves is recorded against the account (``core.models.ProvisionFetch``).
    """
    if on and version is not None:
        return 400, {
            "success": False,
            "error": (
                "Name either 'on' (a date) or 'version' (a number), not both. "
                "They can disagree, and we will not guess which you meant."
            ),
            "meta": None,
        }

    provision = find_provision(edition, division, id)
    if provision is None:
        return 404, {
            "success": False,
            "error": (
                f"No provision {id!r} in {edition!r}"
                + (f" division {division!r}." if division else ".")
            ),
            "meta": _NOT_FOUND_HELP,
        }

    # The same gate as every other surface. An API key never widens what an
    # account may read; it only changes how the account asks.
    if not edition_allowed(request.user, provision.edition.code_name):
        return 403, {
            "success": False,
            "error": f"{provision.edition.code_name} is not included in this plan.",
            "meta": _NOT_FOUND_HELP,
        }

    # The two ways of naming a version, and each branch owns everything it
    # needs — which is also why ``as_of`` is set in one of them rather than
    # ahead of both: a date only means anything when no version was named.
    as_of: date | None = None
    if version is not None:
        target = provision.versions.filter(version=version).first()
        resolved_by = "requested"
    else:
        as_of = parse_iso_date(on) if on else timezone.localdate()
        if as_of is None:
            return 400, {
                "success": False,
                "error": f"'{on}' is not a date. Use YYYY-MM-DD.",
                "meta": None,
            }
        target = version_in_force(provision, as_of)
        resolved_by = "in_force_on"

    if target is None:
        return 404, {
            "success": False,
            "error": (
                f"No version {version} of {id}."
                if version is not None
                else f"Nothing governed {id} on {as_of}."
            ),
            "meta": _NOT_FOUND_HELP,
        }

    record_fetch(request.user, target)
    return {
        "success": True,
        "results": [provision_out(target)],
        "error": None,
        "meta": {
            "on": as_of.isoformat() if as_of is not None else None,
            "resolved_by": resolved_by,
            "version_count": provision.versions.count(),
        },
    }
