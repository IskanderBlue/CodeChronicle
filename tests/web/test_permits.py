"""The permit bar, and the permits that an account saves."""

import json
from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.test import Client

from core.models import SavedPermit, User
from tests.markup import without_mono

FACTS = "yes.issued:2012-07-01,unknown.start:6"
BAR = "/permits/bar/"


@pytest.fixture
def free(db: None) -> User:
    return User.objects.create_user(email="free@example.com")


@pytest.fixture
def pro(db: None) -> User:
    return User.objects.create_user(email="pro@example.com", pro_courtesy=True)


def saved(user: User, facts: str = FACTS, **fields: Any) -> SavedPermit:
    return SavedPermit.objects.create(user=user, kind="building", facts=facts, **fields)


def bar(client: Client, query: str = "") -> str:
    response = client.get(BAR + query)
    assert response.status_code == 200
    return without_mono(response.content.decode())


class TestTheBar:
    def test_nothing_shows_without_a_permit(self, client, free) -> None:
        assert bar(client) == ""
        client.force_login(free)
        assert bar(client) == ""

    def test_an_anonymous_reader_has_one_unsaved_permit(self, client, db) -> None:
        page = bar(client, f"?kind=building&a={FACTS}&active=1")

        assert "Unsaved permit" in page and "Issued before 2012-07-01" in page
        assert "Not known: Construction started within 6 months" in page
        # The bar has the short words.
        assert ">Started within 6 months?</button>" in page and "data-permit-more" in page
        # Each fact, known or not, has the three answers.
        for key in ("start:6", "issued:2012-07-01"):
            for answer in ("yes", "no", "unknown"):
                assert f"set={answer}.{key}" in page
        assert "<select" not in page
        assert "data-permit-login" in page and "data-permit-forget" in page
        assert "data-permit-new" not in page and not client.cookies

    def test_a_permit_that_is_not_used_only_stays_in_the_list(self, client, db) -> None:
        page = bar(client, f"?kind=building&a={FACTS}&active=0")
        assert "Unsaved permit" in page and "data-active" not in page
        assert "Issued before" not in page and "data-permit-forget" not in page

    def test_a_new_fact_goes_to_the_script(self, client, db) -> None:
        response = client.get(BAR + f"?kind=building&a={FACTS}&set=no.start:6")
        assert response.status_code == 204
        assert json.loads(response["HX-Trigger"])["permit-told"]["a"] == (
            "yes.issued:2012-07-01,no.start:6")

    def test_the_selected_permit_shows_on_each_device(self, client, pro) -> None:
        row = saved(pro, selected=True)
        saved(pro, "on.issued:2015-01-02", name="Main Street 12")
        client.force_login(pro)
        page = bar(client)
        assert "permit-issued-before-2012-07-01" in page and "Main Street 12" in page
        assert f"saved={row.pk}" in page and "Issued before 2012-07-01" in page

    def test_the_permit_of_the_browser_comes_first(self, client, pro) -> None:
        saved(pro, selected=True)
        client.force_login(pro)
        page = bar(client, "?kind=&a=on.applied:2016-01-01&active=1")
        assert "Applied for on 2016-01-01" in page and "Issued before" not in page

    def test_the_name_of_the_reader_is_text(self, client, pro) -> None:
        saved(pro, selected=True, name='"><script>x</script>')
        client.force_login(pro)
        assert "<script>x" not in bar(client)


class TestSavedPermits:
    def _save(self, client: Client, facts: str = FACTS, **more: str) -> Any:
        return client.post("/permits/save/", {"kind": "building", "a": facts, **more})

    def test_save_takes_the_name(self, client, pro) -> None:
        client.force_login(pro)
        self._save(client, name=" Main Street 12 ")
        assert SavedPermit.objects.get(selected=True).name == "Main Street 12"

    def test_the_default_name_is_not_stored(self, client, pro) -> None:
        """It follows the facts, so the row keeps no name."""
        client.force_login(pro)
        self._save(client, name="permit-issued-before-2012-07-01")
        row = SavedPermit.objects.get(selected=True)
        assert row.name == ""
        client.post(f"/permits/{row.pk}/", {"name": "permit-issued-before-2012-07-01"})
        row.refresh_from_db()
        assert row.name == ""

    def test_save_moves_the_permit_and_selects_it(self, client, pro) -> None:
        old = saved(pro, selected=True)
        client.force_login(pro)
        response = self._save(client, "yes.issued:2012-07-01,<b>")

        assert json.loads(response["HX-Trigger"]) == {"permit-changed": {"forget": True}}
        old.refresh_from_db()
        assert not old.selected
        new = SavedPermit.objects.get(user=pro, selected=True)
        assert (new.kind, new.facts, new.name) == ("building", "yes.issued:2012-07-01", "")

    def test_a_free_account_saves_one(self, client, free) -> None:
        client.force_login(free)
        assert 'hx-post="/permits/save/"' in bar(client, f"?a={FACTS}&active=1")
        assert "HX-Trigger" in self._save(client)

        assert self._save(client)["HX-Redirect"] == "/pricing/"
        assert free.saved_permits.count() == 1
        # "New" then leads to the plans.
        page = bar(client)
        assert "data-permit-new" not in page and 'href="/pricing/"' in page

    def test_select_and_unselect(self, client, pro) -> None:
        first, second = saved(pro, selected=True), saved(pro)
        client.force_login(pro)
        client.post("/permits/select/", {"pk": second.pk})
        assert SavedPermit.objects.get(selected=True) == second
        client.post("/permits/select/", {"pk": ""})
        assert not SavedPermit.objects.filter(selected=True).exists()
        assert SavedPermit.objects.count() == 2 and first

    def test_new_facts_and_a_new_name(self, client, pro) -> None:
        row = saved(pro, selected=True)
        client.force_login(pro)
        client.post(f"/permits/{row.pk}/", {"name": "  Main Street 12  "})
        client.post(f"/permits/{row.pk}/", {"kind": "demolition", "a": "no.start:6"})
        row.refresh_from_db()
        assert (row.name, row.kind, row.facts) == ("Main Street 12", "demolition", "no.start:6")

    def test_delete(self, client, pro) -> None:
        row = saved(pro, selected=True)
        client.force_login(pro)
        client.post(f"/permits/{row.pk}/delete/")
        assert not SavedPermit.objects.exists()

    def test_the_permit_of_somebody_else_is_not_found(self, client, pro, free) -> None:
        row = saved(pro, selected=True)
        client.force_login(free)
        assert client.post(f"/permits/{row.pk}/", {"name": "x"}).status_code == 404
        assert client.post(f"/permits/{row.pk}/delete/").status_code == 404
        client.post("/permits/select/", {"pk": row.pk})
        row.refresh_from_db()
        assert row.selected and row.name == ""

    @pytest.mark.parametrize("path", ["save/", "select/", "1/", "1/delete/"])
    def test_the_account_routes_need_a_login_and_a_token(self, client, pro, path) -> None:
        assert client.post(f"/permits/{path}").status_code == 302
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(pro)
        assert strict.post(f"/permits/{path}").status_code == 403

    def test_the_database_allows_one_selected_permit(self, pro) -> None:
        saved(pro, selected=True)
        with pytest.raises(IntegrityError), transaction.atomic():
            saved(pro, selected=True)


@pytest.mark.parametrize("path", ["/search/"])
def test_the_pages_have_the_place_for_the_bar(client, db, path) -> None:
    page = client.get(path).content.decode()
    assert page.count("data-permit-bar ") == 1 and "data-signed-in" not in page
