"""Tests for Proof Article #2 (/permit-transition-ontario/) and its cross-links."""

from datetime import date

import pytest

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    ProvisionMapping,
    Regulation,
    TransitionRule,
)


@pytest.fixture
def permit_transition_corpus(db, settings):
    """Minimal OBC 2006 corpus covering the elevator renumbering and glass-in-guards."""
    settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]
    code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
    edition = CodeEdition.objects.create(
        code=code,
        edition_id="2006",
        year=2006,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2014, 1, 1),
    )
    reg_base = Regulation.objects.create(
        edition=edition,
        reg_id="350/06",
        role=Regulation.Role.BASE,
        effective_date=date(2006, 12, 31),
    )
    reg_205 = Regulation.objects.create(
        edition=edition,
        reg_id="205/08",
        role=Regulation.Role.AMENDMENT,
        effective_date=date(2010, 4, 1),
    )
    reg_159 = Regulation.objects.create(
        edition=edition,
        reg_id="159/12",
        role=Regulation.Role.AMENDMENT,
        effective_date=date(2012, 7, 1),
    )

    p_3268 = CodeEditionProvision.objects.create(
        edition=edition, division="B", provision_id="3.2.6.8.", level="article"
    )
    p_3264 = CodeEditionProvision.objects.create(
        edition=edition, division="B", provision_id="3.2.6.4.", level="article"
    )
    p_3347 = CodeEditionProvision.objects.create(
        edition=edition, division="B", provision_id="3.3.4.7.", level="article"
    )
    p_4131 = CodeEditionProvision.objects.create(
        edition=edition, division="C", provision_id="4.1.3.1.", level="article"
    )
    p_4151 = CodeEditionProvision.objects.create(
        edition=edition, division="C", provision_id="4.1.5.1.", level="article"
    )

    CodeEditionProvisionVersion.objects.create(
        provision=p_3268,
        version=0,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2010, 4, 1),
        title="Emergency Operation of Elevators",
        html="<p>(1) Manual emergency recall shall be provided for all elevators.</p>",
    )
    CodeEditionProvisionVersion.objects.create(
        provision=p_3264,
        version=0,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2010, 4, 1),
        title="Sprinklered Buildings",
        html="<p>(1) The requirements of Sentences 3.2.6.2.(2) and (4) are waived.</p>",
    )
    v_3264_1 = CodeEditionProvisionVersion.objects.create(
        provision=p_3264,
        version=1,
        effective_date=date(2010, 4, 1),
        ineffective_date=date(2014, 1, 1),
        title="Emergency Operation of Elevators",
        html="<p>(1) Manual emergency recall shall be provided for all elevators.</p>",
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
        edition=edition,
        rule_id="C|4.1.3.1.",
        article=v_4131_0,
        cutoff_date=date(2010, 4, 1),
        as_read_on=date(2010, 3, 31),
        permits=["building"],
        permit_issued_before=date(2010, 4, 1),
        application_before=date(2010, 4, 1),
        construction_start_months=6,
    )

    CodeEditionProvisionVersion.objects.create(
        provision=p_3347,
        version=0,
        effective_date=date(2006, 12, 31),
        ineffective_date=date(2012, 7, 1),
        title="Stairs, Handrails and Guards for Dwelling Units",
        html="<p>(1) Stairs, handrails and guards within a dwelling unit shall conform to Section 9.8.</p>",
    )
    CodeEditionProvisionVersion.objects.create(
        provision=p_3347,
        version=1,
        effective_date=date(2012, 7, 1),
        ineffective_date=date(2014, 1, 1),
        title="Stairs, Handrails and Guards for Dwelling Units",
        html="<p>(1) Stairs, handrails and interior guards within a dwelling unit shall conform to Section 9.8.</p>",
        transition_rule_ids=["C|4.1.5.1."],
    )
    CodeEditionProvisionVersion.objects.create(
        provision=p_4151,
        version=0,
        effective_date=date(2012, 7, 1),
        ineffective_date=date(2014, 1, 1),
        title="Transition Rule",
        html="<p>(3) Despite Subsections 4.1.1. to 4.1.4., glass in guards applies after June 30, 2012.</p>",
    )
    return {
        "edition": edition,
        "reg_base": reg_base,
        "reg_205": reg_205,
        "reg_159": reg_159,
    }


@pytest.mark.django_db
class TestPermitTransitionArticle:
    def test_renders_on_empty_db_without_crashing(self, client):
        response = client.get("/permit-transition-ontario/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "How a Code transition goes wrong" in body
        assert "not legal advice" in body

    def test_renders_comparisons_rules_and_flowchart(self, client, permit_transition_corpus):
        response = client.get("/permit-transition-ontario/")
        assert response.status_code == 200
        body = response.content.decode()
        # Compare links for wrong subject, renumbered rule, and glass in guards
        assert "/compare/?a=OBC_2006/B/3.2.6.4./v0&amp;b=OBC_2006/B/3.2.6.4./v1" in body
        assert "/compare/?a=OBC_2006/B/3.2.6.8./v0&amp;b=OBC_2006/B/3.2.6.4./v1" in body
        assert "/compare/?a=OBC_2006/B/3.3.4.7./v0&amp;b=OBC_2006/B/3.3.4.7./v1" in body
        # Transition rules rendered live
        assert "4.1.3.1." in body
        assert "4.1.5.1." in body
        # Cross-link back to guard-height article and JSON-LD Article schema
        assert "/guard-height-ontario/" in body
        assert '"@type": "Article"' in body
        # No CSRF cookie on public cacheable page
        assert "csrftoken" not in response.cookies

    def test_guard_height_links_to_permit_transition_article(self, client):
        response = client.get("/guard-height-ontario/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "/permit-transition-ontario/" in body
        # Existing invariant preserved: CTA date stays 2008-06-01
        assert "2008-06-01" in body

    def test_included_in_static_pages_sitemap(self, client):
        response = client.get("/sitemap-pages.xml")
        assert response.status_code == 200
        assert "/permit-transition-ontario/" in response.content.decode()
