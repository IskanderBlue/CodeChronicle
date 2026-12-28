"""Within-edition cross-references: anchoring, inline linking, cite lists.

CCM ships :class:`~core.models.ProvisionCrossReference` records naming a
citation's text, its resolved target version(s), and **where it sits** —
``container`` (the version body, or a table's html / notes) plus ``start`` /
``end`` character offsets into that string.  Rendering a citation is then
"slice, wrap": :func:`linkify` needs no matching at all.

One wrinkle the spans make explicit rather than hide: a span may contain
markup, because the printed citation straddles a block boundary
(``…in Section</p><p>9.38.``).  Those anchor as one link per text run inside
the span (:func:`_span_runs`) rather than being dropped.

**Pre-span payloads.**  Editions built before CCM shipped spans carry only
``surface_text``, so the load derives a position instead: :func:`locate_surfaces`
finds each surface's occurrences (longest-first, claimed spans masked, tag
spans excluded) and :func:`assign_occurrences` pins each record to one.  That
path is a fallback, and a lossy one — it is blind to the ~1.5% of citations
whose text doesn't occur literally, and to the handful of surfaces that also
appear as *external* citations the detector deliberately excluded.  It exists
so a payload already on disk still links; it goes away when the editions
rebuild.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Sequence

from django.db.models import prefetch_related_objects

from core.models import (
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    ProvisionCrossReference,
    ProvisionVersionTable,
    natural_provision_key,
)
from corpus.cross_ref_render import (
    assign_occurrences,
    linkify,
    locate_surfaces,
    provision_url,
    render_citation,
    slice_url,
    target_on,
    targets_on,
    window_title,
)
from corpus.permalinks import provision_permalink_url

__all__ = [
    "annotate_tables",
    "annotate_versions",
    "assign_occurrences",
    "cited_by",
    "cited_by_map",
    "cites",
    "in_container",
    "linkify",
    "locate_surfaces",
    "render_citation",
    "stamp_provision_titles",
    "target_on",
    "window_title",
]

def cites(
    records: Iterable[ProvisionCrossReference],
    code_name: str,
    *,
    on_date: date | None = None,
    stamp_titles: bool = True,
) -> list[dict[str, Any]]:
    """Outbound citations, deduplicated by target provision.

    The list form of the same records the inline links use — the only
    cross-reference affordance available on a version rendered as page images
    (OBC 1997's scanned base versions), where there is no html to link into.
    """
    rows: dict[str, dict[str, Any]] = {}
    for record in records:
        provision = record.to_provision
        if provision is None:
            continue
        slice_ = target_on(record, on_date) or (record.targets or [None])[-1]
        if slice_ is None:
            continue
        key = f"{provision.division}|{provision.provision_id}"
        rows.setdefault(key, {
            "provision_id": provision.provision_id,
            "division": provision.division,
            "surface_text": record.surface_text,
            "url": slice_url(record, slice_, code_name),
            "title": window_title(slice_),
            "note": record.note,
            "provision_pk": provision.pk,
            "version": slice_["version"],
            "alternates": _alternate_rows(record, code_name, on_date),
        })
    out = list(rows.values())
    if stamp_titles:
        stamp_provision_titles(out)
    return out


def _version_titles(
    pairs: Iterable[tuple[int, int]],
) -> dict[tuple[int, int], str]:
    """Provision title for each ``(provision pk, version)`` pair, in one query.

    Keyed by the pair, not by the provision, because a title can change
    between versions: a link must name the title of the version it points at,
    never the provision's latest title.  Untitled versions are left out, so a
    caller's ``.get`` falls back to the id on its own.
    """
    wanted = set(pairs)
    if not wanted:
        return {}
    return {
        (provision_pk, version): title
        for provision_pk, version, title in (
            CodeEditionProvisionVersion.objects
            .filter(provision_id__in={pk for pk, _ in wanted})
            .values_list("provision_id", "version", "title")
        )
        if title and (provision_pk, version) in wanted
    }


def stamp_provision_titles(rows: list[dict[str, Any]]) -> None:
    """Fill ``provision_title`` on each row and its alternates, in one query.

    The lists name provisions other than the one being read, so the link text
    carries the title (``tasks/c-lineage-anchor-text.md``).  Stamped after the
    rows are built rather than inside the loop: one query for the whole list.
    """
    targets = [r for row in rows for r in (row, *row.get("alternates", ()))]
    titles = _version_titles((r["provision_pk"], r["version"]) for r in targets)
    for row in targets:
        row["provision_title"] = titles.get((row["provision_pk"], row["version"]), "")


def _alternate_rows(
    record: ProvisionCrossReference,
    code_name: str,
    on_date: date | None,
) -> list[dict[str, Any]]:
    """The intended-reading rows for a ``cites`` entry (image-only fallback)."""
    if record.pk is None:
        return []
    out: list[dict[str, Any]] = []
    for alt in record.alternates.all():
        provision = alt.to_provision
        targets = alt.targets or []
        if provision is None or not targets:
            continue
        slice_ = targets_on(targets, on_date) or targets[-1]
        url = provision_url(provision, slice_, code_name)
        if url is None:
            continue
        out.append({
            "provision_id": provision.provision_id,
            "division": provision.division,
            "url": url,
            "title": window_title(slice_),
            "provision_pk": provision.pk,
            "version": slice_["version"],
        })
    return out


def in_container(
    records: Iterable[ProvisionCrossReference],
    container: str,
    table_id: str = "",
) -> list[ProvisionCrossReference]:
    """The records whose spans index the named emitted string.

    A version body, a table's html, and that table's notes are three separately
    emitted strings; a record's offsets index exactly one of them.
    """
    return [
        r for r in records
        if r.container == container and (not table_id or r.table_id == table_id)
    ]


def annotate_tables(
    tables: Iterable[ProvisionVersionTable],
    records: Iterable[ProvisionCrossReference],
    code_name: str,
    *,
    on_date: date | None = None,
    fan_out: bool = False,
) -> None:
    """Attach ``linked_html`` / ``linked_notes`` to each table, in place."""
    rows = list(records)
    for table in tables:
        table.linked_html = linkify(
            table.html,
            in_container(
                rows, ProvisionCrossReference.Container.TABLE, table.table_id
            ),
            code_name, on_date=on_date, fan_out=fan_out,
        )
        table.linked_notes = linkify(
            table.notes,
            in_container(
                rows, ProvisionCrossReference.Container.NOTE, table.table_id
            ),
            code_name, on_date=on_date, fan_out=fan_out,
        )


def annotate_versions(
    versions: Sequence[CodeEditionProvisionVersion],
    code_name: str,
    *,
    on_date: date | None = None,
    fan_out: bool = False,
) -> None:
    """Attach ``linked_html`` and ``cross_ref_cites`` to each version (and
    ``linked_html`` / ``linked_notes`` to its tables), in place.

    One query for the whole page.  The search path doesn't use this — it warms
    ``cross_references__to_provision`` in the result prefetch instead (see
    ``search.engine.orchestration``) and formats from that cache.
    """
    if not versions:
        return
    # The template reads ``tables`` after this.  Without a prefetch it gets new
    # rows from the database, which do not have the links made below.
    prefetch_related_objects(versions, "tables")
    records = (
        ProvisionCrossReference.objects
        .filter(from_version__in=versions)
        .select_related("to_provision")
        .prefetch_related("alternates__to_provision")
    )
    by_version: dict[int, list[ProvisionCrossReference]] = {}
    for record in records:
        by_version.setdefault(record.from_version_id, []).append(record)

    all_cites: list[dict[str, Any]] = []
    for version in versions:
        rows = by_version.get(version.pk, [])
        version.linked_html = linkify(
            version.html,
            in_container(rows, ProvisionCrossReference.Container.BODY),
            code_name, on_date=on_date, fan_out=fan_out,
        )
        version.cross_ref_cites = cites(
            rows, code_name, on_date=on_date, stamp_titles=False,
        )
        all_cites.extend(version.cross_ref_cites)
        annotate_tables(
            version.tables.all(), rows, code_name,
            on_date=on_date, fan_out=fan_out,
        )
    if all_cites:
        stamp_provision_titles(all_cites)


def cited_by(
    version: CodeEditionProvisionVersion,
    provision: CodeEditionProvision,
    code_name: str,
) -> list[dict[str, Any]]:
    """Provision versions citing ``provision`` whose window overlaps ``version``.

    The fan-in is the half of this data the printed code and e-Laws do not
    carry: 947 distinct provisions are cited somewhere in OBC 2006.  Restricted
    to citing versions in force alongside the one on screen, so the panel
    answers "who pointed here *then*", not "ever".

    One query; deduplicated per citing provision-version.
    """
    records = (
        ProvisionCrossReference.objects
        .filter(to_provision=provision)
        .select_related("from_version__provision")
        .only(
            "to_provision_id",
            "surface_text",
            "from_version__id",
            "from_version__version",
            "from_version__title",
            "from_version__effective_date",
            "from_version__ineffective_date",
            "from_version__provision__division",
            "from_version__provision__provision_id",
        )
    )
    return _cited_by_rows(records, version, code_name)


def cited_by_map(
    versions: Sequence[CodeEditionProvisionVersion],
) -> dict[int, list[dict[str, Any]]]:
    """:func:`cited_by` for a whole result set — one query, keyed by version pk.

    The search page shows many provisions at once, so the fan-in is fetched in
    a single ``to_provision__in`` query rather than per result.  Each version's
    rows are still filtered to the citing versions in force alongside *it*.
    """
    if not versions:
        return {}
    by_provision: dict[int, list[ProvisionCrossReference]] = {}
    records = (
        ProvisionCrossReference.objects
        .filter(to_provision_id__in={v.provision_id for v in versions})
        .select_related("from_version__provision")
        .only(
            "to_provision_id",
            "surface_text",
            "from_version__id",
            "from_version__version",
            "from_version__title",
            "from_version__effective_date",
            "from_version__ineffective_date",
            "from_version__provision__division",
            "from_version__provision__provision_id",
        )
    )
    for record in records:
        by_provision.setdefault(record.to_provision_id or 0, []).append(record)

    return {
        version.pk: _cited_by_rows(
            by_provision.get(version.provision_id, []),
            version,
            version.provision.edition.code_name,
        )
        for version in versions
    }


def _cited_by_rows(
    records: Iterable[ProvisionCrossReference],
    version: CodeEditionProvisionVersion,
    code_name: str,
) -> list[dict[str, Any]]:
    rows: dict[tuple[Any, ...], dict[str, Any]] = {}
    for record in records:
        citing = record.from_version
        if not citing.overlaps(version):
            continue
        key = (
            citing.provision.division,
            natural_provision_key(citing.provision.provision_id),
            citing.version,
        )
        if key in rows:
            continue
        rows[key] = {
            "provision_id": citing.provision.provision_id,
            "division": citing.provision.division,
            "version": citing.version,
            "version_label": f"v{citing.version}",
            "title": f"cites “{record.surface_text}”",
            # The citing provision is a *different* provision, so its title
            # belongs in the link text — see tasks/c-lineage-anchor-text.md.
            # Free here: ``from_version`` is already selected.
            "provision_title": citing.title,
            "surface_text": record.surface_text,
            "url": provision_permalink_url(
                code_name,
                citing.provision.division,
                citing.provision.provision_id,
                citing.version,
            ),
        }
    return [rows[key] for key in sorted(rows)]
