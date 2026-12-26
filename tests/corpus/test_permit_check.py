"""Which text applies to a permit.  The conditions are those of real rules."""

from datetime import date
from typing import Any

import pytest
from django.template.loader import render_to_string

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EditionTransition,
    ProvisionMapping,
    ProvisionVersionTable,
    TransitionRule,
)
from corpus.permit_check import (
    CHANGE,
    KEEP,
    KNOWN,
    OPEN,
    Box,
    Check,
    LineAnswer,
    PermitWalk,
    RuleLoader,
    _ends,
    annotate_permit_lines,
    answer_lines,
    branch_for,
    check_permit,
    permits_of,
    steps_for,
    walk,
    walk_permit,
)
from corpus.permits import Facts, Permit

D = date.fromisoformat
BUILDING = {"permits": ["building"]}
TRIVIAL = "trivial changes, such as spacing, hyphens, italics, markers or table headers"


def drawings_rule(cutoff: str, application: str) -> dict[str, Any]:
    """The form of most rules before 2010, for example OBC 2006 C 4.1.1.1."""
    return {
        **BUILDING, "permit_issued_before": D(cutoff), "application_before": D(application),
        "application_drawings_complete_before": D(cutoff),
        "application_under_earlier_text": True, "construction_start_months": 6,
    }


def applied(day: str, then_issued: str = "") -> Facts:
    return Facts(applied_on=D(day), issued_on=D(then_issued) if then_issued else None)


def issued(day: str) -> Facts:
    return Facts(issued_on=D(day))


def told(facts: str) -> Permit:
    return Permit.read("building", facts)


def boxes(walk: PermitWalk) -> list[tuple[str, str]]:
    return [(box.text, box.chosen) for box in walk.boxes]


def every(_code_name: str) -> bool:
    return True


def reading(version: CodeEditionProvisionVersion) -> RuleLoader:
    return RuleLoader([version], every)


class TestSteps:
    """The steps of one rule.  No database."""

    RULE = TransitionRule(
        cutoff_date=D("2006-12-31"), prior_law="O. Reg. 403/97",
        **drawings_rule("2006-12-31", "2007-03-31"),
    )

    def _walk(self, facts: Facts, rule: TransitionRule | None = None) -> Any:
        return walk(steps_for(rule or self.RULE), facts)

    def test_an_issue_in_time_keeps_the_text_if_construction_started(self) -> None:
        way = self._walk(issued("2006-08-31"))
        assert way.end == KEEP
        assert way.if_started.key == "start:6"

    def test_construction_that_did_not_start_ends_the_rule(self) -> None:
        facts = Facts(issued_on=D("2006-08-31"), answers={"start:6": False})
        assert self._walk(facts).end == CHANGE

    def test_the_cutoff_is_the_first_day_that_is_too_late(self) -> None:
        assert self._walk(issued("2006-12-30")).end == KEEP
        # An issue on this day proves an application before 2007-03-31.
        assert self._walk(issued("2006-12-31")).open_step.key == "drawings:2006-12-31"
        # A late issue leaves the application open.
        assert self._walk(issued("2007-05-01")).open_step.key == "applied:2007-03-31"

    def test_both_dates_settle_the_limits(self) -> None:
        way = self._walk(Facts(applied_on=D("2007-04-01"), issued_on=D("2007-05-01")))
        assert way.end == CHANGE
        # Issued in time: the drawings do not matter.
        way = self._walk(Facts(applied_on=D("2006-10-01"), issued_on=D("2006-12-01")))
        assert way.end == KEEP

    def test_an_early_application_asks_for_the_drawings_first(self) -> None:
        assert self._walk(applied("2006-10-01")).open_step.key == "issued:2006-12-31"
        yes = Facts(applied_on=D("2006-10-01"), answers={"drawings:2006-12-31": True, "issued:2006-12-31": False})
        # The application was before the change, so it was under the earlier text.
        assert self._walk(yes).end == KEEP
        no = Facts(applied_on=D("2006-10-01"), answers={"drawings:2006-12-31": False})
        assert self._walk(no).open_step.key == "issued:2006-12-31"

    def test_an_application_after_the_change_asks_which_text_it_used(self) -> None:
        # An application after the limit is an issue after it too.
        facts = Facts(applied_on=D("2007-02-01"), answers={"drawings:2006-12-31": True})
        assert self._walk(facts).open_step.key == "under:2006-12-31"

    def test_a_late_application_settles_it(self) -> None:
        assert self._walk(applied("2007-03-31")).end == CHANGE

    def test_the_date_of_the_application_does_not_answer_an_issue_rule(self) -> None:
        # OBC 2006 C 4.1.5.1.: only the issue counts.
        rule = TransitionRule(
            cutoff_date=D("2012-07-01"), **BUILDING,
            permit_issued_before=D("2012-07-01"), construction_start_months=6,
        )
        assert self._walk(applied("2012-06-15"), rule).open_step.key == "issued:2012-07-01"
        assert self._walk(applied("2012-07-01"), rule).end == CHANGE
        assert self._walk(issued("2012-07-20"), rule).end == CHANGE


@pytest.fixture
def corpus(db: None) -> dict[str, Any]:
    """OBC 2006 and OBC 2012, with one article that goes through both."""
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    e2006 = CodeEdition.objects.create(
        code=code, edition_id="2006", year=2006,
        effective_date=D("2006-12-31"), ineffective_date=D("2014-01-01"),
    )
    e2012 = CodeEdition.objects.create(
        code=code, edition_id="2012", year=2012, effective_date=D("2014-01-01"),
    )
    EditionTransition.objects.create(old_edition=e2006, new_edition=e2012)
    made: dict[str, Any] = {"e2006": e2006, "e2012": e2012}

    def provision(edition: CodeEdition, pid: str) -> CodeEditionProvision:
        return CodeEditionProvision.objects.create(
            edition=edition, provision_id=pid, level="article", division="B",
        )

    def version(
        prov: CodeEditionProvision, n: int, start: str, end: str | None, html: str,
        rules: list[str],
    ) -> CodeEditionProvisionVersion:
        return CodeEditionProvisionVersion.objects.create(
            provision=prov, version=n, effective_date=D(start),
            ineffective_date=D(end) if end else None, html=html, transition_rule_ids=rules,
        )

    old, new = provision(e2006, "3.1.1.1."), provision(e2012, "3.1.1.1.")
    made["old0"] = version(old, 0, "2006-12-31", "2010-04-01", "<p>first</p>", [])
    made["old1"] = version(old, 1, "2010-04-01", "2014-01-01", "<p>second</p>", ["C|4.1.3.1."])
    made["new0"] = version(
        new, 0, "2014-01-01", "2017-01-01", "<div>third</div>", ["C|4.1.1.1."])
    made["new1"] = version(
        new, 1, "2017-01-01", None, "<p>fourth</p>", ["C|4.1.3.1.", "C|4.1.1.1."])
    ProvisionMapping.objects.create(
        old_provision=old, new_provision=new, mapping_type="renumbered")

    def rule(edition: CodeEdition, rule_id: str, cutoff: str, eve: str, **fields: Any) -> Any:
        return TransitionRule.objects.create(**{
            "edition": edition, "rule_id": rule_id, "article": made["old0"],
            "cutoff_date": D(cutoff), "as_read_on": D(eve), "scope": "provisions",
            "prior_kind": "same_edition", "provision_quote": rule_id, **fields,
        })

    made["r2010"] = rule(
        e2006, "C|4.1.3.1.", "2010-04-01", "2010-03-31", **BUILDING,
        permit_issued_before=D("2010-04-01"), application_before=D("2010-04-01"),
        construction_start_months=6,
    )
    made["r2014"] = rule(
        e2012, "C|4.1.1.1.", "2014-01-01", "2013-12-31", **BUILDING,
        application_before=D("2014-01-01"), construction_start_months=6,
        scope="whole_code", prior_kind="previous_edition", prior_law="O. Reg. 350/06",
    )
    made["r2017"] = rule(
        e2012, "C|4.1.3.1.", "2017-01-01", "2016-12-31", **BUILDING,
        application_before=D("2017-01-01"), construction_start_months=6,
    )
    made["provision"], made["version"], made["rule"] = provision, version, rule
    return made


def texts(check: Check) -> list[Any]:
    return [text.version for kept in check.kept for text in kept.texts]


class TestTheWalk:
    """The reader clicks through the flowchart."""

    APPLIED_2014 = "Was the building permit applied for before 2014-01-01?"
    APPLIED_2010 = "Was the building permit applied for before 2010-04-01?"
    START = "Did construction start within 6 months after the permit was issued?"

    def _walk(self, version: CodeEditionProvisionVersion, facts: str) -> PermitWalk:
        return walk_permit(version, told(facts), reading(version))

    def test_one_box_at_a_time_and_the_start_last(self, corpus) -> None:
        walk = self._walk(corpus["new0"], "")
        assert boxes(walk) == [(self.APPLIED_2014, "")] and walk.outcomes == []
        assert [e.fact for e in walk.boxes[0].exits] == [
            "yes.applied:2014-01-01", "no.applied:2014-01-01", "unknown.applied:2014-01-01"]
        # The questions go back, and the first "no" settles each older limit.
        walk = self._walk(corpus["new0"], "yes.applied:2014-01-01")
        assert boxes(walk) == [(self.APPLIED_2014, "Yes"), (self.APPLIED_2010, "")]
        assert walk.outcomes == []
        facts = "yes.applied:2014-01-01,no.applied:2010-04-01"
        walk = self._walk(corpus["new0"], facts)
        assert boxes(walk)[1:] == [(self.APPLIED_2010, "No"), (self.START, "")]
        [outcome] = self._walk(corpus["new0"], f"{facts},yes.start:6").outcomes
        assert texts(outcome.check) == [corpus["old1"]]

    def test_a_no_to_the_newest_limit_ends_it(self, corpus) -> None:
        walk = self._walk(corpus["new0"], "no.applied:2014-01-01")
        [outcome] = walk.outcomes
        assert outcome.check.kept == [] and len(walk.boxes) == 1

    def test_an_old_application_goes_on_to_the_old_rules(self, corpus) -> None:
        walk = self._walk(corpus["new0"], "yes.applied:2010-04-01,no.applied:2006-12-31,yes.start:6")
        [outcome] = walk.outcomes
        assert texts(outcome.check) == [corpus["old0"]]

    def test_an_exact_day_answers_each_limit(self, corpus) -> None:
        walk = self._walk(corpus["new0"], "on.applied:2013-06-01,yes.start:6")
        assert boxes(walk) == [
            (self.APPLIED_2014, "Yes"), (self.APPLIED_2010, "No"), (self.START, "Yes")]

    def test_an_old_exact_day_uses_the_old_rules(self, corpus) -> None:
        walk = self._walk(corpus["new0"], "on.applied:2009-06-01,yes.start:6")
        # The application was in time, so the issue is no matter and has no box.
        assert not any(box.kind == "issued" for box in walk.boxes)
        assert texts(walk.outcomes[0].check) == [corpus["old0"]]

    def test_i_do_not_know_goes_on_and_shows_both_texts(self, corpus) -> None:
        walk = self._walk(corpus["new0"], "on.applied:2013-06-01,unknown.start:6")
        assert boxes(walk)[-1] == (self.START, "I don't know")
        kept, this = walk.outcomes
        assert walk.several and this.otherwise
        assert kept.ways == ["construction started within 6 months after the permit was issued"]

    def test_the_same_words_are_still_two_versions(self, corpus) -> None:
        """The reader sees the version that applies, and that its words are the same."""
        ProvisionMapping.objects.update(changed=[], changed_unknown=["tables"])
        walk = self._walk(corpus["new0"], "on.applied:2013-06-01,yes.start:6")
        [text] = walk.outcomes[0].check.kept[0].texts
        assert text.version == corpus["old1"]
        assert text.difference == "The words are the same. The tables can be different."

    def test_the_change_goes_through_each_edition(self, corpus) -> None:
        """The rules of two editions lead to the text, so the note joins both steps."""
        def _difference() -> str:
            walk = self._walk(corpus["new0"], "on.applied:2009-06-01,on.issued:2009-07-01,yes.start:6")
            [text] = walk.outcomes[0].check.kept[0].texts
            assert text.version == corpus["old0"]
            return text.difference

        ProvisionMapping.objects.update(changed=["title"], changed_unknown=[])
        assert _difference() == ""
        CodeEditionProvisionVersion.objects.filter(pk=corpus["old1"].pk).update(
            changed=["trivial"], changed_unknown=[])
        assert _difference() == (
            f"Only the title is different, apart from {TRIVIAL}.")

    def test_the_field_for_the_day_is_on_the_last_box_about_it(self, corpus) -> None:
        walk = self._walk(corpus["new1"], "yes.applied:2017-01-01")
        assert [box.day for box in walk.boxes][-1] is None
        [day] = [box.day for box in walk.boxes if box.day]
        assert day.last == day.value == D("2016-12-31") and day.first is None

    def test_the_queries_do_not_follow_the_number_of_lines(
        self, corpus, django_assert_max_num_queries
    ) -> None:
        permit = told("on.applied:2008-01-01,yes.start:6")
        with django_assert_max_num_queries(4):
            assert answer_lines([corpus["new1"]], permit, every)
        with django_assert_max_num_queries(4):
            answer_lines([corpus["new1"], corpus["new0"], corpus["old1"]], permit, every)

    def test_an_answer_from_another_provision_is_used(self, corpus) -> None:
        # Issued before 2012 proves an application before 2014.
        walk = self._walk(corpus["new0"], "yes.issued:2012-07-01")
        assert boxes(walk)[0] == (self.APPLIED_2014, "Yes")


def _answer(line: LineAnswer) -> str:
    word = "earlier" if line.check.kept else "this"
    return f"{word}, unless before {line.older}" if line.older else word


class TestLineAnswers:
    def _lines(self, facts: str, *versions: CodeEditionProvisionVersion) -> list[str]:
        """``this`` or ``earlier``, and the limit that the line names."""
        found = answer_lines(versions, told(facts), every)
        return [_answer(found[v.pk]) if v.pk in found else "" for v in versions]

    def test_each_line_gets_its_answer(self, corpus) -> None:
        assert self._lines(
            "on.applied:2015-01-01,yes.start:6", corpus["new0"], corpus["new1"]
        ) == ["this", "earlier"]

    def test_an_earlier_text_has_its_reason(self, corpus) -> None:
        version = corpus["new0"]
        line = answer_lines([version], told("on.applied:2013-01-01,yes.start:6"), every)[
            version.pk]
        kept, = line.check.kept
        assert [text.version for text in line.texts] == [corpus["old1"]]
        assert [notice.rule for notice in line.rules] == [corpus["r2014"]]
        assert kept.because == (
            "the application was before 2014-01-01, and construction started within "
            "6 months after the permit was issued")

    def test_a_reason_leaves_out_what_another_fact_proves(self, corpus) -> None:
        version = corpus["new0"]
        line = answer_lines([version], told("on.applied:2008-01-01,yes.start:6"), every)[
            version.pk]
        kept, = line.check.kept
        assert [notice.rule for notice in line.rules] == [corpus["r2014"], corpus["r2010"]]
        # Two rules, one after the other.  The older limit is enough.
        assert len(kept.uses) == 2 and kept.because.count("the application was before") == 1

    def test_a_line_that_needs_a_fact_stays(self, corpus) -> None:
        assert self._lines("on.applied:2013-01-01", corpus["new0"]) == [""]

    def test_a_line_names_the_limit_that_is_open(self, corpus) -> None:
        assert self._lines("yes.applied:2014-01-01,yes.start:6", corpus["new0"]) == [
            "earlier, unless before 2010-04-01"]
        # The issue does not say when the application was.
        assert self._lines("on.issued:2012-06-20,yes.start:6", corpus["new0"]) == [
            "earlier, unless before 2010-04-01"]

    def test_a_change_with_no_rule_asks_nothing(self, corpus) -> None:
        """No rule names its day, so the dates of the versions decide."""
        version = corpus["version"](
            corpus["new1"].provision, 2, "2022-07-01", None, "<p>fifth</p>",
            corpus["new1"].transition_rule_ids)
        asked = {step.day for end in _ends(version, Facts(), reading(version))
                 for step, _ in end.way if step.kind == "applied"}
        assert asked == {D("2017-01-01"), D("2014-01-01"), D("2010-04-01")}

    def test_the_kind_must_be_known_when_there_are_two(self, corpus) -> None:
        corpus["r2014"].permits = ["building", "demolition"]
        corpus["r2014"].save()
        assert answer_lines(
            [corpus["new0"]], Permit.read("", "no.applied:2014-01-01"), every) == {}


class TestTheFlowchart:
    """One flowchart: the boxes of the permit, and each other way as an exit."""

    THIS = "This text, from 2014-01-01"
    ON_THE_DAY = "The version in force on the date of the application"
    EARLIER = "OBC 2006, Division B, 3.1.1.1., as it read on 2013-12-31"

    def _walk(self, corpus, facts: str, version: str = "new0") -> PermitWalk:
        return walk_permit(corpus[version], told(facts), reading(corpus[version]))

    def _sides(self, box: Box | None) -> list[tuple[str, str, str]]:
        assert box
        return [
            (side.label, side.state,
             "; ".join(line.text for line in side.end) or ("box" if side.box else str(side.more)))
            for side in box.sides
        ]

    def test_before_an_answer_each_exit_says_where_it_leads(self, corpus) -> None:
        walk = self._walk(corpus, "")
        assert self._sides(walk.root) == [("Yes", "", "3"), ("No", "", self.ON_THE_DAY)]
        assert walk.root and walk.root.down is None and walk.next_box is walk.root

    def test_the_way_of_the_permit(self, corpus) -> None:
        walk = self._walk(corpus, "on.applied:2013-06-01,yes.start:6")
        assert self._sides(walk.root) == [("Yes", KNOWN, "box"), ("No", "", self.ON_THE_DAY)]
        assert [box.chosen for box in walk.boxes] == ["Yes", "No", "Yes"]
        assert self._sides(walk.boxes[-1]) == [
            ("Yes", KNOWN, self.EARLIER), ("No", "", self.THIS)]
        assert not walk.has_open

    def test_both_ways_are_open_when_the_fact_is_not_known(self, corpus) -> None:
        walk = self._walk(
            corpus, "unknown.applied:2014-01-01,no.applied:2010-04-01,yes.start:6")
        assert walk.root and walk.root.state == OPEN
        assert self._sides(walk.root) == [("Yes", OPEN, "box"), ("No", OPEN, self.ON_THE_DAY)]
        # The answer is known, but not if the permit gets to this box.
        start = walk.boxes[-1]
        assert start.state == KNOWN and self._sides(start)[0] == ("Yes", OPEN, self.EARLIER)

    @pytest.mark.parametrize(("facts", "end"), [
        ("on.applied:2020-01-01", "OBC 2012, Division B, 3.1.1.1., as it read on 2020-01-01"),
        ("on.applied:2023-01-01", "This text, from 2022-07-01"),
        # The rule gives the new text of its own date, and not the one of the application.
        ("on.applied:2016-06-01,no.start:6",
         "OBC 2012, Division B, 3.1.1.1., as it read on 2017-01-01"),
        ("no.applied:2017-01-01", ON_THE_DAY),
        ("no.applied:2017-01-01,no.applied:2022-07-01", "This text, from 2022-07-01"),
    ])
    def test_no_rule_leads_to_the_version_in_force(self, corpus, facts, end) -> None:
        """OBC 2012 B 3.2.2.11. v1 started after the date of the newest rule."""
        versions = CodeEditionProvisionVersion.objects.filter(pk=corpus["new1"].pk)
        versions.update(ineffective_date=D("2022-07-01"))
        corpus["later"] = corpus["version"](
            corpus["new1"].provision, 2, "2022-07-01", None, "<p>fifth</p>",
            corpus["new1"].transition_rule_ids)
        walk = self._walk(corpus, facts, "later")
        [outcome] = walk.outcomes
        assert [line.text for line in outcome.end] == [end]
        last = walk.boxes[-1]
        assert last.chosen == "No" and self._sides(last)[1][2] == end
        assert not walk.shows_result

    def test_the_result_says_what_the_open_way_says(self, corpus) -> None:
        """"I don't know": the box and "In every other case" name the same version."""
        walk = self._walk(corpus, "unknown.applied:2017-01-01,no.applied:2014-01-01,yes.start:6",
                          "new1")
        assert walk.root and self._sides(walk.root)[1] == (
            "No", OPEN, "This text, from 2017-01-01")
        rest = walk.outcomes[-1]
        assert rest.otherwise and [line.text for line in rest.end] == [
            "This text, from 2017-01-01"]

    @pytest.mark.parametrize("start", ["yes.start:6", "unknown.start:6"])
    def test_two_rules_for_one_text_name_the_newest(self, corpus, start) -> None:
        """OBC 2006 B 3.3.4.7. v1: an older rule needs a date that nobody gave."""
        newest = corpus["rule"](
            corpus["e2012"], "C|4.1.4.1.", "2017-01-01", "2016-12-31", **BUILDING,
            permit_issued_before=D("2017-01-01"), construction_start_months=6)
        older = corpus["r2017"]
        older.cutoff_date, older.as_read_on = D("2016-01-01"), D("2015-12-31")
        older.application_before = D("2016-01-01")
        older.save()
        CodeEditionProvisionVersion.objects.filter(pk=corpus["new1"].pk).update(
            transition_rule_ids=[newest.rule_id, older.rule_id])
        corpus["new1"].refresh_from_db()
        walk = self._walk(corpus, f"yes.issued:2017-01-01,no.applied:2014-01-01,{start}", "new1")
        [kept] = walk.outcomes[0].check.kept
        assert kept.notice.rule == newest
        assert kept.texts[0].label.endswith("as it read on 2016-12-31")
        if not walk.several:
            assert kept.because.startswith("the permit was issued before 2017-01-01")

    def test_a_question_with_no_effect_is_not_asked(self, corpus) -> None:
        """OBC 2012 B 3.2.2.11. v1: the rule and its failure both give v0."""
        rule = corpus["r2017"]
        rule.cutoff_date, rule.as_read_on = D("2018-01-01"), D("2017-12-31")
        rule.application_before = D("2018-01-01")
        rule.save()
        CodeEditionProvisionVersion.objects.filter(pk=corpus["new1"].pk).update(
            ineffective_date=D("2022-07-01"))
        corpus["later"] = corpus["version"](
            corpus["new1"].provision, 2, "2022-07-01", None, "<p>fifth</p>",
            corpus["new1"].transition_rule_ids)
        walk = self._walk(corpus, "on.applied:2017-06-01", "later")
        assert [box.key for box in walk.boxes if box.key.startswith("start")] == []
        [outcome] = walk.outcomes
        assert texts(outcome.check) == [corpus["new1"]] and walk.shows_result
        # The box names the text by the same rule as the result.
        [text] = outcome.check.kept[0].texts
        assert text.label.endswith("as it read on 2017-12-31")
        assert text.label in [
            line.text for box in walk.boxes for side in box.sides for line in side.end]
        # The line gives its answer too, without the start of construction.
        line = answer_lines([corpus["later"]], told("on.applied:2017-06-01"), every)
        assert _answer(line[corpus["later"].pk]) == "earlier"

    def test_a_fold_opens_down_to_the_texts(self, corpus) -> None:
        walk = self._walk(corpus, "")
        assert walk.root
        fold = walk.root.sides[0]
        box = branch_for(
            corpus["new0"], "building", fold.branch, reading(corpus["new0"]))
        assert box and box.exits == [] and box.text == TestTheWalk.APPLIED_2010
        while box.down and box.down.box:
            box = box.down.box
        assert box.text == TestTheWalk.START
        older = "OBC 2006, Division B, 3.1.1.1., as it read on 2010-03-31"
        assert self._sides(box) == [("Yes", "", older), ("No", "", self.THIS)]

    def test_every_fold_ends_at_a_text(self, corpus) -> None:
        """With the rules of every edition, one fold can hold another."""
        texts, waiting = set(), [""]
        while waiting:
            box = branch_for(corpus["new1"], "building", waiting.pop(), reading(corpus["new1"]))
            while box:
                texts |= {line.text for side in box.sides for line in side.end}
                waiting += [side.branch for side in box.sides if side.more]
                box = box.down.box if box.down else None
        assert {text[-10:] for text in texts} == {
            "2010-03-31", "2013-12-31", "2016-12-31", "2017-01-01"}

    def test_the_rules_are_newest_first(self, corpus) -> None:
        walk = self._walk(corpus, "on.applied:2009-06-01,yes.start:6", "new1")
        assert [notice.rule for notice in walk.rules] == [
            corpus["r2017"], corpus["r2014"], corpus["r2010"]]


class TestCheck:
    def test_a_permit_after_every_change_uses_this_text(self, corpus) -> None:
        check = check_permit(corpus["new1"], applied("2017-01-01"), reading(corpus["new1"]))
        assert check.kept == [] and check.open_step is None

    def test_the_newest_rule_keeps_the_text_before_the_change(self, corpus) -> None:
        check = check_permit(corpus["new1"], applied("2016-06-01"), reading(corpus["new1"]))
        assert texts(check) == [corpus["new0"]]

    def test_the_oldest_rule_that_holds_decides(self, corpus) -> None:
        check = check_permit(corpus["new1"], applied("2013-06-01"), reading(corpus["new1"]))
        assert texts(check) == [corpus["old1"]]

    def test_the_rules_of_the_earlier_edition_run_on_its_text(self, corpus) -> None:
        """Applied for in March 2010, and opened in OBC 2012."""
        check = check_permit(corpus["new1"], applied("2010-03-10", "2010-03-20"), reading(corpus["new1"]))
        assert texts(check) == [corpus["old0"]]
        [kept] = check.kept
        assert [n.rule for n in kept.through] == [corpus["r2014"]]
        assert kept.notice.rule == corpus["r2010"]

    def test_a_locked_edition_gives_no_url(self, corpus) -> None:
        check = check_permit(
            corpus["new1"], applied("2013-06-01"),
            RuleLoader([corpus["new1"]], lambda name: name == "OBC_2012"))
        [text] = check.kept[0].texts
        assert text.locked and text.url == ""
        assert "OBC 2006" in text.label

    def test_a_merged_provision_shows_its_texts_together(self, corpus) -> None:
        other = corpus["provision"](corpus["e2006"], "3.1.1.2.")
        corpus["version"](other, 0, "2006-12-31", "2010-04-01", "<p>a</p>", [])
        corpus["version"](other, 1, "2010-04-01", "2014-01-01", "<p>b</p>", ["C|4.1.3.1."])
        ProvisionMapping.objects.create(
            old_provision=other, new_provision=corpus["new0"].provision, mapping_type="merged")
        facts = applied("2010-03-10", "2010-03-20")
        [kept] = check_permit(corpus["new0"], facts, reading(corpus["new0"])).kept
        assert [t.version.provision.provision_id for t in kept.texts if t.version] == [
            "3.1.1.1.", "3.1.1.2."]

    def test_a_provision_that_was_not_there(self, corpus) -> None:
        version = corpus["version"](
            corpus["provision"](corpus["e2012"], "3.1.1.9."), 0, "2014-01-01", None,
            "<p>new</p>", ["C|4.1.1.1."])
        [text] = check_permit(version, applied("2013-06-01"), reading(version)).kept[0].texts
        assert text.version is None
        assert text.missing == "This provision was not in the earlier text."

    def test_a_rule_for_a_part_leaves_the_rest(self, corpus) -> None:
        rule = corpus["r2017"]
        rule.targets = [{
            "provision_id": "3.1.1.1.", "division": "B", "match": "exact",
            "qualifier": "Sentence 3.1.1.1.(5)"}]
        rule.save()
        check = check_permit(corpus["new1"], applied("2016-06-01"), reading(corpus["new1"]))
        assert check.partial
        assert texts(check) == [corpus["new0"]]
        # An older rule for all of it decides all of it.
        before = applied("2013-06-01")
        assert not check_permit(corpus["new1"], before, reading(corpus["new1"])).partial

    def test_a_newer_rule_for_all_of_it_leaves_no_rest(self, corpus) -> None:
        rule = corpus["r2014"]
        rule.targets = [{
            "provision_id": "3.1.1.1.", "division": "B", "match": "exact",
            "qualifier": "Sentence 3.1.1.1.(5)"}]
        rule.save()

        def _result(day: str) -> str:
            check = check_permit(corpus["new1"], applied(day), reading(corpus["new1"]))
            assert check.kept
            return render_to_string("partials/_permit_outcome.html", {"check": check})

        page = _result("2013-06-01")
        assert "The rule names only" in page and "applies to the rest" not in page
        corpus["r2017"].delete()
        CodeEditionProvisionVersion.objects.filter(pk=corpus["new1"].pk).update(
            transition_rule_ids=["C|4.1.1.1."])
        corpus["new1"].refresh_from_db()
        assert "This text applies to the rest." in _result("2013-06-01")

    def test_another_permit_does_not_use_the_rule(self, corpus) -> None:
        facts = Facts(applied_on=D("2013-06-01"), permit="plumbing")
        assert check_permit(corpus["new1"], facts, reading(corpus["new1"])).kept == []
        assert permits_of(corpus["new1"], reading(corpus["new1"])) == ["building"]

    def test_an_exception_limits_the_rule_on_its_subject(self, corpus) -> None:
        """OBC 2006 C 4.1.5.1.(3), glass in guards: the issue date counts."""
        rule = corpus["r2010"]
        rule.exceptions = [{
            "article_ref": {}, "sentence": "(3)", "subject": "glass in guards",
            "targets": [{"provision_id": "3.1.1.1.", "division": "B", "match": "exact",
                         "qualifier": "Article 3.1.1.1."}],
            "as_read_after": "2010-03-31", "permit_issued_after": "2012-06-30"}]
        rule.save()
        open_issue = Facts(applied_on=D("2010-01-01"), answers={"issued:2010-04-01": False})
        [kept] = check_permit(corpus["old1"], open_issue, reading(corpus["old1"])).kept
        assert kept.limits == [
            "For glass in guards, the earlier text applies only if the permit was issued "
            "before 2012-07-01."]
        late = Facts(applied_on=D("2010-03-01"), answers={"issued:2012-07-01": False})
        [kept] = check_permit(corpus["old1"], late, reading(corpus["old1"])).kept
        assert "this text applies" in kept.limits[0]
        [kept] = check_permit(
            corpus["old1"], applied("2010-02-01", "2010-03-01"), reading(corpus["old1"])).kept
        assert kept.limits == []

class TestTheLine:
    def _line(self, version: CodeEditionProvisionVersion) -> Any:
        annotate_permit_lines([version], every)
        return getattr(version, "permit_line", None)

    def test_a_different_earlier_text_has_a_line(self, corpus) -> None:
        line = self._line(corpus["new0"])
        assert line.asks_permit
        assert [text.version for text in line.texts] == [corpus["old1"]]
        assert [notice.rule for notice in line.rules] == [corpus["r2014"]]
        assert line.version_ref == "OBC_2012/B/3.1.1.1./v0"

    @pytest.mark.parametrize(("changed", "unknown", "note"), [
        ([], [], "The text did not change."),
        (["title"], [], "Only the title is different."),
        (["trivial"], [], f"Only {TRIVIAL}."),
        (["tables"], [], "Only the tables are different."),
        (["tables", "title"], [], "Only the title and the tables are different."),
        ([], ["trivial"], f"The words are the same. There can be {TRIVIAL}."),
        (["trivial"], ["tables"],
         f"The words are the same. The tables can be different. There are {TRIVIAL}."),
        (["title"], ["tables"],
         "The words are the same. The title is different. The tables can be different."),
        (["words", "title"], [], ""),
        ([], ["words"], ""),
        (None, None, ""),
    ])
    def test_the_line_says_what_changed(self, corpus, changed, unknown, note) -> None:
        ProvisionMapping.objects.update(changed=changed, changed_unknown=unknown)
        assert self._line(corpus["new0"]).difference == note

    def test_texts_with_different_notes_share_one_sentence(self, corpus) -> None:
        ProvisionMapping.objects.update(changed=["title"], changed_unknown=[])
        CodeEditionProvisionVersion.objects.filter(pk=corpus["new1"].pk).update(
            changed=[], changed_unknown=[])
        line = self._line(corpus["new1"])
        assert {text.difference for text in line.texts} == {
            "The text did not change.", "Only the title is different."}
        assert line.difference == "The words are the same."

    def test_the_same_words_are_the_same_subject(self, corpus) -> None:
        """No moves are loaded, so only CCM can say that the number kept its subject."""
        [text] = self._line(corpus["old1"]).texts
        assert text.unreliable and not text.difference
        CodeEditionProvisionVersion.objects.filter(pk=corpus["old1"].pk).update(
            changed=["title"], changed_unknown=[])
        [text] = self._line(corpus["old1"]).texts
        assert text.difference == "Only the title is different." and not text.unreliable

    def test_a_move_on_the_first_day_of_an_edition(self, corpus) -> None:
        """OBC 1997 9.23.9.6. to 9.23.9.7.: the moved version had no day in force."""
        CodeEditionProvisionVersion.objects.filter(pk=corpus["new0"].pk).update(
            ineffective_date=D("2014-01-01"))
        moved = corpus["version"](
            corpus["provision"](corpus["e2012"], "3.1.1.2."), 0, "2014-01-01", None,
            "<p>third</p>", ["C|4.1.1.1."])
        ProvisionMapping.objects.create(
            old_provision=corpus["new0"].provision, new_provision=moved.provision,
            mapping_type="renumbered", introduced_by_version=moved)
        assert [text.version for text in self._line(moved).texts] == [corpus["old1"]]

    def test_a_version_that_was_never_in_force_is_no_step(self, corpus) -> None:
        """At the start, in the middle and at the end of an edition."""
        old, new = corpus["old1"].provision, corpus["new1"].provision
        versions = CodeEditionProvisionVersion.objects
        # The text as filed ended on the first day: OBC 2012 has 183 of these.
        versions.filter(pk=corpus["new0"].pk).update(ineffective_date=D("2014-01-01"))
        # An amendment that was cancelled before its date: C 3.1.1.1. v2.
        corpus["version"](new, 2, "2018-01-01", "2018-01-01", "<p>cancelled</p>", [])
        last = corpus["version"](new, 3, "2018-01-01", None, "<p>fifth</p>", ["C|4.1.1.1."])
        # An amendment that was due after the end of the edition: C 1.10.2.3. v1.
        corpus["version"](old, 2, "2016-01-01", "2014-01-01", "<p>never</p>", [])
        versions.filter(pk__in=[corpus["new1"].pk, last.pk]).update(
            changed=["title"], changed_unknown=[])
        ProvisionMapping.objects.update(changed=["trivial"], changed_unknown=[])

        [text] = self._line(last).texts
        assert text.version == corpus["old1"]
        assert text.difference == (
            f"Only the title is different, apart from {TRIVIAL}.")

    def test_a_move_with_the_first_of_two_versions_of_one_day(self, corpus) -> None:
        """Another regulation changed the text again on the day that it arrived."""
        new = corpus["new1"].provision
        other = corpus["version"](
            corpus["provision"](corpus["e2012"], "3.1.1.2."), 0, "2014-01-01", "2018-01-01",
            "<p>moved</p>", [])
        CodeEditionProvisionVersion.objects.filter(pk=corpus["new1"].pk).update(
            ineffective_date=D("2018-01-01"))
        arrived = corpus["version"](new, 2, "2018-01-01", "2018-01-01", "<p>moved</p>", [])
        last = corpus["version"](new, 3, "2018-01-01", None, "<p>again</p>", ["C|4.1.3.1."])
        ProvisionMapping.objects.create(
            old_provision=other.provision, new_provision=new, mapping_type="renumbered",
            introduced_by_version=arrived)
        assert [text.version for text in self._line(last).texts] == [other]

    def test_a_heading_has_no_line(self, corpus) -> None:
        CodeEditionProvisionVersion.objects.filter(
            pk__in=[corpus["old1"].pk, corpus["new0"].pk]).update(html="")
        assert self._line(corpus["new0"]) is None

    def test_a_table_without_words_has_a_line(self, corpus) -> None:
        CodeEditionProvisionVersion.objects.filter(
            pk__in=[corpus["old1"].pk, corpus["new0"].pk]).update(html="")
        ProvisionVersionTable.objects.create(
            version=corpus["new0"], table_id="Table 3.1.1.1.")
        assert self._line(corpus["new0"]) is not None

    def test_no_rule_has_no_line(self, corpus) -> None:
        assert self._line(corpus["old0"]) is None

    def test_a_rule_with_no_permit_asks_nothing(self, corpus) -> None:
        rule = corpus["r2014"]
        rule.permits, rule.application_before = [], None
        rule.construction_start_months, rule.prior_kind = None, "other_law"
        rule.save()
        assert self._line(corpus["new0"]).asks_permit is False

    def test_a_batch_costs_three_queries(self, corpus, django_assert_max_num_queries) -> None:
        versions = list(CodeEditionProvisionVersion.objects.select_related("provision"))
        with django_assert_max_num_queries(3):
            annotate_permit_lines(versions, every)


def test_the_flowchart_of_the_drawings_rule() -> None:
    steps = steps_for(TestSteps.RULE)
    assert [step.key for step in steps] == [
        "issued:2006-12-31", "applied:2007-03-31", "drawings:2006-12-31",
        "under:2006-12-31", "start:6"]
    assert steps[0].yes == "start:6" and steps[0].no == "applied:2007-03-31"
    assert {step.no for step in steps[1:]} == {CHANGE}
    assert steps[-1].yes == KEEP
