"""An address names the thing, never a database row, and a dead one costs nothing."""

from datetime import date

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from core.models import Code, CodeEdition, CorpusCurrency, Regulation


@pytest.fixture
def regulation(db) -> Regulation:
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition.objects.create(
        code=code, edition_id="2006", year=2006, effective_date=date(2006, 12, 31),
    )
    return Regulation.objects.create(
        reg_id="350/06", edition=edition, role="base", effective_date=date(2006, 12, 31),
    )


def test_a_regulation_keeps_the_zero_of_its_year(client: Client, regulation) -> None:
    assert client.get("/regulation/350/06/").status_code == 200
    assert client.get("/regulation/350/6/").status_code == 404


def test_the_two_pages_link_to_each_other_by_name(client: Client, regulation) -> None:
    assert 'href="/edition/OBC_2006/chain/"' in client.get("/regulation/350/06/").content.decode()
    assert 'href="/regulation/350/06/"' in client.get("/edition/OBC_2006/chain/").content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/regulation/469/", "/edition/12/chain/"])
def test_a_numbered_address_is_gone_and_reads_no_row(client: Client, path: str) -> None:
    with CaptureQueriesContext(connection) as queries:
        assert client.get(path).status_code == 410
    assert len(queries) == 0


@pytest.mark.django_db
def test_an_encoded_comparison_goes_to_the_plain_address(client: Client) -> None:
    with CaptureQueriesContext(connection) as queries:
        response = client.get(
            "/compare/?a=OBC_2006%2FB%2FPart%209%2fv0&b=OBC_2006/B/Part%209/v1"
        )
    assert response.status_code == 301
    assert response["Location"] == (
        "/compare/?a=OBC_2006/B/Part%209/v0&b=OBC_2006/B/Part%209/v1"
    )
    assert len(queries) == 0


def test_a_worker_reads_the_corpus_stamp_one_time(client: Client, regulation) -> None:
    CorpusCurrency.refresh()
    # The sign-in page reads nothing else, and bots ask for it all day.
    client.get("/accounts/login/")
    with CaptureQueriesContext(connection) as queries:
        response = client.get("/accounts/login/")
    assert b"2006-12-31" in response.content
    assert [q["sql"] for q in queries if "corpus_currency" in q["sql"]] == []
