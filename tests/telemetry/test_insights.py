"""Tests for the staff insights dashboard and the metrics behind it.

The load-bearing property is that the headline total, the bars, and the
cumulative line all describe the same rows: a dashboard that disagrees with
itself is worse than none, because it is read for decisions rather than
audited.  Most of these tests assert exactly that agreement.
"""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import BackupRun, EngagementEvent, SearchHistory, User
from telemetry.insights import (
    CHART_HEIGHT,
    backup_state,
    collect_metrics,
    conversion_rates,
    top_queries,
)


def _metric(metrics, key):
    return next(m for m in metrics if m.key == key)


@pytest.fixture
def searches(db):
    """Three anonymous searches today, one 5 days ago, one 200 days ago."""
    now = timezone.now()
    made = []
    for offset in (0, 0, 0, 5, 200):
        row = SearchHistory.objects.create(
            ip_address="203.0.113.9", query=f"q{offset}", result_count=1
        )
        # auto_now_add ignores an assigned value, so the timestamp is pushed
        # back with an update() after the insert.
        SearchHistory.objects.filter(pk=row.pk).update(
            timestamp=now - timedelta(days=offset)
        )
        made.append(row)
    return made


@pytest.mark.django_db
class TestCollectMetrics:
    def test_totals_count_every_row_including_outside_the_window(self, searches):
        metric = _metric(collect_metrics(days=30), "searches_anonymous")
        assert metric.total == 5
        assert metric.window_total == 4  # the 200-day-old row falls outside

    def test_series_is_zero_filled_to_the_window_length(self, searches):
        metric = _metric(collect_metrics(days=30), "searches_anonymous")
        assert len(metric.days) == 30
        assert len(metric.values) == 30
        assert len(metric.cumulative) == 30
        assert metric.values[-1] == 3  # today
        assert metric.values[-6] == 1  # five days ago

    def test_cumulative_ends_at_the_all_time_total(self, searches):
        """The running line and the headline number must agree at the right edge."""
        metric = _metric(collect_metrics(days=30), "searches_anonymous")
        assert metric.cumulative[-1] == metric.total

    def test_bars_span_the_canvas_and_scale_to_the_peak(self, searches):
        metric = _metric(collect_metrics(days=30), "searches_anonymous")
        bars = metric.bars
        assert len(bars) == 30
        tallest = max(bars, key=lambda b: b.height)
        assert tallest.value == metric.peak
        assert tallest.height == pytest.approx(CHART_HEIGHT)
        # A zero day draws nothing; a non-zero day always draws something.
        assert all(b.height == 0 for b in bars if b.value == 0)
        assert all(b.height >= 2 for b in bars if b.value)

    def test_empty_metric_draws_an_empty_axis_not_nothing(self, db):
        """Zero everywhere is a real answer and must render as a flat baseline.

        The window still yields one bar per day, all of zero height, so the
        chart keeps its axis and its date labels — a card that collapses to
        blank reads as broken rather than as "nothing happened".
        """
        metric = _metric(collect_metrics(days=30), "signups")
        assert metric.total == 0
        assert metric.peak == 0
        assert len(metric.bars) == 30
        assert all(bar.height == 0 for bar in metric.bars)
        assert metric.cumulative == [0] * 30

    def test_a_metric_with_no_window_has_no_bars(self, db):
        """The degenerate guard: no days, no geometry, no division by zero."""
        metric = _metric(collect_metrics(days=30), "subscriptions")
        assert metric.bars == []
        assert metric.cumulative_path == ""

    def test_rows_pair_each_day_with_its_value_and_running_total(self, searches):
        metric = _metric(collect_metrics(days=30), "searches_anonymous")
        rows = metric.rows
        assert len(rows) == 30
        assert [r[1] for r in rows] == metric.values
        assert rows[-1][2] == metric.total

    def test_subscriptions_is_a_state_with_no_series(self, db):
        metric = _metric(collect_metrics(days=30), "subscriptions")
        assert metric.is_state is True
        assert metric.values == []


@pytest.mark.django_db
class TestRateLimitBlockCapture:
    """The middleware must leave a row, or the block is invisible to the page."""

    def test_a_teaser_band_search_records_an_event(self, client, settings):
        """The teaser still counts as a block: the reader asked and we withheld."""
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 10
        SearchHistory.objects.create(
            ip_address="203.0.113.9", query="first", result_count=0
        )
        response = client.post(
            "/search-results/", {"query": "second"}, REMOTE_ADDR="203.0.113.9"
        )
        # The search runs, so the page renders — the text is what is withheld.
        assert response.status_code == 200
        blocks = EngagementEvent.objects.filter(
            event_type=EngagementEvent.EventType.RATE_LIMIT_BLOCK
        )
        assert blocks.count() == 1
        block = blocks.first()
        assert block is not None
        assert block.context["band"] == "teaser"
        assert _metric(collect_metrics(days=30), "rate_limit_blocks").total == 1

    def test_a_hard_band_search_is_refused(self, client, settings):
        settings.RATE_LIMIT_ANONYMOUS = 1
        settings.RATE_LIMIT_ANONYMOUS_TEASER = 2
        for text in ("first", "second"):
            SearchHistory.objects.create(
                ip_address="203.0.113.9", query=text, result_count=0
            )
        response = client.post(
            "/search-results/", {"query": "third"}, REMOTE_ADDR="203.0.113.9"
        )
        assert response.status_code == 429
        assert _metric(collect_metrics(days=30), "rate_limit_blocks").total == 1


@pytest.mark.django_db
class TestConversionRates:
    def test_rate_is_none_when_the_denominator_is_empty(self, db):
        rates = conversion_rates(collect_metrics(days=30))
        assert all(r["value"] is None for r in rates)

    def test_signup_per_block_is_a_whole_percentage(self, db):
        for _ in range(4):
            EngagementEvent.objects.create(
                ip_address="203.0.113.9",
                event_type=EngagementEvent.EventType.RATE_LIMIT_BLOCK,
            )
        User.objects.create_user(email="a@example.com", password="x")
        rates = conversion_rates(collect_metrics(days=30))
        assert rates[0]["value"] == 25


@pytest.mark.django_db
class TestTopQueries:
    def test_repeated_text_is_grouped_and_ordered_by_count(self, db):
        for query in ("fire", "fire", "stairs"):
            SearchHistory.objects.create(
                ip_address="203.0.113.9", query=query, result_count=0
            )
        rows = top_queries(days=30)
        assert rows[0] == {"query": "fire", "count": 2}
        assert rows[1] == {"query": "stairs", "count": 1}


@pytest.mark.django_db
class TestBackupState:
    """What "the backup is fine" is allowed to mean on this page.

    Each test here is a way the panel could read healthy while no restorable
    off-host copy exists.  That is the only failure mode worth a test: a panel
    that wrongly says *broken* costs somebody five minutes.
    """

    def _run(self, *, hours_ago: float, succeeded=True, kind=BackupRun.Kind.UPLOAD):
        when = timezone.now() - timedelta(hours=hours_ago)
        run = BackupRun.objects.create(kind=kind, succeeded=succeeded)
        # started_at is auto_now_add, so it needs a second write to move.
        BackupRun.objects.filter(pk=run.pk).update(started_at=when, finished_at=when)
        return BackupRun.objects.get(pk=run.pk)

    def test_a_recent_upload_is_not_stale(self):
        self._run(hours_ago=2)
        assert not backup_state()["is_stale"]

    def test_one_late_run_is_tolerated_but_two_misses_are_not(self):
        """A deploy replacing the container while the timer fires costs a day."""
        self._run(hours_ago=25)
        assert not backup_state()["is_stale"]
        BackupRun.objects.all().delete()
        self._run(hours_ago=27)
        assert backup_state()["is_stale"]

    def test_a_failed_run_does_not_refresh_the_clock(self):
        self._run(hours_ago=40)
        self._run(hours_ago=1, succeeded=False)
        assert backup_state()["is_stale"]
        assert backup_state()["last_attempt"] is not None

    def test_a_local_drill_does_not_refresh_the_clock(self):
        """Otherwise a run of drills hides the absence of an off-host copy."""
        self._run(hours_ago=1, kind=BackupRun.Kind.LOCAL)
        assert backup_state()["is_stale"]

    def test_a_healthy_state_shows_one_timestamp(self):
        """No `last_attempt` when it is the same row, or it reads as two backups."""
        self._run(hours_ago=1)
        assert backup_state()["last_attempt"] is None


@pytest.mark.django_db
class TestInsightsView:
    def test_anonymous_is_redirected_to_login(self, client):
        response = client.get(reverse("web:insights"))
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_signed_in_non_staff_is_redirected(self, client):
        user = User.objects.create_user(email="reader@example.com", password="x")
        client.force_login(user)
        response = client.get(reverse("web:insights"))
        assert response.status_code == 302

    def test_staff_sees_the_dashboard(self, client, searches):
        user = User.objects.create_user(email="staff@example.com", password="x")
        user.is_staff = True
        user.save()
        client.force_login(user)
        response = client.get(reverse("web:insights"))
        assert response.status_code == 200
        body = response.content.decode()
        assert "Anonymous searches" in body
        assert "<rect" in body

    def test_window_falls_back_to_the_default_for_an_unoffered_value(self, client):
        user = User.objects.create_user(email="staff2@example.com", password="x")
        user.is_staff = True
        user.save()
        client.force_login(user)
        for raw in ("7", "abc", ""):
            response = client.get(reverse("web:insights"), {"days": raw})
            assert response.context["days"] == 90
        response = client.get(reverse("web:insights"), {"days": "30"})
        assert response.context["days"] == 30


@pytest.mark.django_db
class TestInsightsQueryOptimization:
    """P2-24: bounded query counts and SQL window sitting aggregation."""

    def test_collect_metrics_query_count_is_consolidated(self, searches):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            metrics = collect_metrics(days=30)

        assert len(metrics) == 11
        # Consolidated from 22 queries down to 13.
        assert len(ctx) <= 13

    def test_export_counts_runs_single_query(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from telemetry.insights import export_counts

        EngagementEvent.objects.create(
            event_type=EngagementEvent.EventType.EXPORT,
            context={"kind": "citation", "format": "legal"},
        )
        EngagementEvent.objects.create(
            event_type=EngagementEvent.EventType.EXPORT,
            context={"kind": "provision_pdf"},
        )

        with CaptureQueriesContext(connection) as ctx:
            rows = export_counts(days=30)

        assert len(ctx) == 1
        by_kind = {r["kind"]: r for r in rows}
        assert by_kind["citation"]["total"] == 1
        assert by_kind["provision_pdf"]["total"] == 1
        citation_fmts = {f["format"]: f["total"] for f in by_kind["citation"]["formats"]}
        assert citation_fmts["legal"] == 1
        assert citation_fmts["report"] == 0

    def test_feedback_reports_batches_regulation_lookups(self):
        from datetime import date

        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from core.models import Code, CodeEdition, ProvisionFeedback, Regulation
        from telemetry.insights import feedback_reports

        code = Code.objects.create(code="OBC", display_name="Ontario Building Code")
        edition = CodeEdition.objects.create(
            code=code, edition_id="2006", year=2006, effective_date=date(2006, 12, 31),
        )
        for i in range(5):
            reg = Regulation.objects.create(
                reg_id=f"{350 + i}/06",
                edition=edition,
                role=Regulation.Role.AMENDMENT,
                effective_date=date(2006, 12, 31),
            )
            ProvisionFeedback.objects.create(
                code_edition="OBC_2006",
                reg_id=reg.reg_id,
                note=f"Issue {i}",
                surface=ProvisionFeedback.Surface.REGULATION,
            )

        with CaptureQueriesContext(connection) as ctx:
            rows = feedback_reports(days=30)

        # 1 query for ProvisionFeedback + 1 batched query for Regulations.
        assert len(ctx) == 2
        assert len(rows) == 5
        assert all(r["target_url"].startswith("/regulation/") for r in rows)

    def test_sittings_in_window_uses_sql_window_lag(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from core.models import ProvisionFetch
        from telemetry.insights import _sittings_in_window

        now = timezone.now()
        u1 = User.objects.create_user(email="u1@example.com", password="x")
        u2 = User.objects.create_user(email="u2@example.com", password="x")

        # u1: 2 sittings (t-180m, t-175m) and (t-10m, t-5m)
        for idx, mins_ago in enumerate((180, 175, 10, 5)):
            at = now - timedelta(minutes=mins_ago)
            ProvisionFetch.objects.create(
                user=u1,
                code_edition="OBC_2012",
                division="B",
                provision_id=f"3.1.{idx}.1.",
                version=0,
                source=ProvisionFetch.Source.WEB,
                first_fetched_at=at,
                last_fetched_at=at,
            )
        # u2: 1 sitting (t-20m, t-10m)
        for idx, mins_ago in enumerate((20, 10)):
            at = now - timedelta(minutes=mins_ago)
            ProvisionFetch.objects.create(
                user=u2,
                code_edition="OBC_2012",
                division="B",
                provision_id=f"9.1.{idx}.1.",
                version=0,
                source=ProvisionFetch.Source.API,
                first_fetched_at=at,
                last_fetched_at=at,
            )

        with CaptureQueriesContext(connection) as ctx:
            counts = _sittings_in_window(now - timedelta(days=1))

        assert len(ctx) == 1
        assert counts == {"u1@example.com": 2, "u2@example.com": 1}
