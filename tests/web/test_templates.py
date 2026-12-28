from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.template import Context, Template
from django.template.loader import render_to_string
from django.utils import timezone

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    RegClause,
    Regulation,
)
from corpus.lineage.provision_lineage import LineageDirection, LineageLink
from data.provision_notes import group_notes

ELAWS_SAMPLE = (
    '<p class="Psection-e">2.2.1.1. Objectives</p>'
    '<p class="subsection-e"><b>(1)</b> The <i>objectives</i> of this Code '
    'shall be those set out in <i>Table 2.2.1.1.</i></p>'
    '<p class="equation-e">'
    '<img src="/laws/images/en/R19088_e_files/image007.gif" '
    'alt="Image of equation"/></p>'
)


@pytest.fixture
def elaws_version(db):
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition.objects.create(
        code=code, edition_id="2012", year=2012,
        effective_date=date(2012, 1, 1),
    )
    provision = CodeEditionProvision.objects.create(
        edition=edition,
        provision_id="2.2.1.1.",
        level=CodeEditionProvision.Level.ARTICLE,
        division="Division A",
    )
    return CodeEditionProvisionVersion.objects.create(
        provision=provision,
        version=0,
        effective_date=date(2012, 1, 1),
        title="Objectives",
        html=ELAWS_SAMPLE,
    )


@pytest.mark.django_db
def test_version_html_renders_verbatim(elaws_version):
    """``version.html`` reaches the rendered output unchanged.

    Regression guard against accidental sanitisation/rewriting of
    trusted e-Laws markup.  If this test ever fails, look for a new
    template filter, Bleach call, or HTML-mutating function.  See
    feedback_no_html_sanitisation.md.
    """
    template = Template("{{ version.html|safe }}")
    rendered = template.render(Context({"version": elaws_version}))
    assert rendered == ELAWS_SAMPLE


@pytest.mark.django_db
def test_provision_content_partial_preserves_html(elaws_version):
    """The provenance/_provision_content.html partial renders
    ``version.html`` verbatim alongside its surrounding markup."""
    template = Template(
        "{% include 'provenance/_provision_content.html' with version=version %}"
    )
    rendered = template.render(Context({"version": elaws_version}))
    # Distinctive class names and tags must survive.
    assert 'class="Psection-e"' in rendered
    assert 'class="equation-e"' in rendered
    assert '/laws/images/en/R19088_e_files/image007.gif' in rendered
    # And no attribute reordering / quote rewriting.
    assert ELAWS_SAMPLE in rendered


def test_search_results_partial_renders_html_content():
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["NBC_2025"]},
            "results": [
                {
                    "id": "3.1.1.1",
                    "title": "Fire Safety",
                    "score": 0.93,
                    "code": "NBC_2025",
                    "code_display_name": "National Building Code 2025",
                    "html_content": "<p>Fire safety requirements</p>",
                    "page_images": [],
                    "tables": [],
                }
            ],
        },
    )

    assert "data-results-accordion" in html
    assert "Fire safety requirements" in html
    assert "data-result-justification" in html


def test_search_results_partial_initializes_first_result_as_open_accordion_item():
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["NBC_2025"]},
            "results": [
                {
                    "id": "3.1.1.1",
                    "title": "Fire Safety",
                    "score": 0.93,
                    "code": "NBC_2025",
                    "division": "B",
                    "code_display_name": "National Building Code 2025",
                },
                {
                    "id": "3.1.1.2",
                    "title": "Closures",
                    "score": 0.75,
                    "code": "NBC_2025",
                    "division": "B",
                    "code_display_name": "National Building Code 2025",
                },
            ],
        },
    )

    # Accordion key is scoped by division so same code+id in different
    # divisions can't collide.
    assert 'activeResult: "NBC_2025_3.1.1.1_B"' in html


def test_accordion_keys_distinguish_same_id_across_divisions():
    """Two provisions with identical code+id in different divisions must get
    distinct accordion keys, or selecting one opens both."""
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["NBC_2025"]},
            "results": [
                {"id": "3.1.1.1", "title": "A-side", "score": 0.9,
                 "code": "NBC_2025", "division": "A",
                 "code_display_name": "National Building Code 2025"},
                {"id": "3.1.1.1", "title": "B-side", "score": 0.8,
                 "code": "NBC_2025", "division": "B",
                 "code_display_name": "National Building Code 2025"},
            ],
        },
    )
    assert "NBC_2025_3.1.1.1_A" in html
    assert "NBC_2025_3.1.1.1_B" in html
    # Each result has a collapse handler (expanded header → null); the expand
    # handlers (collapsed → key) are distinct strings. One collapse per result.
    assert html.count('@click="activeResult = null"') == 2


def test_grouped_result_renders_parent_header_and_children():
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["NBC_2025"]},
            "results": [
                {
                    "id": "3.2.9",
                    "division": "B",
                    "title": "Parent Section",
                    "score": 0.96,
                    "code_display_name": "National Building Code 2025",
                    "group_type": "parent_children",
                    "child_match_count": 5,
                    "child_total_count": 5,
                    "top_scoring_child_id": "3.2.9.2",
                    "active_child": {"id": "3.2.9.2", "title": "Closures"},
                    "parent_result": {
                        "id": "3.2.9", "title": "Parent Section", "division": "B",
                        "code_edition": "NBC_2025", "is_structural": True,
                    },
                    "children": [
                        {
                            "id": "3.2.9.1",
                            "title": "General",
                            "is_match": True,
                            "is_top_scoring": False,
                            "result": {"id": "3.2.9.1", "html_content": "<p>GENERAL BODY</p>"},
                        },
                        {
                            "id": "3.2.9.2",
                            "title": "Closures",
                            "is_match": True,
                            "is_top_scoring": True,
                            "result": {"id": "3.2.9.2", "html_content": "<p>CLOSURES BODY</p>"},
                        },
                    ],
                }
            ],
        },
    )

    assert "3.2.9" in html
    assert "3.2.9.1" in html
    assert "3.2.9.2" in html
    assert "Matching children" in html
    # Children accordion (each child carries its own result body), the per-child
    # accordion state, and the absorbed parent provision all render.
    assert "GENERAL BODY" in html
    assert "CLOSURES BODY" in html
    assert "activeChild" in html
    assert "Parent provision" in html


def test_grouped_result_marks_top_scoring_child():
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["NBC_2025"]},
            "results": [
                {
                    "id": "3.2.9",
                    "division": "B",
                    "title": "Parent Section",
                    "score": 0.96,
                    "code_display_name": "National Building Code 2025",
                    "group_type": "parent_children",
                    "child_match_count": 2,
                    "child_total_count": 2,
                    "top_scoring_child_id": "3.2.9.2",
                    "active_child": {"id": "3.2.9.2", "title": "Closures"},
                    "children": [
                        {
                            "id": "3.2.9.1",
                            "title": "General",
                            "is_match": True,
                            "is_top_scoring": False,
                            "result": {"id": "3.2.9.1"},
                        },
                        {
                            "id": "3.2.9.2",
                            "title": "Closures",
                            "is_match": True,
                            "is_top_scoring": True,
                            "result": {"id": "3.2.9.2"},
                        },
                    ],
                }
            ],
        },
    )

    # The top-scoring child is the default-open accordion item and wears the
    # "Top match" chip.
    assert "activeChild: '3.2.9.2'" in html
    assert "Top match" in html


def test_mixed_grouped_and_standalone_results_render_together():
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["NBC_2025"]},
            "results": [
                {
                    "id": "3.2.9",
                    "division": "B",
                    "title": "Parent Section",
                    "score": 0.96,
                    "code_display_name": "National Building Code 2025",
                    "group_type": "parent_children",
                    "child_match_count": 2,
                    "child_total_count": 2,
                    "top_scoring_child_id": "3.2.9.2",
                    "active_child": {"id": "3.2.9.2", "title": "Closures"},
                    "children": [
                        {
                            "id": "3.2.9.1",
                            "title": "General",
                            "is_match": True,
                            "is_top_scoring": False,
                        },
                        {
                            "id": "3.2.9.2",
                            "title": "Closures",
                            "is_match": True,
                            "is_top_scoring": True,
                        },
                    ],
                },
                {
                    "id": "Table-9.10.3.1.-A",
                    "title": "Standalone Table",
                    "score": 0.8,
                    "code_display_name": "National Building Code 2025",
                },
            ],
        },
    )

    assert "3.2.9" in html
    assert "Table-9.10.3.1.-A" in html


def test_transition_compare_card_renders_transition_text():
    html = render_to_string(
        "partials/search_results_partial.html",
        {
            "success": True,
            "meta": {"applicable_codes": ["BCBC_2024"]},
            "results": [
                {
                    "id": "3.2.9.",
                    "division": "B",
                    "title": "Fire Separations",
                    "score": 1.0,
                    "code": "BCBC_2024",
                    "code_display_name": "British Columbia Building Code 2024",
                    "result_type": "transition_compare",
                    "transition_context": {
                        "is_primary": True,
                        "transition_text": "<p>The code as it read on 2023-12-31 applies...</p>",
                        "pair_key": "map:1",
                    },
                    "versions": [
                        {
                            "id": "3.2.9.",
                            "title": "Fire Separations",
                            "code": "BCBC_2024",
                            "code_display_name": "British Columbia Building Code 2024",
                            "html_content": "<p>New version text</p>",
                            "transition_context": {"is_primary": True},
                        },
                        {
                            "id": "3.2.9.",
                            "title": "Fire Separations",
                            "code": "BCBC_2018",
                            "code_display_name": "British Columbia Building Code 2018",
                            "html_content": "<p>Old version text</p>",
                            "transition_context": {"is_primary": False},
                        },
                    ],
                    "has_renderable_content": True,
                }
            ],
        },
    )

    assert "Transition provision" in html
    assert "as it read on 2023-12-31" in html
    assert "showPrevious" in html  # mobile stacked accordion toggle
    assert "In force" in html
    assert "(previous)" in html
    # Desktop focus-compare wiring: the list column collapses and the center
    # column spans both tracks while `comparePrevious` is set.
    assert "comparePrevious: false" in html  # root accordion state
    assert 'x-show="!comparePrevious"' in html  # results list collapses
    assert "grid-column: 1 / span 2" in html  # center spans list+center width


def test_the_amending_clause_of_a_move_is_escaped():
    html = render_to_string("partials/_result_expanded.html", {"result": {
        "id": "3.2.6.4.", "result_type": "transition_compare", "has_renderable_content": True,
        "versions": [], "transition_context": {
            "is_primary": True, "same_edition": True, "transition_text": "Table <A> & B"},
    }})
    assert "Amending clause" in html and "Table &lt;A&gt; &amp; B" in html


def test_transition_compare_renders_per_version_band_and_provenance():
    """Regression: a transition card has two in-force windows, so its in-force
    band + provenance must render *per version* — not once from the composite
    (which carries no ``version``/``band``, leaving both blank). Guards the
    bug where only the primary version's editor's note showed."""

    class MockBaseReg:
        pk = None  # falsy → plain text, no url reversal
        reg_id = "350/06"

    class MockVersion:
        pk = 5
        version = 0
        effective_date = date(2012, 1, 1)
        ineffective_date = date(2014, 1, 1)

    class MockVersionNew:
        pk = 6
        version = 0
        effective_date = date(2014, 1, 1)
        ineffective_date = None

    def _version_dict(
        *, code, edition_name, is_primary, version_obj, eff_label, pane_label
    ):
        return {
            "id": "1.4.1.2.",
            "pane_label": pane_label,
            "title": "Defined Terms",
            "code": code,
            "code_edition": code,
            "code_display_name": edition_name,
            "division": "A",
            "html_content": f"<p>{eff_label} body</p>",
            "version": version_obj,
            "band": None,  # geometry absent is fine; the From/Until dates come from .version
            "base_regulation": MockBaseReg(),
            "amendment_chain": [version_obj],
            "next_version": None,
            "reg_clause": None,
            "transition_context": {"is_primary": is_primary},
        }

    card = {
        "id": "1.4.1.2.",
        "title": "Defined Terms",
        "code": "OBC_2012",
        "code_display_name": "Ontario Building Code 2012",
        "result_type": "transition_compare",
        "transition_context": {"is_primary": True, "pair_key": "overlap:1.4.1.2.:A"},
        "has_renderable_content": True,
        "versions": [
            _version_dict(code="OBC_2006", edition_name="Ontario Building Code 2006",
                          is_primary=False, version_obj=MockVersion(), eff_label="old",
                          pane_label="350/06"),
            _version_dict(code="OBC_2012", edition_name="Ontario Building Code 2012",
                          is_primary=True, version_obj=MockVersionNew(), eff_label="new",
                          pane_label="332/12"),
        ],
    }

    # ── Mobile / stacked (metadata_in_rail unset): band + provenance inline ──
    html = render_to_string(
        "partials/_result_expanded.html",
        {"result": card, "query_date": "2013-06-01"},
    )
    # In-force band renders per version — both From dates present, not blank.
    assert "2012-01-01" in html  # old version's effective date
    assert "2014-01-01" in html  # new version's effective date (and old's "until")
    # Provenance rail renders per version (two boxes), base reg surfaced.
    assert html.count("Provenance") == 2
    assert "350/06" in html
    # The in-force band is a container (@container); the attestation rail's graphic
    # is @xl-gated (the verbal status is the narrow-pane fallback), so the two
    # narrow compare panes stay compact and equal-width instead of wrapping
    # asymmetrically (the "fatter band" bug). The old From·rail·Until·Dur cells +
    # the "Covers" cell are gone — the rail carries all of that now.
    assert "@container" in html
    # Body owns its diff/expand x-data (shared_expand=False). Guards the bug where
    # shared_expand=True left showDiff undefined and Alpine hid both content divs
    # at runtime, so neither version showed its text.
    assert "showDiff: true" in html
    assert "old body" in html and "new body" in html
    # Pane labels arrive precomputed from merge_transition_compare_results — the
    # template no longer derives them, so the two panes stay distinguishable even
    # when a single clause produced both versions.
    assert "350/06 version (previous)" in html
    assert "332/12 version" in html
    # Below lg the desktop banner toggle is not rendered, so the mobile branch
    # carries the /compare/ link itself or the narrow reader has no route to
    # the comparison page.
    mobile_linked = render_to_string(
        "partials/_result_expanded.html",
        {
            "result": {**card, "compare_url": "/compare/?a=X&b=Y"},
            "query_date": "2013-06-01",
        },
    )
    assert 'href="/compare/?a=X&amp;b=Y"' in mobile_linked

    # ── Master-detail (metadata_in_rail=True): chain/metadata moves to the rail ──
    middle = render_to_string(
        "partials/_result_expanded.html",
        {"result": card, "query_date": "2013-06-01", "metadata_in_rail": True},
    )
    rail = render_to_string("partials/_result_rail.html", {"result": card})
    # Middle keeps the in-force band + bodies, but NOT the provenance rail/justification.
    assert "2012-01-01" in middle and "old body" in middle and "new body" in middle
    assert "Provenance" not in middle
    assert "Why this result" not in middle
    # Desktop is a side-by-side focus-compare driven by the root `comparePrevious`:
    # the previous pane is gated on that state, split by an inline grid that widens
    # the center into two panes.
    assert 'x-show="comparePrevious"' in middle
    assert "display:grid; grid-template-columns:1fr 1fr" in middle
    # The compare control is no longer a standalone button at the foot of the card —
    # it's the citation header's transition banner itself (compare_toggle=True),
    # which toggles the same root `comparePrevious` state.
    header = render_to_string(
        "partials/_result_citation_header.html",
        {"result": card, "compare_toggle": True},
    )
    assert "two versions in force" in header
    assert 'comparePrevious = !comparePrevious' in header
    # Two comparisons, each named for what it is: the toggle opens the panes in
    # place, the link opens the comparison page. Both called "compare" and they
    # read as rivals.
    assert "&middot; inline compare" in header
    assert "&middot; hide" in header
    assert "&middot; hide previous" not in header
    # The link is only rendered when the merge could build one; this card's
    # stub versions carry no version objects, so the header must not emit a
    # dead anchor.
    assert "/compare/?a=" not in header
    linked = render_to_string(
        "partials/_result_citation_header.html",
        {
            "result": {**card, "compare_url": "/compare/?a=X&b=Y"},
            "compare_toggle": True,
        },
    )
    assert 'href="/compare/?a=X&amp;b=Y"' in linked
    # Without the flag (mobile accordion header), the banner stays static text.
    plain_header = render_to_string(
        "partials/_result_citation_header.html", {"result": card}
    )
    assert "two versions in force" in plain_header
    assert "comparePrevious" not in plain_header
    # The right rail carries one provenance box per version plus the justification;
    # the previous version's chain is gated on the same compare state.
    assert rail.count("Provenance") == 2
    assert "350/06" in rail
    assert "Why this result" in rail
    assert 'x-show="comparePrevious"' in rail


def test_amendment_chain_collapses_only_in_paired_ui():
    """The amendment chain collapses behind a toggle in the paired-versions UI
    (collapsible_chain) so two stacked chains stay readable, but standard results
    keep it open. The count label excludes the base entry (forloop.first)."""

    class _Reg:
        pk = None  # falsy → plain text, no url reversal
        reg_id = "100/12"

    class _RegClause:
        pk = 2
        regulation = _Reg()
        reg_clause_id = "1."

    class _Entry:
        def __init__(self, version, pk):
            self.version = version
            self.pk = pk
            self.effective_date = date(2013, 1, 1)
            self.last_contributing_reg_clause = _RegClause()

    base = _Entry(0, 10)
    amended = _Entry(1, 11)
    result = {
        "id": "1.4.1.2.",
        "division": "A",
        "code_edition": "OBC_2012",
        "base_regulation": type("R", (), {"pk": None, "reg_id": "350/06"})(),
        "version": amended,
        "amendment_chain": [base, amended],
        "next_version": None,
    }

    open_rail = render_to_string("partials/_provenance_rail.html", {"result": result})
    collapsed = render_to_string(
        "partials/_provenance_rail.html", {"result": result, "collapsible_chain": True}
    )
    assert "chainOpen" not in open_rail  # standard result: chain always open
    assert "chainOpen" in collapsed  # paired UI: chain collapsible
    assert "Amendment chain (1)" in collapsed  # count excludes the base entry


def test_search_accordion_offers_the_compare_control_below_lg():
    """The stacked surface reaches the rail through the banner.

    ``allow_compare`` is set at the call site, not inside the banner: the
    banner is only a stacker, and the surface is what decides whether it offers
    the control (the landing page's specimen rail deliberately does not).  So
    the flag has to travel two includes deep, and this is the test that it
    does.
    """
    html = render_to_string(
        "partials/_result_body.html",
        {
            "result": {
                "version": None,
                "amendment_chain": [],
                "next_version": None,
                "compare_pair": {"url": "/compare/?a=X&b=Y", "locked": False},
            },
        },
    )
    assert "Compare versions" in html
    assert 'href="/compare/?a=X&amp;b=Y"' in html


def test_provenance_banner_shows_amendment_info():
    """An amended provision's banner shows the in-force band plus the amendment
    chain: the amending clause (from the chain entry's last_contributing_reg_clause)
    and the base regulation."""
    from datetime import date

    class MockRegulation:
        pk = None  # falsy → template renders plain text, no url reversal
        reg_id = "22/98"
        effective_date = date(1998, 4, 6)

    class MockRegClause:
        pk = 1
        regulation = MockRegulation()
        reg_clause_id = "1.(1)"

    class MockBaseReg:
        pk = None
        reg_id = "403/97"

    class MockBaseEntry:
        pk = 10
        version = 0
        effective_date = date(1997, 11, 20)
        source_reg_clause = None  # base entry has no amending clause

    class MockAmendedEntry:
        pk = 11
        version = 1
        effective_date = date(1998, 4, 6)
        source_reg_clause = MockRegClause()
        source_regulation = source_reg_clause.regulation

    class MockVersion:
        pk = 11  # matches the amended chain entry → highlighted as current
        effective_date = date(1998, 4, 6)
        ineffective_date = None

    html = render_to_string(
        "partials/_provenance_banner.html",
        {
            "result": {
                "reg_clause": MockRegClause(),
                "is_base": False,
                "version": MockVersion(),
                "base_regulation": MockBaseReg(),
                "amendment_chain": [MockBaseEntry(), MockAmendedEntry()],
                "next_version": None,
                # Division-less edition (OBC 1997): cross-links must reverse the
                # no-division permalink route, not be suppressed.
                "division": "",
                "code_edition": "OBC_1997",
                "code_display_name": "Ontario Building Code 1997",
                "id": "1.1.3.2.",
                "title": "Definitions",
            },
        },
    )

    assert "22/98" in html
    assert "1.(1)" in html
    assert "amended" in html  # band label: "In force · amended"
    assert "In force" in html
    assert "403/97" in html
    # The base-version cross-link routes through the no-division permalink.
    assert "/provision/OBC_1997/1.1.3.2./v0/" in html


def test_provenance_banner_shows_base_regulation():
    """Base provisions show in-force date and 'Original' label."""
    from datetime import date

    class MockBaseReg:
        reg_id = "403/97"

    class MockVersion:
        effective_date = date(1998, 4, 6)

    html = render_to_string(
        "partials/_provenance_banner.html",
        {
            "result": {
                "reg_clause": None,
                "is_base": True,
                "version": MockVersion(),
                "base_regulation": MockBaseReg(),
                "code_display_name": "Ontario Building Code 1997",
                "division": "Division B",
                "id": "3.1.4.7.",
                "title": "Fire Separations",
            },
        },
    )

    assert "In force" in html
    # IN FORCE band renders the effective date in the design's serif
    # ISO form; see search.formatters.band / _provenance_banner.html.
    assert "1998-04-06" in html
    assert "403/97" in html
    assert "Original" in html
    assert "base regulation" in html


def _lineage_link(**overrides: Any) -> LineageLink:
    """An unsaved LineageLink wired to OBC 2012 B 9.10.18.7. — the template
    only reads attributes, so nothing touches the DB."""
    code = Code(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition(
        code=code, edition_id="2012", year=2012, effective_date=date(2014, 1, 1),
    )
    fields: dict[str, Any] = {
        "provision": CodeEditionProvision(
            provision_id="9.10.18.7.", level="article", division="B",
        ),
        "edition": edition,
        "url": "/provision/OBC_2012/B/9.10.18.7./v0/",
        "version": 0,
        "mapping_type": "renumbered",
        "same_id": False,
        "same_edition": False,
        "verb": "renumbered to",
        "locked": False,
    }
    fields.update(overrides)
    return LineageLink(**fields)


def _rail(result_extra):
    base = {"id": "9.10.18.6.", "division": "B", "code_edition": "OBC_2006"}
    return render_to_string(
        "partials/_provenance_rail.html", {"result": {**base, **result_extra}}
    )


class TestLineageRows:
    """Lineage rows on the provenance rail — links above/below the chain."""

    def test_linked_successor_row(self):
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[_lineage_link()],
        )})
        assert "OBC 2012" in html
        assert "renumbered to" in html
        assert "/provision/OBC_2012/B/9.10.18.7./v0/" in html
        assert "9.10.18.7." in html
        # No version chip: the other edition's version numbering would read
        # as this edition's (the URL still pins the hand-off version).
        assert "View this version" not in html
        # Same division as the source result → no redundant division label.
        assert "Div. B" not in html

    def test_same_id_row_uses_continues_verb(self):
        link = _lineage_link(mapping_type="", same_id=True, verb="continues as")
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[link],
        )})
        assert "continues as" in html
        # The verb carries the meaning; no "(same number)" suffix.
        assert "(same number)" not in html

    def test_outside_corpus_leg_renders_extra_row(self):
        # One verdict, two legs (the real 2006 B 12.3.4.6. split: one leg
        # in-Code, one delegated to SB-10): the linked row AND the
        # out-of-corpus leg marker render together, naming the target
        # document when the disposition recorded it.
        link = _lineage_link(mapping_type="split", verb="split into")
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[link], outside_corpus=True,
            outside_reference="SB-10",
        )})
        assert "split into" in html
        assert "Some content moved to SB-10, not yet covered" in html

    def test_outside_corpus_leg_without_reference_stays_generic(self):
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[_lineage_link()], outside_corpus=True,
        )})
        assert "Some content moved to a document not yet covered" in html

    def test_not_processed_marker_names_the_reference(self):
        # Standalone not_processed (whole content left the corpus, e.g.
        # Part 12 → SB-12): the no-data marker names the destination
        # instead of the generic "not yet mapped" wording.
        code = Code(code="OBC")
        e2012 = CodeEdition(code=code, edition_id="2012", year=2012,
                            effective_date=date(2014, 1, 1))
        html = _rail({"lineage_successors": LineageDirection(
            state="no_data_yet", edition=e2012, outside_reference="SB-12",
        )})
        assert "Content moved to SB-12, not yet covered" in html
        assert "not yet mapped" not in html

    def test_division_crossing_link_names_target_division(self):
        link = _lineage_link(
            provision=CodeEditionProvision(
                provision_id="3.1.1.3.", level="article", division="C",
            ),
            url="/provision/OBC_2012/C/3.1.1.3./v0/",
        )
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[link],
        )})
        assert "Div. C" in html

    def test_locked_link_upsells_to_pricing(self):
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[_lineage_link(locked=True)],
        )})
        assert "Pro" in html
        assert "/pricing/" in html
        # Never the raw target URL — it would 403 after click-through.
        assert "/provision/OBC_2012/B/9.10.18.7./v0/" not in html

    def test_intra_edition_renumber_reads_this_edition(self):
        link = _lineage_link(same_edition=True, verb="renumbered from")
        html = _rail({"lineage_predecessors": LineageDirection(
            state="linked", links=[link],
        )})
        assert "This edition" in html

    def test_marker_rows(self):
        code = Code(code="OBC")
        e2006 = CodeEdition(code=code, edition_id="2006", year=2006,
                            effective_date=date(2006, 12, 31))
        e2012 = CodeEdition(code=code, edition_id="2012", year=2012,
                            effective_date=date(2014, 1, 1))
        pred_disc = _rail({"lineage_predecessors": LineageDirection(
            state="discontinued", edition=e2006,
        )})
        assert "New in this edition" in pred_disc
        assert "no OBC 2006 predecessor" in pred_disc
        succ_disc = _rail({"lineage_successors": LineageDirection(
            state="discontinued", edition=e2012,
        )})
        assert "Discontinued" in succ_disc
        assert "no OBC 2012 successor" in succ_disc
        not_mapped = _rail({"lineage_successors": LineageDirection(
            state="no_data_yet", edition=e2012,
        )})
        assert "Transition to OBC 2012 not yet mapped" in not_mapped
        beyond_corpus = _rail({"lineage_successors": LineageDirection(
            state="no_data_yet", edition=None,
        )})
        assert "Later editions not yet mapped" in beyond_corpus
        first_edition = _rail({"lineage_predecessors": LineageDirection(
            state="endpoint",
        )})
        assert "First edition" in first_edition

    def test_successor_endpoint_renders_nothing(self):
        html = _rail({"lineage_successors": LineageDirection(state="endpoint")})
        plain = _rail({})
        assert html == plain


def test_result_list_row_added_badge_for_amend_add_provision():
    # The compact row's tag reads "Added" for an amend-add-created provision and
    # "Amended" for an ordinary amendment — both gated on a contributing clause.
    added = render_to_string("partials/_result_list_row.html", {
        "result": {"id": "3.7.6.3.", "title": "Location of Plumbing Fixtures",
                   "division": "", "reg_clause": {"x": 1}, "is_added": True}})
    assert "Added" in added
    assert "Amended" not in added

    amended = render_to_string("partials/_result_list_row.html", {
        "result": {"id": "3.1.1.1.", "title": "Application", "division": "",
                   "reg_clause": {"x": 1}, "is_added": False}})
    assert "Amended" in amended


def _band(result_extra: dict[str, Any], **context: Any) -> str:
    base = {
        "version": CodeEditionProvisionVersion(
            version=0,
            effective_date=date(2014, 1, 1),
            ineffective_date=date(2025, 1, 1),
        ),
    }
    return render_to_string(
        "partials/_provenance_band.html",
        {"result": {**base, **result_extra}, **context},
    )


class TestProvenanceBand:
    """The IN FORCE band — label and commencement ⓘ edges."""

    def test_amended_label_dropped_in_compare_panes(self):
        # The side-by-side transition panes equalize band widths: the pane
        # header already names the amending regulation, so the label drops
        # the "· amended" suffix there (its width made the two bands wrap,
        # and so size, differently at equal pane widths).
        result = {"reg_clause": {"commencement": None}}
        assert "amended" in _band(result)
        assert "amended" not in _band(result, compare_pane=True)

    def test_added_label_for_amend_add_created_provision(self):
        # A v0 enacted by an amend-add clause reads "· added", not "· amended" —
        # the introducing reg created it; there was no predecessor to amend.
        result = {"reg_clause": {"commencement": None}, "is_added": True}
        html = _band(result)
        assert "added" in html
        assert "amended" not in html

    def test_from_info_renders_for_base_versions(self):
        # A base version proves its From edge with the base regulation's own
        # commencement record (formatter fallback) — same popup as a clause.
        record = {
            "regulation": "332/12", "reg_clause": "4.4.1.1(1)", "is_default": True,
            "effective_date": "2014-01-01", "source": "parsed",
            "commencement_reg_clause": "Comes into force on January 1, 2014.",
        }
        html = _band({"from_commencement": record})
        assert "Why this date?" in html
        assert "Comes into force on January 1, 2014." in html
        assert "O. Reg. 332/12" in html

    def test_until_info_renders_without_next_version(self):
        # An edition-final version proves its Until edge with the replacing
        # edition's base regulation — no next_version needed.
        record = {
            "regulation": "163/24", "reg_clause": "1(1)", "is_default": True,
            "effective_date": "2025-01-01", "source": "parsed",
            "commencement_reg_clause": "Comes into force on January 1, 2025.",
        }
        html = _band({
            "until_commencement": record,
            "until_commencement_date": date(2025, 1, 1),
        })
        assert "Why does it end here?" in html
        assert "Comes into force on January 1, 2025." in html
        assert "2025-01-01" in html
        # No same-provision successor → the End modal is context B: the next
        # EDITION replaced it. The modal's wording switches to "edition" and
        # carries no permalink. (The band's compact From/Until ⓘ tooltip is a
        # separate element and still says "next version" — not under test here.)
        assert "/provision/" not in html
        assert "Next edition in force" in html
        assert "next edition replaced it" in html
        assert "edition&rsquo;s base regulation&rsquo;s" in html
        # The compact From/Until ⓘ tooltip is context-aware too.
        assert "the next edition's commencement" in html

    def test_until_modal_links_next_version_permalink(self):
        # The End modal frames its body as the SUCCESSOR's commencement and
        # links the "Next version" references to that version's permalink —
        # the same v→ permalink the provenance rail uses.
        record = {
            "regulation": "163/24", "reg_clause": "1(1)", "is_default": True,
            "effective_date": "2025-01-01", "source": "parsed",
        }
        html = _band({
            "until_commencement": record,
            "until_commencement_date": date(2025, 1, 1),
            "next_version": CodeEditionProvisionVersion(version=6),
            "code_edition": "OBC_2012", "division": "B", "id": "3.1.1.1",
        })
        assert "/provision/OBC_2012/B/3.1.1.1/v6/" in html  # successor permalink
        assert "Next version in force" in html              # relabelled date
        assert "ui-cite" in html                            # rendered as a link
        assert "the next version's commencement" in html    # context-aware tooltip
        # Division-less editions route through the no-division permalink.
        nd = _band({
            "until_commencement": record,
            "until_commencement_date": date(2025, 1, 1),
            "next_version": CodeEditionProvisionVersion(version=6),
            "code_edition": "OBC_1997", "division": "", "id": "3.1.1.1",
        })
        assert "/provision/OBC_1997/3.1.1.1/v6/" in nd

    def test_never_in_force_version_does_not_claim_a_period(self):
        # An empty window — zero-duration or revoked before commencement —
        # is a chain link that never operated: the band drops the in-force
        # claim and the dates get honest edge labels instead of From/Until.
        html = _band({
            "version": CodeEditionProvisionVersion(
                version=1,
                effective_date=date(2016, 1, 1),
                ineffective_date=date(2014, 1, 1),
            ),
            "reg_clause": {"commencement": None},
        })
        # The label stacks, so the phrase spans elements: the tense word, then
        # "In force", then its period mark — a bare stop tick, no bar.
        assert ">Never</span>" in html
        assert "In force" in html
        assert "fmark-never" in html
        assert "amended" not in html
        assert "Scheduled" in html
        assert "Superseded" in html
        assert "2016-01-01" in html
        assert "2014-01-01" in html
        # No duration for a period that never ran ("0 minutes" was nonsense).
        assert "Dur." not in html

    def test_the_label_is_tensed_against_today(self):
        # A bare "In force" was a present-tense claim, and the corpus is
        # entirely historical: no loaded version governs today, so the badge
        # was false on every page in the product. The tense comes from
        # version.force_state, so all four states are named.
        today = timezone.localdate()
        start = today - timedelta(days=800)
        cases = [
            (start, today - timedelta(days=1), "Was", "fmark-past"),
            # Half-open [effective, ineffective): a window ENDING today did not
            # govern today, so it reads as past already.
            (start, today, "Was", "fmark-past"),
            (start, today + timedelta(days=1), "Currently", "fmark-current"),
            (start, None, "Currently", "fmark-current"),
            (today + timedelta(days=30), None, "Not yet", "fmark-future"),
        ]
        for effective, ineffective, word, mark in cases:
            html = _band({"version": CodeEditionProvisionVersion(
                version=0, effective_date=effective, ineffective_date=ineffective,
            )})
            assert f">{word}</span>" in html, (effective, ineffective)
            assert mark in html, (effective, ineffective)
            # The verb keeps its own row, so the tense qualifies one phrase.
            assert "In force" in html, (effective, ineffective)

    def test_the_period_mark_draws_a_bar_only_where_days_were_governed(self):
        # The mark carries the state without colour, and reads before a word
        # does: a bar for the days governed, then what happens at its end —
        # an arrow where the window has none, a stop tick where it closed.
        # A never-in-force version gets the tick alone; it governed nothing.
        today = timezone.localdate()
        past = _band({"version": CodeEditionProvisionVersion(
            version=0, effective_date=date(2014, 1, 1), ineffective_date=date(2025, 1, 1),
        )})
        assert 'class="bar"' in past and 'class="stop"' in past
        assert 'class="run"' not in past

        current = _band({"version": CodeEditionProvisionVersion(
            version=0, effective_date=today - timedelta(days=10), ineffective_date=None,
        )})
        assert 'class="bar"' in current and 'class="run"' in current
        assert 'class="stop"' not in current

        # Neither empty state draws a bar, and they are told apart by which
        # side of the gap the tick sits on. Drawn the obvious way, a
        # not-yet-commenced version showed the same bar-and-stop as a closed
        # one — it claimed a period it has not had.
        never = _band({"version": CodeEditionProvisionVersion(
            version=0, effective_date=date(2016, 1, 1), ineffective_date=date(2014, 1, 1),
        )})
        assert 'class="stop"' in never
        assert 'class="bar"' not in never
        assert "fmark-never" in never

        future = _band({"version": CodeEditionProvisionVersion(
            version=0, effective_date=today + timedelta(days=30), ineffective_date=None,
        )})
        assert 'class="stop"' in future
        assert 'class="bar"' not in future
        assert "fmark-future" in future


class TestNeverInForceRail:
    """The PROVENANCE box must not assert commencement for never-operated
    versions — neither the amendment-chain rows nor the Next row."""

    @pytest.fixture
    def chain(self, db):
        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        edition = CodeEdition.objects.create(
            code=code, edition_id="2006", year=2006,
            effective_date=date(2006, 12, 31),
        )
        prov = CodeEditionProvision.objects.create(
            edition=edition, provision_id="1.10.2.4.", level="article", division="C",
        )
        v0 = CodeEditionProvisionVersion.objects.create(
            provision=prov, version=0,
            effective_date=date(2011, 1, 1), ineffective_date=date(2016, 1, 1),
        )
        # Revoked before commencement: due 2016-01-01, edition replaced 2014.
        v1 = CodeEditionProvisionVersion.objects.create(
            provision=prov, version=1,
            effective_date=date(2016, 1, 1), ineffective_date=date(2014, 1, 1),
        )
        reg = Regulation.objects.create(
            reg_id="315/10", edition=edition, role="amendment",
            effective_date=date(2011, 1, 1),
        )
        reg_clause = RegClause.objects.create(regulation=reg, reg_clause_id="3(3)")
        CodeEditionProvisionVersionRegClause.objects.create(
            version=v1, reg_clause=reg_clause, apply_order=0,
        )
        return v0, v1

    def test_chain_row_and_next_row_say_never_in_force(self, chain):
        v0, v1 = chain
        html = _rail({
            "version": v0,
            "amendment_chain": [v0, v1],
            "next_version": v1,
        })
        # Both rows say it the same way: the chain row for v1, and the Next
        # row, which used to phrase it as a trailing parenthetical.
        assert html.count("Never in force") == 2
        assert "In force 2016-01-01" not in html
        assert "not in force until" not in html.lower()

    def test_operating_next_version_keeps_the_date(self, chain):
        v0, v1 = chain
        v1.effective_date = date(2013, 1, 1)
        v1.ineffective_date = date(2016, 1, 1)
        html = _rail({
            "version": v0,
            "amendment_chain": [v0, v1],
            "next_version": v1,
        })
        assert "In force 2013-01-01" in html
        # The Next row's own second line, which reads like the chain's dates
        # above it rather than as a parenthetical trailing the citation.
        assert "Not in force until 2013-01-01" in html
        assert "Never in force" not in html


def test_permalink_nav_row_puts_each_version_on_its_own_row():
    """Several overlapping versions stack one per row in column two, under
    the id — a wrapping line of dates gave no way to tell them apart."""
    html = render_to_string(
        "regulation/_permalink_nav_item.html",
        {"glyph": "↓", "item": {
            "provision_id": "1.10.2.4.", "title": "Time Periods", "versions": [
                {"version": 0, "effective_date": date(2011, 1, 1),
                 "last_day": date(2015, 12, 31), "never_in_force": False,
                 "url": "/x/v0/"},
                {"version": 1, "effective_date": date(2016, 1, 1),
                 "last_day": date(2013, 12, 31), "never_in_force": True,
                 "url": "/x/v1/"},
            ]}},
    )
    assert '<div class="pnav-row">' in html
    assert "↓" in html
    assert '<ul class="pnav-versions">' in html
    assert html.count("<li>") == 2
    assert ">2011-01-01</a>" in html
    assert ">never in force</a>" in html


def test_permalink_nav_chip_title_says_never_in_force():
    html = render_to_string(
        "regulation/_permalink_nav_item.html",
        {"item": {"provision_id": "1.10.2.4.", "versions": [
            {"version": 0, "effective_date": date(2011, 1, 1),
             "last_day": date(2015, 12, 31), "never_in_force": False,
             "url": "/x/v0/"},
            {"version": 1, "effective_date": date(2016, 1, 1),
             "last_day": date(2013, 12, 31), "never_in_force": True,
             "url": "/x/v1/"},
        ]}},
    )
    # The view hands the partial the last day governed, not the stored
    # (exclusive) end date, and the tooltip prints what it is given.
    assert "in force 2011-01-01 to 2015-12-31" in html
    # The chips name the same provision at different versions, so the date is
    # the link text and the hover leads with the version it points at.
    assert "v1 &middot; never in force" in html
    assert ">never in force</a>" in html
    assert ">2011-01-01</a>" in html


class TestAnchorTextNamesTheSubject:
    """tasks/c-lineage-anchor-text.md — what a link's text may claim.

    Two halves, and the tests keep them apart.  A link to a *different*
    provision names it, id and title.  A link to *another version of the
    same* provision keeps its date and version, and puts the title in the
    hover: down a chain the id and title do not change, so a title in every
    link would make every link read alike and repeat the page heading.
    """

    def test_lineage_row_puts_the_title_in_the_hover_not_the_row(self):
        """The rail is 19rem and every other row is an id and a date, so the
        lineage row keeps its prose in the hover — the one place the rule
        yields to the surface."""
        html = _rail({"lineage_successors": LineageDirection(
            state="linked",
            links=[_lineage_link(title="Fire Department Access Routes")],
        )})
        assert 'title="9.10.18.7. &mdash; Fire Department Access Routes"' in html
        anchor_text = (
            html.split('href="/provision/OBC_2012/B/9.10.18.7./v0/"')[1]
            .split(">", 1)[1]
            .split("</a>")[0]
        )
        assert "9.10.18.7." in anchor_text
        assert "Fire Department Access Routes" not in anchor_text

    def test_untitled_lineage_link_hovers_the_id_alone(self):
        html = _rail({"lineage_successors": LineageDirection(
            state="linked", links=[_lineage_link(title="")],
        )})
        # Never a dangling separator with nothing after it.
        assert 'title="9.10.18.7."' in html
        assert "&mdash; \"" not in html

    def test_locked_lineage_row_hovers_the_title_beside_the_upsell(self):
        html = _rail({"lineage_successors": LineageDirection(
            state="linked",
            links=[_lineage_link(locked=True, title="Fire Department Access Routes")],
        )})
        assert (
            'title="Fire Department Access Routes &middot; Available on Pro"' in html
        )
        assert "9.10.18.7. &mdash; Pro" in html

    def test_chain_row_keeps_its_version_and_puts_the_title_in_the_hover(self, db):
        """The chain names one provision at several dates, so the link text
        stays the version and the title goes to the hover."""
        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        edition = CodeEdition.objects.create(
            code=code, edition_id="2006", year=2006,
            effective_date=date(2006, 12, 31),
        )
        prov = CodeEditionProvision.objects.create(
            edition=edition, provision_id="9.10.18.6.", level="article", division="B",
        )
        v0 = CodeEditionProvisionVersion.objects.create(
            provision=prov, version=0, title="Alarm and Detection",
            effective_date=date(2007, 1, 1), ineffective_date=date(2012, 1, 1),
        )
        # The title changed at v1 — the hover must follow the version it links.
        v1 = CodeEditionProvisionVersion.objects.create(
            provision=prov, version=1, title="Fire Alarm and Detection",
            effective_date=date(2012, 1, 1),
        )
        reg = Regulation.objects.create(
            reg_id="315/10", edition=edition, role="amendment",
            effective_date=date(2012, 1, 1),
        )
        reg_clause = RegClause.objects.create(regulation=reg, reg_clause_id="3(3)")
        CodeEditionProvisionVersionRegClause.objects.create(
            version=v1, reg_clause=reg_clause, apply_order=0,
        )
        html = _rail({
            "version": v0, "amendment_chain": [v0, v1], "next_version": v1,
        })
        assert 'title="Fire Alarm and Detection"' in html
        assert "v1 &rarr;" in html
        # The chain link text names no title — that is the whole point.
        assert ">Fire Alarm and Detection<" not in html
        assert "View this version" not in html

    def test_chain_row_without_a_title_falls_back_to_the_id(self, chain_no_titles):
        v0, v1 = chain_no_titles
        html = _rail({
            "version": v0, "amendment_chain": [v0, v1], "next_version": v1,
        })
        # Never an empty hover: the id stands in for a missing title.
        assert 'title=""' not in html
        assert 'title="9.10.18.6."' in html

    @pytest.fixture
    def chain_no_titles(self, db):
        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        edition = CodeEdition.objects.create(
            code=code, edition_id="2006", year=2006,
            effective_date=date(2006, 12, 31),
        )
        prov = CodeEditionProvision.objects.create(
            edition=edition, provision_id="9.10.18.6.", level="article", division="B",
        )
        v0 = CodeEditionProvisionVersion.objects.create(
            provision=prov, version=0,
            effective_date=date(2007, 1, 1), ineffective_date=date(2012, 1, 1),
        )
        v1 = CodeEditionProvisionVersion.objects.create(
            provision=prov, version=1, effective_date=date(2012, 1, 1),
        )
        reg = Regulation.objects.create(
            reg_id="315/10", edition=edition, role="amendment",
            effective_date=date(2012, 1, 1),
        )
        reg_clause = RegClause.objects.create(regulation=reg, reg_clause_id="3(3)")
        CodeEditionProvisionVersionRegClause.objects.create(
            version=v1, reg_clause=reg_clause, apply_order=0,
        )
        return v0, v1


def test_revoked_version_renders_tombstone_warning():
    """The document block surfaces the revoked warning iff version.revoked."""
    from types import SimpleNamespace

    revoked_html = render_to_string(
        "partials/_result_document_block.html",
        {"result": {"version": SimpleNamespace(revoked=True), "reg_clause": None}},
    )
    assert "has been revoked" in revoked_html


def test_non_revoked_version_omits_tombstone_warning():
    from types import SimpleNamespace

    live_html = render_to_string(
        "partials/_result_document_block.html",
        {"result": {"version": SimpleNamespace(revoked=False), "reg_clause": None}},
    )
    assert "has been revoked" not in live_html


class TestBackdropKnockouts:
    """A knockout mark must follow its container's fill, not assume one.

    A few marks punch a hole in the line they sit on — the attestation rail's
    reconstruction ring, the legend's ring swatch — by filling with the colour
    behind them.  That fill was hard-coded to ``--surface``, which is a guess
    about the container: on the search and permalink pages the rail sits inside
    the IN FORCE band's ``bg-secondary-soft`` wrapper, so the ring punched a
    page-coloured hole in a band-coloured field, and any new container repeated
    the bug.

    The contract is now: the mark fills with ``--backdrop``; any element that
    paints a background and may contain such a mark re-declares ``--backdrop``
    to the same token.  These tests pin both halves, because the failure is
    invisible in review — the CSS is valid and the page still renders.
    """

    KNOCKOUT_RULES = (".vrail .mk-ring", ".rail-legend .sw-ring::before")

    def _base_css(self) -> str:
        return (settings.BASE_DIR / "static" / "css" / "input.css").read_text(encoding="utf-8")

    def test_the_backdrop_token_has_a_page_default(self) -> None:
        """An undeclared container must still get the page background — that is
        the common case and must not need an opt-in."""
        assert "--backdrop: var(--surface);" in self._base_css()

    @pytest.mark.parametrize("selector", KNOCKOUT_RULES)
    def test_a_knockout_does_not_hard_code_the_page_background(self, selector: str) -> None:
        css = self._base_css()
        start = css.index(selector)
        rule = css[start:css.index("}", start)]
        assert "var(--backdrop)" in rule, f"{selector} stopped following its container"
        assert "var(--surface)" not in rule, (
            f"{selector} assumes the page background again"
        )

    def test_the_in_force_band_declares_the_backdrop_it_paints(self) -> None:
        """The band paints ``bg-secondary-soft`` and contains the rail, so it
        owes a declaration.  Both halves must move together or the ring is wrong
        again."""
        band = (
            settings.BASE_DIR / "templates" / "partials" / "_provenance_band.html"
        ).read_text(encoding="utf-8")
        assert "bg-secondary-soft" in band
        assert "[--backdrop:var(--secondary-soft)]" in band

    def test_the_landing_specimen_box_paints_no_fill(self) -> None:
        """Section III mounts the shipping partials.  A fill on the specimen box
        would put them on a backdrop they were not built against — which is what
        made them look wrong — without declaring ``--backdrop`` to match."""
        landing = (settings.BASE_DIR / "static" / "css" / "landing.css").read_text(
            encoding="utf-8"
        )
        start = landing.index("\n.lp-spec {")
        rule = landing[start:landing.index("}", start)]
        assert "background" not in rule, (
            ".lp-spec paints a fill again; either drop it or declare --backdrop"
        )


class TestOneOfEachComponent:
    """A component has ONE implementation, and every surface renders that one.

    Two copies had already drifted before these tests existed: the landing page
    drew its own search bar (twice, both missing the Jurisdiction cell the real
    form has), and it capped a specimen at a width transcribed out of another
    page's grid — a width that was wrong on the first read, because the
    subtraction spans four files.

    A copy of a component, and a number copied out of a component's layout, are
    the same defect: a claim about the product that nothing keeps true. These
    tests read the template sources, because the failure is invisible in review
    — every copy renders perfectly well on its own.
    """

    def _template(self, *parts: str) -> str:
        return (settings.BASE_DIR / "templates" / Path(*parts)).read_text(encoding="utf-8")

    SEARCH_FORM = "partials/_search_form.html"
    #: Counted as an include, not as a filename — the filename also appears in
    #: the prose comments that explain why there is only one of these.
    INCLUDES_FORM = f'{{% include "{SEARCH_FORM}"'

    def test_the_search_page_renders_the_shared_form(self) -> None:
        assert self.INCLUDES_FORM in self._template("search.html")

    def test_the_landing_page_renders_the_shared_form_twice(self) -> None:
        """The hero and the section III row 01 specimen. Both used to be hand
        drawn, and both had lost the Jurisdiction cell."""
        assert self._template("landing.html").count(self.INCLUDES_FORM) == 2

    def test_the_shared_form_keeps_the_ids_the_search_page_depends_on(self) -> None:
        """``id="search-form"`` is what the relevance-floor control re-runs the
        query through (``hx-include``), and the search page's script focuses
        ``id="query"``. The partial must not prefix either in live mode."""
        form = self._template(*self.SEARCH_FORM.split("/"))
        assert 'id="search-form"' in form
        assert 'id="{{ id_prefix }}query"' in form

    def test_the_shared_form_shows_the_jurisdiction_cell_unconditionally(self) -> None:
        """The cell says what the tool covers. Its absence is exactly what made
        the landing copies read as a smaller, different control, so it must not
        sit behind the mode flag."""
        form = self._template(*self.SEARCH_FORM.split("/"))
        cell = form.index('>Jurisdiction</span>')
        opened = form.rindex("<div", 0, cell)
        assert "{% if" not in form[opened:cell], (
            "the Jurisdiction cell went behind the mode flag again"
        )

    WORKING_GRIDS = ("partials/search_results_partial.html", "regulation/provision_permalink.html")

    @pytest.mark.parametrize("template", WORKING_GRIDS)
    def test_the_working_surfaces_share_one_column_grid(self, template: str) -> None:
        """Both spend the page on the same three tracks. The tracks live in
        ``.ws-cols`` (base.html); a literal ``grid-cols-[…]`` here is a second
        copy of them."""
        source = self._template(*template.split("/"))
        assert "ws-cols" in source
        assert "grid-cols-[" not in source, f"{template} declares its own tracks again"

    def test_the_column_tracks_are_declared_once(self) -> None:
        base_css = (settings.BASE_DIR / "static" / "css" / "input.css").read_text(encoding="utf-8")
        assert "grid-template-columns: var(--ws-nav) minmax(0, 1fr) var(--ws-rail);" in base_css
        assert "--ws-centre: calc(" in base_css

    @pytest.mark.parametrize("rule", (".lp-mount-centre", ".lp-mount-rail"))
    def test_the_landing_specimens_read_the_grid_tokens(self, rule: str) -> None:
        """Not a measured pixel value. ``.lp-mount-centre`` was 964px against a
        real 933px, which put the attestation rail past the width at which it
        collapses its labels — so the specimen showed a layout no reader can
        reach."""
        landing = (settings.BASE_DIR / "static" / "css" / "landing.css").read_text(encoding="utf-8")
        start = landing.index(f"\n{rule} {{")
        assert "var(--ws-" in landing[start:landing.index("}", start)], (
            f"{rule} transcribes a width again"
        )

    def test_the_verification_guide_teaches_the_whole_band(self) -> None:
        """The rail is never seen alone in the product — it is the band's body,
        and the band paints the fill its marks are drawn against. The guide used
        to render the bare rail, so it taught the object in a colour no reader
        ever meets."""
        guide = self._template("verification_guide.html")
        assert "partials/_provenance_band.html" in guide
        assert "partials/_attestation_rail.html" not in guide

    def test_the_verification_guide_declares_the_backdrop_it_paints(self) -> None:
        """Its panel paints ``--surface-2`` and holds the symbol key's ring
        knockout — see ``TestBackdropKnockouts`` for the contract."""
        guide = self._template("verification_guide.html")
        assert "bg-surface-2" in guide
        assert "[--backdrop:var(--surface-2)]" in guide


_TWO_COLUMN_TABLE_IMAGE = {
    "image": "documents/ont_reg_1997_v2/410.webp",
    "bboxes": [
        {"x": 0.05, "y": 0.6, "w": 0.42, "h": 0.25},
        {"x": 0.52, "y": 0.04, "w": 0.46, "h": 0.21},
    ],
}


def test_table_page_image_greys_out_the_page_outside_its_boxes():
    """A page holds neighbouring tables; the mask has one hole for each box of this one."""
    html = render_to_string(
        "provenance/_table.html",
        {"table": {"table_id": "Table-11.2.1.1.E.", "images": [_TWO_COLUMN_TABLE_IMAGE]}},
    )
    assert html.count("data-dim-outside") == 1
    assert html.count('fill="black" />') == 2
    assert '<rect x="0.52" y="0.04" width="0.46" height="0.21" fill="black" />' in html


@pytest.mark.parametrize("template", ["provenance/_table.html", "partials/_result_document_block.html"])
def test_table_title_shows_its_superscript(template):
    table = {
        "table_id": "Table-4.1.6.2.", "title": "Load, kN/m²", "title_html": "Load, kN/m<sup>2</sup>",
        "html": "<table></table>",
    }
    html = render_to_string(template, {"table": table, "result": {"tables": [table]}})
    assert "Load, kN/m<sup>2</sup></span>" in html


def test_version_note_text_is_escaped():
    """A note is plain text: a tag that it quotes must show as text."""
    notes = [
        {"kind": kind, "text": "reads 'Newtons<sup> (2)'"}
        for kind in ("editor", "unapplied-directive", "strike-text-override")
    ]
    html = render_to_string("partials/_version_notes.html", {"version": {"grouped_notes": group_notes(notes)}})
    assert html.count("Newtons&lt;sup&gt; (2)") == 3


def test_provision_page_image_is_not_greyed_out():
    html = render_to_string(
        "partials/_document_images.html",
        {"entries": [_TWO_COLUMN_TABLE_IMAGE], "alt_text": "11.2.1.1."},
    )
    assert "data-dim-outside" not in html
