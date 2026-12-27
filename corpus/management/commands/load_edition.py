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
from django.db.models import Q

from core.models import (
    Code,
    CodeEdition,
    CorpusCurrency,
    EditionTransition,
    ProvinceCode,
    ProvisionDisposition,
)
from corpus.loader.cross_refs import load_cross_references
from corpus.loader.lineage import (
    NOT_PROCESSED_SENTINEL,
    load_mapping_coverage,
    load_provision_dispositions,
    load_provision_mappings,
)
from corpus.loader.provisions import (
    load_provisions,
    load_tables,
    load_transition_rules,
    load_version_assets,
    load_version_reg_clause_links,
    load_versions,
    resolve_transition_provisions,
    update_version_counts,
)
from corpus.loader.regulations import (
    load_reg_clauses,
    load_regulation_assets,
    load_regulations,
)
from corpus.loader.validation import parse_loader_date, require_loader_date
from data.code_metadata import DISPLAY_NAMES

logger = Logger(__name__)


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
    NOT_PROCESSED_SENTINEL = NOT_PROCESSED_SENTINEL

    def add_arguments(self, parser: Any) -> None:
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
            dated.append((require_loader_date(data["effective_date"], "effective_date"), path))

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
            regulations_data = data["regulations"]
            provisions_data = data.get("provisions", [])
            reg_lookup = load_regulations(edition, regulations_data)
            reg_clause_lookup = load_reg_clauses(reg_lookup, regulations_data)
            asset_count = load_regulation_assets(reg_lookup, regulations_data)
            prov_lookup = load_provisions(edition, provisions_data)
            version_lookup = load_versions(prov_lookup, provisions_data)
            reg_clause_link_count = load_version_reg_clause_links(
                version_lookup, reg_clause_lookup, reg_lookup, provisions_data,
            )
            table_count = load_tables(version_lookup, provisions_data)
            version_asset_count = load_version_assets(version_lookup, provisions_data)
            resolve_transition_provisions(version_lookup, provisions_data)
            rule_count = load_transition_rules(
                edition, version_lookup, reg_clause_lookup, data["transition_rules"],
            )
            update_version_counts(prov_lookup)
            mapping_count = load_provision_mappings(
                code, version_lookup, data.get("provision_mappings", []),
            )
            disposition_count = load_provision_dispositions(
                code,
                version_lookup,
                data.get("provision_discontinuations", []),
                data.get("provision_mappings", []),
            )
            coverage_count = load_mapping_coverage(
                code, data.get("mapping_coverage", []),
            )
            xref_count, xref_unanchored = load_cross_references(
                prov_lookup, version_lookup, provisions_data,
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
                "effective_date": require_loader_date(
                    data.get("effective_date"), "effective_date",
                ),
                "ineffective_date": parse_loader_date(data.get("ineffective_date")),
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
