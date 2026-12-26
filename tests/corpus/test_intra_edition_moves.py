"""Tests for intra-edition moves (lineage, permit check, compare, search pairing, loader).

Covers every real-regulation scenario from ``tasks/a-moves-inside-an-edition.md``:
- Reused number (OBC 2006 B 3.2.6.4. / 3.2.6.8., O. Reg. 205/08)
- Split where one part keeps the number (OBC 2006 B 3.2.2.43. / 3.2.2.44.)
- Merge (OBC 2006 B 3.2.6.2., 3.2.6.4., 3.2.6.6. -> 3.2.6.2.)
- Rule that ended inside an edition (OBC 2006 B 3.2.6.3. / 3.2.6.7.)
- Chain over two editions (OBC 1997 2.4.5.2. -> 2.4.5.5. -> OBC 2006 C 1.3.5.5.)
- No move (amended in place, covered vs uncovered edition)
- Loader strictness and loading a second move between the same two numbers
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    EditionTransition,
    ProvisionDisposition,
    ProvisionMapping,
    RegClause,
    Regulation,
    TransitionRule,
)
from corpus.lineage.compare import PreparedPair, pairing_basis, prepared_pair, version_timeline
from corpus.lineage.provision_lineage import (
    DISCONTINUED,
    LINKED,
    NEVER_IN_FORCE,
    resolve_lineage,
)
from corpus.permit_check import RuleLoader
from search.engine.orchestration import (
    _merge_provision_mapping_transitions,
    _truncate_clause_text,
)


def _make_prov_versions(
    edition: CodeEdition,
    provision_id: str,
    division: str,
    specs: list[tuple[int, date, date | None, str, str]],
) -> tuple[CodeEditionProvision, list[CodeEditionProvisionVersion]]:
    prov = CodeEditionProvision.objects.create(
        edition=edition,
        provision_id=provision_id,
        division=division,
        level="article",
    )
    versions = []
    for num, eff, ineff, title, html in specs:
        versions.append(
            CodeEditionProvisionVersion.objects.create(
                provision=prov,
                version=num,
                effective_date=eff,
                ineffective_date=ineff,
                title=title,
                html=html,
            )
        )
    return prov, versions


@pytest.fixture
def obc_moves_fixture(db) -> dict[str, Any]:
    """Fixture modelling O. Reg. 205/08 (2010-04-01) in OBC 2006 + 1997->2006 chain."""
    code = Code.objects.create(
        code="OBC",
        display_name="Ontario Building Code",
        first_edition_date=date(1975, 12, 31),
    )
    e1997 = CodeEdition.objects.create(
        code=code, edition_id="1997", year=1997,
        effective_date=date(1998, 4, 6), ineffective_date=date(2006, 12, 31),
    )
    e2006 = CodeEdition.objects.create(
        code=code, edition_id="2006", year=2006,
        effective_date=date(2006, 12, 31), ineffective_date=date(2014, 1, 1),
    )
    e2012 = CodeEdition.objects.create(
        code=code, edition_id="2012", year=2012,
        effective_date=date(2014, 1, 1),
    )
    EditionTransition.objects.create(old_edition=e1997, new_edition=e2006)
    EditionTransition.objects.create(old_edition=e2006, new_edition=e2012)
    EditionTransition.objects.create(old_edition=e2006, new_edition=e2006)
    EditionTransition.objects.create(old_edition=e1997, new_edition=e1997)

    reg_205 = Regulation.objects.create(
        edition=e2006,
        reg_id="205/08",
        role=Regulation.Role.AMENDMENT,
        filed_date=date(2008, 6, 18),
        effective_date=date(2010, 4, 1),
    )
    clause_sub = RegClause.objects.create(
        regulation=reg_205,
        reg_clause_id="42",
        action=RegClause.Action.REVOKE_AND_SUBSTITUTE,
        reg_clause_text=(
            "Articles 3.2.6.2. to 3.2.6.8. of Division B of the Regulation are "
            "revoked and the following substituted: " + ("long text " * 40)
        ),
        effective_date=date(2010, 4, 1),
    )

    d0 = date(2006, 12, 31)
    d_move = date(2010, 4, 1)
    d_end = date(2014, 1, 1)

    # 1. Reused number: 3.2.6.4. and 3.2.6.8.
    p_3264, [v_3264_0, v_3264_1] = _make_prov_versions(e2006, "3.2.6.4.", "B", [
        (0, d0, d_move, "Sprinklered Buildings", "<p>Sprinklered buildings.</p>"),
        (1, d_move, d_end, "Emergency Operation of Elevators", "<p>Elevators.</p>"),
    ])
    p_3268, [v_3268_0, v_3268_1] = _make_prov_versions(e2006, "3.2.6.8.", "B", [
        (0, d0, d_move, "Emergency Operation of Elevators", "<p>Old elevators.</p>"),
        (1, d_move, d_end, "Voice communication system", "<p>Voice comm.</p>"),
    ])
    CodeEditionProvisionVersionRegClause.objects.create(
        version=v_3264_1, reg_clause=clause_sub, apply_order=1,
    )

    # 2. Merge into 3.2.6.2. (from 3.2.6.2., 3.2.6.4., 3.2.6.6.)
    p_3262, [v_3262_0, v_3262_1] = _make_prov_versions(e2006, "3.2.6.2.", "B", [
        (0, d0, d_move, "Limits to Smoke Movement", "<p>Smoke movement old.</p>"),
        (1, d_move, d_end, "Limits to Smoke Movement", "<p>Smoke movement merged.</p>"),
    ])
    p_3266, [v_3266_0] = _make_prov_versions(e2006, "3.2.6.6.", "B", [
        (0, d0, d_move, "Venting to Aid Firefighting", "<p>Venting.</p>"),
    ])

    # Cross-edition successor for 3.2.6.4. (Elevators -> 2012)
    p12_3264, [v12_3264_0] = _make_prov_versions(e2012, "3.2.6.4.", "B", [
        (0, d_end, None, "Emergency Operation of Elevators", "<p>2012 elevators.</p>"),
    ])

    # Mappings for O. Reg. 205/08
    ProvisionMapping.objects.create(
        old_provision=p_3268, new_provision=p_3264,
        mapping_type=ProvisionMapping.MappingType.RENUMBERED,
        introduced_by_version=v_3264_1,
    )
    ProvisionMapping.objects.create(
        old_provision=p_3264, new_provision=p_3264,
        mapping_type=ProvisionMapping.MappingType.REPLACED,
        introduced_by_version=v_3264_1,
    )
    for old_p, what in (
        (p_3262, "Base smoke control requirements"),
        (p_3264, "Sprinklered building provisions"),
        (p_3266, "Firefighting venting requirements"),
    ):
        ProvisionMapping.objects.create(
            old_provision=old_p, new_provision=p_3262,
            mapping_type=ProvisionMapping.MappingType.MERGED,
            introduced_by_version=v_3262_1,
            what_moved=what,
        )
    ProvisionMapping.objects.create(
        old_provision=p_3264, new_provision=p12_3264,
        mapping_type=ProvisionMapping.MappingType.RENUMBERED,
    )

    # 3. Split: 3.2.2.43. -> 3.2.2.43. + 3.2.2.44.
    p_43, [v_43_0, v_43_1] = _make_prov_versions(e2006, "3.2.2.43.", "B", [
        (0, d0, d_move, "Group C, up to 6 Storeys", "<p>Old 43.</p>"),
        (1, d_move, d_end, "Group C, up to 6 Storeys", "<p>New 43.</p>"),
    ])
    p_44, [v_44_1] = _make_prov_versions(e2006, "3.2.2.44.", "B", [
        (1, d_move, d_end, "Group C, up to 4 Storeys", "<p>New 44.</p>"),
    ])
    ProvisionMapping.objects.create(
        old_provision=p_43, new_provision=p_43,
        mapping_type=ProvisionMapping.MappingType.SPLIT,
        introduced_by_version=v_43_1,
        what_moved="6-storey sprinklered requirements",
    )
    ProvisionMapping.objects.create(
        old_provision=p_43, new_provision=p_44,
        mapping_type=ProvisionMapping.MappingType.SPLIT,
        introduced_by_version=v_44_1,
        what_moved="4-storey unsprinklered requirements",
    )

    # 4. Rule that ended + reused number: 3.2.6.3. (areas of refuge) & 3.2.6.7. -> 3.2.6.3.
    p_3263, [v_3263_0, v_3263_1] = _make_prov_versions(e2006, "3.2.6.3.", "B", [
        (0, d0, d_move, "Areas of Refuge", "<p>Areas of refuge.</p>"),
        (1, d_move, d_end, "Connected Buildings", "<p>Connected buildings.</p>"),
    ])
    p_3267, [v_3267_0] = _make_prov_versions(e2006, "3.2.6.7.", "B", [
        (0, d0, d_move, "Connected Buildings", "<p>Old connected buildings.</p>"),
    ])
    CodeEditionProvisionVersionRegClause.objects.create(
        version=v_3263_1, reg_clause=clause_sub, apply_order=1,
    )
    ProvisionDisposition.objects.create(
        provision=p_3263,
        new_edition=e2006,
        introduced_by_version=v_3263_1,
        status=ProvisionDisposition.Status.DISCONTINUED,
    )
    ProvisionMapping.objects.create(
        old_provision=p_3263, new_provision=p_3263,
        mapping_type=ProvisionMapping.MappingType.REPLACED,
        introduced_by_version=v_3263_1,
    )
    ProvisionMapping.objects.create(
        old_provision=p_3267, new_provision=p_3263,
        mapping_type=ProvisionMapping.MappingType.RENUMBERED,
        introduced_by_version=v_3263_1,
    )

    # Purely replaced number (no earlier subject moved in)
    p_pure_rep, [v_pure_rep_0, v_pure_rep_1] = _make_prov_versions(e2006, "3.2.9.9.", "B", [
        (0, d0, d_move, "Old Topic", "<p>Old topic.</p>"),
        (1, d_move, d_end, "Brand New Topic", "<p>Brand new topic.</p>"),
    ])
    ProvisionMapping.objects.create(
        old_provision=p_pure_rep, new_provision=p_pure_rep,
        mapping_type=ProvisionMapping.MappingType.REPLACED,
        introduced_by_version=v_pure_rep_1,
    )

    # 5. Chain over two editions: 1997 2.4.5.2. -> 2.4.5.5. (2005-07-01) -> 2006 C 1.3.5.5.
    d97 = date(1998, 4, 6)
    d97_move = date(2005, 7, 1)
    p97_2452, [v97_2452_0] = _make_prov_versions(e1997, "2.4.5.2.", "", [
        (0, d97, d97_move, "Transition Old", "<p>1997 2.4.5.2.</p>"),
    ])
    p97_2455, [v97_2455_1] = _make_prov_versions(e1997, "2.4.5.5.", "", [
        (1, d97_move, d0, "Transition Moved", "<p>1997 2.4.5.5.</p>"),
    ])
    p06_1355, [v06_1355_0] = _make_prov_versions(e2006, "1.3.5.5.", "C", [
        (0, d0, d_end, "Transition 2006", "<p>2006 C 1.3.5.5.</p>"),
    ])
    ProvisionMapping.objects.create(
        old_provision=p97_2452, new_provision=p97_2455,
        mapping_type=ProvisionMapping.MappingType.RENUMBERED,
        introduced_by_version=v97_2455_1,
    )
    ProvisionMapping.objects.create(
        old_provision=p97_2455, new_provision=p06_1355,
        mapping_type=ProvisionMapping.MappingType.RENUMBERED,
    )

    # 6. No move: amended in place
    p_plain, [v_plain_0, v_plain_1] = _make_prov_versions(e2006, "3.1.1.1.", "B", [
        (0, d0, d_move, "Plain", "<p>Plain v0.</p>"),
        (1, d_move, d_end, "Plain", "<p>Plain v1.</p>"),
    ])

    # Transition rules for permit check
    rule_2010 = TransitionRule.objects.create(
        edition=e2006,
        rule_id="obc2006_2010",
        reg_clause=clause_sub,
        cutoff_date=d_move,
        as_read_on=date(2010, 3, 31),
        prior_kind=TransitionRule.PriorKind.SAME_EDITION,
        permits=["building"],
        permit_issued_before=d_move,
    )
    rule_1997_pre_move = TransitionRule.objects.create(
        edition=e2006,
        rule_id="obc2006_from_1997",
        article=v06_1355_0,
        cutoff_date=d0,
        as_read_on=date(2005, 6, 30),
        prior_kind=TransitionRule.PriorKind.PREVIOUS_EDITION,
        permits=["building"],
        permit_issued_before=d0,
    )
    for v in (v_3264_1, v_44_1, v_3262_1, v_3263_1, v_pure_rep_1, v_plain_1):
        v.transition_rule_ids = [rule_2010.rule_id]
        v.save(update_fields=["transition_rule_ids"])
    v06_1355_0.transition_rule_ids = [rule_1997_pre_move.rule_id]
    v06_1355_0.save(update_fields=["transition_rule_ids"])

    return {
        "code": code,
        "e1997": e1997,
        "e2006": e2006,
        "e2012": e2012,
        "reg_205": reg_205,
        "clause_sub": clause_sub,
        "v_3264_0": v_3264_0,
        "v_3264_1": v_3264_1,
        "v_3268_0": v_3268_0,
        "v_3268_1": v_3268_1,
        "v_3262_0": v_3262_0,
        "v_3262_1": v_3262_1,
        "v_3266_0": v_3266_0,
        "v12_3264_0": v12_3264_0,
        "v_43_0": v_43_0,
        "v_43_1": v_43_1,
        "v_44_1": v_44_1,
        "v_3263_0": v_3263_0,
        "v_3263_1": v_3263_1,
        "v_3267_0": v_3267_0,
        "v_pure_rep_0": v_pure_rep_0,
        "v_pure_rep_1": v_pure_rep_1,
        "v97_2452_0": v97_2452_0,
        "v97_2455_1": v97_2455_1,
        "v06_1355_0": v06_1355_0,
        "v_plain_0": v_plain_0,
        "v_plain_1": v_plain_1,
        "rule_2010": rule_2010,
        "rule_1997_pre_move": rule_1997_pre_move,
    }


@pytest.mark.django_db
class TestPermitCheckIntraEditionMoves:
    def test_reused_number_follows_move_not_same_number(self, obc_moves_fixture):
        fx = obc_moves_fixture
        loader = RuleLoader([fx["v_3264_1"]], may_read=lambda _: True)
        earlier = loader.earlier(fx["rule_2010"], fx["v_3264_1"])
        assert [v.pk for v in earlier] == [fx["v_3268_0"].pk]

    def test_split_follows_source_provision(self, obc_moves_fixture):
        fx = obc_moves_fixture
        loader = RuleLoader([fx["v_44_1"]], may_read=lambda _: True)
        earlier = loader.earlier(fx["rule_2010"], fx["v_44_1"])
        assert [v.pk for v in earlier] == [fx["v_43_0"].pk]

    def test_merge_returns_all_three_sources(self, obc_moves_fixture):
        fx = obc_moves_fixture
        loader = RuleLoader([fx["v_3262_1"]], may_read=lambda _: True)
        earlier = loader.earlier(fx["rule_2010"], fx["v_3262_1"])
        assert {v.pk for v in earlier} == {
            fx["v_3262_0"].pk,
            fx["v_3264_0"].pk,
            fx["v_3266_0"].pk,
        }

    def test_reused_number_where_old_subject_ended(self, obc_moves_fixture):
        fx = obc_moves_fixture
        loader = RuleLoader([fx["v_3263_1"]], may_read=lambda _: True)
        earlier = loader.earlier(fx["rule_2010"], fx["v_3263_1"])
        assert [v.pk for v in earlier] == [fx["v_3267_0"].pk]

    def test_pure_replaced_has_no_earlier_text(self, obc_moves_fixture):
        fx = obc_moves_fixture
        loader = RuleLoader([fx["v_pure_rep_1"]], may_read=lambda _: True)
        assert loader.earlier(fx["rule_2010"], fx["v_pure_rep_1"]) == []

    def test_chain_over_two_editions(self, obc_moves_fixture):
        fx = obc_moves_fixture
        loader = RuleLoader([fx["v06_1355_0"]], may_read=lambda _: True, every_edition=False)
        earlier = loader.earlier(fx["rule_1997_pre_move"], fx["v06_1355_0"])
        assert [v.pk for v in earlier] == [fx["v97_2452_0"].pk]

    def test_no_move_same_number_covered_vs_uncovered(self, obc_moves_fixture):
        fx = obc_moves_fixture
        # Covered edition -> reliable
        loader = RuleLoader([fx["v_plain_1"]], may_read=lambda _: True)
        hits = loader.earlier_hits(fx["rule_2010"], fx["v_plain_1"])
        assert len(hits) == 1
        assert hits[0].version.pk == fx["v_plain_0"].pk
        assert hits[0].unreliable is False

        # Remove intra-edition coverage -> still links same number, marked unreliable
        EditionTransition.objects.filter(
            old_edition=fx["e2006"], new_edition=fx["e2006"]
        ).delete()
        loader2 = RuleLoader([fx["v_plain_1"]], may_read=lambda _: True)
        hits2 = loader2.earlier_hits(fx["rule_2010"], fx["v_plain_1"])
        assert len(hits2) == 1
        assert hits2[0].version.pk == fx["v_plain_0"].pk
        assert hits2[0].unreliable is True


@pytest.mark.django_db
class TestLineageIntraEditionMoves:
    def test_old_and_new_reused_number_have_different_history_links(self, obc_moves_fixture):
        fx = obc_moves_fixture
        old_v, new_v = fx["v_3264_0"], fx["v_3264_1"]
        result = resolve_lineage([old_v, new_v])

        # Old 3.2.6.4. (Sprinklered Buildings):
        # - backward: new in 2006 (covered 1997->2006 with no mapping)
        # - forward: merged into 3.2.6.2. v1 + replaced link to 3.2.6.4. v1
        old_lin = result[old_v.pk]
        assert old_lin.predecessors.state == DISCONTINUED
        assert old_lin.successors.state == LINKED
        non_rep_succ = [li for li in old_lin.successors.links if not li.is_replaced]
        rep_succ = [li for li in old_lin.successors.links if li.is_replaced]
        assert len(non_rep_succ) == 1
        assert non_rep_succ[0].provision.provision_id == "3.2.6.2."
        assert non_rep_succ[0].version == 1
        assert non_rep_succ[0].verb == "merged into"
        assert non_rep_succ[0].what_moved == "Sprinklered building provisions"
        assert len(rep_succ) == 1
        assert rep_succ[0].provision.provision_id == "3.2.6.4."
        assert rep_succ[0].verb == "number reused by"

        # New 3.2.6.4. (Elevators):
        # - backward: renumbered from 3.2.6.8. v0 (NOT v1!) + replaced link to 3.2.6.4. v0
        # - forward: continues as OBC 2012 3.2.6.4. v0
        new_lin = result[new_v.pk]
        assert new_lin.predecessors.state == LINKED
        non_rep_pred = [li for li in new_lin.predecessors.links if not li.is_replaced]
        rep_pred = [li for li in new_lin.predecessors.links if li.is_replaced]
        assert len(non_rep_pred) == 1
        assert non_rep_pred[0].provision.provision_id == "3.2.6.8."
        assert non_rep_pred[0].version == 0
        assert non_rep_pred[0].verb == "renumbered from"
        assert len(rep_pred) == 1
        assert rep_pred[0].provision.provision_id == "3.2.6.4."
        assert rep_pred[0].version == 0
        assert rep_pred[0].verb == "reuses number of"

        assert new_lin.successors.state == LINKED
        assert len(new_lin.successors.links) == 1
        assert new_lin.successors.links[0].edition.edition_id == "2012"

    def test_intra_edition_discontinuation_with_amendment_link(self, obc_moves_fixture):
        fx = obc_moves_fixture
        lin = resolve_lineage([fx["v_3263_0"]])[fx["v_3263_0"].pk]
        assert lin.successors.state == DISCONTINUED
        assert lin.successors.same_edition_discontinued is True
        assert "205/08" in lin.successors.discontinued_by_label
        assert lin.successors.discontinued_by_url != ""
        # Replaced link still available so user can click onto new 3.2.6.3.
        assert len(lin.successors.links) == 1
        assert lin.successors.links[0].is_replaced is True
        assert lin.successors.links[0].version == 1

    def test_compare_rejects_reused_number_as_same_provision(self, obc_moves_fixture):
        fx = obc_moves_fixture
        basis = pairing_basis(fx["v_3264_0"], fx["v_3264_1"])
        assert basis.state == "unmapped"

        # Valid intra-edition move is recognised as mapped
        valid_basis = pairing_basis(fx["v_3268_0"], fx["v_3264_1"])
        assert valid_basis.state == "mapped"

        # Timeline for new 3.2.6.4. excludes old 3.2.6.4. (different subject)
        tl = version_timeline(fx["v_3264_1"], fx["v12_3264_0"], may_read=lambda _: True)
        pks = {tick.version.pk for row in tl.rows for tick in row.ticks}
        assert fx["v_3264_1"].pk in pks
        assert fx["v_3264_0"].pk not in pks

    @staticmethod
    def _offered(version: CodeEditionProvisionVersion) -> PreparedPair | None:
        lineage = resolve_lineage([version])[version.pk]
        return prepared_pair(
            version=version,
            chain=list(CodeEditionProvisionVersion.objects.filter(provision=version.provision)),
            predecessors=lineage.predecessors, successors=lineage.successors,
        )

    def test_an_amendment_after_a_move_compares_in_place(self, obc_moves_fixture):
        """Version 2 keeps the link to the move of version 1, but it did not arrive."""
        v1 = obc_moves_fixture["v_3264_1"]
        v2 = CodeEditionProvisionVersion.objects.create(
            provision=v1.provision, version=2, effective_date=date(2012, 1, 1),
            ineffective_date=date(2014, 1, 1), html="<p>Elevators, amended.</p>")
        pair = self._offered(v2)
        assert pair and pair.a.path == "OBC_2006/B/3.2.6.4./v1"
        moved = self._offered(v1)
        assert moved and moved.a.path == "OBC_2006/B/3.2.6.8./v0"

    def test_the_offer_does_not_cross_to_another_subject(self, obc_moves_fixture):
        fx = obc_moves_fixture
        # The subject was merged into 3.2.6.2., and the number got another one.
        pair = self._offered(fx["v_3264_0"])
        assert pair and pair.b.path == "OBC_2006/B/3.2.6.2./v1"
        # The rule ended, and only the number goes on.
        assert self._offered(fx["v_3263_0"]) is None
        # One part of a split stays at its number.
        stays = self._offered(fx["v_43_0"])
        assert stays and stays.b.path == "OBC_2006/B/3.2.2.43./v1"

    def test_a_mapping_pairs_only_the_subject_that_it_leads_to(self, obc_moves_fixture):
        """OBC 2012 3.2.6.4. comes from the elevators, not from the text before them."""
        fx = obc_moves_fixture
        assert pairing_basis(fx["v_3264_1"], fx["v12_3264_0"]).state == "mapped"
        assert pairing_basis(fx["v_3264_0"], fx["v12_3264_0"]).state == "unmapped"
        # From 3.2.6.8. the elevators went to 3.2.6.4. v1, not to its v0.
        assert pairing_basis(fx["v_3268_0"], fx["v_3264_0"]).state == "unmapped"

    def test_a_revoked_version_shows_where_its_text_went(self, obc_moves_fixture):
        fx = obc_moves_fixture
        gone = CodeEditionProvisionVersion.objects.create(
            provision=fx["v_3266_0"].provision, version=1, revoked=True,
            effective_date=date(2010, 4, 1), ineffective_date=date(2014, 1, 1))
        [link] = resolve_lineage([gone])[gone.pk].successors.links
        assert (link.verb, link.provision.provision_id) == ("merged into", "3.2.6.2.")

    def test_a_text_that_ended_says_so_on_its_last_version(self, obc_moves_fixture):
        """A "Reserved" version has no flag, so the end of the rule is the sign."""
        fx = obc_moves_fixture
        prov, [_, reserved] = _make_prov_versions(fx["e2006"], "3.9.9.9.", "B", [
            (0, date(2006, 12, 31), date(2010, 4, 1), "Old rule", "<p>Old.</p>"),
            (1, date(2010, 4, 1), date(2014, 1, 1), "Reserved", ""),
        ])
        ProvisionDisposition.objects.create(
            provision=prov, new_edition=fx["e2006"], introduced_by_version=reserved,
            status=ProvisionDisposition.Status.DISCONTINUED)
        assert resolve_lineage([reserved])[reserved.pk].successors.same_edition_discontinued
        # 3.2.6.3. ended too, but another subject came in with this version.
        other = resolve_lineage([fx["v_3263_1"]])[fx["v_3263_1"].pk].successors
        assert not other.same_edition_discontinued

    def test_a_version_that_applied_to_nobody_has_no_later_move(self, obc_moves_fixture):
        fx = obc_moves_fixture
        first = fx["v_3266_0"]
        CodeEditionProvisionVersion.objects.filter(pk=first.pk).update(version=1)
        filed = CodeEditionProvisionVersion.objects.create(
            provision=first.provision, version=0,
            effective_date=date(2006, 12, 31), ineffective_date=date(2006, 12, 31))
        lineage = resolve_lineage([filed])[filed.pk]
        assert lineage.predecessors.state == lineage.successors.state == NEVER_IN_FORCE

    def test_the_viewer_explains_a_reused_number(self, client, obc_moves_fixture, settings):
        settings.FREE_TIER_CODE_NAMES = ["OBC_2006"]

        def _nav(provision_id: str) -> str:
            return client.get(reverse("web:viewer_edition_nav"), {
                "code": "OBC_2006", "provision_id": provision_id, "division": "B",
                "query_date": "2009-01-01",
            }).content.decode()

        merged = _nav("3.2.6.4.")
        assert "Sprinklered building provisions" in merged
        assert merged.count("this number was reused for a different subject") == 1
        ended = _nav("3.2.6.3.")
        assert "Discontinued by" in ended and "number reused by 3.2.6.3." in ended

    def test_a_clause_in_html_becomes_plain_text(self):
        """A cut inside a tag of the clause broke the page."""
        clause = (
            '<p class="s">1.\u2002<i>Article</i> 3.2.6.4. &amp; Table &lt;A&gt;</p><p class="s">is '
            + "revoked " * 60 + "</p>")
        text, truncated = _truncate_clause_text(clause)
        assert text.startswith("1. Article 3.2.6.4. & Table <A> is revoked")
        assert truncated and "class=" not in text

    def test_plain_text_what_moved_keeps_angle_brackets(self):
        text, truncated = _truncate_clause_text(
            "Buildings < 600 m² and > 3 storeys", is_html=False
        )
        assert text == "Buildings < 600 m² and > 3 storeys"
        assert truncated is False

    def test_search_pairing_checks_versions_and_truncates_substitute_clause(
        self, obc_moves_fixture
    ):
        fx = obc_moves_fixture
        # Valid pair: old 3.2.6.8. v0 + new 3.2.6.4. v1
        valid_results = [
            {"provision": fx["v_3268_0"].provision, "version": fx["v_3268_0"]},
            {"provision": fx["v_3264_1"].provision, "version": fx["v_3264_1"]},
        ]
        _merge_provision_mapping_transitions(valid_results)
        ctx = valid_results[1].get("transition_context")
        assert ctx is not None
        assert ctx["same_edition"] is True
        assert ctx["transition_truncated"] is True
        assert ctx["transition_text"].endswith("\u2026")
        assert "205/08" in ctx["transition_reg_label"]
        assert ctx["transition_reg_url"] != ""

        # Wrong versions: old 3.2.6.4. v0 + new 3.2.6.8. v1 must NOT pair
        wrong_results = [
            {"provision": fx["v_3264_0"].provision, "version": fx["v_3264_0"]},
            {"provision": fx["v_3268_1"].provision, "version": fx["v_3268_1"]},
        ]
        _merge_provision_mapping_transitions(wrong_results)
        assert "transition_context" not in wrong_results[0]
        assert "transition_context" not in wrong_results[1]


@pytest.mark.django_db
class TestLoadEditionIntraEditionMoves:
    def _write_payload(self, tmp_path: Path, **overrides: Any) -> Path:
        base_fixture = Path(__file__).resolve().parent / "fixtures" / "test_edition.json"
        payload = json.loads(base_fixture.read_text(encoding="utf-8"))
        payload["edition"] = "2006"
        payload["provisions"] = [
            {
                "provision_id": "3.2.6.4.",
                "division": "B",
                "level": "article",
                "versions": [
                    {
                        "version": 0,
                        "effective_date": "2006-12-31",
                        "ineffective_date": "2010-04-01",
                        "title": "Old",
                        "html": "<p>v0</p>",
                    },
                    {
                        "version": 1,
                        "effective_date": "2010-04-01",
                        "ineffective_date": "2012-01-01",
                        "title": "Mid",
                        "html": "<p>v1</p>",
                    },
                    {
                        "version": 2,
                        "effective_date": "2012-01-01",
                        "ineffective_date": "2014-01-01",
                        "title": "New",
                        "html": "<p>v2</p>",
                    },
                ],
            },
            {
                "provision_id": "3.2.6.8.",
                "division": "B",
                "level": "article",
                "versions": [
                    {
                        "version": 0,
                        "effective_date": "2006-12-31",
                        "ineffective_date": "2014-01-01",
                        "title": "Other",
                        "html": "<p>other</p>",
                    },
                ],
            },
        ]
        payload["transition_rules"] = []
        payload["provision_mappings"] = []
        payload["provision_discontinuations"] = []
        payload["mapping_coverage"] = [{"old_edition": "2006", "new_edition": "2006"}]
        payload["cross_references"] = []
        payload.update(overrides)
        out = tmp_path / "OBC_2006.json"
        out.write_text(json.dumps(payload), encoding="utf-8")
        return out

    def test_second_move_between_same_two_numbers_loads(self, tmp_path: Path):
        path = self._write_payload(
            tmp_path,
            provision_mappings=[
                {
                    "old_edition": "2006",
                    "old_division": "B",
                    "old_provision_id": "3.2.6.8.",
                    "new_edition": "2006",
                    "new_division": "B",
                    "new_provision_id": "3.2.6.4.",
                    "mapping_type": "split",
                    "what_moved": "First move",
                    "introduced_by": {"provision_id": "3.2.6.4.", "division": "B", "version": 1},
                },
                {
                    "old_edition": "2006",
                    "old_division": "B",
                    "old_provision_id": "3.2.6.8.",
                    "new_edition": "2006",
                    "new_division": "B",
                    "new_provision_id": "3.2.6.4.",
                    "mapping_type": "merged",
                    "what_moved": "Second move",
                    "introduced_by": {"provision_id": "3.2.6.4.", "division": "B", "version": 2},
                },
            ],
        )
        call_command("load_edition", "--source", str(path), "--skip-consolidations")
        rows = list(
            ProvisionMapping.objects.order_by("introduced_by_version__version")
        )
        assert len(rows) == 2
        assert [r.what_moved for r in rows] == ["First move", "Second move"]

    def test_missing_introduced_by_version_stops_load(self, tmp_path: Path):
        path = self._write_payload(
            tmp_path,
            provision_mappings=[
                {
                    "old_edition": "2006",
                    "old_division": "B",
                    "old_provision_id": "3.2.6.8.",
                    "new_edition": "2006",
                    "new_division": "B",
                    "new_provision_id": "3.2.6.4.",
                    "mapping_type": "renumbered",
                    "introduced_by": {"provision_id": "3.2.6.4.", "division": "B", "version": 99},
                },
            ],
        )
        with pytest.raises(CommandError, match="introduced_by"):
            call_command("load_edition", "--source", str(path), "--skip-consolidations")

    def test_duplicate_mapping_stops_load(self, tmp_path: Path):
        row = {
            "old_edition": "2006",
            "old_division": "B",
            "old_provision_id": "3.2.6.8.",
            "new_edition": "2006",
            "new_division": "B",
            "new_provision_id": "3.2.6.4.",
            "mapping_type": "renumbered",
            "introduced_by": {"provision_id": "3.2.6.4.", "division": "B", "version": 1},
        }
        path = self._write_payload(tmp_path, provision_mappings=[row, row])
        with pytest.raises(CommandError, match="Duplicate"):
            call_command("load_edition", "--source", str(path), "--skip-consolidations")

    def test_intra_edition_discontinuation_requires_introduced_by(self, tmp_path: Path):
        path = self._write_payload(
            tmp_path,
            provision_discontinuations=[
                {
                    "old_edition": "2006",
                    "old_division": "B",
                    "old_provision_id": "3.2.6.4.",
                    "new_edition": "2006",
                    "status": "discontinued",
                },
            ],
        )
        with pytest.raises(CommandError, match="introduced_by"):
            call_command("load_edition", "--source", str(path), "--skip-consolidations")
