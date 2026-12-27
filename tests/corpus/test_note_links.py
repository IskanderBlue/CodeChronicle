"""Links in a version note: load-time shape, rendering, and a target that is not loaded."""

from datetime import date

import pytest
from django.template.loader import render_to_string

from core.models import Code, CodeEdition, CodeEditionProvision, CodeEditionProvisionVersion
from corpus.permalinks import provision_permalink_url
from data.provision_notes import normalize_loaded_notes

TEXT = "Prints <b>. Table A-12 of the 1986 Building Code has X."
WORDS = "Table A-12 of the 1986 Building Code"
LINK = {
    "start": TEXT.index(WORDS), "end": TEXT.index(WORDS) + len(WORDS), "edition": "1986",
    "provision_id": "9.23.4.1.", "division": "", "table_id": "Table-A-12",
    "version": 0, "effective_date": "1986-10-20",
}
NOTE = {"kind": "editor", "text": TEXT, "scope": "Table-A-10", "links": [LINK]}


def _version(code: Code, edition_id: str, provision_id: str, start: date, notes: list | None = None):
    edition = CodeEdition.objects.create(
        code=code, edition_id=edition_id, year=int(edition_id), effective_date=start,
    )
    provision = CodeEditionProvision.objects.create(edition=edition, provision_id=provision_id, level="article")
    return CodeEditionProvisionVersion.objects.create(
        provision=provision, version=0, effective_date=start, notes=notes or [],
    )


@pytest.fixture
def code(db) -> Code:
    return Code.objects.create(code="OBC", display_name="Ontario Building Code")


def _render(version: CodeEditionProvisionVersion) -> str:
    return render_to_string("partials/_version_notes.html", {"version": version})


def test_a_reference_to_another_edition_is_a_link(code: Code) -> None:
    _version(code, "1986", "9.23.4.1.", date(1986, 10, 20))
    html = _render(_version(code, "1990", "9.23.13.11.", date(1990, 10, 1), [NOTE]))
    url = provision_permalink_url("OBC_1986", "", "9.23.4.1.", 0)
    assert f'<a href="{url}"' in html
    assert f">{WORDS}</a> has X." in html
    assert "Table A-12 in 9.23.4.1." in html
    assert "Prints &lt;b&gt;. " in html


@pytest.mark.parametrize("loaded", [None, date(1988, 5, 20)])
def test_a_target_that_is_not_loaded_stays_text(code: Code, loaded: date | None) -> None:
    """The edition is absent, or its version has another date."""
    if loaded:
        _version(code, "1986", "9.23.4.1.", loaded)
    html = _render(_version(code, "1990", "9.23.13.11.", date(1990, 10, 1), [NOTE]))
    assert "<a " not in html
    assert f"{WORDS} has X." in html


def test_the_load_keeps_the_links() -> None:
    assert normalize_loaded_notes([NOTE]) == [NOTE]


@pytest.mark.parametrize("links", [
    [LINK | {"end": len(TEXT) + 1}],
    [LINK | {"end": LINK["start"]}],
    [LINK, LINK],
    [LINK | {"version": "0"}],
    [{k: v for k, v in LINK.items() if k != "edition"}],
    {"start": 0},
])
def test_a_malformed_link_raises_at_load(links: object) -> None:
    with pytest.raises(ValueError, match="note link"):
        normalize_loaded_notes([NOTE | {"links": links}])


def test_outer_spaces_raise_for_a_note_with_links() -> None:
    with pytest.raises(ValueError, match="outer spaces"):
        normalize_loaded_notes([NOTE | {"text": f" {TEXT}"}])


def test_overlapping_links_do_not_duplicate_text(code: Code) -> None:
    _version(code, "1986", "9.23.4.1.", date(1986, 10, 20))
    overlapping = {
        **LINK,
        "start": TEXT.index(WORDS) + 6,
        "end": TEXT.index(WORDS) + len(WORDS),
    }
    version = _version(
        code, "1990", "9.23.13.11.", date(1990, 10, 1),
        [NOTE | {"links": [LINK, overlapping]}],
    )
    html = _render(version)
    assert html.count("<a ") == 1
    assert html.count(WORDS) == 1
