"""The traction numbers, and the geometry to draw them.

One module, deliberately, for two jobs that must not drift apart: what a metric
counts, and what its chart shows.  A dashboard whose headline says "412" while
its bars sum to 380 is worse than no dashboard, so both come from the same
per-day series here rather than from two queries written months apart.

Three questions this page exists to answer, in order:

1. Are people finding it?          -> searches, by anonymous visitors
2. Does the wall convert?          -> signups per rate-limit block
3. Does anyone pay?                -> active subscriptions

Everything else on the page is context for those three.  Counts are *events*,
not states, with one exception (``subscriptions``) that is called out where it
is built — a state has no per-day history to draw, and pretending otherwise
would draw a shape the data does not have.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from django.db.models import Count, Q, QuerySet
from django.db.models.functions import TruncDate
from django.utils import timezone
from djstripe.models import Subscription

from core.models import (
    AuthEvent,
    EditionRequest,
    EngagementEvent,
    ProvisionFeedback,
    SearchHistory,
    User,
)

#: Default width of the time window, in days.  Long enough that a weekly rhythm
#: is visible, short enough that one bar is still wide enough to hover.
DEFAULT_WINDOW_DAYS = 90

#: Chart canvas, in SVG user units.  Fixed rather than fluid so the bar width
#: and the 2px inter-bar gap are computed once, in Python, against a known
#: canvas; the rendered element scales by viewBox and keeps its aspect.
CHART_WIDTH = 720
CHART_HEIGHT = 132

#: Gap between adjacent bars, in the same units.  From the house mark spec: a
#: 2px surface gap between adjacent fills, so a run of non-zero days reads as
#: separate days rather than one block.
CHART_BAR_GAP = 2


@dataclass(frozen=True)
class Bar:
    """One day's column in a per-day chart."""

    x: float
    y: float
    width: float
    height: float
    day: date
    value: int


@dataclass
class Metric:
    """One counted thing, with its window series and its all-time total."""

    key: str
    label: str
    #: What the number means, in one line — shown under the headline.  A
    #: counter with no definition gets re-interpreted every time it is read.
    definition: str
    total: int
    window_total: int
    #: Same-length lists, oldest day first, with zero-days filled in.  A series
    #: that omits its empty days draws a lie: seven scattered bars look like a
    #: solid week.
    days: list[date] = field(default_factory=list)
    values: list[int] = field(default_factory=list)
    #: Running total *including* everything before the window, so the cumulative
    #: line ends at ``total`` rather than at ``window_total``.
    cumulative: list[int] = field(default_factory=list)
    #: True when the metric is a current state rather than an event stream, so
    #: the template shows the headline and suppresses the charts.
    is_state: bool = False

    @property
    def last_value(self) -> int:
        return self.values[-1] if self.values else 0

    @property
    def peak(self) -> int:
        return max(self.values) if self.values else 0

    @property
    def bars(self) -> list[Bar]:
        """Per-day bars, scaled to the tallest day in the window.

        Scaled to the window peak, not to a shared axis across metrics: these
        series differ by orders of magnitude (searches vs. subscriptions), and
        a shared scale would flatten the small ones to nothing.  Each chart is
        therefore its own axis, which is why the peak is labelled on every one.
        """
        n = len(self.values)
        if not n:
            return []
        slot = CHART_WIDTH / n
        width = max(1.0, slot - CHART_BAR_GAP)
        peak = self.peak or 1
        bars: list[Bar] = []
        for i, value in enumerate(self.values):
            # A non-zero day always gets at least 2 units of height, so "one
            # search happened" never renders identically to "none did".
            height = max(2.0, value / peak * CHART_HEIGHT) if value else 0.0
            bars.append(Bar(
                x=i * slot,
                y=CHART_HEIGHT - height,
                width=width,
                height=height,
                day=self.days[i],
                value=value,
            ))
        return bars

    @property
    def cumulative_low(self) -> int:
        """The running total the window opens at — the cumulative chart's floor."""
        if not self.cumulative:
            return 0
        return self.cumulative[0] - (self.values[0] if self.values else 0)

    @property
    def rows(self) -> list[tuple[date, int, int]]:
        """``(day, value, running total)`` triples for the data table.

        Built here because a Django template cannot zip three lists, and the
        table is the non-visual reading of the same numbers the charts draw —
        it must come from the same place or it is a second, drifting dataset.
        """
        return list(zip(self.days, self.values, self.cumulative, strict=True))

    @property
    def cumulative_path(self) -> str:
        """An SVG ``d`` for the running-total line.

        Baselined at the window's *starting* total rather than at zero: the
        interesting shape is the growth inside the window, and a line that
        starts at the all-time count squashes it against the top of the canvas.
        """
        if not self.cumulative:
            return ""
        n = len(self.cumulative)
        low = self.cumulative[0] - (self.values[0] if self.values else 0)
        high = self.cumulative[-1]
        span = max(1, high - low)
        step = CHART_WIDTH / max(1, n - 1) if n > 1 else CHART_WIDTH
        points = [
            f"{i * step:.2f},{CHART_HEIGHT - (v - low) / span * CHART_HEIGHT:.2f}"
            for i, v in enumerate(self.cumulative)
        ]
        return "M" + " L".join(points)


def _window_days(days: int) -> list[date]:
    """The window's calendar days, oldest first, ending today."""
    today = timezone.localdate()
    return [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]


def _window_start(window: list[date]) -> datetime:
    """Timezone-aware midnight at the start of ``window[0]``.

    Used for index-friendly ``__gte`` range scans instead of ``__date__gte``,
    which wraps the timestamp column in a cast and defeats B-tree indexes.
    """
    return timezone.make_aware(
        datetime.combine(window[0], time.min),
        timezone.get_current_timezone(),
    )


def _daily_counts(
    queryset: QuerySet[Any], field_name: str, window: list[date]
) -> list[int]:
    """Count ``queryset`` rows per day of ``window``, zero-filling gaps."""
    rows = (
        queryset
        .filter(**{f"{field_name}__gte": _window_start(window)})
        .annotate(day=TruncDate(field_name))
        .values("day")
        .annotate(n=Count("id"))
    )
    by_day = {row["day"]: row["n"] for row in rows}
    return [by_day.get(day, 0) for day in window]


def _metric_from_series(
    key: str,
    label: str,
    definition: str,
    window: list[date],
    values: list[int],
    total: int,
) -> Metric:
    """Build a :class:`Metric` from pre-aggregated daily values and an all-time total."""
    window_total = sum(values)
    # Walk the running total backwards from the all-time count so the last
    # point equals `total` exactly — deriving it forwards from a "before the
    # window" count needs a second query and can disagree by a row written
    # between the two.
    cumulative: list[int] = []
    running = total - window_total
    for value in values:
        running += value
        cumulative.append(running)
    return Metric(
        key=key,
        label=label,
        definition=definition,
        total=total,
        window_total=window_total,
        days=window,
        values=values,
        cumulative=cumulative,
    )


def _build(
    key: str,
    label: str,
    definition: str,
    queryset: QuerySet[Any],
    field_name: str,
    window: list[date],
) -> Metric:
    """Assemble one event-stream metric from a single queryset."""
    values = _daily_counts(queryset, field_name, window)
    total = queryset.count()
    return _metric_from_series(key, label, definition, window, values, total)


def _subscription_metric(*, courtesy: int | None = None) -> Metric:
    """Active paid subscriptions — a state, so no series.

    dj-stripe keeps subscription status inside the ``stripe_data`` JSON and
    rewrites the row in place on every webhook, so there is no per-day history
    to draw: yesterday's count is simply not recorded anywhere.  The metric
    therefore ships with ``is_state=True`` and the template omits its charts,
    rather than inventing a series from ``created`` timestamps that would count
    cancellations as if they were still active.
    """
    active = Subscription.objects.filter(
        stripe_data__status__in=["active", "trialing"]
    ).count()
    if courtesy is None:
        courtesy = User.objects.filter(pro_courtesy=True).count()
    return Metric(
        key="subscriptions",
        label="Paying subscribers",
        definition=(
            "Stripe subscriptions in status active or trialing. "
            f"{courtesy} account{'' if courtesy == 1 else 's'} "
            f"hold{'s' if courtesy == 1 else ''} Pro by courtesy flag and "
            "are not counted here."
        ),
        total=active,
        window_total=active,
        is_state=True,
    )


def collect_metrics(days: int = DEFAULT_WINDOW_DAYS) -> list[Metric]:
    """Every metric on the insights page, in reading order."""
    window = _window_days(days)
    start_dt = _window_start(window)

    # SearchHistory: 2 metrics (anonymous + signed-in) from 2 grouped queries
    # instead of 4 separate scans.
    search_daily_rows = (
        SearchHistory.objects
        .filter(timestamp__gte=start_dt)
        .annotate(day=TruncDate("timestamp"))
        .values("day")
        .annotate(
            anon=Count("id", filter=Q(user__isnull=True)),
            signed_in=Count("id", filter=Q(user__isnull=False)),
        )
    )
    search_anon_by_day: dict[date, int] = {}
    search_signed_by_day: dict[date, int] = {}
    for row in search_daily_rows:
        search_anon_by_day[row["day"]] = row["anon"]
        search_signed_by_day[row["day"]] = row["signed_in"]
    search_totals = SearchHistory.objects.aggregate(
        anon=Count("id", filter=Q(user__isnull=True)),
        signed_in=Count("id", filter=Q(user__isnull=False)),
    )

    # EngagementEvent: 4 metrics from 2 grouped queries instead of 8.
    et = EngagementEvent.EventType
    tracked_types = (
        et.RATE_LIMIT_BLOCK,
        et.LOCKED_CONTENT_VIEW,
        et.VERSION_COMPARISON,
    )
    q_rate_limit = Q(event_type=et.RATE_LIMIT_BLOCK)
    q_locked = Q(event_type=et.LOCKED_CONTENT_VIEW)
    q_comp = Q(event_type=et.VERSION_COMPARISON)
    q_comp_cross = Q(
        event_type=et.VERSION_COMPARISON,
        context__cross_edition=True,
    )
    events_qs = EngagementEvent.objects.filter(event_type__in=tracked_types)
    event_daily_rows = (
        events_qs
        .filter(timestamp__gte=start_dt)
        .annotate(day=TruncDate("timestamp"))
        .values("day")
        .annotate(
            rate_limit=Count("id", filter=q_rate_limit),
            locked=Count("id", filter=q_locked),
            comp=Count("id", filter=q_comp),
            comp_cross=Count("id", filter=q_comp_cross),
        )
    )
    rate_limit_by_day: dict[date, int] = {}
    locked_by_day: dict[date, int] = {}
    comp_by_day: dict[date, int] = {}
    comp_cross_by_day: dict[date, int] = {}
    for event_row in event_daily_rows:
        day = event_row["day"]
        rate_limit_by_day[day] = event_row["rate_limit"]
        locked_by_day[day] = event_row["locked"]
        comp_by_day[day] = event_row["comp"]
        comp_cross_by_day[day] = event_row["comp_cross"]
    event_totals = events_qs.aggregate(
        rate_limit=Count("id", filter=q_rate_limit),
        locked=Count("id", filter=q_locked),
        comp=Count("id", filter=q_comp),
        comp_cross=Count("id", filter=q_comp_cross),
    )

    # User: signups total + courtesy Pro count in one aggregate.
    user_daily = _daily_counts(User.objects.all(), "date_joined", window)
    user_totals = User.objects.aggregate(
        total=Count("id"),
        courtesy=Count("id", filter=Q(pro_courtesy=True)),
    )

    return [
        _metric_from_series(
            "searches_anonymous",
            "Anonymous searches",
            "Searches run by a visitor with no account. The top of the funnel.",
            window,
            [search_anon_by_day.get(day, 0) for day in window],
            search_totals["anon"],
        ),
        _metric_from_series(
            "rate_limit_blocks",
            "Blocked searches",
            "Anonymous visitors who asked for a search after spending the day's one. "
            "The denominator for the wall's conversion rate.",
            window,
            [rate_limit_by_day.get(day, 0) for day in window],
            event_totals["rate_limit"],
        ),
        _metric_from_series(
            "locked_views",
            "Locked-content hits",
            "A free-tier reader met an edition their plan does not cover.",
            window,
            [locked_by_day.get(day, 0) for day in window],
            event_totals["locked"],
        ),
        _metric_from_series(
            "comparisons",
            "Comparisons",
            "Readers who opened two versions side by side. The question the "
            "product exists to answer, and the one two browser tabs cannot.",
            window,
            [comp_by_day.get(day, 0) for day in window],
            event_totals["comp"],
        ),
        _metric_from_series(
            "comparisons_cross_edition",
            "Cross-edition comparisons",
            "Comparisons spanning two editions. Pro is needed on at least one "
            "side, so this is the value the price buys.",
            window,
            [comp_cross_by_day.get(day, 0) for day in window],
            event_totals["comp_cross"],
        ),
        _metric_from_series(
            "signups",
            "Signups",
            "Accounts created. The wall's numerator.",
            window,
            user_daily,
            user_totals["total"],
        ),
        _build(
            "edition_requests",
            "Edition requests",
            "Visitors who told us which code or edition they need. Demand for "
            "what we do not carry yet.",
            EditionRequest.objects.all(),
            "created_at",
            window,
        ),
        _build(
            "feedback_reports",
            "Reader reports",
            "Readers who told us a text on the site looks wrong. Free verification, "
            "and the clearest sign that somebody read closely enough to argue.",
            ProvisionFeedback.objects.all(),
            "created_at",
            window,
        ),
        _subscription_metric(courtesy=user_totals["courtesy"]),
        _metric_from_series(
            "searches_signed_in",
            "Signed-in searches",
            "Searches by an account holder. Usage, not acquisition — this is the "
            "number that says whether anyone comes back.",
            window,
            [search_signed_by_day.get(day, 0) for day in window],
            search_totals["signed_in"],
        ),
        _build(
            "logins",
            "Logins",
            "Successful sign-ins. Returning readers, counted per session rather "
            "than per search.",
            AuthEvent.objects.filter(event_type=AuthEvent.EventType.LOGIN),
            "timestamp",
            window,
        ),
    ]


def conversion_rates(metrics: list[Metric]) -> list[dict[str, Any]]:
    """The two ratios worth watching, as whole percentages.

    Reported all-time rather than per-window: at current volume a 90-day window
    can hold a single-digit denominator, and a rate computed on four blocks
    swings 25 points on one signup.  The window charts show the trend; these
    show the level.
    """
    by_key = {m.key: m for m in metrics}

    def ratio(numerator: str, denominator: str) -> int | None:
        low = by_key[denominator].total
        return round(by_key[numerator].total / low * 100) if low else None

    return [
        {
            "label": "Signup per blocked search",
            "value": ratio("signups", "rate_limit_blocks"),
            "definition": "Signups ÷ blocked searches, all time. Measures the wall's copy.",
        },
        {
            "label": "Paid per signup",
            "value": ratio("subscriptions", "signups"),
            "definition": "Active subscriptions ÷ accounts, all time. "
                          "Measures whether the gated editions are worth paying for.",
        },
    ]
