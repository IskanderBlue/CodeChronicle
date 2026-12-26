"""Helpers for a test that reads the HTML of a page."""

import re


def without_mono(page: str) -> str:
    """The page without the markup of ``mono_refs``, so a sentence is one text."""
    return re.sub(r'<span class="mono-ref">([^<]*)</span>', r"\1", page)
