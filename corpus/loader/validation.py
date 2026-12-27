"""Date parsing and CCM payload contract checks for the edition loader."""

from datetime import date
from typing import Any

from django.core.management.base import CommandError

from core.models import RegClause, Regulation, TextPart
from corpus.permits import KINDS

# The keys of every ``regulations[]`` entry (CCM ``contract.edition.Regulation``).
# Two keys are optional: ``assets`` (CCM writes it only when the e-Laws filing
# has images) and ``source_citation`` (only for a print with no online copy).
_REGULATION_KEYS = (
    "reg_id", "role", "amends", "filed_date", "effective_date", "source_doc",
    "source_url", "source_kind", "reg_clauses", "notes", "commencement",
)

#: The keys of a ``transition_rules[]`` record that each record has.
_RULE_KEYS = frozenset({
    "rule_id", "article_ref", "subsection", "title", "cutoff_date", "as_read_on", "scope",
    "prior_kind", "prior_law", "targets", "exclusions", "exceptions", "provision_quote",
})
#: The conditions.  An absent key means that the rule does not have the condition.
_RULE_CONDITIONS = frozenset({
    "permits", "permit_issued_before", "application_before",
    "application_drawings_complete_before", "application_under_earlier_text",
    "construction_start_months", "construction_start_by",
})
#: The other keys that a record can have.
_RULE_OPTIONAL_KEYS = frozenset({"reg_clause_ref", "amending_regulation", "revoked_only"})


def parse_loader_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value)


def require_loader_date(value: str | None, field: str) -> date:
    if not value:
        raise ValueError(f"Missing required date field: {field}")
    return date.fromisoformat(value)


def text_change_fields(row: dict[str, Any], where: str) -> dict[str, list[str] | None]:
    """The fields ``changed`` and ``changed_unknown`` of a version or a mapping row.

    A row without them says that nobody compared the texts.  That is not an
    empty list, which says that nothing changed.
    """
    fields: dict[str, list[str] | None] = {
        key: row.get(key) for key in ("changed", "changed_unknown")
    }
    lists = [parts for parts in fields.values() if parts is not None]
    if not lists:
        return fields
    parts = [part for found in lists for part in found]
    if len(lists) != 2 or len(set(parts)) != len(parts) or not set(parts) <= set(TextPart.values):
        raise CommandError(
            f"{where}: changed and changed_unknown must both be lists of "
            f"{', '.join(TextPart.values)}, with each value one time; got {fields}"
        )
    return fields


def check_rule_keys(rule_id: str, rule: dict[str, Any]) -> None:
    """Raise on a key that this loader does not know.

    An absent condition means "no condition".  So a file with an older or a
    newer name for a condition would load as a rule with fewer conditions, and
    the product would then give a wrong answer about a permit.
    """
    unknown = rule.keys() - _RULE_KEYS - _RULE_CONDITIONS - _RULE_OPTIONAL_KEYS
    if unknown:
        raise CommandError(f"Transition rule {rule_id!r} has unknown keys: {sorted(unknown)}.")
    missing = _RULE_KEYS - rule.keys()
    if missing:
        raise CommandError(f"Transition rule {rule_id!r} has no {sorted(missing)}.")
    empty = [key for key in sorted(_RULE_CONDITIONS & rule.keys()) if not rule[key]]
    if empty:
        raise CommandError(
            f"Transition rule {rule_id!r} has an empty condition {empty}; "
            "a rule without the condition must not have the key."
        )
    permits = set(rule.get("permits", []))
    if permits - set(KINDS):
        raise CommandError(
            f"Transition rule {rule_id!r} has unknown permits: {sorted(permits - set(KINDS))}."
        )
    tests_permit = bool({"permit_issued_before", "application_before"} & rule.keys())
    if bool(permits) != tests_permit:
        raise CommandError(
            f"Transition rule {rule_id!r}: permits and the dates of the permit do not agree."
        )


def check_regulation(reg_data: dict[str, Any]) -> None:
    """Raise ``CommandError`` when a ``regulations[]`` entry breaks the contract.

    A missing key or an empty source is an edition that CCM built before the
    contract changed, or a CCM defect; a load with a default would hide the
    loss of the source link and the page images.
    """
    reg_id = reg_data.get("reg_id")
    missing = [key for key in _REGULATION_KEYS if key not in reg_data]
    if missing:
        raise CommandError(f"Regulation {reg_id!r} has no {', '.join(missing)}.")
    if reg_data["role"] not in Regulation.Role.values:
        raise CommandError(f"Regulation {reg_id!r} has the unknown role {reg_data['role']!r}.")
    # A print that only the archive holds has a citation, and no online copy.
    source = (
        "source_citation"
        if reg_data["source_kind"] == Regulation.SourceKind.ARCHIVES_ONTARIO
        else "source_url"
    )
    for key in ("source_doc", source):
        if not reg_data.get(key):
            raise CommandError(f"Regulation {reg_id!r} has an empty {key}.")
    if reg_data["source_kind"] not in Regulation.SourceKind.values:
        raise CommandError(
            f"Regulation {reg_id!r} has the unknown source_kind {reg_data['source_kind']!r}."
        )
    is_full_text = reg_data["role"] in (Regulation.Role.BASE, Regulation.Role.REVISION)
    if is_full_text != (reg_data["amends"] is None):
        raise CommandError(
            f"Regulation {reg_id!r}: amends must be null for the base regulation "
            f"and a revision only (role {reg_data['role']!r}, amends {reg_data['amends']!r})."
        )
    if not isinstance(reg_data["commencement"], list):
        raise CommandError(f"Regulation {reg_id!r}: commencement must be a list.")


def out_of_scope_reason(reg_id: str, reg_clause: dict[str, Any]) -> str:
    """The reason of a clause that changes no provision; empty for each other clause."""
    reason = reg_clause.get("out_of_scope_reason") or ""
    if reason and reason not in RegClause.OutOfScopeReason.values:
        raise CommandError(
            f"Regulation {reg_id!r} cl. {reg_clause['reg_clause_id']}: "
            f"unknown out_of_scope_reason {reason!r}."
        )
    return reason


def asset_fields(asset_data: dict[str, Any]) -> dict[str, Any] | None:
    """Read the five manifest keys both asset scopes share.

    CCM emits the same shape under ``regulations[]`` and under
    ``provisions[].versions[]`` (contract §``provisions[].versions[].assets[]``),
    so one reader serves both and the two cannot drift.  Returns ``None`` for
    an entry with no ``path``: without it there is nothing to publish or check.
    """
    path = asset_data.get("path")
    if not path:
        return None
    return {
        "path": path,
        "original_url": asset_data.get("original_url", ""),
        "sha256": asset_data.get("sha256", ""),
        "byte_size": asset_data.get("bytes"),
        "content_type": asset_data.get("content_type", ""),
    }


def max_concurrent_in_force(intervals: list[tuple[date, date | None]]) -> int:
    """Largest number of versions in force on any single day.

    Each interval is ``[effective_date, ineffective_date)`` — half-open, matching
    the in-force search filter (a version is in force on ``d`` iff
    ``effective_date <= d < ineffective_date``).  An ``ineffective_date`` of
    ``None`` means open-ended.  At a shared boundary the ending interval is
    already out of force, so end events (-1) must be processed before start
    events (+1); sorting the ``(date, delta)`` tuples does that since -1 < 1.
    """
    events: list[tuple[date, int]] = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end or date.max, -1))
    events.sort()

    depth = 0
    peak = 0
    for _, delta in events:
        depth += delta
        peak = max(peak, depth)
    return peak
