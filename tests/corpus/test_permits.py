"""What a reader told us about a permit.  No database."""

from datetime import date

import pytest

from corpus.permits import MAX_LENGTH, Facts, Permit, is_step_key

D = date.fromisoformat


def told(facts: str, *more: str) -> Permit:
    permit = Permit.read("building", facts)
    for part in more:
        permit = permit.told(part)
    return permit


def test_one_answer_holds_for_the_same_fact_on_another_day() -> None:
    facts = Facts(answers={"issued:2006-12-31": True, "drawings:2010-01-01": False})
    assert facts.knows("issued:2010-04-01") is True
    assert facts.knows("issued:1998-04-06") is None
    assert facts.knows("drawings:2006-12-31") is False
    # Issued in time proves an application in time.
    assert facts.knows("applied:2006-12-31") is True


@pytest.mark.parametrize(("key", "valid"), [
    ("issued:2012-07-01", True), ("start:6", True),
    ("issued:2012-13-01", False), ("start:six", False), ("other:1", False),
])
def test_step_keys_from_a_url(key: str, valid: bool) -> None:
    assert is_step_key(key) is valid


@pytest.mark.parametrize("facts", [
    "yes.issued:2012-07-01,unknown.start:6", "no.applied:2014-01-01,on.issued:2015-02-01", "",
])
def test_the_string_reads_back(facts: str) -> None:
    assert Permit.read("building", facts).write() == facts


def test_a_string_that_is_not_ours_gives_nothing() -> None:
    assert Permit.read("castle", "yes.issued:soon,maybe.start:6,<b>,on.start:6") == Permit()
    # A long string costs no more than a short one.
    assert Permit.read("", "," * MAX_LENGTH + "yes.start:6").is_empty


class TestANewFact:
    def test_the_newest_answer_wins(self) -> None:
        assert told("yes.issued:2010-04-01", "no.issued:2012-07-01").write() == (
            "no.issued:2012-07-01")
        assert told("no.applied:2014-01-01", "yes.issued:2012-07-01").write() == (
            "yes.issued:2012-07-01")

    def test_an_answer_that_agrees_stays(self) -> None:
        assert told("no.issued:2010-04-01", "yes.issued:2012-07-01").answers == {
            "issued:2010-04-01": False, "issued:2012-07-01": True}

    def test_an_exact_day_goes_when_an_answer_refuses_it(self) -> None:
        assert told("on.issued:2012-06-20", "no.issued:2012-07-01").issued_on is None
        assert told("on.issued:2012-06-20", "yes.issued:2012-07-01").issued_on == D("2012-06-20")

    def test_an_exact_day_replaces_the_answers_that_it_settles(self) -> None:
        permit = told("yes.issued:2012-07-01,no.start:6", "on.issued:2012-06-20")
        assert permit.write() == "no.start:6,on.issued:2012-06-20"

    def test_the_issue_is_not_before_the_application(self) -> None:
        permit = told("on.applied:2012-06-01", "on.issued:2012-05-01")
        assert permit.applied_on is None and permit.issued_on == D("2012-05-01")

    def test_i_do_not_know_removes_what_settled_it(self) -> None:
        permit = told("yes.issued:2010-04-01,on.applied:2009-01-01", "unknown.issued:2012-07-01")
        assert permit.answers == {"issued:2012-07-01": None}
        assert permit.applied_on == D("2009-01-01")


class TestTheBar:
    def test_the_field_allows_the_days_that_agree(self) -> None:
        field = told("no.issued:2010-04-01,yes.issued:2012-07-01").day_field("issued")
        assert field and (field.first, field.last) == (D("2010-04-01"), D("2012-06-30"))
        assert field.value == D("2012-06-30")
        # The application comes before the issue.
        field = told("yes.applied:2014-01-01,on.issued:2012-06-20").day_field("applied")
        assert field and field.last == D("2012-06-20")
        assert told("yes.start:6").day_field("issued") is None

    def test_the_rows(self) -> None:
        permit = told(
            "no.issued:2010-04-01,yes.issued:2012-07-01,yes.start:6,unknown.drawings:2010-04-01")
        assert [row.text for row in permit.rows] == [
            "Issued on or after 2010-04-01, before 2012-07-01",
            "Construction started within 6 months after the permit was issued",
            "The drawings were substantially complete before 2010-04-01"]
        assert [row.short for row in permit.rows] == [
            "Issued 2010-04-01 to 2012-06-30", "Started within 6 months",
            "Drawings before 2010-04-01?"]
        assert [[(ask.key, ask.answer) for ask in row.asks] for row in permit.rows] == [
            [("issued:2010-04-01", "no"), ("issued:2012-07-01", "yes")],
            [("start:6", "yes")], [("drawings:2010-04-01", "unknown")]]
        assert [row.unknown for row in permit.rows] == [False, False, True]

    def test_an_exact_day_can_go(self) -> None:
        permit = told("on.applied:2012-01-05,on.issued:2012-06-20")
        issued = permit.rows[0]
        assert issued.asks == () and issued.day and issued.day.value == D("2012-06-20")
        assert permit.told(issued.forget_day).write() == "on.applied:2012-01-05"

    def test_an_unknown_date_can_get_its_day(self) -> None:
        row, = told("unknown.issued:2012-07-01").rows
        assert row.unknown and row.day
        assert (row.day.first, row.day.last, row.day.value) == (None, None, D("2012-06-30"))

    def test_a_fact_that_is_known_now_is_not_asked_again(self) -> None:
        permit = told("unknown.applied:2014-01-01", "yes.issued:2012-07-01")
        assert [row.unknown for row in permit.rows] == [False]

    @pytest.mark.parametrize(("kind", "facts", "name"), [
        ("building", "on.issued:2012-06-20,yes.start:6",
         "permit-issued-2012-06-20-const-within-6m"),
        ("demolition", "no.issued:2010-04-01,yes.issued:2012-07-01",
         "demolition-permit-issued-from-2010-04-01-before-2012-07-01"),
        ("", "", "permit"),
    ])
    def test_the_name(self, kind: str, facts: str, name: str) -> None:
        assert Permit.read(kind, facts).default_name == name
