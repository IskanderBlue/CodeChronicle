"""The transition rules on the pages and in the API: the words, the line and the check."""

import json
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest
from django.test import Client

from core.models import (
    ApiKey,
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EditionTransition,
    EngagementEvent,
    ProvinceCode,
    ProvisionMapping,
    RegClause,
    Regulation,
    TransitionRule,
    User,
)
from corpus.transition_rules import notices_for
from tests.markup import without_mono

WHOLE_2012 = "C|4.1.1.1."
NARROW = "C|4.1.3.1."
EPA = "12.1.2.1."


def _provision(edition: CodeEdition, provision_id: str, division: str = "B") -> Any:
    return CodeEditionProvision.objects.create(
        edition=edition, provision_id=provision_id, level="article", division=division,
    )


def _version(
    provision: CodeEditionProvision, number: int, start: date, end: date | None = None,
    rules: list[str] | None = None, html: str = "<p>Smoke alarms are required.</p>",
) -> CodeEditionProvisionVersion:
    return CodeEditionProvisionVersion.objects.create(
        provision=provision, version=number, effective_date=start, ineffective_date=end,
        title="Smoke Alarms", html=html,
        keyword_counts={"smoke": 2, "alarms": 2}, transition_rule_ids=rules or [],
    )


def _rule(edition: CodeEdition, rule_id: str, cutoff: date, eve: date, **fields: Any) -> TransitionRule:
    return TransitionRule.objects.create(**{
        "edition": edition, "rule_id": rule_id, "title": "Transition Rule",
        "cutoff_date": cutoff, "as_read_on": eve, "permits": ["building"],
        "application_before": cutoff, "scope": "whole_code", "prior_kind": "same_edition",
        "provision_quote": f"The words of {rule_id}", **fields,
    })


@pytest.fixture
def corpus(db: None) -> dict[str, Any]:
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    ProvinceCode.objects.create(province="ON", code=code)
    e2006 = CodeEdition.objects.create(
        code=code, edition_id="2006", year=2006,
        effective_date=date(2006, 12, 31), ineffective_date=date(2014, 1, 1),
    )
    e2012 = CodeEdition.objects.create(
        code=code, edition_id="2012", year=2012, effective_date=date(2014, 1, 1),
    )
    EditionTransition.objects.create(old_edition=e2006, new_edition=e2012)
    source = _version(_provision(e2012, "4.1.1.1.", "C"), 0, date(2014, 1, 1))

    old = _provision(e2006, "9.10.18.6.")
    _version(old, 0, date(2006, 12, 31), date(2014, 1, 1))
    new = _provision(e2012, "9.10.18.7.")
    v0 = _version(new, 0, date(2014, 1, 1), date(2017, 1, 1), [WHOLE_2012])
    v1 = _version(new, 1, date(2017, 1, 1), None, [NARROW],
                  "<p>Smoke alarms are required. They have a light.</p>")
    ProvisionMapping.objects.create(
        old_provision=old, new_provision=new, mapping_type="renumbered",
    )
    # In the edition, and with no row that maps it to the previous one.
    unmapped = _version(
        _provision(e2012, "9.10.18.8."), 0, date(2014, 1, 1), None, [WHOLE_2012]
    )
    _rule(
        e2012, WHOLE_2012, date(2014, 1, 1), date(2013, 12, 31), article=source,
        prior_kind="previous_edition", prior_law="O. Reg. 350/06",
        construction_start_months=6,
    )
    _rule(
        e2012, NARROW, date(2017, 1, 1), date(2016, 12, 31), article=source,
        scope="provisions", targets=[{
            "provision_id": "9.10.18.7.", "division": "B", "match": "exact",
            "qualifier": "Sentence 9.10.18.7.(5)",
        }],
    )
    return {"e2012": e2012, "source": source, "v0": v0, "v1": v1, "unmapped": unmapped}


class TestNotices:
    def _notice(self, version: CodeEditionProvisionVersion) -> Any:
        [notice] = notices_for([version])[version.pk]
        return notice

    def test_the_words_name_the_condition(self, corpus):
        notice = self._notice(corpus["v1"])

        assert notice.summary == (
            "Construction with a building permit applied for before 2017-01-01 may still be "
            "governed by the earlier text, as it read on 2016-12-31."
        )
        assert notice.qualifiers == ["Sentence 9.10.18.7.(5)"]

    def test_the_drawings_route_is_a_condition(self, corpus):
        TransitionRule.objects.filter(rule_id=NARROW).update(
            permit_issued_before=date(2017, 1, 1), application_before=date(2017, 4, 1),
            application_drawings_complete_before=date(2017, 1, 1),
            application_under_earlier_text=True,
        )
        notice = self._notice(corpus["v1"])

        assert "a building permit issued before 2017-01-01" in notice.summary
        assert "applied for under the earlier text before 2017-04-01" in notice.conditions[0]

    def test_a_rule_with_no_permit_names_none(self, corpus):
        """OBC 1997 12.1.2.1.: only the start of construction counts."""
        _rule(
            corpus["e2012"], EPA, date(2014, 1, 1), date(2013, 12, 31),
            article=corpus["source"], scope="other_law", prior_kind="other_law",
            prior_law="Environmental Protection Act, s. 77", permits=[],
            application_before=None, construction_start_by=date(2014, 10, 5),
        )
        version = _version(
            _provision(corpus["e2012"], "8.1.1.1."), 0, date(2014, 1, 1), None, [EPA]
        )
        notice = self._notice(version)

        assert "permit" not in notice.summary
        assert "Environmental Protection Act, s. 77" in notice.summary
        assert notice.conditions == ["Construction must start on or before 2014-10-05."]

    def test_a_rule_without_an_article_links_to_its_clause(self, corpus):
        """Three rules of OBC 1986 are in the amending regulation, not in the code."""
        regulation = Regulation.objects.create(
            edition=corpus["e2012"], reg_id="183/88", role="amendment",
            effective_date=date(2014, 1, 1),
        )
        clause = RegClause.objects.create(regulation=regulation, reg_clause_id="95")
        _rule(
            corpus["e2012"], "183/88 s. 95", date(2014, 1, 1), date(2013, 12, 31),
            reg_clause=clause, scope="amending_regulation",
        )
        version = _version(
            _provision(corpus["e2012"], "3.1.1.1."), 0, date(2014, 1, 1), None,
            ["183/88 s. 95"],
        )
        notice = self._notice(version)

        assert notice.source_label.endswith("183/88, cl. 95")
        assert notice.source_url == f"/regulation/{regulation.pk}/#reg-clause-{clause.pk}"

    def test_a_batch_costs_one_query(self, corpus, django_assert_num_queries):
        versions = list(CodeEditionProvisionVersion.objects.select_related("provision"))
        with django_assert_num_queries(1):
            notices_for(versions)

    def test_a_version_gives_the_newest_rule_first(self, corpus):
        corpus["v1"].transition_rule_ids = [WHOLE_2012, NARROW]
        notices = notices_for([corpus["v1"]])[corpus["v1"].pk]

        assert [notice.rule.rule_id for notice in notices] == [NARROW, WHOLE_2012]

    def test_a_rule_that_names_the_whole_article_has_no_qualifier(self, corpus):
        rule = TransitionRule.objects.get(rule_id=NARROW)
        rule.targets[0]["qualifier"] = "Article 9.10.18.7."
        rule.save()

        assert self._notice(corpus["v1"]).qualifiers == []


class TestPages:
    PANEL = "/permit-check/?v=OBC_2012/B/9.10.18.7./v0"

    @pytest.fixture(autouse=True)
    def every_edition_is_free(self, settings):
        settings.FREE_TIER_CODE_NAMES = ["OBC_2006", "OBC_2012"]

    def _page(self, client: Client, path: str) -> str:
        response = client.get(path)
        assert response.status_code == 200
        return without_mono(response.content.decode())

    @pytest.fixture
    def pro(self, client: Client, db: None) -> Client:
        client.force_login(User.objects.create_user(email="r@example.com", pro_courtesy=True))
        return client

    @pytest.fixture
    def other_words(self, corpus) -> None:
        """9.10.18.7. gets words that OBC 2006 does not have."""
        corpus["v0"].html = "<p>Other words.</p>"
        corpus["v0"].save()

    def test_the_line_is_above_the_text_and_opens_the_check(self, client, corpus):
        page = self._page(client, "/provision/OBC_2012/B/9.10.18.7./v1/")

        assert page.count("data-permit-line") == 1
        assert page.index("data-permit-line") < page.index("Smoke alarms are required.")
        # The sentence links to the earlier text and to the rule.
        assert '<a href="/provision/OBC_2012/B/9.10.18.7./v0/"' in page
        assert "as it read on 2016-12-31" in page and "/provision/OBC_2012/C/4.1.1.1./v0/" in page
        assert "Check your permit</button>" not in page
        assert "/permit-check/?v=OBC_2012/B/9.10.18.7./v1" in page

    def test_the_same_text_has_a_line_that_says_so(self, client, corpus):
        """9.10.18.7. has the same words in OBC 2006 and in OBC 2012."""
        ProvisionMapping.objects.update(changed=[], changed_unknown=["italics"])
        page = self._page(client, "/provision/OBC_2012/B/9.10.18.7./v0/")
        assert "data-permit-line" in page and "The words are the same." in page

    def test_no_rule_no_line(self, client, corpus):
        page = self._page(client, "/provision/OBC_2012/C/4.1.1.1./v0/")
        assert "data-permit-line" not in page

    def test_the_exhibit_names_the_rules(self, pro, corpus):
        page = self._page(pro, "/provision/OBC_2012/B/9.10.18.7./v1/print/")

        assert "data-permit-line" not in page
        assert page.count("data-permit-rules>") == 1
        assert "An earlier text may apply to work with an earlier permit." in page
        assert page.index("Smoke alarms are required.") < page.index("data-permit-rules>")
        assert "earlier work" not in page

    def test_the_exhibit_of_a_rule_that_tests_no_permit(self, pro, corpus):
        TransitionRule.objects.update(
            permits=[], permit_issued_before=None, application_before=None,
            construction_start_months=None)
        page = self._page(pro, "/provision/OBC_2012/B/9.10.18.7./v1/print/")
        assert "An earlier law may apply to earlier work." in page
        assert "with an earlier permit" not in page

    def test_the_overlay_shows_the_line(self, pro, corpus):
        page = self._page(
            pro,
            "/viewer/section-content/?code=OBC&edition_id=2012&division=B"
            "&provision_id=9.10.18.7.&query_date=2018-01-01",
        )
        assert "/permit-check/?v=OBC_2012/B/9.10.18.7./v1" in page

    def test_the_first_box_opens_with_no_cookie(self, client, corpus, other_words):
        page = self._page(client, self.PANEL)

        assert "Was the building permit applied for before 2014-01-01?" in page
        assert page.count("I don&#x27;t know") == 1
        assert "Did construction start" not in page and "data-permit-result" not in page
        # "No" leads to a text, and "Yes" to a fold.
        assert "This text, from 2014-01-01" in page and ">Up to 2 more questions<" in page
        # There is one kind of permit, so the panel does not ask which.
        assert "Which permit do you have?" not in page
        assert "Clear" not in page
        assert not client.cookies

    def test_a_click_tells_the_browser_the_new_fact(self, client, corpus, other_words):
        response = client.get(self.PANEL + "&kind=building&a=&set=yes.applied:2014-01-01")

        assert json.loads(response["HX-Trigger"]) == {"permit-told": {
            "kind": "building", "a": "yes.applied:2014-01-01", "url": ""}}
        page = without_mono(response.content.decode())
        assert "Was the permit applied for before 2006-12-31?" in page
        # The exact day, on the correct side of the limit.
        assert 'value="2013-12-31" max="2013-12-31"' in page
        assert "HX-Trigger" not in client.get(self.PANEL + "&a=yes.applied:2014-01-01")

    def test_the_panel_saves_the_permit(self, client, pro, corpus, other_words):
        facts = self.PANEL + "&kind=building&a=yes.applied:2014-01-01"
        page = self._page(pro, facts)
        assert "Unsaved permit" in page and 'hx-post="/permits/save/"' in page

        row = User.objects.get().saved_permits.create(
            facts="yes.applied:2014-01-01", name="Main Street 12", selected=True)
        page = self._page(pro, self.PANEL)
        assert "Main Street 12" in page and f"saved={row.pk}" in page
        assert "Unsaved permit" not in page and 'hx-post="/permits/save/"' not in page

    def test_the_panel_sends_an_anonymous_reader_to_the_login(self, client, corpus, other_words):
        page = self._page(client, self.PANEL + "&kind=building&a=yes.applied:2014-01-01")
        assert "data-permit-login" in page and "<dialog" not in page
        assert not client.cookies

    def test_the_exact_day_replaces_the_answer(self, client, corpus, other_words):
        response = client.get(
            self.PANEL + "&a=yes.applied:2014-01-01&day_kind=applied&day=2013-06-01")
        told = json.loads(response["HX-Trigger"])["permit-told"]
        assert told["a"] == "on.applied:2013-06-01"

    def test_the_panel_asks_which_permit_when_there_are_two(self, client, corpus):
        TransitionRule.objects.filter(rule_id=WHOLE_2012).update(
            permits=["building", "demolition"])
        page = self._page(client, self.PANEL)
        assert "Which permit do you have?" in page and "set_kind=demolition" in page
        assert "Was the" not in page

        response = client.get(self.PANEL + "&kind=&a=&set_kind=demolition")
        assert json.loads(response["HX-Trigger"])["permit-told"]["kind"] == "demolition"

    def test_a_permit_of_another_kind_shows_its_kind(self, client, corpus):
        """The rule names a building permit only."""
        page = self._page(client, self.PANEL + "&kind=plumbing&a=yes.applied:2014-01-01")
        assert "Which permit do you have?" in page
        assert "An earlier text applies" not in page

    def test_an_early_permit_gets_the_earlier_text(self, pro, corpus, other_words):
        page = self._page(pro, self.PANEL + "&a=on.applied:2013-01-01,yes.start:6")

        assert "An earlier text applies to your permit." in page
        assert "OBC 2006, Division B, 9.10.18.6., as it read on 2013-12-31" in page
        # The text comes through the route with the gate and the reading ledger.
        assert "/provision/OBC_2006/B/9.10.18.6./v0/text/" in page

    def test_i_do_not_know_shows_both_texts(self, client, corpus, other_words):
        page = self._page(client, self.PANEL + "&a=on.applied:2013-01-01,unknown.start:6")

        assert "One of these texts applies to your permit." in page
        assert 'class="walk-box is-open"' in page
        assert 'data-permit-result="earlier"' in page and 'data-permit-result="this"' in page

    def test_construction_that_did_not_start_gets_this_text(self, client, corpus, other_words):
        page = self._page(client, self.PANEL + "&a=on.applied:2013-01-01,no.start:6")
        assert 'data-permit-result="this"' in page

    def test_a_locked_edition_leads_to_the_plans(self, client, corpus, settings, other_words):
        settings.FREE_TIER_CODE_NAMES = ["OBC_2012"]
        page = self._page(client, self.PANEL + "&a=on.applied:2013-01-01,yes.start:6")

        assert "Available on Pro" in page
        assert "/provision/OBC_2006/" not in page

    def test_a_fact_that_is_not_one_of_ours_is_ignored(self, client, corpus, other_words):
        response = client.get(self.PANEL + "&a=yes.start:x,<b>&set=other&day=soon&day_kind=start")
        assert response.status_code == 200 and "HX-Trigger" not in response
        assert "<b>" not in response.content.decode()

    def test_a_change_with_no_rule_gives_no_answer(self, client, corpus):
        """The product does not guess: OBC 2012 B 3.2.2.11., changed on 2022-07-01."""
        _version(corpus["v1"].provision, 2, date(2022, 7, 1), None, [NARROW], "<p>New.</p>")
        page = self._page(
            client, "/permit-check/?v=OBC_2012/B/9.10.18.7./v2&a=on.applied:2022-03-01")

        assert 'data-permit-result="no-rule"' in page
        assert "This text applies to your permit" not in page

    def test_the_lines_get_their_answers_in_one_request(self, client, corpus, other_words):
        refs = ["OBC_2012/B/9.10.18.7./v0", "OBC_2012/B/9.10.18.7./v1", "nothing"]
        body = {"kind": "building", "a": "on.applied:2015-01-01", "v": refs}
        answers = client.post("/permit-check/lines/", body).json()

        assert set(answers) == set(refs[:2])
        assert "This text applies to <button" in answers[refs[0]]
        # A link to the earlier text, the rule, and the reason.
        earlier = answers[refs[1]]
        assert '<a href="/provision/OBC_2012/B/9.10.18.7./v0/"' in earlier
        assert '<a href="/provision/OBC_2012/C/4.1.1.1./v0/"' in earlier
        assert "Why: the" in earlier and "in part to <button" in earlier
        assert not client.cookies
        assert client.post("/permit-check/lines/", {"v": refs}).json() == {}

    def test_the_lines_keep_the_gate(self, client, corpus, settings):
        settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]
        body = {"a": "on.applied:2015-01-01", "v": ["OBC_2012/B/9.10.18.7./v1"]}
        assert client.post("/permit-check/lines/", body).json() == {}

    BRANCH = "/permit-check/branch/?v=OBC_2012/B/9.10.18.7./v0&kind=building"

    def test_a_fold_opens_its_boxes(self, client, corpus, other_words):
        response = client.get(self.BRANCH + "&b=yes.applied:2014-01-01")
        page = without_mono(response.content.decode())
        assert "Did construction start within 6 months after the permit was issued?" in page
        assert "OBC 2006, Division B, 9.10.18.6., as it read on 2013-12-31" in page
        # The reader looks at another way, so nothing changes the permit.
        assert "set=" not in page and "HX-Trigger" not in response and not client.cookies

    def test_a_fold_keeps_the_gate_and_refuses_wrong_values(self, client, corpus, settings):
        assert client.get(self.BRANCH.replace("building", "castle")).status_code == 400
        settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]
        assert client.get(self.BRANCH).status_code == 403

    FLOWCHART = "/permit-flowchart/?v=OBC_2012/B/9.10.18.7./v0&kind=building"

    def _sheet(self, page: str) -> str:
        """What goes on paper: the controls are for the screen."""
        sheet = page.split('<header class="border-b-[3px]')[1].split("</main")[0]
        before, controls = sheet.split('<div id="print-controls"')
        return before + controls.split("</div>", 1)[1]

    def test_the_flowchart_page_shows_the_answers(self, pro, corpus, other_words):
        page = self._page(pro, self.FLOWCHART + "&a=on.applied:2013-01-01,yes.start:6")
        assert page.count("Your answer: <strong>Yes</strong>") == 2
        assert "Applied for on 2013-01-01" in page and 'class="walk-box is-known"' in page
        assert "An earlier text applies to your permit." in page
        assert "The words of C|4.1.1.1." in page and "answers=off" in page
        # The reader can change an answer here, as in the panel.
        assert 'hx-get="/permit-flowchart/?v=OBC_2012/B/9.10.18.7./v0' in page
        assert ">Permit flowchart</h1>" in page
        # The controls are between the flowchart and the rules.
        places = ("Your answer: ", "data-print-button", "The words of C|4.1.1.1.")
        assert [page.index(p) for p in places] == sorted(page.index(p) for p in places)
        # To look at the page is not an export.  The print button records one.
        assert not EngagementEvent.objects.filter(event_type="export").exists()
        pro.post("/export/record/", {"kind": "flowchart_pdf", "v": "OBC_2012/B/9.10.18.7./v0"})
        event = EngagementEvent.objects.get(event_type="export")
        assert event.context["provision_id"] == "9.10.18.7."

    def test_the_flowchart_page_without_the_rules(self, pro, corpus, other_words):
        page = self._page(pro, self.FLOWCHART + "&a=on.applied:2013-01-01&rules=off")
        assert "The words of C|4.1.1.1." not in page and "(off)</span></a>" in page
        assert "Did construction start within 6 months" in page

    def test_the_panel_links_to_the_flowchart_page(self, client, corpus, other_words):
        page = self._page(client, self.PANEL + "&a=yes.applied:2014-01-01")
        assert 'href="/permit-flowchart/?v=OBC_2012/B/9.10.18.7./v0&amp;kind=building' in page
        assert "A free account is required" in page
        # The link is in the foot, before "Clear".
        foot = page.split('class="permit-foot"')[1]
        assert foot.index("Full page") < foot.index("data-permit-clear")
        # The foot is there before the first answer too.
        empty = self._page(client, self.PANEL)
        assert "Full page" in empty and "data-permit-clear" not in empty

    def test_the_flowchart_page_without_the_answers(self, pro, corpus, other_words):
        page = self._page(
            pro, self.FLOWCHART + "&a=on.applied:2013-01-01,yes.start:6&answers=off")
        body = self._sheet(page)
        assert "(off)</span></a>" in page and "&amp;set=" not in page
        # The same boxes, and nothing about the permit.
        assert "Did construction start within 6 months" in body
        assert "Your answer" not in body and "2013-01-01" not in body
        assert "is-known" not in body and "applies to your permit" not in body
        # The way that the result named still names its text.
        assert "OBC 2006, Division B, 9.10.18.6., as it read on 2013-12-31" in body

    def test_the_flowchart_page_shows_the_open_folds(self, pro, corpus, other_words):
        facts = self.FLOWCHART + "&a=no.applied:2014-01-01"
        question = "Did construction start within 6 months"
        page = self._page(pro, facts)
        assert 'aria-expanded="false" data-permit-fold="yes"' in page and question not in page
        page = self._page(pro, facts + "&fold=yes.applied:2014-01-01&fold=x|soon")
        assert 'aria-expanded="true" data-permit-fold="yes"' in page
        # The toggles keep the fold.
        assert "fold=yes.applied%3A2014-01-01" in page

    def test_an_answer_on_the_flowchart_page(self, pro, corpus, other_words):
        response = pro.get(
            self.FLOWCHART + "&a=on.applied:2013-01-01&rules=off&set=no.start:6",
            headers={"HX-Request": "true"})
        # Only the inside of the page, and the address follows the answer.
        page = without_mono(response.content.decode())
        assert "<html" not in page and "This text applies to your permit." in page
        address = response["HX-Replace-Url"]
        assert "no.start:6" in address and "rules=off" in address and "set=" not in address
        assert json.loads(response["HX-Trigger"])["permit-told"]["a"].startswith("no.start:6")

    def test_the_flowchart_page_never_uses_the_row_of_somebody_else(self, pro, corpus, other_words):
        other = User.objects.create_user(email="other@example.com")
        row = other.saved_permits.create(facts="no.start:6", name="Private")
        page = self._page(pro, self.FLOWCHART + f"&a=yes.applied:2014-01-01&saved={row.pk}")
        assert "Private" not in page and "saved=" not in page

    def test_the_flowchart_page_needs_an_account_and_keeps_the_facts(self, client, corpus, settings):
        response = client.get(self.FLOWCHART + "&a=yes.applied:2014-01-01")
        assert response.status_code == 302 and "yes.applied" in response["Location"]
        settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]
        assert client.get(self.FLOWCHART).status_code == 403

    def test_a_wrong_reference_is_refused(self, client, corpus):
        assert client.get("/permit-check/?v=nothing").status_code == 400

    def test_a_locked_provision_is_refused(self, client, corpus, settings):
        settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]
        response = client.get(self.PANEL)
        assert response.status_code == 403
        assert "The words of" not in response.content.decode()


class TestSearch:
    @pytest.fixture
    def user(self, db: None) -> User:
        return User.objects.create_user(email="pro@example.com", pro_courtesy=True)

    @pytest.fixture(autouse=True)
    def parser(self):
        with patch("search.service.parse_user_query") as parse:
            parse.side_effect = lambda query: {
                "date": "2016-01-01", "province": "ON",
                "keywords": ["smoke", "alarms"], "section_references": [],
            }
            yield

    def test_the_line_shows_on_the_card(self, client, corpus, user):
        client.force_login(user)
        page = client.post(
            "/search-results/", {"query": "smoke alarms", "date": "2018-01-01"}
        ).content.decode()

        # One card, in the two layouts (the accordion and the columns).
        assert page.count("/permit-check/?v=OBC_2012/B/9.10.18.7./v1") == 2
        # The words of a rule wait for the click.
        assert "The words of" not in page

    def test_the_api_names_the_rules_of_a_search(self, client, corpus, user):
        _, token = ApiKey.generate(user, "tests")
        headers = {"authorization": f"Bearer {token}"}
        body = client.post(
            "/api/search", data=json.dumps({"query": "smoke alarms", "date": "2018-01-01"}),
            content_type="application/json", headers=headers,
        ).json()

        assert [r["rule_id"] for r in body["transition_rules"]] == [NARROW, WHOLE_2012]
        ids = {r["id"]: r["transition_rule_ids"] for r in body["results"]}
        assert ids["9.10.18.7."] == [NARROW]
        assert ids["9.10.18.8."] == [WHOLE_2012]
        # A search serves no text, and the quotation is text.
        assert "The words of" not in json.dumps(body)

    def test_the_api_gives_the_words_with_the_provision(self, client, corpus, user):
        _, token = ApiKey.generate(user, "tests")
        [row] = client.get(
            "/api/provision?edition=OBC_2012&division=B&id=9.10.18.7.&on=2018-01-01",
            headers={"authorization": f"Bearer {token}"},
        ).json()["results"]

        [rule] = row["transition_rules"]
        assert rule["permits"] == ["building"]
        assert rule["application_before"] == "2017-01-01"
        assert rule["permit_issued_before"] is None
        assert rule["quote"] == "The words of C|4.1.3.1."
        assert rule["qualifiers"] == ["Sentence 9.10.18.7.(5)"]
