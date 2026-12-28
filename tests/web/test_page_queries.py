"""The read pages ask the database for each thing one time.

Production waits 28 ms for each query, because the database is in another
region.  A signed-in reader never gets a cached page, so that reader waits for
every one of them.
"""

from collections import Counter
from collections.abc import Iterator
from datetime import date

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CorpusCurrency,
    ProvisionCrossReference,
    ProvisionVersionTable,
    Regulation,
    User,
)

PAGE = "/provision/OBC_1997/1.1.1.1./v0/"


@pytest.fixture
def reader(client: Client, settings) -> Iterator[Client]:
    settings.FREE_TIER_CODE_NAMES = ["OBC_1997"]
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition.objects.create(
        code=code, edition_id="1997", year=1997, effective_date=date(1998, 4, 6),
    )
    Regulation.objects.create(
        reg_id="403/97", edition=edition, role="base", effective_date=date(1998, 4, 6),
    )
    versions = {}
    for number in ("1.1.1.1.", "1.1.1.2."):
        provision = CodeEditionProvision.objects.create(
            edition=edition, provision_id=number, level="article", division="",
        )
        versions[number] = CodeEditionProvisionVersion.objects.create(
            provision=provision, version=0, effective_date=date(1998, 4, 6),
            title="Application", html="<p>This Code applies.</p>",
        )
    ProvisionVersionTable.objects.create(
        version=versions["1.1.1.1."], table_id="T1", html="<table><tr><td>1.1.1.2.</td></tr></table>",
    )
    ProvisionCrossReference.objects.create(
        from_version=versions["1.1.1.1."], to_provision=versions["1.1.1.2."].provision,
        container=ProvisionCrossReference.Container.TABLE, table_id="T1",
        surface_text="1.1.1.2.", start=15, end=23,
        targets=[{"version": 0, "effective_date": "1998-04-06", "ineffective_date": None}],
    )
    CorpusCurrency.refresh()
    client.force_login(User.objects.create_user(email="r@example.com", password="x"))
    client.get(PAGE)
    yield client


@pytest.mark.django_db
def test_a_provision_page_repeats_almost_no_query(reader: Client) -> None:
    with CaptureQueriesContext(connection) as queries:
        assert reader.get(PAGE).status_code == 200
    repeats = {sql[:200]: n for sql, n in Counter(q["sql"] for q in queries).items() if n > 1}
    assert sum(n - 1 for n in repeats.values()) <= 2, repeats


@pytest.mark.django_db
def test_a_reference_in_the_table_of_the_provision_is_a_link(reader: Client) -> None:
    """The template read the tables again, and the new rows had no links."""
    body = reader.get(PAGE).content.decode()
    table = body[body.index("<table><tr><td>"):]
    assert table.startswith('<table><tr><td><a href="/provision/OBC_1997/1.1.1.2./v0/"')
