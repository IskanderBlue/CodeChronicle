"""How many searches an anonymous address has failed today.

A failed search writes no ``SearchHistory`` row, so the daily allowance never
saw it, yet it can cost a language-model parse.  Nonsense, or a date outside the
coverage, was therefore free to repeat without end.

The count lives in the cache, not the database: it matters for one day only, and
the workers share the cache in production.
"""

from __future__ import annotations

from typing import Any

from django.core.cache import cache
from django.utils import timezone

from shared.ip import visitor_range

_DAY_SECONDS = 86400


def _key(ip: str) -> str:
    # The UTC day, the same boundary the allowance uses.
    return f"failed-searches:{visitor_range(ip)[0]}:{timezone.now():%Y-%m-%d}"


def failed_searches_today(ip: str) -> int:
    return len(cache.get(_key(ip), []))


def record_outcome(ip: str | None, query: str, day: str, result: dict[str, Any]) -> None:
    """Count this search as a failure, if it was one.

    Every search that recorded no history counts, unless ``run_search`` says it
    was ``not_charged``.  That way round, a new way to fail is counted until
    somebody decides otherwise.

    A repeat of one failed question is not counted again when it was parsed,
    because the parse is stored and the repeat costs nothing.  A question with
    no parse goes to the model again each time, so each time counts.
    """
    if not ip or result.get("search_history_id") or result.get("not_charged"):
        return
    failed = cache.get(_key(ip), [])
    question = (query, day)
    if question in failed and result.get("parsed_params"):
        return
    cache.set(_key(ip), [*failed, question], _DAY_SECONDS)
