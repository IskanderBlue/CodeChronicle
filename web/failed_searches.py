"""How many searches an anonymous address has failed today.

A failed search writes no ``SearchHistory`` row, so the daily allowance never
saw it, yet it can cost a language-model parse.  Nonsense, or a date outside the
coverage, was therefore free to repeat without end.

The count lives in the cache, not the database: it matters for one day only, and
the workers share the cache in production.  Counters and per-question
deduplication markers use atomic ``cache.add()`` / ``cache.incr()`` operations
so concurrent worker processes cannot lose updates under ``FileBasedCache``.
"""

from __future__ import annotations

import hashlib
from typing import Any

from django.core.cache import cache
from django.utils import timezone

from shared.ip import visitor_range

_DAY_SECONDS = 86400


def _count_key(ip: str) -> str:
    # The UTC day, the same boundary the allowance uses.
    return f"failed-searches:count:{visitor_range(ip)[0]}:{timezone.now():%Y-%m-%d}"


def _question_key(ip: str, query: str, day: str) -> str:
    digest = hashlib.sha256(f"{query}\0{day}".encode("utf-8")).hexdigest()[:32]
    return f"failed-searches:q:{visitor_range(ip)[0]}:{timezone.now():%Y-%m-%d}:{digest}"


def failed_searches_today(ip: str) -> int:
    return int(cache.get(_count_key(ip), 0))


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
    if result.get("parsed_params"):
        if not cache.add(_question_key(ip, query, day), 1, _DAY_SECONDS):
            return
    key = _count_key(ip)
    if not cache.add(key, 1, _DAY_SECONDS):
        try:
            cache.incr(key)
        except ValueError:
            if not cache.add(key, 1, _DAY_SECONDS):
                cache.incr(key)
