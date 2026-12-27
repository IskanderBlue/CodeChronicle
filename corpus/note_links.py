"""Links in a version note: a reference to a provision, often of another edition.

A note is plain text.  CCM marks a reference in it with an item of ``links``: the
place of the words, and the provision version that they name (contract
§``versions[].notes``).  ``cross_references[]`` cannot do this, because its records
stay inside one edition.

The target is found when the page renders, not when the edition loads, so the
editions can load in any order.  A target that is not in the database (the other
edition is not loaded) leaves the words as plain text.
"""

from __future__ import annotations

from typing import Any

from django.utils.html import escape, format_html
from django.utils.safestring import SafeString, mark_safe

from core.models import CodeEditionProvisionVersion
from corpus.cross_refs import window_title
from corpus.permalinks import provision_permalink_url


def linked_note_text(note: dict[str, Any], version: Any) -> SafeString:
    """The escaped text of *note*, a note of *version*, with its references as links."""
    text = note["text"]
    parts: list[str] = []
    cursor = 0
    for link in sorted(note.get("links") or [], key=lambda item: item["start"]):
        if link["start"] < cursor:
            continue
        parts.append(escape(text[cursor:link["start"]]))
        parts.append(_anchor(link, text[link["start"]:link["end"]], version))
        cursor = link["end"]
    parts.append(escape(text[cursor:]))
    return mark_safe("".join(parts))  # noqa: S308 — each part is escaped above


def _anchor(link: dict[str, Any], words: str, version: CodeEditionProvisionVersion) -> str:
    """*words* as a permalink to the target of *link*, or as plain text when it is not loaded."""
    target = (
        CodeEditionProvisionVersion.objects
        .filter(
            provision__edition__code_id=version.provision.edition.code_id,
            provision__edition__edition_id=link["edition"],
            provision__provision_id=link["provision_id"],
            provision__division=link["division"],
            version=link["version"],
            effective_date=link["effective_date"],
        )
        .select_related("provision__edition__code")
        .first()
    )
    if target is None:
        return escape(words)
    provision = target.provision
    place = f"{link['table_id'].replace('Table-', 'Table ')} in {provision.provision_id}" if link["table_id"] else provision.provision_id
    window = window_title({
        "version": target.version,
        "effective_date": target.effective_date,
        "ineffective_date": target.ineffective_date,
    })
    return format_html(
        '<a href="{}" class="cross-ref ui-cite" data-cross-ref="{}" title="{}">{}</a>',
        provision_permalink_url(
            provision.edition.code_name, provision.division, provision.provision_id, target.version,
        ),
        provision.provision_id,
        f"{provision.edition.code_name} {place} — {window}",
        words,
    )
