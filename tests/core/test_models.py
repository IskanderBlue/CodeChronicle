from datetime import date, timedelta

import pytest
from django.utils import timezone

from core.models import (
    ApiKey,
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    CorpusCurrency,
    EngagementEvent,
    ProvisionFetch,
    RegClause,
    Regulation,
    SearchHistory,
    User,
)


@pytest.mark.django_db
class TestSearchHistory:
    def setup_method(self):
        self.user = User.objects.create_user(
            email="history@example.com",
            password="password",
        )

    def test_create_history(self):
        """Test creating a search history entry."""
        entry = SearchHistory.objects.create(
            user=self.user,
            query="fire safety",
            parsed_params={'keywords': ['fire']},
            result_count=5
        )
        assert entry.id is not None
        assert entry.user == self.user
        assert entry.timestamp <= timezone.now()

    def test_anonymous_history(self):
        """Test creating history for anonymous user."""
        entry = SearchHistory.objects.create(
            ip_address="127.0.0.1",
            query="anonymous search",
            result_count=0
        )
        assert entry.user is None
        assert entry.ip_address == "127.0.0.1"

    def test_user_delete_preserves_audit_rows_and_cascades_provision_fetch(self):
        """Deleting a user sets user=None on SearchHistory, EngagementEvent, and
        ApiKey while cascading ProvisionFetch per the retention policy."""
        history = SearchHistory.objects.create(
            user=self.user,
            query="guards",
            parsed_params={"keywords": ["guards"]},
            result_count=1,
        )
        event = EngagementEvent.objects.create(
            user=self.user,
            event_type=EngagementEvent.EventType.PROVISION_VERSION_VIEW,
            object_type="CodeEditionProvisionVersion",
            object_id=42,
        )
        api_key, _ = ApiKey.generate(self.user, "audit-key")
        fetch = ProvisionFetch.objects.create(
            user=self.user,
            code_edition="OBC_2012",
            division="B",
            provision_id="9.8.8.1.",
            version=0,
            source=ProvisionFetch.Source.WEB,
        )

        self.user.delete()

        history.refresh_from_db()
        event.refresh_from_db()
        api_key.refresh_from_db()
        assert history.user is None
        assert event.user is None
        assert api_key.user is None
        assert api_key.is_active is False
        assert "audit-key" in str(api_key)
        assert not ProvisionFetch.objects.filter(pk=fetch.pk).exists()


@pytest.mark.django_db
class TestCorpusCurrency:
    def test_open_edition_among_closed_reports_present(self):
        """An open-ended current edition alongside older closed editions must
        report the corpus as still in force.

        ``Max(ineffective_date)`` ignores the current edition's NULL end date,
        so without an explicit open-edition check the masthead would fall back
        to the older edition's end date and wrongly mark the corpus closed.
        """
        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        old_edition = CodeEdition.objects.create(
            code=code, edition_id="2012", year=2012,
            effective_date=date(2012, 1, 1),
            ineffective_date=date(2024, 1, 1),
        )
        current_edition = CodeEdition.objects.create(
            code=code, edition_id="2024", year=2024,
            effective_date=date(2024, 1, 1),
            ineffective_date=None,
        )
        for edition in (old_edition, current_edition):
            Regulation.objects.create(
                reg_id=f"{edition.edition_id}/base", edition=edition, role="base",
                effective_date=edition.effective_date,
            )

        currency = CorpusCurrency.refresh()

        assert currency.corpus_span.endswith("present")
        assert currency.coverage_end is None or currency.coverage_end >= date(2024, 1, 1)
        assert currency.data_current_to is not None


@pytest.mark.django_db
class TestContributingClauseOrdering:
    """first/last_contributing_reg_clause follow the (filed_date, reg_clause_id)
    contract order via the through model's apply_order — not heap order."""

    def _version_with_two_reg_clauses(self) -> CodeEditionProvisionVersion:
        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        edition = CodeEdition.objects.create(
            code=code, edition_id="1997", year=1997,
            effective_date=date(1998, 4, 6),
        )
        provision = CodeEditionProvision.objects.create(
            edition=edition, provision_id="3.1.4.7.", level="article", division="B",
        )
        version = CodeEditionProvisionVersion.objects.create(
            provision=provision, version=2,
            effective_date=date(1999, 4, 1), title="Fire Separations",
        )
        # Two amending regs filed on different dates, created in the *reverse*
        # of filed order so heap/pk order would disagree with the contract
        # (regulation.filed_date, reg_clause_id) order.
        later = Regulation.objects.create(
            reg_id="152/99", edition=edition, role="amendment",
            effective_date=date(1999, 4, 1), filed_date=date(1999, 3, 15),
        )
        earlier = Regulation.objects.create(
            reg_id="22/98", edition=edition, role="amendment",
            effective_date=date(1998, 4, 6), filed_date=date(1998, 2, 1),
        )
        self.cl_later = RegClause.objects.create(
            regulation=later, reg_clause_id="1.(1)",
        )
        self.cl_earlier = RegClause.objects.create(
            regulation=earlier, reg_clause_id="3.(2)",
        )
        # apply_order mirrors the (filed_date, reg_clause_id) projection load_edition
        # writes: earliest-filed reg first.
        CodeEditionProvisionVersionRegClause.objects.create(
            version=version, reg_clause=self.cl_earlier, apply_order=0,
        )
        CodeEditionProvisionVersionRegClause.objects.create(
            version=version, reg_clause=self.cl_later, apply_order=1,
        )
        return version

    def test_first_is_earliest_filed_last_is_latest(self):
        version = self._version_with_two_reg_clauses()
        assert version.first_contributing_reg_clause == self.cl_earlier
        assert version.last_contributing_reg_clause == self.cl_later

    def test_empty_when_no_contributing_clauses(self):
        code = Code.objects.create(code="NBC", display_name="National Building Code")
        edition = CodeEdition.objects.create(
            code=code, edition_id="2020", year=2020, effective_date=date(2020, 1, 1),
        )
        provision = CodeEditionProvision.objects.create(
            edition=edition, provision_id="1.1.", level="section", division="",
        )
        version = CodeEditionProvisionVersion.objects.create(
            provision=provision, version=0, effective_date=date(2020, 1, 1),
        )
        assert version.first_contributing_reg_clause is None
        assert version.last_contributing_reg_clause is None


class TestNeverInForce:
    """never_in_force — an empty half-open window [effective, ineffective)."""

    def test_inverted_window(self):
        # Revoked before its deferred commencement (OBC 2006 1.10.2.4. v1).
        v = CodeEditionProvisionVersion(
            effective_date=date(2016, 1, 1), ineffective_date=date(2014, 1, 1),
        )
        assert v.never_in_force is True

    def test_zero_duration_window(self):
        # Superseded the day it was to commence (base v0 amended on the
        # edition's own start date).
        v = CodeEditionProvisionVersion(
            effective_date=date(2014, 1, 1), ineffective_date=date(2014, 1, 1),
        )
        assert v.never_in_force is True

    def test_operating_windows_are_not_flagged(self):
        closed = CodeEditionProvisionVersion(
            effective_date=date(2014, 1, 1), ineffective_date=date(2016, 1, 1),
        )
        open_ended = CodeEditionProvisionVersion(
            effective_date=date(2014, 1, 1), ineffective_date=None,
        )
        assert closed.never_in_force is False
        assert open_ended.never_in_force is False


class TestForceState:
    """force_state — the tense the provenance band's badge is allowed to use.

    Measured against today, because the badge carries no date of its own and
    a reader resolves it against now.  One property, because two private
    copies of the half-open rule would eventually disagree about what the law
    is.
    """

    def test_a_closed_window_is_past(self):
        v = CodeEditionProvisionVersion(
            effective_date=date(2014, 1, 1), ineffective_date=date(2020, 1, 1),
        )
        assert v.force_state == "past"

    def test_a_window_ending_today_is_already_past(self):
        # Half-open [effective, ineffective): today is not inside it.
        today = timezone.localdate()
        v = CodeEditionProvisionVersion(
            effective_date=today - timedelta(days=100), ineffective_date=today,
        )
        assert v.force_state == "past"

    def test_an_open_window_is_current(self):
        today = timezone.localdate()
        open_ended = CodeEditionProvisionVersion(
            effective_date=today - timedelta(days=100), ineffective_date=None,
        )
        ends_tomorrow = CodeEditionProvisionVersion(
            effective_date=today - timedelta(days=100),
            ineffective_date=today + timedelta(days=1),
        )
        assert open_ended.force_state == "current"
        assert ends_tomorrow.force_state == "current"

    def test_a_window_that_has_not_started_is_future(self):
        today = timezone.localdate()
        v = CodeEditionProvisionVersion(
            effective_date=today + timedelta(days=30), ineffective_date=None,
        )
        assert v.force_state == "future"

    def test_an_empty_window_is_never_whatever_the_dates_say(self):
        # "never" wins over the date comparison: an inverted window starts in
        # the future and would otherwise read as "not yet in force", which
        # promises a commencement that was revoked.
        v = CodeEditionProvisionVersion(
            effective_date=date(2016, 1, 1), ineffective_date=date(2014, 1, 1),
        )
        assert v.force_state == "never"
