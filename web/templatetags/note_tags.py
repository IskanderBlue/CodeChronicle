"""The text of a version note in a template (:mod:`corpus.note_links`)."""

from typing import Any

from django import template
from django.utils.safestring import SafeString

from corpus.note_links import linked_note_text

register = template.Library()


@register.simple_tag
def note_text(note: dict[str, Any], version: Any) -> SafeString:
    """Usage: ``{% note_text note version %}``, for a note of ``version.grouped_notes``."""
    return linked_note_text(note, version)
