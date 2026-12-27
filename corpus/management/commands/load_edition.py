"""Load a CCM consolidated edition JSON into provenance models.

Loads one edition for each run; ``--all`` loads every edition in the source
directory, oldest first.  It finishes by calling ``load_consolidations`` so
newly loaded editions (or a fresh database) have their consolidation date
ranges populated.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

from coloured_logger import Logger
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Q

from core.models import (
    Code,
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    CodeEditionProvisionVersionRegClause,
    CorpusCurrency,
    EditionTransition,
    ProvinceCode,
    ProvisionCrossReference,
    ProvisionCrossReferenceAlternate,
    ProvisionDisposition,
    ProvisionMapping,
    ProvisionVersionAsset,
    ProvisionVersionTable,
    RegClause,
    Regulation,
    RegulationAsset,
    TextPart,
    TransitionRule,
)
from core.provision_notes import normalize_loaded_notes
from corpus.cross_refs import assign_occurrences
from corpus.permits import KINDS
from data.code_metadata import DISPLAY_NAMES

logger = Logger(__name__)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value)


def _require_date(value: str | None, field: str) -> date:
    if not value:
        raise ValueError(f"Missing required date field: {field}")
    return date.fromisoformat(value)


def _text_change(row: dict[str, Any], where: str) -> dict[str, list[str] | None]:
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


def _check_rule_keys(rule_id: str, rule: dict[str, Any]) -> None:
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


def _check_regulation(reg_data: dict[str, Any]) -> None:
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


def _out_of_scope_reason(reg_id: str, reg_clause: dict[str, Any]) -> str:
    """The reason of a clause that changes no provision; empty for each other clause."""
    reason = reg_clause.get("out_of_scope_reason") or ""
    if reason and reason not in RegClause.OutOfScopeReason.values:
        raise CommandError(
            f"Regulation {reg_id!r} cl. {reg_clause['reg_clause_id']}: unknown out_of_scope_reason {reason!r}."
        )
    return reason


def _asset_fields(asset_data: dict[str, Any]) -> dict[str, Any] | None:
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


def _max_concurrent_in_force(intervals: list[tuple[date, date | None]]) -> int:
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


class Command(BaseCommand):
    help = (
        "Load a CCM consolidated edition JSON into provenance models.  "
        "One edition for each run; pass --all to load every edition in the "
        "source directory, oldest first."
    )

    #: Default location of CCM's consolidated edition JSON output, mirroring
    #: sync_images.  A bare ``load_edition`` loads DEFAULT_FILE from here.
    DEFAULT_SOURCE_DIR = Path("..") / "CodeChronicleMapping" / "data" / "outputs"
    #: The only edition currently in scope to load (OBC 2012).
    DEFAULT_FILE = "OBC_2012.json"

    #: Real-world first-edition in-force dates, seeded onto ``Code`` on every
    #: load (not a data migration — Code rows can be wiped and recreated by a
    #: reload, which would lose a one-time migration seed).  Not in the CCM
    #: JSON: the payload describes one edition, this is a fact about the
    #: code's whole real-world history.  Backs the lineage resolver's
    #: "first edition" endpoint detection.
    FIRST_EDITION_DATES = {
        "OBC": date(1975, 12, 31),
    }

    #: Which province each code governs.  Seeded on every load, for the same
    #: reason as FIRST_EDITION_DATES: a reload can wipe and recreate ``Code``,
    #: which cascades ``ProvinceCode`` away, so a data migration would not
    #: survive.  The payload's own top-level ``province`` still wins when CCM
    #: ships one; this is the fallback, and CCM ships none today.
    #:
    #: Without the row, `search.engine.orchestration` resolves the searcher's
    #: province to no code and every search answers with nothing.  The site
    #: then looks empty rather than broken, which sends you to the corpus to
    #: look for a fault that is not there.  The B8 restore drill on 2026-08-09
    #: met exactly that: 0 matches before the row existed, 158 after.
    CODE_PROVINCES = {
        "OBC": "ON",
    }

    #: Sentinel ``new_provision_id`` on a provision_mappings row meaning the
    #: old provision's content left our corpus (e.g. OBC 2006 Part 12
    #: delegated to Supplementary Standard SB-12).  Such rows are ingested
    #: as ``ProvisionDisposition`` records, never as mapping rows.
    NOT_PROCESSED_SENTINEL = "not_processed"

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--source",
            default=str(self.DEFAULT_SOURCE_DIR),
            help=(
                "Path to a consolidated edition JSON file, or a directory "
                "containing one (in which case --file is appended).  "
                f"Defaults to {self.DEFAULT_SOURCE_DIR}."
            ),
        )
        parser.add_argument(
            "--file",
            default=self.DEFAULT_FILE,
            help=(
                "Edition JSON filename to load when --source is a directory.  "
                f"Defaults to {self.DEFAULT_FILE}."
            ),
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help=(
                "Load every edition JSON in the --source directory, oldest "
                "first, instead of the single --file.  This is what a restore "
                "needs: a reload wipes the cross-edition rows touching the "
                "edition it loads, and the newer edition's payload is what "
                "puts them back, so the order is not a preference."
            ),
        )
        parser.add_argument(
            "--skip-consolidations",
            action="store_true",
            help=(
                "Do not restore the e-Laws consolidation rows afterwards.  "
                "Loading an edition deletes them, so skipping this leaves the "
                "edition without its consolidation date ranges."
            ),
        )
        parser.add_argument(
            "--allow-incomplete-chain",
            action="store_true",
            help=(
                "Permit ingest of an edition whose JSON has "
                "amendment_chain_complete=false.  Off by default — the "
                "contract is explicit that incomplete chains are out-of-spec."
            ),
        )
        parser.add_argument(
            "--allow-unverified",
            action="store_true",
            help=(
                "Permit ingest of an edition whose JSON lacks verified=true "
                "(reconstruction discrepancies not yet reviewed).  Off by "
                "default so an unverified edition can't reach prod by "
                "accident; pass this for dev/work-in-progress loads."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        source = Path(options["source"]).expanduser().resolve()
        if options["all"]:
            paths = self._all_edition_files(source)
        else:
            # When --source names a directory (the default), append --file so a
            # bare `load_edition` resolves to DEFAULT_SOURCE_DIR / DEFAULT_FILE.
            paths = [source / options["file"] if source.is_dir() else source]

        for index, path in enumerate(paths, start=1):
            if len(paths) > 1:
                logger.info("Edition %d of %d: %s", index, len(paths), path.name)
            try:
                self._load_file(path, options)
            except Exception as exc:
                # Name what did land.  Each file loads in its own transaction,
                # so an abort half way leaves the earlier editions loaded and
                # the later ones missing — and the cross-edition rows between a
                # loaded edition and a missing one are gone with them.  Re-run
                # the whole command; every load is idempotent.
                if len(paths) > 1:
                    done = ", ".join(p.name for p in paths[: index - 1]) or "none"
                    raise CommandError(
                        f"{path.name} failed: {exc}\n"
                        f"Loaded before the failure: {done}.  "
                        f"The corpus is now part-loaded, and the consolidation "
                        f"rows were not restored.  Fix the cause and re-run the "
                        f"same command — it reloads from the start."
                    ) from exc
                raise

        if not options["skip_consolidations"]:
            self._restore_consolidations()

    def _restore_consolidations(self) -> None:
        """Populate or refresh the e-Laws consolidation rows after loading.

        ``_load_edition`` updates ``CodeEdition`` in place via
        ``update_or_create`` (so existing ``Consolidation`` rows survive a
        re-load), but a fresh database or a newly added edition has no
        consolidation rows until ``load_consolidations`` runs.  Asking a
        person to remember that is how production came to hold 54 rows where
        a rebuild makes 66: the missing 12 were OBC 1997's, absent after that
        edition was loaded without re-running ``load_consolidations``.

        Runs once, after every edition in this invocation.  Running it after
        each edition instead would report the not-yet-loaded editions as
        skipped, which reads as a fault and is not one.

        A missing source file warns rather than stops the command.  The file is
        in this repository, so its absence is abnormal — but the edition data is
        already loaded and correct by this point, and failing a ten-minute load
        over a follow-up step is the worse trade.
        """
        try:
            call_command("load_consolidations")
        except CommandError as exc:
            logger.warning(
                "The editions loaded, but the consolidation rows were not "
                "restored: %s.  Every edition loaded just now has lost its "
                "consolidation date ranges.  Run `manage.py "
                "load_consolidations` once the source file is there.",
                exc,
            )

    def _all_edition_files(self, source: Path) -> list[Path]:
        """Every edition JSON in ``source``, oldest edition first.

        Order is load-bearing, not cosmetic.  Loading an edition deletes the
        cross-edition rows that touch it, and the *newer* edition's payload
        carries the ``mapping_coverage`` that restores them — so newest-first
        leaves a corpus with no transitions and reports success.

        Reads each file twice: once here for its ``effective_date``, once again
        to load it.  The three OBC files total 80 MB of JSON, so holding all of
        them parsed at once to save the second read costs far more memory than
        the re-read costs time.

        Only the directory's own ``*.json`` files count.  ``snapshots/`` and
        ``laws/`` are subdirectories, so a non-recursive glob already excludes
        CCM's intermediates, and the guard in ``_load_file`` is the backstop.
        """
        if not source.is_dir():
            raise CommandError(
                f"--all needs --source to name a directory, and {source} is a file.  "
                f"Drop --all to load that one file."
            )

        dated: list[tuple[date, Path]] = []
        for path in sorted(source.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                logger.warning("Skipping %s: not readable as JSON", path.name)
                continue
            # A JSON file in this directory is not necessarily an edition.
            # Skip anything lacking the three keys that make it one, rather
            # than let it fail later with a message about a missing field.
            if not (data.get("code") and data.get("edition") and data.get("effective_date")):
                logger.warning(
                    "Skipping %s: no code/edition/effective_date, so it is not an edition",
                    path.name,
                )
                continue
            dated.append((_require_date(data["effective_date"], "effective_date"), path))

        if not dated:
            raise CommandError(f"No edition JSON found in {source}.")

        dated.sort()
        logger.info(
            "Loading %d editions, oldest first: %s",
            len(dated),
            ", ".join(p.name for _, p in dated),
        )
        return [path for _, path in dated]

    def _load_file(self, source_path: Path, options: dict[str, Any]) -> None:
        """Load one edition JSON.  The whole of the original ``handle``."""
        if not source_path.exists():
            raise CommandError(f"Source file not found: {source_path}")

        # Sanity guard: snapshots/ holds CCM's raw e-Laws scrapes whose
        # shape matches the consolidated file but whose content is
        # intermediate.  Ingesting them would silently double-load.
        if "snapshots" in source_path.parts:
            raise CommandError(
                f"Refusing to ingest a path under snapshots/: {source_path}.  "
                f"snapshots/ contains CCM's raw e-Laws intermediate files; "
                f"consolidated edition JSON lives at the data/outputs/ root."
            )

        try:
            data = json.loads(source_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"Invalid JSON: {exc}") from exc

        code_str = data.get("code")
        edition_str = data.get("edition")
        if not code_str or not edition_str:
            raise CommandError("JSON must have 'code' and 'edition' top-level fields.")

        if "edition_mappings" in data:
            raise CommandError(
                "JSON contains the deprecated 'edition_mappings' key. "
                "Re-run CCM to emit 'provision_mappings' instead "
                "(see CCM impl-19 / CC provision-mapping-rename)."
            )

        # Sanity guard: contract §"What CodeChronicle Does NOT Expect" —
        # "Editions with incomplete amendment chains" are out-of-spec.
        if not data.get("amendment_chain_complete", False) and not options["allow_incomplete_chain"]:
            raise CommandError(
                "Edition JSON has amendment_chain_complete=False.  "
                "Pass --allow-incomplete-chain to ingest anyway."
            )

        # Publish gate: a complete chain only means every amendment was
        # processed; verified means the reconstruction's discrepancies were
        # also reviewed.  Only verified editions belong on prod.
        if not data.get("verified", False) and not options["allow_unverified"]:
            raise CommandError(
                "Edition JSON is not verified=true.  "
                "Pass --allow-unverified to ingest anyway."
            )

        with transaction.atomic():
            code, edition = self._load_edition(data)
            if "regulations" not in data:
                raise CommandError("Edition JSON has no 'regulations'.")
            if "transition_rules" not in data:
                raise CommandError("Edition JSON has no 'transition_rules'.")
            reg_lookup = self._load_regulations(edition, data["regulations"])
            reg_clause_lookup = self._load_reg_clauses(reg_lookup, data.get("regulations", []))
            asset_count = self._load_assets(reg_lookup, data.get("regulations", []))
            prov_lookup = self._load_provisions(edition, data.get("provisions", []))
            version_lookup = self._load_versions(prov_lookup, data.get("provisions", []))
            reg_clause_link_count = self._load_version_reg_clause_links(
                version_lookup, reg_clause_lookup, reg_lookup, data.get("provisions", []),
            )
            table_count = self._load_tables(version_lookup, data.get("provisions", []))
            version_asset_count = self._load_version_assets(
                version_lookup, data.get("provisions", []),
            )
            self._resolve_transition_provisions(
                version_lookup, prov_lookup, data.get("provisions", []),
            )
            rule_count = self._load_transition_rules(
                edition, version_lookup, reg_clause_lookup, data["transition_rules"],
            )
            self._update_version_counts(prov_lookup)
            mapping_count = self._load_provision_mappings(
                code, version_lookup, data.get("provision_mappings", []),
            )
            disposition_count = self._load_provision_dispositions(
                code,
                version_lookup,
                data.get("provision_discontinuations", []),
                data.get("provision_mappings", []),
            )
            coverage_count = self._load_mapping_coverage(
                code, data.get("mapping_coverage", []),
            )
            xref_count, xref_unanchored = self._load_cross_references(
                prov_lookup, version_lookup, data.get("provisions", []),
                data.get("cross_references", []),
            )

        # Refresh the masthead provenance stamp once per load — outside the
        # atomic block, so it snapshots committed data.  (Computing the
        # corpus span / consolidation-currency date per request would be
        # wasteful; the context processor just reads this singleton.)
        currency = CorpusCurrency.refresh()

        logger.info(
            "Loaded %s %s: %d regulations, %d clauses, %d filing assets, "
            "%d provisions, %d versions, %d version-clause links, %d tables, "
            "%d version assets, %d transition rules, %d mappings, "
            "%d dispositions, %d covered transitions, %d cross-references "
            "(%d unanchored); corpus current to %s",
            code_str,
            edition_str,
            len(reg_lookup),
            len(reg_clause_lookup),
            asset_count,
            len(prov_lookup),
            len(version_lookup),
            reg_clause_link_count,
            table_count,
            version_asset_count,
            rule_count,
            mapping_count,
            disposition_count,
            coverage_count,
            xref_count,
            xref_unanchored,
            currency.data_current_to,
        )

    def _load_edition(self, data: dict[str, Any]) -> tuple[Code, CodeEdition]:
        # Only set what the payload actually carries.  CCM ships neither
        # ``display_name`` nor ``is_national``, so a default here is not a
        # default at all — it is an overwrite that runs on every reload, and
        # the ``update_or_create`` below spends it on a row somebody else
        # seeded.  That is how the one code we serve came to have an empty
        # display name while every code we do not serve kept its own: the
        # unserved ones are never reloaded.  A national code would lose
        # ``is_national`` the same way, and nothing would report it.
        # Precedence: the payload, then the repository, then leave the row
        # alone.  Never a literal default — CCM ships neither key, so a
        # ``data.get(key, "")`` is not a default but an overwrite that runs on
        # every reload and spends itself on a row seeded elsewhere.  That is
        # how the one code we serve came to have an empty display name while
        # every code we do not serve kept its own: the unserved ones are never
        # reloaded.  ``is_national`` had the same defect and would have
        # un-flagged a national code with nothing to report it.
        code_defaults: dict[str, Any] = {}
        for key in ("display_name", "is_national"):
            if key in data:
                code_defaults[key] = data[key]
        # The reader-facing name, from version control.  It outranks the stored
        # row on purpose: the row's value has no traceable origin, which is the
        # state this map exists to end.  A code absent from the map keeps
        # whatever the row holds.
        if "display_name" not in code_defaults and data["code"] in DISPLAY_NAMES:
            code_defaults["display_name"] = DISPLAY_NAMES[data["code"]]
        # Only set when known — never null out a date seeded by other means
        # (e.g. admin) for a code this dict hasn't caught up with.
        if data["code"] in self.FIRST_EDITION_DATES:
            code_defaults["first_edition_date"] = self.FIRST_EDITION_DATES[data["code"]]
        code, _ = Code.objects.update_or_create(
            code=data["code"], defaults=code_defaults,
        )
        edition, _ = CodeEdition.objects.update_or_create(
            code=code,
            edition_id=data["edition"],
            defaults={
                "year": int(data.get("year", data["edition"])),
                "effective_date": _require_date(data.get("effective_date"), "effective_date"),
                "ineffective_date": _parse_date(data.get("ineffective_date")),
                "amendment_chain_complete": data.get("amendment_chain_complete", False),
                "verified": data.get("verified", False),
            },
        )

        province = data.get("province") or self.CODE_PROVINCES.get(data["code"])
        if province:
            ProvinceCode.objects.update_or_create(
                province=province,
                defaults={"code": code},
            )

        # Clear existing provenance data for idempotency.  CASCADE on
        # ProvisionMapping.{old,new}_provision cleans up dangling mappings
        # (including cross-edition ones touching this edition) automatically.
        # CASCADE on RegulationAsset.regulation cleans up assets too.
        edition.transition_rules.all().delete()
        edition.provisions.all().delete()
        edition.regulations.all().delete()

        # The CASCADE above also kills cross-edition mapping rows touching
        # this edition, so any coverage claim over those rows must die with
        # them — a stale EditionTransition with its rows gone would make the
        # lineage resolver mint false "discontinued" verdicts.  The payload's
        # mapping_coverage re-declares whatever this load still covers.
        EditionTransition.objects.filter(
            Q(old_edition=edition) | Q(new_edition=edition)
        ).delete()

        # Same symmetry for per-provision dispositions.  Old-side rows die
        # with the provisions CASCADE above, but rows *targeting* this
        # edition were declared by this edition's payload — wipe them so a
        # stale override can't outlive the load that asserted it.
        ProvisionDisposition.objects.filter(new_edition=edition).delete()

        return code, edition

    def _load_regulations(
        self, edition: CodeEdition, regulations: list[dict[str, Any]]
    ) -> dict[str, Regulation]:
        reg_lookup: dict[str, Regulation] = {}

        for reg_data in regulations:
            _check_regulation(reg_data)
            reg_id = reg_data["reg_id"]
            reg = Regulation.objects.create(
                reg_id=reg_id,
                edition=edition,
                role=reg_data["role"],
                filed_date=_parse_date(reg_data["filed_date"]),
                effective_date=_require_date(
                    reg_data["effective_date"], f"{reg_id}.effective_date",
                ),
                source_doc=reg_data["source_doc"],
                source_url=reg_data["source_url"],
                source_kind=reg_data["source_kind"],
                source_citation=reg_data.get("source_citation", ""),
                commencement=reg_data["commencement"],
            )
            reg_lookup[reg_id] = reg

        # Second pass: set amends FK
        for reg_data in regulations:
            amends_id = reg_data["amends"]
            if amends_id is None:
                continue
            if amends_id not in reg_lookup:
                raise CommandError(
                    f"Regulation {reg_data['reg_id']!r} amends {amends_id!r}, "
                    f"which is not a regulation of this edition."
                )
            reg = reg_lookup[reg_data["reg_id"]]
            reg.amends = reg_lookup[amends_id]
            reg.save(update_fields=["amends"])

        return reg_lookup

    def _load_reg_clauses(
        self,
        reg_lookup: dict[str, Regulation],
        regulations: list[dict[str, Any]],
    ) -> dict[tuple[str, str], RegClause]:
        """Build RegClause rows from each regulation's clauses[].

        Meta-amendment back-pointer stubs (clauses carrying only
        ``reg_clause_id`` + ``amended_by``, no ``action``/``target_*``) and
        full clauses for the same ``(regulation, reg_clause_id)`` are merged
        into one row to satisfy the unique constraint.  The full clause
        wins on the populated fields; ``amended_by`` from the stub is
        preserved when the full clause lacks it.
        """
        merged: dict[tuple[str, str], dict[str, Any]] = {}

        for reg_data in regulations:
            reg_id = reg_data["reg_id"]
            for cl_data in reg_data.get("reg_clauses", []):
                reg_clause_id = cl_data["reg_clause_id"]
                key = (reg_id, reg_clause_id)
                existing = merged.get(key)
                if existing is None:
                    merged[key] = dict(cl_data)
                    continue
                # Merge: prefer non-empty fields from whichever entry has them.
                for field, value in cl_data.items():
                    cur = existing.get(field)
                    if cur in (None, "", []) and value not in (None, "", []):
                        existing[field] = value
                # amended_by is a list — concatenate if both have it.
                stub_ab = cl_data.get("amended_by")
                full_ab = existing.get("amended_by")
                if stub_ab and full_ab and stub_ab is not full_ab:
                    seen = {json.dumps(e, sort_keys=True) for e in full_ab}
                    for entry in stub_ab:
                        if json.dumps(entry, sort_keys=True) not in seen:
                            full_ab.append(entry)
                    existing["amended_by"] = full_ab

        commencement_by_reg_clause = self._resolve_reg_clause_commencement(regulations)

        reg_clause_lookup: dict[tuple[str, str], RegClause] = {}
        reg_clauses_to_create: list[RegClause] = []
        for (reg_id, reg_clause_id), cl_data in merged.items():
            reg_clause = RegClause(
                regulation=reg_lookup[reg_id],
                reg_clause_id=reg_clause_id,
                parent_reg_clause=cl_data.get("parent_reg_clause", ""),
                action=cl_data.get("action", ""),
                target_level=cl_data.get("target_level", ""),
                target_id=cl_data.get("target_id", ""),
                target_division=cl_data.get("target_division", ""),
                target_reg=cl_data.get("target_reg", ""),
                effective_date=_parse_date(cl_data.get("effective_date")),
                reg_clause_text=cl_data.get("reg_clause_text", ""),
                strike_text=cl_data.get("strike_text"),
                sub_text=cl_data.get("sub_text"),
                add_text=cl_data.get("add_text", ""),
                add_anchor=cl_data.get("add_anchor", ""),
                directives=cl_data.get("directives"),
                commencement=commencement_by_reg_clause.get((reg_id, reg_clause_id)),
                out_of_scope_reason=_out_of_scope_reason(reg_id, cl_data),
                amended_by=cl_data.get("amended_by"),
                page=cl_data.get("page"),
                bbox=cl_data.get("bbox"),
                overlay=cl_data.get("overlay"),
            )
            reg_clauses_to_create.append(reg_clause)
            reg_clause_lookup[(reg_id, reg_clause_id)] = reg_clause

        if reg_clauses_to_create:
            RegClause.objects.bulk_create(reg_clauses_to_create)

        return reg_clause_lookup

    def _resolve_reg_clause_commencement(
        self, regulations: list[dict[str, Any]],
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Map each ``(reg_id, reg_clause_id)`` to the commencement entry that set
        its ``effective_date`` — the clause-side companion the contract added
        as ``resolved_reg_clauses`` (CCM provenance contract).

        A regulation's ``commencement`` schedule is a default entry plus
        deferred entries; each deferred entry names the clause ids it governs
        in ``resolved_reg_clauses``.  We invert that to clause -> entry, with the
        default entry covering any clause no deferred entry claims (its
        ``effective_date`` is then the regulation's blanket date).  CCM now
        normalises ``resolved_reg_clauses`` to the same form as ``reg_clause_id``, so
        the ids match directly.  One that matches no clause is warned, not
        silently dropped — it would signal a regression in that normalisation.
        """
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for reg_data in regulations:
            reg_id = reg_data["reg_id"]
            entries = reg_data.get("commencement") or []
            if not entries:
                continue
            default_entry = next(
                (e for e in entries if e.get("is_default")), None
            )
            reg_clause_ids = {
                cl["reg_clause_id"] for cl in reg_data.get("reg_clauses", [])
            }

            claimed: set[str] = set()
            for entry in entries:
                for rc in entry.get("resolved_reg_clauses") or []:
                    if rc not in reg_clause_ids:
                        logger.warning(
                            "Reg %s commencement entry %r: resolved_reg_clauses id "
                            "%r matches no reg_clause_id", reg_id, entry.get("reg_clause"), rc,
                        )
                        continue
                    out[(reg_id, rc)] = entry
                    claimed.add(rc)

            # Clauses no deferred entry claims fall under the default entry.
            if default_entry is not None:
                for cid in reg_clause_ids:
                    if cid not in claimed:
                        out.setdefault((reg_id, cid), default_entry)

        return out

    def _load_assets(
        self,
        reg_lookup: dict[str, Regulation],
        regulations: list[dict[str, Any]],
    ) -> int:
        """Persist ``regulations[].assets[]`` manifest entries.

        The bytes themselves are mirrored by ``sync_images`` — this step
        only writes the manifest so the FK ``regulation.assets`` is
        populated for ingest-time verification and for later
        serving/auditing.

        This is the *source-filing* set.  It is not what a reader needs; see
        :meth:`_load_version_assets` for the set the served HTML names.
        """
        assets_to_create: list[RegulationAsset] = []
        for reg_data in regulations:
            reg_id = reg_data["reg_id"]
            regulation = reg_lookup.get(reg_id)
            if regulation is None:
                continue
            for asset_data in reg_data.get("assets", []) or []:
                fields = _asset_fields(asset_data)
                if fields is None:
                    continue
                assets_to_create.append(
                    RegulationAsset(regulation=regulation, **fields)
                )

        if assets_to_create:
            RegulationAsset.objects.bulk_create(assets_to_create)

        return len(assets_to_create)

    def _load_version_assets(
        self,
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
                    fields = _asset_fields(asset_data)
                    if fields is None:
                        continue
                    assets_to_create.append(
                        ProvisionVersionAsset(version=version, **fields)
                    )

        if assets_to_create:
            ProvisionVersionAsset.objects.bulk_create(assets_to_create)

        return len(assets_to_create)

    def _load_provisions(
        self,
        edition: CodeEdition,
        provisions: list[dict[str, Any]],
    ) -> dict[tuple[str, str], CodeEditionProvision]:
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

    def _load_versions(
        self,
        prov_lookup: dict[tuple[str, str], CodeEditionProvision],
        provisions: list[dict[str, Any]],
    ) -> dict[tuple[str, str, int], CodeEditionProvisionVersion]:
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
                    effective_date=_require_date(
                        ver_data.get("effective_date"),
                        f"{provision_id} v{version_num}.effective_date",
                    ),
                    ineffective_date=_parse_date(ver_data.get("ineffective_date")),
                    title=ver_data.get("title", ""),
                    html=ver_data.get("html", ""),
                    page_images=ver_data.get("page_images"),
                    keyword_counts=ver_data.get("keyword_counts"),
                    title_keyword_counts=ver_data.get("title_keyword_counts"),
                    notes=normalize_loaded_notes(ver_data.get("notes")),
                    revoked=bool(ver_data.get("revoked", False)),
                    transition_rule_ids=ver_data.get("transition_rule_ids", []),
                    **_text_change(ver_data, f"{provision_id} v{version_num}"),
                )
                versions_to_create.append(version)
                version_lookup[(provision_id, division, version_num)] = version

        self._check_every_provision_has_a_version(provisions)
        self._check_in_force_overlaps(versions_to_create)

        if versions_to_create:
            CodeEditionProvisionVersion.objects.bulk_create(versions_to_create)

        return version_lookup

    def _check_every_provision_has_a_version(
        self, provisions: list[dict[str, Any]]
    ) -> None:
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

    def _check_in_force_overlaps(
        self, versions: list[CodeEditionProvisionVersion]
    ) -> None:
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
            peak = _max_concurrent_in_force(intervals)
            if peak >= 3:
                prov = provisions[key]
                raise CommandError(
                    f"Provision {prov.provision_id!r} (division {prov.division!r}) "
                    f"has {peak} versions in force simultaneously; the transition "
                    f"model supports at most 2. Fix the upstream "
                    f"effective_date/ineffective_date ranges."
                )

    def _load_version_reg_clause_links(
        self,
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        reg_clause_lookup: dict[tuple[str, str], RegClause],
        reg_lookup: dict[str, Regulation],
        provisions: list[dict[str, Any]],
    ) -> int:
        """Populate ``CodeEditionProvisionVersionRegClause`` from
        ``versions[].clauses[]``.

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

    def _load_tables(
        self,
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        provisions: list[dict[str, Any]],
    ) -> int:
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

    def _resolve_transition_provisions(
        self,
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        prov_lookup: dict[tuple[str, str], CodeEditionProvision],
        provisions: list[dict[str, Any]],
    ) -> None:
        """Resolve ``transition_provision_ref`` records to FK pins.

        Contract shape (CCM impl-57):
        ``{"provision_id": str, "division": str, "version": int}``.
        Hard error on the legacy ``transition_provision_id`` string.
        """
        del prov_lookup  # impl-57: no longer needed; the ref carries division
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

    def _load_transition_rules(
        self,
        edition: CodeEdition,
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        reg_clause_lookup: dict[tuple[str, str], RegClause],
        rules: list[dict[str, Any]],
    ) -> int:
        """Store ``transition_rules[]``; raise when a rule or a link is not complete."""
        rows: list[TransitionRule] = []
        for rule in rules:
            rule_id = rule["rule_id"]
            _check_rule_keys(rule_id, rule)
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
                cutoff_date=_require_date(rule["cutoff_date"], f"{rule_id}.cutoff_date"),
                as_read_on=_require_date(rule["as_read_on"], f"{rule_id}.as_read_on"),
                permits=rule.get("permits", []),
                permit_issued_before=_parse_date(rule.get("permit_issued_before")),
                application_before=_parse_date(rule.get("application_before")),
                application_drawings_complete_before=_parse_date(
                    rule.get("application_drawings_complete_before")
                ),
                application_under_earlier_text=rule.get("application_under_earlier_text", False),
                construction_start_months=rule.get("construction_start_months"),
                construction_start_by=_parse_date(rule.get("construction_start_by")),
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

    def _load_provision_mappings(
        self,
        code: Code,
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        provision_mappings: list[dict[str, Any]],
    ) -> int:
        active_mappings = [
            mapping_data
            for mapping_data in provision_mappings
            if mapping_data["new_provision_id"] != self.NOT_PROCESSED_SENTINEL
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
                **_text_change(
                    mapping_data, f"Mapping {old_provision_id} -> {new_provision_id}"),
            ))

        if mappings_to_create:
            ProvisionMapping.objects.bulk_create(mappings_to_create)

        return len(mappings_to_create)

    def _container_html(
        self, provisions: list[dict[str, Any]]
    ) -> dict[tuple[str, str, int], dict[tuple[str, str], str]]:
        """Every emitted string a citation span can index, per version.

        Keyed ``(container, table_id)``: ``("body", "")`` is the version's own
        html, ``("table", tid)`` / ``("note", tid)`` a table's html / notes.
        Built from the payload (not the ORM) because this runs mid-load, before
        the table rows are queryable.
        """
        strings: dict[tuple[str, str, int], dict[tuple[str, str], str]] = {}
        for prov_data in provisions:
            provision_id = prov_data["provision_id"]
            division = prov_data.get("division", "")
            for ver_data in prov_data.get("versions", []):
                by_container: dict[tuple[str, str], str] = {
                    ("body", ""): ver_data.get("html", "") or "",
                }
                for tbl in ver_data.get("tables", []):
                    table_id = tbl["table_id"]
                    by_container[("table", table_id)] = tbl.get("html", "") or ""
                    by_container[("note", table_id)] = tbl.get("notes", "") or ""
                strings[(provision_id, division, ver_data["version"])] = by_container
        return strings

    def _load_cross_references(
        self,
        prov_lookup: dict[tuple[str, str], CodeEditionProvision],
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        provisions: list[dict[str, Any]],
        cross_references: list[dict[str, Any]],
    ) -> tuple[int, int]:
        """Persist the top-level ``cross_references[]`` array.

        Each record is one resolved internal citation (contract §
        ``cross_references[]``).  Two things are stored **verbatim** because
        the producer resolved them with the whole edition in hand, and a second
        derivation here could only disagree: ``targets`` (the target's version
        timeline clipped to the citing version's window — the same discipline
        as the transition ``pair_key``) and the ``container`` / ``start`` /
        ``end`` span saying exactly which characters of which emitted string
        the citation occupies.

        Pre-span payloads (built before CCM shipped offsets) carry neither, so
        ``assign_occurrences`` derives a position per container by matching the
        surface text.  That path is lossy — see ``corpus.cross_refs`` — and dies
        with the next edition rebuild.

        A record whose ``to_provision_id`` is empty is a curator **no-link**
        correction (the printed id was never enacted) — stored with a null FK
        so the citation and its note still reach the reader.
        """
        container_html = self._container_html(provisions)
        # Grouped per (version, container) — the unit ``assign_occurrences``
        # searches.  Keyed by lookup tuple rather than model instance:
        # ``Model.__hash__`` raises on an unsaved row, and this runs inside the
        # transaction that created them.
        grouped: dict[
            tuple[tuple[str, str, int], str, str], list[ProvisionCrossReference]
        ] = {}
        missing_targets = 0
        missing_alt_targets = 0
        spanned = 0
        # Curator "intended reading" specs, keyed by ``id()`` of the parent
        # record — the records are unsaved here (``Model.__hash__`` raises on a
        # null pk), so ``id()`` is the only safe handle until ``bulk_create``
        # backfills the pks.
        alt_specs: dict[
            int, list[tuple[CodeEditionProvision | None, list[dict[str, Any]]]]
        ] = {}

        for order, ref_data in enumerate(cross_references):
            from_key = (
                ref_data["from_provision_id"],
                ref_data.get("from_division", ""),
                ref_data["from_version"],
            )
            version = version_lookup.get(from_key)
            if version is None:
                logger.warning(
                    "Cross-reference from unknown version %s/%s v%s; skipping",
                    *from_key,
                )
                continue

            to_provision: CodeEditionProvision | None = None
            to_id = ref_data.get("to_provision_id", "")
            if to_id:
                to_provision = prov_lookup.get(
                    (to_id, ref_data.get("to_division", ""))
                )
                if to_provision is None:
                    # The producer raises on unresolved citations, so this is a
                    # payload/ingest mismatch rather than expected data.
                    missing_targets += 1
                    logger.warning(
                        "Cross-reference %s -> %s: target provision not found",
                        ref_data["from_provision_id"], to_id,
                    )
                    continue

            container = ref_data.get("container") or ProvisionCrossReference.Container.BODY
            table_id = ref_data.get("table_id", "")
            start, end = ref_data.get("start"), ref_data.get("end")
            if (start is None) != (end is None):
                raise CommandError(
                    f"Cross-reference from {from_key} ({container}/{table_id}) has "
                    f"half-specified span: start={start!r}, end={end!r}."
                )
            if start is not None and end is not None:
                spanned += 1
            record = ProvisionCrossReference(
                from_version=version,
                to_provision=to_provision,
                surface_text=ref_data["surface_text"],
                container=container,
                table_id=table_id,
                start=start,
                end=end,
                targets=ref_data.get("targets", []),
                note=ref_data.get("note", ""),
                order=order,
            )
            grouped.setdefault((from_key, container, table_id), []).append(record)

            # ``alternates`` is omitted when empty (contract §cross_references[]),
            # so ``.get`` with a default, not ``[key]``.  Each carries the same
            # three keys the primary does; store ``targets`` verbatim.
            resolved_alts: list[
                tuple[CodeEditionProvision | None, list[dict[str, Any]]]
            ] = []
            for alt in ref_data.get("alternates", []):
                alt_id = alt.get("to_provision_id", "")
                alt_provision = (
                    prov_lookup.get((alt_id, alt.get("to_division", "")))
                    if alt_id else None
                )
                if alt_id and alt_provision is None:
                    missing_alt_targets += 1
                    logger.warning(
                        "Cross-reference %s -> %s: alternate provision not found",
                        ref_data["from_provision_id"], alt_id,
                    )
                    continue
                resolved_alts.append((alt_provision, alt.get("targets", [])))
            if resolved_alts:
                alt_specs[id(record)] = resolved_alts

        to_create: list[ProvisionCrossReference] = []
        unanchored = 0
        for (from_key, container, table_id), records in grouped.items():
            html = container_html.get(from_key, {}).get((container, table_id), "")
            spans: list[tuple[int, int]] = []
            for record in records:
                if record.start is not None and record.end is not None:
                    if (
                        isinstance(record.start, bool)
                        or isinstance(record.end, bool)
                        or not isinstance(record.start, int)
                        or not isinstance(record.end, int)
                        or not (0 <= record.start < record.end <= len(html))
                    ):
                        raise CommandError(
                            f"Cross-reference from {from_key} ({container}/{table_id}) has "
                            f"invalid span ({record.start!r}, {record.end!r}) for "
                            f"html length {len(html)}."
                        )
                    spans.append((record.start, record.end))
            spans.sort()
            for (prev_start, prev_end), (curr_start, curr_end) in zip(
                spans, spans[1:], strict=False
            ):
                if prev_end > curr_start:
                    raise CommandError(
                        f"Cross-reference spans overlap in {from_key} ({container}/{table_id}): "
                        f"({prev_start}, {prev_end}) and ({curr_start}, {curr_end})."
                    )
            unanchored += assign_occurrences(html, records)
            to_create.extend(records)

        if to_create:
            ProvisionCrossReference.objects.bulk_create(to_create)

        # Alternates need the parent pk, so build them after the parents land.
        alternates_to_create: list[ProvisionCrossReferenceAlternate] = []
        for record in to_create:
            for alt_order, (alt_provision, alt_targets) in enumerate(
                alt_specs.get(id(record), [])
            ):
                alternates_to_create.append(
                    ProvisionCrossReferenceAlternate(
                        cross_reference=record,
                        to_provision=alt_provision,
                        targets=alt_targets,
                        order=alt_order,
                    )
                )
        if alternates_to_create:
            ProvisionCrossReferenceAlternate.objects.bulk_create(alternates_to_create)
            logger.info(
                "%d cross-references carry a curator's intended-reading alternate",
                len(alternates_to_create),
            )

        if unanchored:
            # Pre-span payloads only: citations straddling a block boundary in
            # the emitted html (CCM matched on normalised text).  They still
            # list under "cites"/"cited by", they just don't link inline.
            logger.warning(
                "%d of %d cross-references carry no producer span and could "
                "not be anchored by surface text; they render as plain text",
                unanchored, len(to_create),
            )
        if to_create and spanned != len(to_create):
            logger.info(
                "%d of %d cross-references carry producer spans",
                spanned, len(to_create),
            )
        if missing_targets:
            logger.warning(
                "%d cross-references named a target provision absent from this "
                "payload and were dropped", missing_targets,
            )
        if missing_alt_targets:
            logger.warning(
                "%d cross-references named an alternate provision absent from "
                "this payload; the alternate was dropped (printed link stands)",
                missing_alt_targets,
            )

        return len(to_create), unanchored

    def _load_provision_dispositions(
        self,
        code: Code,
        version_lookup: dict[tuple[str, str, int], CodeEditionProvisionVersion],
        discontinuations: list[dict[str, Any]],
        provision_mappings: list[dict[str, Any]],
    ) -> int:
        """Persist per-provision disposition overrides for covered transitions.

        Two payload sources feed one record type: explicit
        ``provision_discontinuations`` entries, and ``provision_mappings``
        rows carrying the ``"not_processed"`` sentinel (content delegated
        outside the corpus, e.g. OBC 2006 Part 12 → SB-12).  These records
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
            if row["new_provision_id"] == self.NOT_PROCESSED_SENTINEL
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

    def _load_mapping_coverage(
        self, code: Code, mapping_coverage: list[dict[str, Any]]
    ) -> int:
        """Persist the payload's explicit transition-coverage declarations.

        Each entry asserts "the old→new edition transition's provision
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

    def _update_version_counts(
        self,
        prov_lookup: dict[tuple[str, str], CodeEditionProvision],
    ) -> None:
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
