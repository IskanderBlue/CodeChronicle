"""Operational queues, export usage counts, backup state, and top queries."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.models import (
    BackupRun,
    EditionRequest,
    EngagementEvent,
    ProvisionFeedback,
    Regulation,
    SearchHistory,
)
from data.exports import EXPORT_KINDS
from telemetry.insights.metrics import DEFAULT_WINDOW_DAYS

#: How old the newest good off-host backup may be before the panel calls it
#: stale.  The schedule is daily, so 26 hours allows one late run — a deploy
#: replacing the container while the timer fires costs a day — without letting
#: two consecutive misses pass as healthy.
BACKUP_STALE_AFTER_HOURS = 26


def edition_requests(limit: int = 25, days: int = DEFAULT_WINDOW_DAYS) -> list[dict[str, Any]]:
    """What visitors asked us to carry, newest first.

    Shown as rows rather than as counts because the text is free-form: "NBC
    2015", "the 1990 OBC" and "Alberta" are three different asks that no
    grouping key would combine correctly, and reading twenty of them is how
    the pattern actually becomes visible.
    """
    since = timezone.now() - timedelta(days=days)
    rows = (
        EditionRequest.objects
        .filter(created_at__gte=since)
        .order_by("-created_at")[:limit]
    )
    return [
        {
            "code_text": row.code_text,
            "email": row.email,
            # Read from the choices map rather than get_FOO_display() so
            # Pyright (no Django plugin) can see the attribute exists.
            "surface": dict(EditionRequest.Surface.choices).get(
                row.surface, row.surface
            ),
            "created_at": row.created_at,
        }
        for row in rows
    ]


def _feedback_target_url(
    row: ProvisionFeedback,
    *,
    regs_by_key: dict[tuple[str, str], int] | None = None,
) -> str:
    """A link back to what the reader was looking at, or "".

    Built from the stored natural key rather than from a saved URL string: the
    permalink shape is allowed to change, and a report filed last year should
    still open the right page after it does.  Returns "" rather than raising —
    a report whose edition has since been unloaded is still a report worth
    reading, and the queue must not 500 over a dead link.
    """
    if row.reg_id:
        # Regulation pages are addressed by row pk, and pk is exactly what a
        # reload replaces, so resolve the number to a row at read time.
        # code_name is a property, not a column, hence the Python-side match.
        if regs_by_key is not None:
            reg_pk = regs_by_key.get((row.reg_id, row.code_edition))
            return reverse("web:regulation_detail", args=[reg_pk]) if reg_pk is not None else ""
        for regulation in Regulation.objects.filter(
            reg_id=row.reg_id
        ).select_related("edition", "edition__code"):
            if regulation.edition.code_name == row.code_edition:
                return reverse("web:regulation_detail", args=[regulation.pk])
        return ""
    if row.version is None or not row.provision_id:
        return ""
    try:
        if row.division:
            return reverse(
                "web:provision_permalink",
                args=[row.code_edition, row.division, row.provision_id, row.version],
            )
        return reverse(
            "web:provision_permalink_no_division",
            args=[row.code_edition, row.provision_id, row.version],
        )
    except NoReverseMatch:
        return ""


def _feedback_dict(
    row: ProvisionFeedback,
    *,
    regs_by_key: dict[tuple[str, str], int] | None = None,
) -> dict[str, Any]:
    """One queue row, shaped for the template."""
    return {
        "id": row.pk,
        "note": row.note,
        "email": row.email,
        "target_ref": row.target_ref,
        "target_url": _feedback_target_url(row, regs_by_key=regs_by_key),
        "status": row.status,
        # Read from the choices map rather than get_FOO_display() so Pyright
        # (no Django plugin) can see the attribute exists.
        "status_label": dict(ProvisionFeedback.Status.choices).get(
            row.status, row.status
        ),
        "surface": dict(ProvisionFeedback.Surface.choices).get(
            row.surface, row.surface
        ),
        "created_at": row.created_at,
    }


def feedback_row(pk: int) -> dict[str, Any] | None:
    """One queue row by pk, for the status control's partial re-render."""
    row = ProvisionFeedback.objects.filter(pk=pk).first()
    return _feedback_dict(row) if row is not None else None


def feedback_reports(limit: int = 50, days: int = DEFAULT_WINDOW_DAYS) -> list[dict[str, Any]]:
    """Reader reports, untriaged first and newest first within that.

    Ordered by state before date on purpose.  The question this queue answers
    is "what have I not decided about yet", and a strict date order buries a
    week-old untriaged report under yesterday's resolved ones.

    Windowed like the other sections, with one exception: a report still in
    ``new`` is always listed, however old.  An unanswered report does not stop
    being unanswered because 90 days passed — that is precisely when it most
    needs to be visible.
    """
    since = timezone.now() - timedelta(days=days)
    rows = list(
        ProvisionFeedback.objects
        .filter(Q(created_at__gte=since) | Q(status=ProvisionFeedback.Status.NEW))
        .order_by(
            # Postgres sorts by the stored value, and "new" happens to sort
            # after "fixed" alphabetically, so order on a computed flag rather
            # than on the column.
            Case(
                When(status=ProvisionFeedback.Status.NEW, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            "-created_at",
        )[:limit]
    )
    reg_ids = {row.reg_id for row in rows if row.reg_id}
    regs_by_key: dict[tuple[str, str], int] = {}
    if reg_ids:
        regs_by_key = {
            (reg.reg_id, reg.edition.code_name): reg.pk
            for reg in Regulation.objects.filter(reg_id__in=reg_ids).select_related(
                "edition", "edition__code"
            )
        }
    return [_feedback_dict(row, regs_by_key=regs_by_key) for row in rows]


def export_counts(days: int = DEFAULT_WINDOW_DAYS) -> list[dict[str, Any]]:
    """How often each export was taken, in the window and all time.

    The reason all four exports shipped at once.  We could not guess which one
    a code consultant reaches for, and asking produces an opinion rather than
    a measurement — so this table is the measurement, and after sixty days an
    export nobody used is removed rather than defended.

    A kind with no rows still gets a row here, reading zero.  A missing line
    would be read as "not built yet", which is the opposite of the finding.

    The citation kinds are broken out by format for the same reason: a factum
    and a report body take different strings, and one of the two may turn out
    to be nobody's.
    """
    since = timezone.now() - timedelta(days=days)
    grouped = (
        EngagementEvent.objects
        .filter(event_type=EngagementEvent.EventType.EXPORT)
        .annotate(
            kind=KeyTextTransform("kind", "context"),
            fmt=KeyTextTransform("format", "context"),
        )
        .values("kind", "fmt")
        .annotate(
            total=Count("id"),
            window=Count("id", filter=Q(timestamp__gte=since)),
        )
    )
    kind_totals: dict[str, int] = {}
    kind_windows: dict[str, int] = {}
    citation_format_totals: dict[str, int] = {}
    citation_format_windows: dict[str, int] = {}
    for entry in grouped:
        kind = entry["kind"] or ""
        fmt = entry["fmt"] or ""
        kind_totals[kind] = kind_totals.get(kind, 0) + entry["total"]
        kind_windows[kind] = kind_windows.get(kind, 0) + entry["window"]
        if kind == "citation" and fmt:
            citation_format_totals[fmt] = (
                citation_format_totals.get(fmt, 0) + entry["total"]
            )
            citation_format_windows[fmt] = (
                citation_format_windows.get(fmt, 0) + entry["window"]
            )

    rows: list[dict[str, Any]] = []
    for kind, label, description in EXPORT_KINDS:
        row: dict[str, Any] = {
            "kind": kind,
            "label": label,
            "description": description,
            "window": kind_windows.get(kind, 0),
            "total": kind_totals.get(kind, 0),
            "formats": [],
        }
        if kind == "citation":
            row["formats"] = [
                {
                    "format": fmt,
                    "window": citation_format_windows.get(fmt, 0),
                    "total": citation_format_totals.get(fmt, 0),
                }
                for fmt in ("legal", "report", "reference")
            ]
        rows.append(row)
    return rows


def backup_state() -> dict[str, Any]:
    """When the off-host backup last worked, and whether that is recent enough.

    This is the record, not the alarm.  Nobody watches a dashboard at 07:00, so
    the alarm is the dead-man's switch that pings from the backup host.  What
    this answers is the question you have *after* something goes wrong: when did
    it last work, how big was it, and what did the failure say.

    Age is measured from the newest **succeeded upload**.  Three exclusions,
    each of which would otherwise let the panel read healthy while no off-host
    copy exists:

    * a failed run is not a backup, however recent its row;
    * a ``--dest`` drill uploads nothing, so a run of drills must not refresh
      the clock;
    * an empty table reads as stale, not as unknown — a backup that has never
      run and a backup whose history was lost are the same situation.
    """
    uploads = BackupRun.objects.filter(kind=BackupRun.Kind.UPLOAD)
    newest_good = uploads.filter(succeeded=True).order_by("-started_at").first()
    newest_any = BackupRun.objects.order_by("-started_at").first()

    age_hours: float | None = None
    if newest_good and newest_good.finished_at:
        delta = timezone.now() - newest_good.finished_at
        age_hours = delta.total_seconds() / 3600

    return {
        "last_good": newest_good,
        # Shown only when it is not the same row, so a healthy panel does not
        # carry a second timestamp that reads like a second backup.
        "last_attempt": newest_any if newest_any != newest_good else None,
        "age_hours": age_hours,
        "stale_after_hours": BACKUP_STALE_AFTER_HOURS,
        "is_stale": age_hours is None or age_hours > BACKUP_STALE_AFTER_HOURS,
        "failures_recent": uploads.filter(succeeded=False).count(),
    }


def top_queries(limit: int = 15, days: int = DEFAULT_WINDOW_DAYS) -> list[dict[str, Any]]:
    """The most-repeated search text in the window.

    Not a vanity number: this is free keyword research from real visitors, and
    it is the shortest path from "someone searched for X" to a page that ranks
    for X.
    """
    since = timezone.now() - timedelta(days=days)
    rows = (
        SearchHistory.objects
        .filter(timestamp__gte=since)
        .values("query")
        .annotate(n=Count("id"))
        .order_by("-n", "query")[:limit]
    )
    return [{"query": row["query"], "count": row["n"]} for row in rows]
