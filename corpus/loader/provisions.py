"""Load provisions, versions, clause links, tables, assets, and transition rules."""

from datetime import date
from typing import Any

from coloured_logger import Logger
from django.core.management.base import CommandError
from django.db.models import Count

from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    ProvisionVersionAsset,
    ProvisionVersionTable,
    RegClause,
    Regulation,
    TransitionRule,
)
from corpus.loader.validation import (
    asset_fields,
    check_rule_keys,
    max_concurrent_in_force,
    parse_loader_date,
    require_loader_date,
    text_change_fields,
)
from data.provision_notes import normalize_loaded_notes

logger = Logger(__name__)


def load_provisions(
    edition: CodeEdition,
    provisions: list[dict[str, Any]],
) -> dict[tuple[str, str], CodeEditionProvision]:
    """Create ``CodeEditionProvision`` rows and wire ``parent`` / ``appendix_of`` FKs."""
    prov_lookup: dict[tuple[str, str], CodeEditionProvision] = {}
    provs_to_create: list[CodeEditionProvision] = []

    # First pass: create without parent/appendix_of FKs
    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        prov = CodeEditionProvision(
            edition=edition,
            provision_id=provision_id,
            level=prov_data["level"],
            division=division,
        )
        provs_to_create.append(prov)
        prov_lookup[(provision_id, division)] = prov

    if provs_to_create:
        CodeEditionProvision.objects.bulk_create(provs_to_create)

    # Second pass: set parent and appendix_of FKs
    provs_to_update: list[CodeEditionProvision] = []
    # Index by bare provision_id for the appendix_of fallback below: a
    # cross-division appendix target becomes an O(1) lookup instead of a
    # linear scan of prov_lookup per unresolved appendix provision.  First
    # insertion wins, matching the previous "first match in iteration order".
    provs_by_id: dict[str, CodeEditionProvision] = {}
    for (pid, _division), candidate in prov_lookup.items():
        provs_by_id.setdefault(pid, candidate)
    parent_map: dict[tuple[str, str], tuple[str, str]] = {}
    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        key = (provision_id, division)
        prov = prov_lookup[key]

        changed = False
        parent_id = prov_data.get("parent_id")
        if parent_id:
            parent_key = (parent_id, division)
            parent = prov_lookup.get(parent_key)
            if parent is None:
                raise CommandError(
                    f"Provision {provision_id!r} (division={division!r}) has "
                    f"unresolved parent_id {parent_id!r}."
                )
            prov.parent = parent
            parent_map[key] = parent_key
            changed = True

        appendix_of_id = prov_data.get("appendix_of_id")
        if appendix_of_id:
            # Appendix provisions link to body provisions which may be in
            # a different division or no division
            appendix_target = (
                prov_lookup.get((appendix_of_id, division))
                or prov_lookup.get((appendix_of_id, ""))
                or provs_by_id.get(appendix_of_id)
            )
            if appendix_target is None:
                raise CommandError(
                    f"Provision {provision_id!r} (division={division!r}) has "
                    f"unresolved appendix_of_id {appendix_of_id!r}."
                )
            prov.appendix_of = appendix_target
            changed = True

        if changed:
            provs_to_update.append(prov)

    # Reject parent_id cycles (self-parenting A -> A and multi-node A -> B -> A)
    # before writing the hierarchy to the database.
    checked: set[tuple[str, str]] = set()
    for start_key in parent_map:
        if start_key in checked:
            continue
        path: set[tuple[str, str]] = set()
        current: tuple[str, str] | None = start_key
        while current is not None and current not in checked:
            if current in path:
                raise CommandError(
                    f"Provision parent_id cycle detected involving "
                    f"{current[0]!r} (division={current[1]!r})."
                )
            path.add(current)
            current = parent_map.get(current)
        checked.update(path)

    if provs_to_update:
        CodeEditionProvision.objects.bulk_update(
            provs_to_update, ["parent", "appendix_of"], batch_size=500
        )

    return prov_lookup


def load_versions(
    prov_lookup: dict[tuple[str, str], CodeEditionProvision],
    provisions: list[dict[str, Any]],
) -> dict[tuple[str, str, int], CodeEditionProvisionVersion]:
    """Create ``CodeEditionProvisionVersion`` rows after contract validation."""
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion] = {}
    versions_to_create: list[CodeEditionProvisionVersion] = []

    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        provision = prov_lookup[(provision_id, division)]

        for ver_data in prov_data.get("versions", []):
            version_num = ver_data["version"]
            version = CodeEditionProvisionVersion(
                provision=provision,
                version=version_num,
                effective_date=require_loader_date(
                    ver_data.get("effective_date"),
                    f"{provision_id} v{version_num}.effective_date",
                ),
                ineffective_date=parse_loader_date(ver_data.get("ineffective_date")),
                title=ver_data.get("title", ""),
                html=ver_data.get("html", ""),
                page_images=ver_data.get("page_images"),
                keyword_counts=ver_data.get("keyword_counts"),
                title_keyword_counts=ver_data.get("title_keyword_counts"),
                notes=normalize_loaded_notes(ver_data.get("notes")),
                revoked=bool(ver_data.get("revoked", False)),
                transition_rule_ids=ver_data.get("transition_rule_ids", []),
                **text_change_fields(ver_data, f"{provision_id} v{version_num}"),
            )
            versions_to_create.append(version)
            version_lookup[(provision_id, division, version_num)] = version

    _check_every_provision_has_a_version(provisions)
    _check_in_force_overlaps(versions_to_create)

    if versions_to_create:
        CodeEditionProvisionVersion.objects.bulk_create(versions_to_create)

    return version_lookup


def _check_every_provision_has_a_version(provisions: list[dict[str, Any]]) -> None:
    """Reject a payload that ships a provision with no version.

    A provision carries no content of its own: the title, the text, the
    dates and the keyword counts all live on a version.  So a provision
    with no version does not exist as far as every reading surface is
    concerned, and drawing one produces a card with a blank where the text
    goes rather than an error anybody can act on.

    This is the check that lets everything downstream of the loader read
    ``provision.versions`` and use the answer.  Refuse here, name the
    provisions, and let the attribute access speak everywhere else.
    """
    missing = [
        (prov_data["provision_id"], prov_data.get("division", ""))
        for prov_data in provisions
        if not prov_data.get("versions")
    ]
    if not missing:
        return

    named = ", ".join(
        f"{pid!r} (division {division!r})" for pid, division in missing
    )
    raise CommandError(
        f"{len(missing)} provision(s) carry no version: {named}. "
        f"A provision holds no content of its own, so a versionless "
        f"provision cannot be read. Fix the upstream payload."
    )


def _check_in_force_overlaps(versions: list[CodeEditionProvisionVersion]) -> None:
    """Reject data where a provision has 3+ versions in force at once.

    The transition model is pairwise: during a commencement window at most
    two versions of a provision (the outgoing and the incoming one) overlap,
    and the search grouping (:func:`search.engine.orchestration._group_transitions`)
    only ever pairs two.  A third concurrently-in-force version is malformed
    upstream data that would be silently dropped at query time, so we fail
    the load loudly here rather than serve a corpus that hides versions.
    """
    by_provision: dict[tuple[str, str], list[tuple[date, date | None]]] = {}
    provisions: dict[tuple[str, str], CodeEditionProvision] = {}
    for v in versions:
        # Zero-width "as-filed but superseded same day" rows are never in
        # force, so they can't contribute to an overlap — skip them, the
        # same way the in-force search filter excludes them.
        if v.ineffective_date is not None and v.ineffective_date == v.effective_date:
            continue
        key = (v.provision.provision_id, v.provision.division)
        by_provision.setdefault(key, []).append(
            (v.effective_date, v.ineffective_date)
        )
        provisions[key] = v.provision

    for key, intervals in by_provision.items():
        peak = max_concurrent_in_force(intervals)
        if peak >= 3:
            prov = provisions[key]
            raise CommandError(
                f"Provision {prov.provision_id!r} (division {prov.division!r}) "
                f"has {peak} versions in force simultaneously; the transition "
                f"model supports at most 2. Fix the upstream "
                f"effective_date/ineffective_date ranges."
            )


def load_version_reg_clause_links(
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    reg_clause_lookup: dict[tuple[str, str], RegClause],
    reg_lookup: dict[str, Regulation],
    provisions: list[dict[str, Any]],
) -> int:
    """Populate ``CodeEditionProvisionVersionRegClause`` from
    ``versions[].reg_clauses[]``.

    Contract: clauses are listed in application order, which is
    ``(regulation.filed_date, reg_clause_id)``.  CCM commits to this
    ordering on the producer side, but we re-sort defensively so
    ``apply_order`` is a stable projection of the contract rule
    rather than a snapshot of however the producer happened to emit.
    """
    through_rows: list[CodeEditionProvisionVersionRegClause] = []

    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        for ver_data in prov_data.get("versions", []):
            version_num = ver_data["version"]
            version = version_lookup.get((provision_id, division, version_num))
            if version is None:
                continue

            refs: list[tuple[str, str]] = []
            for cl_ref in ver_data.get("reg_clauses", []) or []:
                reg_id = cl_ref.get("regulation")
                reg_clause_id = cl_ref.get("reg_clause_id")
                if not reg_id or not reg_clause_id:
                    continue
                refs.append((reg_id, reg_clause_id))

            def _sort_key(ref: tuple[str, str]) -> tuple[date, str]:
                reg_id, reg_clause_id = ref
                reg = reg_lookup.get(reg_id)
                filed = reg.filed_date if reg and reg.filed_date else date.min
                return (filed, reg_clause_id)

            refs.sort(key=_sort_key)

            for apply_order, ref in enumerate(refs):
                reg_clause = reg_clause_lookup.get(ref)
                if reg_clause is None:
                    logger.warning(
                        "Version %s/%s v%d references missing clause %s/%s",
                        provision_id, division, version_num, ref[0], ref[1],
                    )
                    continue
                through_rows.append(CodeEditionProvisionVersionRegClause(
                    version=version,
                    reg_clause=reg_clause,
                    apply_order=apply_order,
                ))

    if through_rows:
        CodeEditionProvisionVersionRegClause.objects.bulk_create(through_rows)

    return len(through_rows)


def load_tables(
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    provisions: list[dict[str, Any]],
) -> int:
    """Persist ``ProvisionVersionTable`` rows from ``versions[].tables[]``."""
    tables_to_create: list[ProvisionVersionTable] = []

    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        for ver_data in prov_data.get("versions", []):
            version_num = ver_data["version"]
            version = version_lookup.get((provision_id, division, version_num))
            if not version:
                continue
            for tbl_data in ver_data.get("tables", []):
                tables_to_create.append(ProvisionVersionTable(
                    version=version,
                    table_id=tbl_data["table_id"],
                    title=tbl_data["title"],
                    title_html=tbl_data["title_html"],
                    images=tbl_data.get("images", []),
                    html=tbl_data.get("html", ""),
                    notes=tbl_data.get("notes", ""),
                    order=tbl_data.get("order", 0),
                ))

    if tables_to_create:
        ProvisionVersionTable.objects.bulk_create(tables_to_create)

    return len(tables_to_create)


def load_version_assets(
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    provisions: list[dict[str, Any]],
) -> int:
    """Persist ``provisions[].versions[].assets[]`` manifest entries.

    This is the manifest that describes what a reader's browser asks for:
    CCM derives it from the HTML it writes, so every ``<img src>`` in a
    stored body has a row here.  ``regulations[].assets[]`` cannot serve
    that purpose — e-Laws names an asset per consolidation version, so one
    figure has a different path in each version and a regulation-scoped
    union cannot say which version needs which.

    Only the manifest is written; ``sync_images`` publishes the bytes.
    The value of the row is the *check*: an asset the HTML names and no
    manifest records is a 404 nobody can detect, which is how 115 broken
    images reached production (``tasks/a-missing-elaws-inline-assets.md``).
    """
    assets_to_create: list[ProvisionVersionAsset] = []
    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        for ver_data in prov_data.get("versions", []):
            version = version_lookup.get(
                (provision_id, division, ver_data["version"])
            )
            if version is None:
                continue
            for asset_data in ver_data.get("assets", []) or []:
                fields = asset_fields(asset_data)
                if fields is None:
                    continue
                assets_to_create.append(
                    ProvisionVersionAsset(version=version, **fields)
                )

    if assets_to_create:
        ProvisionVersionAsset.objects.bulk_create(assets_to_create)

    return len(assets_to_create)


def resolve_transition_provisions(
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    provisions: list[dict[str, Any]],
) -> None:
    """Resolve ``transition_provision_ref`` records to FK pins.

    Contract shape (CCM impl-57):
    ``{"provision_id": str, "division": str, "version": int}``.
    Hard error on the legacy ``transition_provision_id`` string.
    """
    versions_to_update: list[CodeEditionProvisionVersion] = []

    for prov_data in provisions:
        provision_id = prov_data["provision_id"]
        division = prov_data.get("division", "")
        for ver_data in prov_data.get("versions", []):
            if "transition_provision_id" in ver_data:
                raise CommandError(
                    "Edition JSON carries the legacy "
                    "'transition_provision_id' field.  Re-emit from "
                    "CCM under impl-57 (the field was renamed to "
                    "'transition_provision_ref' and reshaped to a "
                    "{provision_id, division, version} record)."
                )
            ref = ver_data.get("transition_provision_ref")
            if ref is None:
                continue
            version_num = ver_data["version"]
            version = version_lookup.get((provision_id, division, version_num))
            if version is None:
                raise ValueError(
                    f"Linking version not found in version_lookup: "
                    f"{provision_id} (division={division!r}) v{version_num}."
                )

            tp_pid = ref["provision_id"]
            tp_div = ref.get("division", "") or ""
            tp_ver = int(ref["version"])
            tp_version = version_lookup.get((tp_pid, tp_div, tp_ver))
            if tp_version is None:
                raise ValueError(
                    f"transition_provision_ref does not resolve: "
                    f"(provision_id={tp_pid!r}, division={tp_div!r}, "
                    f"version={tp_ver}) is not present in the edition's "
                    f"provision-version set.  Linking version: "
                    f"{provision_id} (division={division!r}) v{version_num}.  "
                    f"Fix the producer (CCM impl-57)."
                )

            version.transition_provision = tp_version
            versions_to_update.append(version)

    if versions_to_update:
        CodeEditionProvisionVersion.objects.bulk_update(
            versions_to_update, ["transition_provision"], batch_size=500
        )


def load_transition_rules(
    edition: CodeEdition,
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    reg_clause_lookup: dict[tuple[str, str], RegClause],
    rules: list[dict[str, Any]],
) -> int:
    """Store ``transition_rules[]``; raise when a rule or a link is not complete."""
    rows: list[TransitionRule] = []
    for rule in rules:
        rule_id = rule["rule_id"]
        check_rule_keys(rule_id, rule)
        article_ref = rule.get("article_ref")
        clause_ref = rule.get("reg_clause_ref")
        if (article_ref is None) == (clause_ref is None):
            raise CommandError(
                f"Transition rule {rule_id!r} must have an article_ref or a "
                "reg_clause_ref, and not both."
            )
        article = reg_clause = None
        if article_ref is not None:
            article = version_lookup.get(
                (article_ref["provision_id"], article_ref["division"], article_ref["version"])
            )
        elif clause_ref is not None:
            reg_clause = reg_clause_lookup.get(
                (clause_ref["regulation"], clause_ref["reg_clause_id"])
            )
        if article is None and reg_clause is None:
            raise CommandError(
                f"Transition rule {rule_id!r}: its source "
                f"{article_ref or clause_ref!r} is not in the edition."
            )
        for field, choices in (
            ("scope", TransitionRule.Scope),
            ("prior_kind", TransitionRule.PriorKind),
        ):
            if rule[field] not in choices.values:
                raise CommandError(
                    f"Transition rule {rule_id!r} has the unknown {field} {rule[field]!r}."
                )
        rows.append(TransitionRule(
            edition=edition,
            rule_id=rule_id,
            article=article,
            reg_clause=reg_clause,
            title=rule["title"],
            cutoff_date=require_loader_date(rule["cutoff_date"], f"{rule_id}.cutoff_date"),
            as_read_on=require_loader_date(rule["as_read_on"], f"{rule_id}.as_read_on"),
            permits=rule.get("permits", []),
            permit_issued_before=parse_loader_date(rule.get("permit_issued_before")),
            application_before=parse_loader_date(rule.get("application_before")),
            application_drawings_complete_before=parse_loader_date(
                rule.get("application_drawings_complete_before")
            ),
            application_under_earlier_text=rule.get("application_under_earlier_text", False),
            construction_start_months=rule.get("construction_start_months"),
            construction_start_by=parse_loader_date(rule.get("construction_start_by")),
            exceptions=rule["exceptions"],
            scope=rule["scope"],
            prior_kind=rule["prior_kind"],
            prior_law=rule["prior_law"],
            targets=rule["targets"],
            exclusions=rule["exclusions"],
            provision_quote=rule["provision_quote"],
        ))

    known = {row.rule_id for row in rows}
    for (provision_id, division, number), version in version_lookup.items():
        unknown = set(version.transition_rule_ids) - known
        if unknown:
            raise CommandError(
                f"{provision_id} (division={division!r}) v{number} names transition "
                f"rules that are not in transition_rules[]: {sorted(unknown)}."
            )
    TransitionRule.objects.bulk_create(rows)
    return len(rows)


def update_version_counts(
    prov_lookup: dict[tuple[str, str], CodeEditionProvision],
) -> None:
    """Sync denormalized ``CodeEditionProvision.version_count``."""
    counts = (
        CodeEditionProvisionVersion.objects
        .filter(provision__in=prov_lookup.values())
        .values("provision_id")
        .annotate(cnt=Count("id"))
    )
    count_map: dict[int, int] = {row["provision_id"]: row["cnt"] for row in counts}

    provs_to_update: list[CodeEditionProvision] = []
    for prov in prov_lookup.values():
        new_count = count_map.get(prov.pk, 0)
        if prov.version_count != new_count:
            prov.version_count = new_count
            provs_to_update.append(prov)

    if provs_to_update:
        CodeEditionProvision.objects.bulk_update(
            provs_to_update, ["version_count"], batch_size=500
        )
