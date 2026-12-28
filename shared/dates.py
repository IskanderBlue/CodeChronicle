"""Shared date parsing helpers."""

from __future__ import annotations

from datetime import date
from typing import Any


def parse_iso_date(value: Any) -> date | None:
    """Coerce a value to a ``date``; return None if it can't be parsed.

    Accepts ``date`` objects and ISO ``YYYY-MM-DD`` strings (extra time
    components are ignored).
    """
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
