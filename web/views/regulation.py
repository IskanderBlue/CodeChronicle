"""Regulation detail, edition contents, and amendment-chain views."""

import re
from datetime import date
from typing import Any

from django.db.models import Count, Exists, OuterRef, Prefetch
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render

from accounts.access import edition_allowed
from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EngagementEvent,
    ProvisionVersionTable,
    Regulation,
    natural_provision_key,
)
from corpus.permalinks import edition_contents_url, provision_permalink_url
from corpus.seo import TITLE_SUFFIX, last_governed_day, regulation_jsonld, site_origin
from data.part_applicability import part_of
from shared.dates import parse_iso_date
from telemetry.attribution import (
    crown_years_for_provisions,
    crown_years_for_regulations,
)
from telemetry.events import record_event
from web.http_cache import corpus_conditional
from web.views.provenance import (
    edition_roots,
    locked_edition_response,
    provenance_result,
)
from web.views.provision_permalink import provision_permalink, provision_text
from web.views.regulation_targets import (
    preload_clause_target_lookups,
    reg_clause_targets,
)

__all__ = [
    "edition_chain",
    "edition_contents",
    "locked_edition_response",
    "numbered_address_gone",
    "provenance_result",
    "provision_permalink",
    "provision_text",
    "regulation_detail",
]


def numbered_address_gone(_request: HttpRequest, pk: int) -> HttpResponse:
    """The old address of a regulation or a chain, which named a database row.

    410 and not a redirect: a load replaced the rows, so the number does not
    say which page it meant.  Text only, because a crawler asks and a page of
    the site reads the database.
    """
    return HttpResponse(
        "This address is no longer in use. Search for the regulation by its "
        "number at /search/.\n",
        status=410,
        content_type="text/plain; charset=utf-8",
    )


def _edition_or_404(code_edition: str) -> CodeEdition:
    """The edition that ``OBC_2006`` names, the form that the permalinks use."""
    if "_" not in code_edition:
        raise Http404("Unknown edition")
    system_code, edition_id = code_edition.split("_", 1)
    return get_object_or_404(
        CodeEdition.objects.select_related("code"),
        code__code=system_code,
        edition_id=edition_id,
    )


def _sibling_editions(edition: CodeEdition) -> list[CodeEdition]:
    """Every edition of the same code that a reader can actually open.

    Loaded editions only.  The corpus carries a placeholder row for each
    consolidation of an edition (``OBC 2006_v07`` and some sixty more) and a
    row for every code we intend to hold but do not yet — all of them with
    zero provisions.  A pager offering those would be a list of empty rooms,
    so the test is whether the edition has any structure, which is the same
    thing as whether it can be navigated.
    """
    return list(
        CodeEdition.objects
        .select_related("code")
        .filter(
            Exists(CodeEditionProvision.objects.filter(edition_id=OuterRef("pk"))),
            code=edition.code,
        )
        .order_by("effective_date")
    )


_TABLE_REF_RE = re.compile(r"^Table-", re.IGNORECASE)
_APPENDIX_TABLE_RE = re.compile(r"^[A-Za-z]-")


def _is_appendix_table(label: str) -> bool:
    """An appendix table ref (``Table-A-10``) — a ``Table-`` whose body is a
    letter-dash form, not a numeric article address."""
    return bool(_TABLE_REF_RE.match(label)) and bool(
        _APPENDIX_TABLE_RE.match(label[len("Table-"):])
    )


def _format_table_label(table_id: str) -> str:
    """Display form of an appendix table id: ``Table-A-10`` → ``Table A-10``."""
    return f"Table {table_id[len('Table-'):]}" if _TABLE_REF_RE.match(table_id) else table_id


def _reduce_provision_ref(raw: str) -> str:
    """Reduce a commencement provision ref to the provision it lives in.

    Refs arrive at whatever granularity the amending clause operated, since
    they're the clauses' resolved targets — a sentence/clause/subclause
    (``4.2.1.1.(1)(b)``), a whole article (``3.1.4.2.``), or a numbered table
    (``Table-11.2.1.1.B.``).  Permalinks exist only at the article level, so
    everything collapses to its containing article:

    - Sentence/clause/subclause: drop everything from the first ``(``.
    - Table ``Table-<article>[.<letter>.]``: strip the ``Table-`` prefix and
      keep the first four dotted segments — the article the table hangs off.
      Its trailing table-letter (``.B.``, ``.D/E.``) is a fifth segment that
      names *which* table on that article and isn't part of the address.
      The 4th segment may carry a letter (``3.3.2.8A.``) — that stays.

    Appendix tables (``Table-A-10``) carry no article address, so they're
    handled separately — :func:`_is_appendix_table` routes them to a
    ``ProvisionVersionTable`` lookup (the link lives on the provision side).
    """
    if _TABLE_REF_RE.match(raw):
        body = raw[len("Table-"):]
        if _APPENDIX_TABLE_RE.match(body):
            return raw
        segments = [s for s in body.split(".") if s]
        article = ".".join(segments[:4])
        return f"{article}." if article else raw
    return raw.split("(", 1)[0].strip()


def _commencement_schedule(
    regulation: Regulation,
) -> list[dict[str, Any]]:
    """Shape ``Regulation.commencement`` into display rows — one per parsed
    commencement record, sorted by in-force date (default first).

    A regulation's blanket ``effective_date`` is only its *default*
    commencement; Ontario regs routinely stagger later in-force dates for
    specific provisions.  Each record's ``resolved_provisions`` is a list of
    ``"<provision_id>|<division>"`` refs (bare-letter division per
    reference_division_format) — the *targets* of the amending clauses the
    commencement subsection names, at whatever granularity each clause
    operated.  We split them into:

    - ``provisions`` — sentence/clause/article/numbered-table refs reduced to
      their containing article (:func:`_reduce_provision_ref`), **deduped by
      provision** (one clause can touch a sentence five times; O. Reg. 88/19
      defers 441 raw refs that collapse to far fewer articles).
    - ``tables`` — appendix tables (``Table-A-10``), which have no article
      address of their own; each links to the provision(s) that *own* it,
      resolved on the provision side via ``ProvisionVersionTable``.

    Both link to the version in force on the record's date — the version the
    deferral brings into effect.  The template renders this schedule only
    when it carries a staggered (non-default) date.
    """
    code_name = regulation.edition.code_name
    rows: list[dict[str, Any]] = []
    for rec in regulation.commencement or []:
        provisions: list[dict[str, Any]] = []
        tables: list[dict[str, Any]] = []
        seen_provisions: set[tuple[str, str]] = set()
        seen_tables: set[str] = set()
        for ref in rec.get("resolved_provisions") or []:
            label, _, division = str(ref).partition("|")
            if _is_appendix_table(label):
                if label in seen_tables:
                    continue
                seen_tables.add(label)
                tables.append({
                    "table_id": label,
                    "label": _format_table_label(label),
                    "division": division,
                    "owners": [],
                })
                continue
            provision_id = _reduce_provision_ref(label)
            key = (division, provision_id)
            if key in seen_provisions:
                continue
            seen_provisions.add(key)
            provisions.append({
                "provision_id": provision_id,
                "division": division,
                "url": None,
            })
        tables.sort(key=lambda t: natural_provision_key(t["table_id"]))
        rows.append({
            "date": parse_iso_date(rec.get("effective_date")),
            "is_default": bool(rec.get("is_default")),
            "reg_clause": rec.get("reg_clause", ""),
            "text": rec.get("commencement_reg_clause", ""),
            "provisions": provisions,
            "tables": tables,
            "affected_count": len(provisions) + len(tables),
        })
    _link_commencement_provisions(regulation, code_name, rows)
    for row in rows:
        row["provision_groups"] = _group_provisions(row["provisions"], row["tables"])
    rows.sort(key=lambda r: (r["date"] or date.min, not r["is_default"]))
    return rows


# Appendix tables (``Table-A-<n>``) carry no Part in their id, but in the OBC
# they're all Part 9 housing tables — so they're grouped under their
# division's Part 9 alongside the Part 9 provisions.
_APPENDIX_TABLE_PART = 9


def _group_provisions(
    provisions: list[dict[str, Any]],
    tables: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Group the (already-linked) provisions and appendix tables by Division
    then Part so a large deferral (O. Reg. 191/14 defers 156) reads as a few
    labelled blocks the template can flow through columns, rather than one
    undifferentiated blob.

    Grouping by ``(division, part)`` also fixes cross-division interleaving:
    a flat natural sort on ``provision_id`` alone would sort ``1.1.2.1.`` (Div
    A) next to ``1.3.1.1.`` (Div B).  Appendix tables join their division's
    Part 9 bucket (see ``_APPENDIX_TABLE_PART``).  Within each block,
    provisions are natural-sorted and the tables follow.
    """
    buckets: dict[tuple[str, int | None], dict[str, list[dict[str, Any]]]] = {}

    def _bucket(division: str, part: int | None) -> dict[str, list[dict[str, Any]]]:
        return buckets.setdefault(
            (division, part), {"provisions": [], "tables": []}
        )

    for p in provisions:
        _bucket(p["division"], part_of(p["provision_id"]))["provisions"].append(p)
    for t in tables or []:
        _bucket(t["division"], _APPENDIX_TABLE_PART)["tables"].append(t)

    def _group_key(key: tuple[str, int | None]) -> tuple[str, int]:
        division, part = key
        # Parts in number order; an id with no Part sorts after all of them.
        return (division, part if part is not None else 1_000_000)

    groups: list[dict[str, Any]] = []
    for division, part in sorted(buckets, key=_group_key):
        if division and part is not None:
            group_label = f"Div {division} · Part {part}"
        elif part is not None:
            group_label = f"Part {part}"
        elif division:
            group_label = f"Div {division}"
        else:
            group_label = "Other"
        bucket = buckets[(division, part)]
        groups.append({
            "label": group_label,
            "provisions": sorted(
                bucket["provisions"], key=lambda p: natural_provision_key(p["provision_id"])
            ),
            "tables": sorted(
                bucket["tables"], key=lambda t: natural_provision_key(t["table_id"])
            ),
        })
    return groups


def _dated_provision_url(
    provision: CodeEditionProvision, day: date | None, code_name: str
) -> str:
    """Permalink for ``provision`` as it reads on ``day`` — the version in
    force then, falling back to the earliest."""
    versions = sorted(provision.versions.all(), key=lambda v: v.version)
    chosen = next(
        (v for v in versions if day and v.in_force_on(day)), versions[0]
    )
    return provision_permalink_url(
        code_name, provision.division, provision.provision_id, chosen.version
    )


def _link_commencement_provisions(
    regulation: Regulation, code_name: str, rows: list[dict[str, Any]]
) -> None:
    """Fill in each schedule entry's permalink(s) in place.

    Two batched lookups for the whole schedule (88/19 defers hundreds):

    - **Provisions** — one ``provision_id__in`` query; each links to the
      version in force on its record's date.  A ref resolving to no
      provision/version keeps ``url=None``.
    - **Appendix tables** — one ``ProvisionVersionTable`` query keyed by
      ``table_id``; the link lives on the provision side, so a table can own
      several provisions (``Table-A-12`` → four).  Each owner is listed as a
      dated permalink.
    """
    prov_keys = {
        (p["division"], p["provision_id"])
        for row in rows for p in row["provisions"] if p["provision_id"]
    }
    lookup: dict[tuple[str, str], CodeEditionProvision] = {}
    _light_versions = CodeEditionProvisionVersion.objects.only(
        "id", "provision_id", "version", "title", "effective_date", "ineffective_date"
    )
    if prov_keys:
        provisions = CodeEditionProvision.objects.filter(
            edition=regulation.edition,
            provision_id__in={pid for _, pid in prov_keys},
        ).prefetch_related(Prefetch("versions", queryset=_light_versions))
        lookup = {(p.division, p.provision_id): p for p in provisions}

    # Appendix-table owners: table_id → distinct owning provisions.
    table_ids = {t["table_id"] for row in rows for t in row["tables"]}
    owners_by_table: dict[str, dict[int, CodeEditionProvision]] = {}
    if table_ids:
        pvts = (
            ProvisionVersionTable.objects.filter(
                version__provision__edition=regulation.edition,
                table_id__in=table_ids,
            )
            .select_related("version__provision")
            .only("table_id", "version__id", "version__provision__id", "version__provision__provision_id", "version__provision__division")
            .prefetch_related(Prefetch("version__provision__versions", queryset=_light_versions))
        )
        for pvt in pvts:
            prov = pvt.version.provision
            owners_by_table.setdefault(pvt.table_id, {})[prov.pk] = prov

    for row in rows:
        day = row["date"]
        for p in row["provisions"]:
            matched = lookup.get((p["division"], p["provision_id"]))
            if matched is not None:
                p["url"] = _dated_provision_url(matched, day, code_name)
        for t in row["tables"]:
            owners = owners_by_table.get(t["table_id"], {}).values()
            t["owners"] = [
                {
                    "provision_id": prov.provision_id,
                    "division": prov.division,
                    "url": _dated_provision_url(prov, day, code_name),
                }
                for prov in sorted(
                    owners, key=lambda pr: natural_provision_key(pr.provision_id)
                )
            ]


@corpus_conditional
def regulation_detail(request: HttpRequest, reg_id: str) -> HttpResponse:
    """Show a single regulation with all its clauses."""
    regulation = get_object_or_404(
        Regulation.objects.select_related("edition__code", "amends"),
        reg_id=reg_id,
    )
    if not edition_allowed(request.user, regulation.edition.code_name):
        return locked_edition_response(
            request, regulation.edition, surface="regulation_detail"
        )
    # ``reg_clause_id`` is a CharField, so a DB ``order_by`` is lexicographic
    # (1, 10, 11, 2, 3, …).  Re-sort in Python on the natural key so clauses
    # read in numeric order (1, 2, 3, …, 10, 11, …) — the order a reader
    # expects and the order the index nav mirrors.
    reg_clauses = sorted(
        regulation.reg_clauses.select_related("regulation__edition__code")
        .prefetch_related(
            Prefetch(
                "contributed_to_versions",
                queryset=CodeEditionProvisionVersion.objects.select_related(
                    "provision__edition__code"
                ).only(
                    "id",
                    "provision_id",
                    "version",
                    "title",
                    "effective_date",
                    "ineffective_date",
                    "provision__id",
                    "provision__provision_id",
                    "provision__division",
                    "provision__level",
                    "provision__edition__id",
                    "provision__edition__edition_id",
                    "provision__edition__code__id",
                    "provision__edition__code__code",
                ),
            )
        ),
        key=lambda c: natural_provision_key(c.reg_clause_id),
    )
    # Annotate each clause with the full list of provisions it affects
    # (resolved server-side so the template stays logic-free).  See
    # reg_clause_targets: all targets, natural-ordered, indented as a hierarchy.
    # Also flag staggered commencement — a clause whose own effective_date
    # is later than the regulation's blanket date — so the template can mark
    # it without a date comparison of its own.
    regulations_by_id, provisions_by_id = preload_clause_target_lookups(
        regulation, reg_clauses
    )
    for reg_clause in reg_clauses:
        reg_clause.targets = reg_clause_targets(  # type: ignore[attr-defined]
            reg_clause,
            regulations_by_id=regulations_by_id,
            provisions_by_id=provisions_by_id,
        )
        reg_clause.is_staggered = bool(  # type: ignore[attr-defined]
            reg_clause.effective_date
            and reg_clause.effective_date != regulation.effective_date
        )

    commencement = _commencement_schedule(regulation)
    has_staggered_commencement = any(not row["is_default"] for row in commencement)
    # Engagement: a user landed on this regulation's detail page.  Non-fatal.
    record_event(
        request,
        event_type=EngagementEvent.EventType.REGULATION_VIEW,
        object_type="Regulation",
        object_id=regulation.pk,
        search_id=request.GET.get("search_id"),
        context={"reg_id": regulation.reg_id, "role": regulation.role},
    )
    return render(request, "regulation/detail.html", {
        "regulation": regulation,
        # This page reproduces one regulation's own clause text, so it
        # names itself rather than looking through to versions.
        "crown_years": crown_years_for_regulations([regulation]),
        "reg_clauses": reg_clauses,
        "commencement": commencement,
        "has_staggered_commencement": has_staggered_commencement,
        # The schema.org/Legislation block. A provision's block names this
        # regulation in legislationConsolidates and links here, so the object
        # it names describes itself when a crawler follows the link.
        "jsonld": regulation_jsonld(regulation, origin=site_origin(request)),
    })


@corpus_conditional
def edition_contents(request: HttpRequest, code_edition: str) -> HttpResponse:
    """One edition's structure: its roots, and the editions either side of it.

    The top of the navigation ladder.  A provision page climbs to its parent,
    and a parent to its parent, but a root had nowhere left to go — so a
    reader inside Division B could not reach Division C, and no page in the
    product listed an edition's own contents.

    Two moves from here.  **Down**, into the roots — divisions in OBC 2006 and
    2012, parts in OBC 1997, whichever that edition holds.  **Sideways**, into
    the neighbouring editions, which is an edition-level move and needs no
    provision mapping: the rail already answers "where did *this provision*
    go", from mapping rows and never from a matching number, and that question
    is not this one.

    ``code_edition`` is the ``OBC_2006`` form the provision permalinks use.
    """
    edition = _edition_or_404(code_edition)
    # The gate, before anything is read. An edition's contents is the shape of
    # the edition, which is content.
    if not edition_allowed(request.user, edition.code_name):
        return locked_edition_response(request, edition, surface="edition_contents")

    roots = edition_roots(edition)
    # Each root as it last read. A contents page is not pinned to a date — the
    # reader has not chosen one yet — so it links the highest version, which is
    # the same rule corpus.seo uses to pick a canonical URL.
    entries = []
    for root in roots:
        versions = sorted(root.versions.all(), key=lambda v: v.version)
        newest = versions[-1]
        entries.append({
            "provision_id": root.provision_id,
            "division": root.division,
            "level": root.get_level_display(),
            "title": newest.title,
            "url": provision_permalink_url(
                code_edition, root.division, root.provision_id, newest.version
            ),
        })

    siblings = _sibling_editions(edition)
    return render(request, "regulation/edition_contents.html", {
        "edition": edition,
        "code_display_name": f"{edition.code.code} {edition.edition_id}".strip(),
        # The last day this edition governed, not the stored end — that is the
        # first day it did not.  corpus.seo owns the conversion for the product.
        "last_day": last_governed_day(edition.ineffective_date),
        "entries": entries,
        "crown_years": crown_years_for_provisions(roots),
        "editions": [
            {
                "label": f"{e.code.code} {e.edition_id}".strip(),
                "effective_date": e.effective_date,
                "last_day": last_governed_day(e.ineffective_date),
                "url": edition_contents_url(f"{e.code.code}_{e.edition_id}"),
                "is_current": e.pk == edition.pk,
            }
            for e in siblings
        ],
        "meta_title": f"{edition.code.code} {edition.edition_id} — contents{TITLE_SUFFIX}",
    })


@corpus_conditional
def edition_chain(request: HttpRequest, code_edition: str) -> HttpResponse:
    """Show the amendment chain timeline for a code edition."""
    edition = _edition_or_404(code_edition)
    if not edition_allowed(request.user, edition.code_name):
        return locked_edition_response(request, edition, surface="edition_chain")
    regulations = (
        edition.regulations
        .select_related("amends")
        .annotate(clause_count=Count("reg_clauses"))
        .order_by("effective_date", "filed_date", "pk")
    )
    return render(request, "regulation/chain.html", {
        "edition": edition,
        "regulations": regulations,
        "crown_years": crown_years_for_regulations(regulations),
    })
