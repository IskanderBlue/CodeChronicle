"""The mono font for the dates and the codes inside a sentence."""

import pytest
from django.utils.safestring import mark_safe

from tests.markup import without_mono
from web.templatetags.permit_tags import mono_refs


@pytest.mark.parametrize("reference", [
    "2012-07-01", "O. Reg. 332/12", "R.R.O. Reg. 61/90", "OBC 2006", "3.3.4.7.",
    "9.10.18.7.(1)", "A-9.10.1.",
])
def test_a_reference_is_mono(reference: str) -> None:
    text = f"See {reference} for it"
    assert mono_refs(text) == f'See <span class="mono-ref">{reference}</span> for it'
    assert without_mono(mono_refs(text)) == text


def test_other_numbers_stay_as_they_are() -> None:
    assert mono_refs("Started within 6 months?") == "Started within 6 months?"


def test_the_text_is_escaped_one_time() -> None:
    assert mono_refs("<b> I don't") == "&lt;b&gt; I don&#x27;t"
    assert mono_refs(mark_safe("I don&#x27;t")) == "I don&#x27;t"
