"""Tests for GET /api/compare, POST /api/permit-check, and public API/MCP docs."""

import json
from datetime import date

import pytest
from django.test import Client

from core.models import (
    ApiKey,
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    ProvisionFetch,
    ProvisionMapping,
    TransitionRule,
    User,
)


def _auth_headers(user: User) -> dict[str, str]:
    _, token = ApiKey.generate(user, "api-tests")
    return {"authorization": f"Bearer {token}"}


@pytest.fixture
def api_corpus(db, settings):
    """OBC 2006 (free) and OBC 2012 (Pro) provisions with a renumbering and transition rule."""
    settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    ed_2006 = CodeEdition.objects.create(
        code=code,
        edition_id="2006",
        year=2006,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2014, 1, 1),
    )
    ed_2012 = CodeEdition.objects.create(
        code=code,
        edition_id="2012",
        year=2012,
        effective_date=date(2014, 1, 1),
    )

    p_3268 = CodeEditionProvision.objects.create(
        edition=ed_2006, division="B", provision_id="3.2.6.8.", level="article"
    )
    p_3264 = CodeEditionProvision.objects.create(
        edition=ed_2006, division="B", provision_id="3.2.6.4.", level="article"
    )
    p_4131 = CodeEditionProvision.objects.create(
        edition=ed_2006, division="C", provision_id="4.1.3.1.", level="article"
    )
    p_2012 = CodeEditionProvision.objects.create(
        edition=ed_2012, division="B", provision_id="3.2.6.4.", level="article"
    )

    CodeEditionProvisionVersion.objects.create(
        provision=p_3268,
        version=0,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2010, 4, 1),
        title="Emergency Operation of Elevators",
        html="<p>(1) Manual emergency recall shall be provided for all elevators serving storeys above the first storey.</p>",
    )
    CodeEditionProvisionVersion.objects.create(
        provision=p_3264,
        version=0,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2010, 4, 1),
        title="Sprinklered Buildings",
        html="<p>(1) The requirements of Sentences 3.2.6.2.(2) and (4) are waived when a building is sprinklered.</p>",
    )
    v_3264_1 = CodeEditionProvisionVersion.objects.create(
        provision=p_3264,
        version=1,
        effective_date=date(2010, 4, 1),
        ineffective_date=date(2014, 1, 1),
        title="Emergency Operation of Elevators",
        html="<p>(1) Manual emergency recall shall be provided for all elevators serving storeys above the first storey in all buildings.</p>",
        transition_rule_ids=["C|4.1.3.1."],
    )
    ProvisionMapping.objects.create(
        old_provision=p_3268,
        new_provision=p_3264,
        mapping_type=ProvisionMapping.MappingType.RENUMBERED,
        introduced_by_version=v_3264_1,
    )

    v_4131_0 = CodeEditionProvisionVersion.objects.create(
        provision=p_4131,
        version=0,
        effective_date=date(2010, 4, 1),
        ineffective_date=date(2014, 1, 1),
        title="Transition Rule",
        html="<p>(1) This Regulation as it read on March 31, 2010 continues in force.</p>",
    )
    TransitionRule.objects.create(
        edition=ed_2006,
        rule_id="C|4.1.3.1.",
        article=v_4131_0,
        cutoff_date=date(2010, 4, 1),
        as_read_on=date(2010, 3, 31),
        prior_kind="same_edition",
        permits=["building"],
        permit_issued_before=date(2010, 4, 1),
        application_before=date(2010, 4, 1),
        construction_start_months=6,
    )

    CodeEditionProvisionVersion.objects.create(
        provision=p_2012,
        version=0,
        effective_date=date(2014, 1, 1),
        title="Emergency Operation of Elevators",
        html="<p>(1) Manual emergency recall shall be provided for all elevators.</p>",
    )
    return {"ed_2006": ed_2006, "ed_2012": ed_2012}


@pytest.mark.django_db
class TestCompareApi:
    def setup_method(self):
        self.client = Client()
        self.pro_user = User.objects.create_user(email="pro-cmp@example.com", pro_courtesy=True)
        self.free_user = User.objects.create_user(email="free-cmp@example.com", pro_courtesy=False)
        self.pro_headers = _auth_headers(self.pro_user)
        self.free_headers = _auth_headers(self.free_user)

    def test_requires_api_key(self, api_corpus):
        resp = self.client.get(
            "/api/compare",
            {"a": "OBC_2006/B/3.2.6.8./v0", "b": "OBC_2006/B/3.2.6.4./v1"},
        )
        assert resp.status_code == 401
        assert resp.json()["success"] is False

    def test_refuses_free_user_key(self, api_corpus):
        resp = self.client.get(
            "/api/compare",
            {"a": "OBC_2006/B/3.2.6.8./v0", "b": "OBC_2006/B/3.2.6.4./v1"},
            headers=self.free_headers,
        )
        assert resp.status_code == 403
        assert resp.json()["success"] is False

    def test_validates_refs_and_same_version(self, api_corpus):
        bad = self.client.get(
            "/api/compare",
            {"a": "not-a-ref", "b": "OBC_2006/B/3.2.6.4./v1"},
            headers=self.pro_headers,
        )
        assert bad.status_code == 400

        same = self.client.get(
            "/api/compare",
            {"a": "OBC_2006/B/3.2.6.4./v1", "b": "OBC_2006/B/3.2.6.4./v1"},
            headers=self.pro_headers,
        )
        assert same.status_code == 400

        missing = self.client.get(
            "/api/compare",
            {"a": "OBC_2006/B/9.9.9.9./v0", "b": "OBC_2006/B/3.2.6.4./v1"},
            headers=self.pro_headers,
        )
        assert missing.status_code == 404

    def test_happy_path_orders_earlier_first_and_records_fetches(self, api_corpus):
        # Pass later first to verify earlier-to-later normalisation.
        resp = self.client.get(
            "/api/compare",
            {"a": "OBC_2006/B/3.2.6.4./v1", "b": "OBC_2006/B/3.2.6.8./v0"},
            headers=self.pro_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["error"] is None
        assert body["meta"] == {
            "a": "OBC_2006/B/3.2.6.8./v0",
            "b": "OBC_2006/B/3.2.6.4./v1",
        }
        data = body["data"]
        assert data["earlier"]["id"] == "3.2.6.8."
        assert data["later"]["id"] == "3.2.6.4."
        assert data["redline"] is True
        assert data["earlier_diff_html"] is not None
        assert data["later_diff_html"] is not None
        assert data["basis"]["state"] == "mapped"
        assert data["cross_edition"] is False
        assert data["compare_url"] == "/compare/?a=OBC_2006/B/3.2.6.8./v0&b=OBC_2006/B/3.2.6.4./v1"
        assert ProvisionFetch.objects.filter(user=self.pro_user).count() == 2

    def test_pro_user_can_compare_across_editions(self, api_corpus):
        resp = self.client.get(
            "/api/compare",
            {"a": "OBC_2006/B/3.2.6.4./v1", "b": "OBC_2012/B/3.2.6.4./v0"},
            headers=self.pro_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["cross_edition"] is True


@pytest.mark.django_db
class TestPermitCheckApi:
    def setup_method(self):
        self.client = Client()
        self.pro_user = User.objects.create_user(email="pro-pc@example.com", pro_courtesy=True)
        self.free_user = User.objects.create_user(email="free-pc@example.com", pro_courtesy=False)
        self.pro_headers = _auth_headers(self.pro_user)
        self.free_headers = _auth_headers(self.free_user)

    def _post(self, payload: dict, headers: dict[str, str] | None = None):
        return self.client.post(
            "/api/permit-check",
            data=json.dumps(payload),
            content_type="application/json",
            headers=headers or {},
        )

    def test_requires_pro_api_key(self, api_corpus):
        anon = self._post({"version_ref": "OBC_2006/B/3.2.6.4./v1"})
        assert anon.status_code == 401

        free = self._post({"version_ref": "OBC_2006/B/3.2.6.4./v1"}, headers=self.free_headers)
        assert free.status_code == 403

    def test_validates_inputs(self, api_corpus):
        bad_ref = self._post({"version_ref": "bad"}, headers=self.pro_headers)
        assert bad_ref.status_code == 400

        bad_kind = self._post(
            {"version_ref": "OBC_2006/B/3.2.6.4./v1", "permit_kind": "zoning"},
            headers=self.pro_headers,
        )
        assert bad_kind.status_code == 400

        bad_key = self._post(
            {"version_ref": "OBC_2006/B/3.2.6.4./v1", "answers": {"invalid:1": True}},
            headers=self.pro_headers,
        )
        assert bad_key.status_code == 400

        missing = self._post(
            {"version_ref": "OBC_2006/B/9.9.9.9./v0"},
            headers=self.pro_headers,
        )
        assert missing.status_code == 404

    def test_returns_next_question_when_facts_incomplete(self, api_corpus):
        resp = self._post(
            {"version_ref": "OBC_2006/B/3.2.6.4./v1", "permit_kind": "building"},
            headers=self.pro_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        data = body["data"]
        assert data["has_transition_rules"] is True
        assert data["next_question"] is not None
        assert data["rules"][0]["rule_id"] == "C|4.1.3.1."

    def test_resolves_renumbered_earlier_text_for_worked_permit(self, api_corpus):
        resp = self._post(
            {
                "version_ref": "OBC_2006/B/3.2.6.4./v1",
                "permit_kind": "building",
                "applied_on": "2010-03-10",
                "issued_on": "2010-05-15",
                "answers": {"start:6": True},
            },
            headers=self.pro_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        data = body["data"]
        assert data["shows_result"] is True
        assert data["always_kept"] is True
        assert data["next_question"] is None
        kept = data["outcomes"][0]["kept"][0]
        assert kept["rule_id"] == "C|4.1.3.1."
        assert kept["texts"][0]["version_ref"] == "OBC_2006/B/3.2.6.8./v0"
        assert "on.applied:2010-03-10" in body["meta"]["permit_facts"]

    def test_handles_provision_without_transition_rules(self, api_corpus):
        resp = self._post(
            {"version_ref": "OBC_2006/B/3.2.6.8./v0"},
            headers=self.pro_headers,
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["has_transition_rules"] is False
        assert data["outcomes"] == []


@pytest.mark.django_db
class TestPublicApiMcpDocs:
    def test_pricing_page_documents_api_and_mcp(self, client):
        resp = client.get("/pricing/")
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "codechronicle-mcp" in body
        assert "GET /api/compare" in body
        assert "POST /api/permit-check" in body
        assert "CODECHRONICLE_API_KEY" in body

    def test_openapi_declares_bearer_auth_for_compare_and_permit_check(self, client):
        resp = client.get("/api/openapi.json")
        assert resp.status_code == 200
        schema = resp.json()
        assert schema["paths"]["/api/compare"]["get"].get("security")
        assert schema["paths"]["/api/permit-check"]["post"].get("security")
