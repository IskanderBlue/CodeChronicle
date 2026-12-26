"""The mono font for the dates and the codes inside a sentence."""

import re

from django import template
from django.utils.html import conditional_escape
from django.utils.safestring import SafeString, mark_safe

register = template.Library()

# A date, a regulation, an edition, or a provision number ("9.10.18.7.(1)").
_REFERENCE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:O|R\.R\.O)\. ?Reg\. \d+/\d+|OBC \d{4}"
    r"|(?:[A-Z]-)?\d+(?:\.\d+)+\.?(?:\(\w+\))*)"
)


@register.filter
def mono_refs(text: str) -> SafeString:
    """Usage: ``{{ row.text|mono_refs }}``, for plain text and not for HTML.

    Python writes these sentences, and a tooltip shows the same ones, so the
    markup goes in here and not where the sentence is made.
    """
    marked = _REFERENCE.sub(r'<span class="mono-ref">\g<0></span>', conditional_escape(text))
    return mark_safe(marked)  # noqa: S308 - the text is escaped above
