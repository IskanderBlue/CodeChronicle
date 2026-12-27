"""Load provision mappings, dispositions, and transition coverage declarations."""

from typing import Any

from coloured_logger import Logger
from django.core.management.base import CommandError

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EditionTransition,
    ProvisionDisposition,
    ProvisionMapping,
)
from corpus.loader.validation import text_change_fields

logger = Logger(__name__)

#: Sentinel ``new_provision_id`` on a provision_mappings row meaning the
#: old provision's content left our corpus (e.g. OBC 2006 Part 12
#: delegated to Supplementary Standard SB-12).  Such rows are ingested
#: as ``ProvisionDisposition`` records, never as mapping rows.
NOT_PROCESSED_SENTINEL = "not_processed"


def load_provision_mappings(
    code: Code,
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    provision_mappings: list[dict[str, Any]],
) -> int:
    """Persist cross-edition and intra-edition ``ProvisionMapping`` rows."""
    active_mappings = [
        mapping_data
        for mapping_data in provision_mappings
        if mapping_data["new_provision_id"] != NOT_PROCESSED_SENTINEL
    ]
    if not active_mappings:
        return 0

    edition_ids = {
        str(eid)
        for mapping_data in active_mappings
        for eid in (mapping_data["old_edition"], mapping_data["new_edition"])
    }
    provisions_by_key: dict[tuple[str, str, str], CodeEditionProvision] = {
        (prov.edition.edition_id, prov.division, prov.provision_id): prov
        for prov in CodeEditionProvision.objects.filter(
            edition__code=code,
            edition__edition_id__in=edition_ids,
        ).select_related("edition")
    }

    mappings_to_create: list[ProvisionMapping] = []
    seen_keys: set[tuple[int, int, int | None]] = set()

    for mapping_data in active_mappings:
        old_edition_id = str(mapping_data["old_edition"])
        new_edition_id = str(mapping_data["new_edition"])
        old_provision_id = mapping_data["old_provision_id"]
        new_provision_id = mapping_data["new_provision_id"]
        old_division = mapping_data.get("old_division", "")
        new_division = mapping_data.get("new_division", "")
        same_edition = old_edition_id == new_edition_id

        old_provision = provisions_by_key.get(
            (old_edition_id, old_division, old_provision_id)
        )
        new_provision = provisions_by_key.get(
            (new_edition_id, new_division, new_provision_id)
        )

        if not old_provision or not new_provision:
            if same_edition:
                raise CommandError(
                    f"Intra-edition mapping {old_edition_id}/{old_division}/{old_provision_id} "
                    f"-> {new_edition_id}/{new_division}/{new_provision_id}: "
                    "provision not found"
                )
            logger.warning(
                "Skipping mapping %s/%s -> %s/%s: provision not found",
                old_edition_id, old_provision_id,
                new_edition_id, new_provision_id,
            )
            continue

        introduced_by_version: CodeEditionProvisionVersion | None = None
        intro = mapping_data.get("introduced_by")
        if same_edition and intro is None:
            raise CommandError(
                f"Intra-edition mapping {old_provision_id} -> {new_provision_id} "
                f"in {old_edition_id} is missing introduced_by"
            )
        if intro is not None:
            intro_provision_id = intro["provision_id"]
            intro_division = intro.get("division", "")
            intro_version_num = intro["version"]
            introduced_by_version = version_lookup.get(
                (intro_provision_id, intro_division, intro_version_num)
            )
            if introduced_by_version is None:
                raise CommandError(
                    f"Mapping {old_provision_id} -> {new_provision_id}: "
                    f"introduced_by version {intro_provision_id}/{intro_division}"
                    f"/v{intro_version_num} not found"
                )

        key = (
            old_provision.pk,
            new_provision.pk,
            introduced_by_version.pk if introduced_by_version else None,
        )
        if key in seen_keys:
            raise CommandError(
                f"Duplicate provision_mappings row for "
                f"{old_edition_id}/{old_provision_id} -> "
                f"{new_edition_id}/{new_provision_id} "
                f"(introduced_by={intro})"
            )
        seen_keys.add(key)

        mappings_to_create.append(ProvisionMapping(
            old_provision=old_provision,
            new_provision=new_provision,
            mapping_type=mapping_data.get("mapping_type", ""),
            introduced_by_version=introduced_by_version,
            what_moved=mapping_data.get("what_moved", ""),
            notes=mapping_data.get("notes", ""),
            **text_change_fields(
                mapping_data, f"Mapping {old_provision_id} -> {new_provision_id}"),
        ))

    if mappings_to_create:
        ProvisionMapping.objects.bulk_create(mappings_to_create)

    return len(mappings_to_create)


def load_provision_dispositions(
    code: Code,
    version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
    discontinuations: list[dict[str, Any]],
    provision_mappings: list[dict[str, Any]],
) -> int:
    """Persist per-provision disposition overrides for covered transitions.

    Two payload sources feed one record type: explicit
    ``provision_discontinuations`` entries, and ``provision_mappings``
    rows carrying the ``"not_processed"`` sentinel (content delegated
    outside the corpus, e.g. OBC 2006 Part 12 -> SB-12).  These records
    say what plain absence can't: a tombstone adds an authoritative
    verdict with provenance, and ``not_processed`` marks content whose
    fate lies outside the corpus — including alongside mapping rows,
    where it is the out-of-corpus leg of a split.

    Intra-edition discontinuations (``old_edition == new_edition``) must
    carry ``introduced_by`` resolving to a version in this edition (the
    version that starts when the old text ends); missing or unresolved
    references fail the load loudly.
    """
    # Discontinuations first: an explicit tombstone outranks a sentinel
    # row if both name the same provision.  The last tuple element is
    # the out-of-corpus target reference (e.g. "SB-10") — sentinel rows
    # carry it in ``new_division`` (document abuse of the field, never
    # a real division), explicit entries in ``target_reference``.
    entries: list[tuple[dict[str, Any], str, str, str, bool]] = [
        (row, row.get("status", ProvisionDisposition.Status.DISCONTINUED.value),
         row.get("reasoning", ""), row.get("target_reference", ""), False)
        for row in discontinuations
    ]
    entries += [
        (row, ProvisionDisposition.Status.NOT_PROCESSED.value,
         row.get("notes", ""), row.get("new_division", ""), True)
        for row in provision_mappings
        if row["new_provision_id"] == NOT_PROCESSED_SENTINEL
    ]

    if not entries:
        return 0

    old_edition_ids = {str(row["old_edition"]) for row, *_ in entries}
    new_edition_ids = {str(row["new_edition"]) for row, *_ in entries}
    provisions_by_key: dict[tuple[str, str, str], CodeEditionProvision] = {
        (prov.edition.edition_id, prov.division, prov.provision_id): prov
        for prov in CodeEditionProvision.objects.filter(
            edition__code=code,
            edition__edition_id__in=old_edition_ids,
        ).select_related("edition")
    }
    editions_by_id: dict[str, CodeEdition] = {
        ed.edition_id: ed
        for ed in CodeEdition.objects.filter(
            code=code,
            edition_id__in=new_edition_ids,
        )
    }

    to_create: dict[tuple[int, int, int | None], ProvisionDisposition] = {}
    for row, status, reasoning, target_reference, is_sentinel in entries:
        if status not in ProvisionDisposition.Status.values:
            raise CommandError(
                f"Disposition {row['old_edition']}/{row['old_provision_id']}: "
                f"unknown status {status!r}"
            )
        old_edition_id = str(row["old_edition"])
        new_edition_id = str(row["new_edition"])
        same_edition = old_edition_id == new_edition_id
        provision = provisions_by_key.get(
            (old_edition_id, row.get("old_division", ""), row["old_provision_id"])
        )
        new_edition = editions_by_id.get(new_edition_id)
        if not provision or not new_edition:
            if same_edition:
                raise CommandError(
                    f"Intra-edition disposition "
                    f"{row['old_edition']}/{row.get('old_division', '')}/"
                    f"{row['old_provision_id']}: provision not found"
                )
            logger.warning(
                "Skipping disposition %s/%s -> %s: provision or edition not found",
                row["old_edition"], row["old_provision_id"], row["new_edition"],
            )
            continue

        introduced_by_version: CodeEditionProvisionVersion | None = None
        intro = row.get("introduced_by")
        if same_edition and intro is None:
            raise CommandError(
                f"Intra-edition disposition {row['old_provision_id']} "
                f"in {row['old_edition']} is missing introduced_by"
            )
        if intro is not None:
            intro_provision_id = intro["provision_id"]
            intro_division = intro.get("division", "")
            intro_version_num = intro["version"]
            introduced_by_version = version_lookup.get(
                (intro_provision_id, intro_division, intro_version_num)
            )
            if introduced_by_version is None:
                raise CommandError(
                    f"Disposition {row['old_provision_id']}: introduced_by "
                    f"version {intro_provision_id}/{intro_division}"
                    f"/v{intro_version_num} not found"
                )

        key = (
            provision.pk,
            new_edition.pk,
            introduced_by_version.pk if introduced_by_version else None,
        )
        if key in to_create:
            if is_sentinel:
                # Explicit tombstone outranks a sentinel row for the same key.
                continue
            raise CommandError(
                f"Duplicate provision_discontinuations entry for "
                f"{row['old_edition']}/{row['old_provision_id']} -> "
                f"{row['new_edition']} (introduced_by={intro})"
            )
        to_create[key] = ProvisionDisposition(
            provision=provision,
            new_edition=new_edition,
            introduced_by_version=introduced_by_version,
            status=status,
            target_reference=target_reference,
            source=row.get("source", ""),
            reasoning=reasoning,
        )

    if to_create:
        ProvisionDisposition.objects.bulk_create(to_create.values())
    return len(to_create)


def load_mapping_coverage(
    code: Code, mapping_coverage: list[dict[str, Any]]
) -> int:
    """Persist the payload's explicit transition-coverage declarations.

    Each entry asserts "the old->new edition transition's provision
    mapping is fully represented by this payload's provision_mappings" —
    including the case of zero rows (nothing changed identity).  Both
    editions must already exist; a declaration naming an unloaded
    edition is skipped with a warning rather than failing the load.
    """
    created = 0
    for entry in mapping_coverage:
        old_edition_id = str(entry["old_edition"])
        new_edition_id = str(entry["new_edition"])
        old_edition = CodeEdition.objects.filter(
            code=code, edition_id=old_edition_id
        ).first()
        new_edition = CodeEdition.objects.filter(
            code=code, edition_id=new_edition_id
        ).first()
        if not old_edition or not new_edition:
            logger.warning(
                "Skipping mapping_coverage %s -> %s: edition not loaded",
                old_edition_id, new_edition_id,
            )
            continue
        EditionTransition.objects.get_or_create(
            old_edition=old_edition, new_edition=new_edition,
        )
        created += 1
    return created
