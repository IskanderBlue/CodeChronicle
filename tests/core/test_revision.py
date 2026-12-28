"""A complete revision (R.R.O. 1990, Reg. 61) is the source of the versions that it starts."""

from datetime import date
from typing import Any

import pytest
from django.test import Client

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    RegClause,
    Regulation,
    User,
)
from corpus.citations import build_citations
from corpus.seo import base_regulation
from data.regulation_citation import legal_regulation_citation, regulation_citation
from web.views.regulation import provenance_result


@pytest.mark.parametrize(
    ("reg_id", "citation", "legal"),
    [
        ("350/06", "O. Reg. 350/06", "O Reg 350/06"),
        ("RRO 61/1990", "R.R.O. 1990, Reg. 61", "RRO 1990, Reg 61"),
    ],
)
def test_citation(reg_id: str, citation: str, legal: str) -> None:
    assert regulation_citation(reg_id) == citation
    assert legal_regulation_citation(reg_id) == legal


@pytest.fixture
def chain(db: Any) -> dict[str, Any]:
    """413/90, amended by 400/91, replaced by Reg. 61, amended by 158/93."""
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition.objects.create(
        code=code, edition_id="1990", year=1990,
        effective_date=date(1990, 10, 1), ineffective_date=date(1998, 4, 6),
    )

    def regulation(reg_id: str, role: str, start: date, amends: Any = None) -> Regulation:
        return Regulation.objects.create(
            reg_id=reg_id, edition=edition, role=role, amends=amends,
            effective_date=start, filed_date=start,
        )

    base = regulation("413/90", "base", date(1990, 10, 1))
    first = regulation("400/91", "amendment", date(1991, 9, 30), base)
    revision = regulation("RRO 61/1990", "revision", date(1992, 11, 16))
    later = regulation("158/93", "amendment", date(1993, 7, 1), revision)
    provision = CodeEditionProvision.objects.create(
        edition=edition, provision_id="9.1.1.1.", level="article", division="",
    )
    versions = []
    for number, reg in enumerate((base, first, revision, later)):
        version = CodeEditionProvisionVersion.objects.create(
            provision=provision, version=number, effective_date=reg.effective_date,
            title="Beams", html=f"<p>Text {number}.</p>",
        )
        # The version of the revision has the clause of the republished 400/91.
        clause_of = {1: first, 2: first, 3: later}.get(number)
        if clause_of:
            reg_clause, _ = RegClause.objects.get_or_create(regulation=clause_of, reg_clause_id="1")
            CodeEditionProvisionVersionRegClause.objects.create(
                version=version, reg_clause=reg_clause, apply_order=0,
            )
        versions.append(version)
    return {"provision": provision, "versions": versions, "revision": revision, "edition": edition}


def _reg_id(regulation: Regulation | None) -> str:
    assert regulation is not None
    return regulation.reg_id


def test_the_source_of_each_version(chain: dict[str, Any]) -> None:
    versions = chain["versions"]
    assert [v.source_regulation.reg_id for v in versions] == [
        "413/90", "400/91", "RRO 61/1990", "158/93",
    ]
    assert [v.enacting_regulation.reg_id for v in versions] == [
        "413/90", "413/90", "RRO 61/1990", "RRO 61/1990",
    ]
    assert [_reg_id(base_regulation(v)) for v in versions] == [
        "413/90", "413/90", "RRO 61/1990", "RRO 61/1990",
    ]
    assert versions[2].source_reg_clause is None
    assert chain["provision"].origin_regulation.reg_id == "413/90"


def test_a_provision_added_after_the_revision_keeps_its_origin(chain: dict[str, Any]) -> None:
    provision = CodeEditionProvision.objects.create(
        edition=chain["edition"], provision_id="9.1.1.2.", level="article", division="",
    )
    version = CodeEditionProvisionVersion.objects.create(
        provision=provision, version=0, effective_date=date(1993, 7, 1), title="Posts",
    )
    CodeEditionProvisionVersionRegClause.objects.create(
        version=version, apply_order=0,
        reg_clause=RegClause.objects.create(
            regulation=Regulation.objects.get(reg_id="158/93"), reg_clause_id="2",
            action="amend_add",
        ),
    )
    assert _reg_id(version.enacting_regulation) == "158/93"
    assert _reg_id(base_regulation(version)) == "RRO 61/1990"


def test_the_legal_citation_names_the_revision(chain: dict[str, Any]) -> None:
    texts = [
        build_citations(
            chain["provision"], version, origin="https://example.test", provenance_lines=[],
        )[0].text
        for version in chain["versions"]
    ]
    assert [text.split(",")[0] for text in texts] == [
        "O Reg 413/90", "O Reg 413/90", "RRO 1990", "RRO 1990",
    ]


def test_the_chain_lines_name_the_revision(chain: dict[str, Any]) -> None:
    def lines(number: int) -> list[str]:
        return provenance_result(
            chain["provision"], chain["versions"][number], "OBC_1990", "", "9.1.1.1.",
        )["provenance_lines"]

    assert lines(1)[-1].startswith("Next revision: R.R.O. 1990, Reg. 61 (1992-11-16)")
    assert lines(2)[0] == "Base: R.R.O. 1990, Reg. 61 (1992-11-16)"
    assert lines(3) == [
        "Base: R.R.O. 1990, Reg. 61",
        "Amended by: O. Reg. 158/93, cl. 1 (1993-07-01)",
    ]


def test_the_pages_name_the_revision(chain: dict[str, Any], client: Client) -> None:
    client.force_login(
        User.objects.create_user(email="pro@example.com", password="testpass", pro_courtesy=True)
    )
    revision = chain["revision"]
    detail = client.get(f"/regulation/{revision.reg_id}/").content.decode()
    assert "R.R.O. 1990, Reg. 61" in detail
    assert "Complete revision of" in detail
    timeline = client.get(f"/edition/{chain['edition'].code_name}/chain/")
    assert timeline.status_code == 200
    assert "Amends R.R.O. 1990, Reg. 61" in timeline.content.decode()
    assert "O. Reg. RRO" not in detail + timeline.content.decode()
