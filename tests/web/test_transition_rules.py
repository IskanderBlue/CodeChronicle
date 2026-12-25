"""The transition-rule notice: which rules a reader sees, where and in what words."""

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
    ProvinceCode,
    ProvisionMapping,
    RegClause,
    Regulation,
    TransitionRule,
    User,
)
from corpus.transition_rules import notices_for, place_rules

WHOLE_2012 = "C|4.1.1.1."
NARROW = "C|4.1.3.1."
EPA = "12.1.2.1."


def _provision(edition: CodeEdition, provision_id: str, division: str = "B") -> Any:
    return CodeEditionProvision.objects.create(
        edition=edition, provision_id=provision_id, level="article", division=division,
    )


def _version(
    provision: CodeEditionProvision, number: int, start: date, end: date | None = None,
    rules: list[str] | None = None,
) -> CodeEditionProvisionVersion:
    return CodeEditionProvisionVersion.objects.create(
        provision=provision, version=number, effective_date=start, ineffective_date=end,
        title="Smoke Alarms", html="<p>Smoke alarms are required.</p>",
        keyword_counts={"smoke": 2, "alarms": 2}, transition_rule_ids=rules or [],
    )


def _rule(edition: CodeEdition, rule_id: str, cutoff: date, eve: date, **fields: Any) -> TransitionRule:
    return TransitionRule.objects.create(**{
        "edition": edition, "rule_id": rule_id, "title": "Transition Rule",
        "cutoff_date": cutoff, "as_read_on": eve, "period_kind": "indefinite",
        "scope": "whole_code", "prior_kind": "same_edition",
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
    v1 = _version(new, 1, date(2017, 1, 1), None, [NARROW])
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
    def test_same_edition_links_the_version_of_the_day_before(self, corpus):
        [notice] = notices_for([corpus["v1"]])[corpus["v1"].pk]

        assert [text.url for text in notice.earlier] == ["/provision/OBC_2012/B/9.10.18.7./v0/"]
        assert notice.qualifiers == ["Sentence 9.10.18.7.(5)"]
        assert "may still be governed by the earlier text" in notice.summary
        assert "2016-12-31" in notice.summary

    def test_a_deadline_adds_the_drawings_route(self, corpus):
        TransitionRule.objects.filter(rule_id=NARROW).update(
            application_deadline=date(2017, 4, 1)
        )
        [notice] = notices_for([corpus["v1"]])[corpus["v1"].pk]

        assert "permit application" not in notice.summary
        assert "before 2017-04-01" in notice.conditions[0]

    def test_other_law_names_the_law_and_expires(self, corpus):
        _rule(
            corpus["e2012"], EPA, date(2014, 1, 1), date(2013, 12, 31),
            article=corpus["source"], scope="other_law", prior_kind="other_law",
            prior_law="Environmental Protection Act, s. 77",
            period_kind="fixed", period_end=date(2014, 10, 5),
        )
        version = _version(
            _provision(corpus["e2012"], "8.1.1.1."), 0, date(2014, 1, 1), None, [EPA]
        )

        [notice] = notices_for([version], on_date=date(2014, 10, 5))[version.pk]
        assert "Environmental Protection Act, s. 77" in notice.summary
        assert notice.earlier == []
        assert notices_for([version], on_date=date(2014, 10, 6))[version.pk] == []
        # A permalink has no date, so the expired rule still shows.
        assert len(notices_for([version])[version.pk]) == 1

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

        [notice] = notices_for([version])[version.pk]
        assert notice.source_label.endswith("183/88, cl. 95")
        assert notice.source_url == f"/regulation/{regulation.pk}/#reg-clause-{clause.pk}"

    def test_a_batch_costs_two_queries(self, corpus, django_assert_num_queries):
        versions = list(
            CodeEditionProvisionVersion.objects.select_related("provision")
        )
        assert len(versions) == 5
        with django_assert_num_queries(2):
            notices_for(versions)

    def test_a_version_gives_the_newest_rule_first(self, corpus):
        corpus["v1"].transition_rule_ids = [WHOLE_2012, NARROW]
        notices = notices_for([corpus["v1"]])[corpus["v1"].pk]

        assert [notice.rule.rule_id for notice in notices] == [NARROW, WHOLE_2012]

    def test_a_rule_of_every_provision_is_for_the_page(self, corpus):
        versions = [corpus["v0"], corpus["unmapped"]]
        page, own = place_rules(versions, notices_for(versions))

        assert [notice.rule.rule_id for notice in page] == [WHOLE_2012]
        assert own == {corpus["v0"].pk: [], corpus["unmapped"].pk: []}

    def test_a_rule_of_some_provisions_is_on_them(self, corpus):
        """The scope is the whole code, and ``source`` does not have the rule."""
        versions = [corpus["source"], corpus["unmapped"]]
        page, own = place_rules(versions, notices_for(versions))

        assert page == []
        assert own[corpus["source"].pk] == []
        assert [n.rule.rule_id for n in own[corpus["unmapped"].pk]] == [WHOLE_2012]

    def test_a_heading_without_the_rule_does_not_count(self, corpus):
        corpus["source"].html = ""
        versions = [corpus["source"], corpus["unmapped"]]
        page, _ = place_rules(versions, notices_for(versions))

        assert [notice.rule.rule_id for notice in page] == [WHOLE_2012]

    def test_a_rule_that_names_the_whole_article_has_no_qualifier(self, corpus):
        rule = TransitionRule.objects.get(rule_id=NARROW)
        rule.targets[0]["qualifier"] = "Article 9.10.18.7."
        rule.save()
        page, _ = place_rules([corpus["v1"]], notices_for([corpus["v1"]]))

        assert [notice.qualifiers for notice in page] == [[]]

    def test_a_rule_that_names_a_sentence_stays_on_its_provision(self, corpus):
        page, own = place_rules([corpus["v1"]], notices_for([corpus["v1"]]))

        assert page == []
        assert [n.rule.rule_id for n in own[corpus["v1"].pk]] == [NARROW]


class TestPages:
    def _page(self, client: Client, path: str) -> str:
        response = client.get(path)
        assert response.status_code == 200
        return response.content.decode()

    def test_permalink_links_the_previous_edition(self, client, corpus):
        page = self._page(client, "/provision/OBC_2012/B/9.10.18.7./v0/")

        assert page.count("data-transition-rules") == 1
        # Below the text: the reader came for the text.
        assert page.index("Smoke alarms are required.") < page.index("data-transition-rules")
        assert "O. Reg. 350/06" in page
        assert "Construction must start within 6 months" in page
        assert "The words of C|4.1.1.1." in page
        assert "OBC 2006 9.10.18.6." in page

    def test_permalink_without_a_predecessor_shows_the_rule(self, client, corpus):
        page = self._page(client, "/provision/OBC_2012/B/9.10.18.8./v0/")

        assert "O. Reg. 350/06" in page
        assert "Earlier text:" not in page

    def test_no_rule_no_notice(self, client, corpus):
        page = self._page(client, "/provision/OBC_2012/C/4.1.1.1./v0/")

        assert "data-transition-rules" not in page

    def test_the_exhibit_prints_the_notice_open(self, client, corpus):
        client.force_login(User.objects.create_user(email="r@example.com", pro_courtesy=True))
        page = self._page(client, "/provision/OBC_2012/B/9.10.18.7./v1/print/")

        assert "Sentence 9.10.18.7.(5)" in page
        notice = page.split("data-transition-rules")[1].split(">")[0]
        assert notice.endswith(" open")
        assert page.index("Smoke alarms are required.") < page.index("data-transition-rules")
        # The limit is on the line that a closed notice shows, and only there.
        line = page.split("<summary")[1].split("</summary>")[0]
        assert "It names only Sentence 9.10.18.7.(5)." in line

    def test_the_overlay_shows_the_notice(self, client, corpus):
        client.force_login(User.objects.create_user(email="r@example.com", pro_courtesy=True))
        page = self._page(
            client,
            "/viewer/section-content/?code=OBC&edition_id=2012&division=B"
            "&provision_id=9.10.18.7.&query_date=2016-01-01",
        )
        assert page.count("data-transition-rules") == 1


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

    def test_a_rule_of_every_result_shows_one_time(self, client, corpus, user):
        # The transition article itself has no rule, so it must not match.
        CodeEditionProvisionVersion.objects.filter(pk=corpus["source"].pk).update(
            title="Transition Rule", keyword_counts={}, html="<p>The rule.</p>"
        )
        client.force_login(user)
        page = client.post(
            "/search-results/", {"query": "smoke alarms", "date": "2016-01-01"}
        ).content.decode()

        assert "9.10.18.7." in page and "9.10.18.8." in page
        assert page.count("The words of C|4.1.1.1.") == 1
        assert page.rindex("data-results-accordion") < page.index("data-transition-rules")
        assert page.rindex("are required.") < page.index("data-transition-rules")

    def test_a_rule_of_some_results_shows_on_their_cards(self, client, corpus, user):
        client.force_login(user)
        page = client.post(
            "/search-results/", {"query": "smoke alarms", "date": "2018-01-01"}
        ).content.decode()

        # One card, in the two layouts (the accordion and the columns).
        assert page.count("The words of C|4.1.3.1.") == 2
        # A rule of the whole code, but 9.10.18.7. changed later and lost it.
        assert page.count("The words of C|4.1.1.1.") == 2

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
        assert rule["quote"] == "The words of C|4.1.3.1."
        assert rule["qualifiers"] == ["Sentence 9.10.18.7.(5)"]
