"""Who is calling the direct API.

The paid endpoints — ``/api/search``, ``/api/codes``, ``/api/history`` — take
an API key in an ``Authorization: Bearer`` header and nothing else.  A signed-in
browser session is not a credential here; see :class:`core.models.ApiKey` for
why.  ``/api/health`` and ``/api/event`` are open and never reach this module.

Every refusal answers in the product's envelope (``success``/``error``/``meta``)
rather than the framework's default, so one client can read every response the
API gives it.
"""

from __future__ import annotations

import logging
import math
import secrets
from datetime import timedelta
from typing import Any, cast

from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from ninja.security import HttpBearer

from accounts.access import api_access_allowed
from core.models import ApiKey, SearchHistory, User
from shared.cache_lock import cache_add_atomic, cache_refresh_if_equal
from telemetry.throttle_notice import notify_api_throttle

logger = logging.getLogger(__name__)

#: The scheme the header must use.  Case-insensitive, because clients differ.
BEARER_SCHEME = "bearer"

#: How stale ``last_used_at`` may get before a request refreshes it.  The
#: stamp answers "is anything still calling with this key?", which a minute
#: cannot change the answer to, and this keeps a busy key from writing a row
#: on every request.
LAST_USED_RESOLUTION = timedelta(minutes=1)

#: What the reader does about it, on every refusal.
_HELP = {"docs_url": "/api/docs", "keys_url": "/settings/#api", "upgrade_url": "/pricing/"}

#: Searches one account may run through the API in a UTC day before the
#: account must leave a gap between its searches.
#:
#: **Past this number the API slows down; it never stops an account for the
#: day.**  A search that comes too soon gets a 429 with ``Retry-After``, a few
#: seconds long.  A refusal until midnight is the wrong shape: it stops a busy
#: subscriber on a deadline, and it costs a bulk copier one day.
#:
#: **The caller waits, not the server.**  The server used to sleep in the
#: request.  There are two sync workers, so two waiting requests blocked the
#: whole site.
#:
#: **This remains a cost control, not an anti-copying one.**  Each search
#: costs a language-model parse, and the delay is what stops a key being an
#: open tap on that bill.  A search returns up to ``SEARCH_RESULT_CAP`` (100)
#: full provision texts, and only 8,865 versions carry text at all — so the
#: corpus fits inside one or two days of any allowance a real customer could
#: live with, and no threshold tells a heavy day from a copy.  What answers
#: copying is the record (``SearchHistory.source``, ``ProvisionFetch``), the
#: Terms, and the revoke.
API_SEARCHES_BEFORE_THROTTLE = 200

#: How much the gap grows with each search past the line, in seconds.  The gap
#: grows with the overage — the first search past the line waits one step, the
#: tenth waits ten — so the rate falls away the further somebody goes rather
#: than sitting at one flat penalty a script can plan around.
API_THROTTLE_STEP_SECONDS = 2.0

#: The longest gap between two searches.  At the ceiling the account is held to
#: about three searches a minute, which is far below any bulk rate and far
#: above a person's.
API_THROTTLE_MAX_SECONDS = 20.0

#: How long an in-flight throttled API search holds its pacing slot while
#: ``run_search`` is executing.  Longer than the shortest pacing gap (2 s) so a
#: second request cannot slip in while a slow search is still running; shrunk to
#: the actual pacing gap in ``release_search_throttle`` once the search ends.
API_THROTTLE_INFLIGHT_SECONDS = 60


def bearer_token(request) -> str | None:
    """The token from the ``Authorization`` header, or ``None`` when absent.

    An unparsable header is treated as no token, so the caller answers the
    same "send a key" message either way.  Telling a caller *how* their header
    was wrong helps nobody who is not guessing at keys.
    """
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != BEARER_SCHEME:
        return None
    return token.strip() or None


def resolve_key(token: str) -> ApiKey | None:
    """The live key this token names, or ``None``.

    Looks up the clear prefix, then compares hashes with
    ``secrets.compare_digest`` so the time taken says nothing about how much
    of a guess was right.  A revoked key resolves to ``None``: revoking is the
    control an operator reaches for when a key leaks, so it has to act at once.
    """
    candidates = ApiKey.objects.filter(
        lookup=token[: ApiKey.LOOKUP_LENGTH], revoked_at__isnull=True
    ).select_related("user")
    digest = ApiKey.hash_token(token)
    for key in candidates:
        if secrets.compare_digest(key.hashed_key, digest):
            return key
    return None


def stamp_used(key: ApiKey) -> None:
    """Record that the key was used, at ``LAST_USED_RESOLUTION`` granularity."""
    now = timezone.now()
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_RESOLUTION:
        key.last_used_at = now
        key.save(update_fields=["last_used_at"])


def require_api_key(request):
    """``None`` when the caller may proceed; otherwise ``(status, envelope)``.

    On success it sets ``request.user`` to the key's owner, so the endpoints
    attribute the search and read the history against a real account exactly
    as the website does.

    Three refusals, and they are different questions:

    - **No key.** 401. The caller has not said who they are.
    - **A key that resolves to nothing.** 401, with the same wording as a
      revoked one. Whether a key ever existed is not the caller's business.
    - **A key whose owner may not use the API.** 403. A key outlives the
      subscription that justified it, so this is the state a lapsed customer
      meets, and it is fixed by paying rather than by a new key. A deactivated
      account lands here too — ``accounts.access.api_access_allowed`` is what
      decides, and it is the rule every other Pro surface uses.
    """
    token = bearer_token(request)
    if token is None:
        return 401, {
            "success": False,
            "results": [],
            "error": (
                "This endpoint needs an API key. Send it as "
                "'Authorization: Bearer <key>'."
            ),
            "meta": _HELP,
        }

    key = resolve_key(token)
    if key is None:
        return 401, {
            "success": False,
            "results": [],
            "error": "That API key is not valid. It may have been revoked.",
            "meta": _HELP,
        }

    if not api_access_allowed(key.user):
        return 403, {
            "success": False,
            "results": [],
            "error": (
                "The account this key belongs to does not have an active Pro "
                "subscription."
            ),
            "meta": _HELP,
        }

    stamp_used(key)
    request.user = key.user
    return None


class ApiAuthError(Exception):
    """Raised by :class:`ApiKeyBearer` so Ninja emits our ``ApiErrorResponse``."""

    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        super().__init__(payload.get("error", "Unauthorized"))
        self.status = status
        self.payload = payload


class ApiKeyBearer(HttpBearer):
    """Django Ninja ``HttpBearer`` auth delegating to :func:`require_api_key`.

    Using a ``HttpBearer`` subclass registers ``securitySchemes`` in OpenAPI
    so ``/api/docs`` displays the Swagger "Authorize" button, while raising
    :class:`ApiAuthError` preserves the exact 401/403 ``ApiErrorResponse``
    envelope via the API's exception handler.
    """

    def __call__(self, request: HttpRequest) -> Any:
        denied = require_api_key(request)
        if denied is not None:
            status, payload = denied
            raise ApiAuthError(status, payload)
        return request.user

    def authenticate(self, request: HttpRequest, token: str) -> Any:
        # Handled in __call__ so missing/malformed headers also raise ApiAuthError.
        return None


api_key_auth = ApiKeyBearer()


def searches_today(user: User) -> int:
    """API searches this account has run since UTC midnight.

    Counts the account, not the key, so a second key does not buy a second
    allowance.  Counts ``source="api"`` rows only: reading on the website is
    unlimited for a subscriber and must not spend an API allowance.
    """
    midnight = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return SearchHistory.objects.filter(
        user=user, source=SearchHistory.Source.API, timestamp__gte=midnight
    ).count()


def throttle_delay(used: int) -> float:
    """Seconds that must pass since the last search, given how many ran today.

    Zero inside the allowance.  Past it the gap grows one step per search and
    stops at the ceiling.
    """
    over = used - API_SEARCHES_BEFORE_THROTTLE
    if over < 0:
        return 0.0
    return min((over + 1) * API_THROTTLE_STEP_SECONDS, API_THROTTLE_MAX_SECONDS)


def apply_search_throttle(request: HttpRequest, response: HttpResponse):
    """``None`` when the search may run; otherwise ``(429, envelope)``.

    Called after :func:`require_api_key`, and only on ``/api/search``: the
    allowance is on the searches, which each cost a language-model parse.

    Past the allowance, a search must come :func:`throttle_delay` seconds after
    the account's last one.  One that comes sooner is told how long to wait, in
    ``Retry-After`` on ``response`` and in ``meta``.  A refused search writes no
    ``SearchHistory`` row, so a caller that retries too soon does not make its
    own wait longer.
    """
    user = cast(User, request.user)  # require_api_key set the key's owner
    used = searches_today(user)
    delay = throttle_delay(used)
    if delay <= 0:
        return None

    # On every search past the line, not only on a refused one: the operator
    # wants to know that the account crossed it, and a polite caller is never
    # refused.  The notice itself goes out once a day.
    notify_api_throttle(user, used=used, delay=delay)

    last = SearchHistory.objects.filter(
        user=user, source=SearchHistory.Source.API
    ).latest("timestamp")
    remaining = delay - (timezone.now() - last.timestamp).total_seconds()
    pace_seconds = math.ceil(delay)
    if remaining <= 0:
        # Atomically reserve the pacing slot for the in-flight duration so a
        # slow search cannot let a concurrent request slip past a 2-second gap;
        # ``release_search_throttle`` shrinks the TTL to ``pace_seconds`` when
        # the search completes.
        pace_key = f"api-search-pace:{user.pk}"
        token = secrets.token_hex(8)
        inflight_timeout = max(pace_seconds, API_THROTTLE_INFLIGHT_SECONDS)
        if cache_add_atomic(pace_key, token, timeout=inflight_timeout):
            request._api_throttle_reservation = (pace_key, token, pace_seconds)  # type: ignore[attr-defined]
            return None
        wait = pace_seconds
    else:
        wait = math.ceil(remaining)
    logger.info(
        "Throttling API search for %s: %s used today, retry after %ss",
        user.email,
        used,
        wait,
    )
    response["Retry-After"] = str(wait)
    return 429, {
        "success": False,
        "results": [],
        "error": (
            f"This account has passed {API_SEARCHES_BEFORE_THROTTLE} searches "
            f"today, so searches now run more slowly. Try again in {wait} "
            f"second{'' if wait == 1 else 's'}."
        ),
        "meta": {**_HELP, "retry_after_seconds": str(wait)},
    }


def release_search_throttle(request: HttpRequest) -> None:
    """Shrink an in-flight API throttle reservation down to its pacing gap."""
    reservation = getattr(request, "_api_throttle_reservation", None)
    if not reservation:
        return
    pace_key, token, pace_seconds = reservation
    cache_refresh_if_equal(pace_key, token, timeout=pace_seconds)
