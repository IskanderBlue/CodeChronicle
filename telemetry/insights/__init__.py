"""Staff insights package: traction metrics, operational queues, and reading ledger."""

from telemetry.insights.ledger import (
    SITTING_GAP,
    ledger_health,
    reading_coverage,
    sittings_in_window,
)
from telemetry.insights.metrics import (
    CHART_BAR_GAP,
    CHART_HEIGHT,
    CHART_WIDTH,
    DEFAULT_WINDOW_DAYS,
    Bar,
    Metric,
    collect_metrics,
    conversion_rates,
)
from telemetry.insights.queues import (
    BACKUP_STALE_AFTER_HOURS,
    backup_state,
    edition_requests,
    export_counts,
    feedback_reports,
    feedback_row,
    top_queries,
)

# Back-compat alias for unit tests importing the sitting-window helper directly.
_sittings_in_window = sittings_in_window

__all__ = [
    "BACKUP_STALE_AFTER_HOURS",
    "Bar",
    "CHART_BAR_GAP",
    "CHART_HEIGHT",
    "CHART_WIDTH",
    "DEFAULT_WINDOW_DAYS",
    "Metric",
    "SITTING_GAP",
    "backup_state",
    "collect_metrics",
    "conversion_rates",
    "edition_requests",
    "export_counts",
    "feedback_reports",
    "feedback_row",
    "ledger_health",
    "reading_coverage",
    "sittings_in_window",
    "top_queries",
]
