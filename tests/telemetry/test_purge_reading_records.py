"""Tests for the ``purge_reading_records`` management command (P2-9)."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from core.models import ProvisionFetch, User


@pytest.fixture
def reader(db):
    return User.objects.create_user(email="reader@example.com", password="x")


def _make_fetch(
    user: User,
    provision_id: str,
    *,
    first_days_ago: int,
    last_days_ago: int,
) -> ProvisionFetch:
    now = timezone.now()
    return ProvisionFetch.objects.create(
        user=user,
        code_edition="OBC_2012",
        division="B",
        provision_id=provision_id,
        version=0,
        source=ProvisionFetch.Source.WEB,
        first_fetched_at=now - timedelta(days=first_days_ago),
        last_fetched_at=now - timedelta(days=last_days_ago),
    )


@pytest.mark.django_db
class TestPurgeReadingRecords:
    def test_dry_run_default_reports_without_deleting(self, reader):
        _make_fetch(reader, "3.1.1.1.", first_days_ago=800, last_days_ago=800)
        _make_fetch(reader, "3.1.1.2.", first_days_ago=10, last_days_ago=10)

        out = StringIO()
        call_command("purge_reading_records", stdout=out)

        output = out.getvalue()
        assert "Rows last fetched before then: 1." in output
        assert "Dry run. Pass --apply to delete." in output
        assert ProvisionFetch.objects.count() == 2

    def test_apply_deletes_only_rows_past_cutoff(self, reader):
        stale = _make_fetch(reader, "3.1.1.1.", first_days_ago=800, last_days_ago=731)
        fresh = _make_fetch(reader, "3.1.1.2.", first_days_ago=100, last_days_ago=100)

        out = StringIO()
        call_command("purge_reading_records", "--apply", stdout=out)

        output = out.getvalue()
        assert "Deleted 1 reading records." in output
        assert not ProvisionFetch.objects.filter(pk=stale.pk).exists()
        assert ProvisionFetch.objects.filter(pk=fresh.pk).exists()

    def test_cutoff_uses_last_fetched_at_not_first_fetched_at(self, reader):
        """A provision first fetched >730 days ago but re-read recently is kept."""
        re_read = _make_fetch(reader, "3.1.1.1.", first_days_ago=900, last_days_ago=30)
        abandoned = _make_fetch(reader, "3.1.1.2.", first_days_ago=900, last_days_ago=735)

        out = StringIO()
        call_command("purge_reading_records", "--days", "730", "--apply", stdout=out)

        assert ProvisionFetch.objects.filter(pk=re_read.pk).exists()
        assert not ProvisionFetch.objects.filter(pk=abandoned.pk).exists()

    def test_zero_stale_rows_exits_cleanly(self, reader):
        _make_fetch(reader, "3.1.1.1.", first_days_ago=5, last_days_ago=5)

        out = StringIO()
        call_command("purge_reading_records", "--apply", stdout=out)

        output = out.getvalue()
        assert "Rows last fetched before then: 0." in output
        assert "Deleted" not in output
        assert ProvisionFetch.objects.count() == 1

    @pytest.mark.parametrize("bad_days", [0, -1, -365])
    def test_rejects_days_less_than_one(self, reader, bad_days):
        _make_fetch(reader, "3.1.1.1.", first_days_ago=10, last_days_ago=10)

        with pytest.raises(CommandError, match="--days must be at least 1."):
            call_command("purge_reading_records", "--days", str(bad_days), "--apply")

        assert ProvisionFetch.objects.count() == 1
