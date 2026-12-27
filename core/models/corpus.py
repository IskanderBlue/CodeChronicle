"""Codes, editions, consolidations, regulations, clauses, assets, and corpus currency."""

import re
from datetime import date, timedelta
from typing import TYPE_CHECKING

from django.db import models
from django.db.models import Count, Max, Min

from data.regulation_citation import regulation_citation

if TYPE_CHECKING:
    from core.models.provisions import (
        CodeEditionProvision,
        CodeEditionProvisionVersion,
        TransitionRule,
    )


def natural_provision_key(provision_id: str) -> tuple[tuple[int, int, str], ...]:
    """Sort key that orders 'A.1.10.' after 'A.1.9.' (numeric segments).

    Each segment is wrapped as ``(kind, number, text)`` so numeric and word
    segments never compare directly — a subtree can mix shapes like 'Part 3'
    and '3.17.', and a bare ``(int | str)`` tuple would raise ``TypeError`` on
    the cross-type compare.  Lives here rather than in a view because every
    surface that lists provisions needs the same order.
    """
    parts = re.split(r"(\d+)", provision_id or "")
    return tuple(
        (0, int(p), "") if p.isdigit() else (1, 0, p.lower())
        for p in parts if p
    )

class Code(models.Model):
    """
    A building code system (e.g., OBC, NBC).
    """

    code = models.CharField(max_length=20, unique=True)
    display_name = models.CharField(max_length=200, blank=True, default="")
    is_national = models.BooleanField(default=False)
    document_type = models.CharField(
        max_length=20,
        default="code",
        choices=[("code", "code"), ("guide", "guide")],
    )
    #: Real-world in-force date of the code's *first edition ever* (OBC:
    #: 1975-12-31) — a seeded fact, not derivable from loaded data, since
    #: real edition history extends before our corpus window.  Lets the
    #: lineage resolver tell "this is the first edition" (predecessor
    #: endpoint) from "earlier editions exist but aren't covered" (no data
    #: yet).  Null = unknown → the resolver defaults to "no data yet".
    #: Seeded by ``load_edition`` (so it survives a codes wipe + reload).
    first_edition_date = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "codes"
        verbose_name = "Code"
        verbose_name_plural = "Codes"

    def __str__(self):
        return self.code

class CodeEdition(models.Model):
    """
    A specific edition/version of a code system.
    """

    # Reverse relations — declared for Pyright (no plugin); the mypy
    # django-stubs plugin infers these from the related_name on the FK side.
    regulations: "models.Manager[Regulation]"
    provisions: "models.Manager[CodeEditionProvision]"
    consolidations: "models.Manager[Consolidation]"
    transition_rules: "models.Manager[TransitionRule]"
    # FK id-shadow, plugin-only — declared for Pyright.
    code_id: int

    code = models.ForeignKey(Code, on_delete=models.CASCADE, related_name="editions")
    edition_id = models.CharField(max_length=50)
    year = models.IntegerField()
    effective_date = models.DateField()
    ineffective_date = models.DateField(null=True, blank=True)
    amendment_chain_complete = models.BooleanField(default=False)
    #: CCM publish gate.  ``amendment_chain_complete`` only means every
    #: amending regulation was processed; ``verified`` means the resulting
    #: reconstruction's discrepancies against the consolidation record have
    #: also been reviewed.  Public surfaces (the Sources page) list only
    #: verified editions.
    verified = models.BooleanField(default=False)
    version_number = models.IntegerField(null=True, blank=True)
    source = models.CharField(max_length=50, blank=True, default="")
    is_guide = models.BooleanField(default=False)

    class Meta:
        db_table = "code_editions"
        verbose_name = "Code Edition"
        verbose_name_plural = "Code Editions"
        constraints = [
            models.UniqueConstraint(
                fields=["code", "edition_id"], name="code_edition_code_edition_unique"
            ),
        ]
        indexes = [
            models.Index(fields=["code", "effective_date"], name="code_edition_effective_idx"),
        ]

    def __str__(self):
        return f"{self.code.code}_{self.edition_id}"

    @property
    def code_name(self) -> str:
        return f"{self.code.code}_{self.edition_id}"

class ConsolidationManager(models.Manager["Consolidation"]):
    def resolve(
        self, edition_id: int, on_date: date | None
    ) -> "Consolidation | None":
        """The consolidation snapshot covering ``on_date`` for an edition.

        ``effective_to`` is the inclusive last day of the period (a zero-range
        point ``[d, d]`` for the current consolidation), so coverage is the closed
        interval ``effective_from <= on_date <= effective_to``. A date past the
        current point is therefore *not* covered — it rests on reconstruction
        (verification-coverage decision 4), and source-link callers query with the
        version's own ``effective_date`` (== the current row's ``effective_from``),
        which the point still covers. Overlaps (the brief windows where two
        editions' consolidated regs coexist) are broken by the latest-starting
        period. Returns None when no period covers the date — pre-e-Laws spans get
        no link, never a guess.
        """
        if on_date is None:
            return None
        return (
            self.filter(
                edition_id=edition_id,
                effective_from__lte=on_date,
                effective_to__gte=on_date,
            )
            .order_by("-effective_from")
            .first()
        )

class Consolidation(models.Model):
    """A point-in-time e-Laws consolidation of an edition's consolidated reg.

    NOT a source (the regulation is the source) — a formatted, assembled view of
    the code we link to so a provision can be read "as it stood" on a date.
    e-Laws republishes one per amendment commencement, each covering a date
    range; rows are built from the cached consolidation pages' own period banners
    by ``scripts/build_elaws_consolidations.py`` and loaded by
    ``load_consolidations``. ``version`` is the e-Laws version number (the
    ``/v38`` in the URL), distinct from CCM's internal version index.
    """

    # FK id-shadow, plugin-only — declared for Pyright.
    edition_id: int

    edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="consolidations"
    )
    version = models.PositiveSmallIntegerField()
    url = models.URLField(max_length=500)
    effective_from = models.DateField()
    #: Inclusive last day e-Laws states for the period. A closed historical period
    #: is genuinely ``[from, to]`` (e-Laws republished at its end, proving the text
    #: held). The *current* consolidation has no closing republication, so it is a
    #: zero-range point ``[d, d]`` (``effective_to == effective_from``): attested at
    #: the instant, no forward promise. NULL is not used — a date past the current
    #: point falls into the open, reconstruction-only tail (verification-coverage
    #: decision 4), it is not "covered" by the current row.
    effective_to = models.DateField()

    # Explicit annotation so Pyright (no plugin) resolves the manager's
    # ``resolve`` method rather than falling back to the base Manager.
    objects: "ConsolidationManager" = ConsolidationManager()

    class Meta:
        db_table = "consolidations"
        ordering = ["edition", "version"]
        constraints = [
            models.UniqueConstraint(
                fields=["edition", "version"], name="elaws_consolidation_edition_version_unique"
            ),
        ]
        indexes = [
            models.Index(
                fields=["edition", "effective_from", "effective_to"],
                name="elaws_consolidation_window_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.edition} consolidation v{self.version}"

class ProvinceCode(models.Model):
    """
    Map a province abbreviation to its primary code system.
    """

    province = models.CharField(max_length=2, unique=True)
    code = models.ForeignKey(Code, on_delete=models.CASCADE, related_name="provinces")

    class Meta:
        db_table = "province_codes"
        verbose_name = "Province Code"
        verbose_name_plural = "Province Codes"

    def __str__(self):
        return f"{self.province} -> {self.code.code}"

class Regulation(models.Model):
    """An Ontario regulation — base code enactment or amendment."""

    # Reverse relations (see note on CodeEdition).
    reg_clauses: "models.Manager[RegClause]"
    assets: "models.Manager[RegulationAsset]"

    class Role(models.TextChoices):
        BASE = "base", "Base"
        # A complete revision (R.R.O. 1990, Reg. 61): from its effective date it
        # replaces the full text of the edition.  Like the base, it amends
        # nothing and has no clause.
        REVISION = "revision", "Revision"
        AMENDMENT = "amendment", "Amendment"

    class SourceKind(models.TextChoices):
        # Where the regulation-as-enacted can be read online. NOT the e-Laws
        # consolidation snapshot (that is a point-in-time view of the assembled
        # code, modelled separately) — this is the authoritative published
        # instrument: an e-Laws regulation page, a gazette scan, etc.
        ELAWS = "elaws", "e-Laws"
        # A scanned volume on archive.org: The Ontario Gazette, or the Revised
        # Regulations of Ontario, which are not in the Gazette.
        ARCHIVE_ORG = "archive_org", "archive.org"
        ONTARIO_CA = "ontario_ca", "Ontario.ca"
        # A print that only the archive holds.  It has no online copy, so
        # ``source_url`` is empty and ``source_citation`` names the item.
        ARCHIVES_ONTARIO = "archives_ontario", "Archives of Ontario"
        OTHER = "other", "Other"

    reg_id = models.CharField(max_length=50, unique=True)
    edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="regulations"
    )
    role = models.CharField(max_length=20, choices=Role.choices)
    amends = models.ForeignKey(
        "self", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="amended_by",
    )
    filed_date = models.DateField(null=True, blank=True)
    effective_date = models.DateField()
    # The source file: the gazette .pdf or the e-Laws <filing>.html.
    source_doc = models.CharField(max_length=200, blank=True, default="")
    source_url = models.URLField(
        max_length=500,
        blank=True,
        default="",
        help_text=(
            "Authoritative online location of the regulation as enacted "
            "(e.g. its e-Laws regulation page or an archive.org scan). "
            "Supplied by CCM; absent → no source link is shown, never a guess."
        ),
    )
    source_kind = models.CharField(
        max_length=30,
        choices=SourceKind.choices,
        blank=True,
        default="",
        help_text="Which kind of source `source_url` points at, for labelling.",
    )
    source_citation = models.CharField(
        max_length=300,
        blank=True,
        default="",
        help_text="The archive item of a source that has no online copy.",
    )
    commencement = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "CCM-parsed commencement records: the regulation's default "
            "'comes into force on …' clause plus any staggered exceptions. "
            "Each record carries {reg_clause, is_default, commencement_reg_clause, "
            "effective_date, resolved_provisions, …}. The default record's "
            "date mirrors ``effective_date``; non-default records pin "
            "later in-force dates for the provisions they name."
        ),
    )

    class Meta:
        db_table = "regulations"
        indexes = [
            models.Index(fields=["edition", "effective_date"]),
        ]

    def __str__(self):
        return f"{self.citation} ({self.role})"

    @property
    def citation(self) -> str:
        """The instrument as a reader cites it: ``O. Reg. 350/06``.

        ``reg_id`` is the bare number.  On its own it names nothing — a reader
        cannot tell "350/06" from a date or a docket, and a machine reading it
        out of a structured block has no way to learn what it is.  The prefix
        is the part that makes it a citation, so it belongs to the model and
        not to each surface that prints one.

        Ontario's form, because Ontario is the only jurisdiction loaded.  A
        national or another province's instrument takes a different prefix; it
        is spelled once, here, so there is one place to widen it.
        """
        return regulation_citation(self.reg_id)

    @property
    def source_link_label(self) -> str:
        """Call-to-action for the source link, phrased per ``source_kind``.

        Each kind names its own phrase here, because "Other" has no name to
        view the source on. Mixed-case; the template upper-cases to match the
        header's mono style. Empty kind (url but no kind) falls back to the
        neutral "View source".
        """
        labels: dict[str, str] = {
            self.SourceKind.ELAWS.value: "View on e-Laws",
            self.SourceKind.ARCHIVE_ORG.value: "View on archive.org",
            self.SourceKind.ONTARIO_CA.value: "View on Ontario.ca",
            self.SourceKind.OTHER.value: "View source",
        }
        return labels.get(self.source_kind, "View source")

class RegClause(models.Model):
    """A single amendment directive within a regulation."""

    # Reverse relations (see note on CodeEdition).  The M2M back-accessor of
    # CodeEditionProvisionVersion.contributing_reg_clauses (related_name).
    contributed_to_versions: "models.Manager[CodeEditionProvisionVersion]"

    if TYPE_CHECKING:
        # Choice-field display methods Django generates at class creation.
        # The mypy plugin synthesises these; plain Pyright (editor) can't see
        # them, so declare the ones we call.  Guarded by TYPE_CHECKING so the
        # real generated methods are used at runtime.
        def get_action_display(self) -> str: ...
        def get_target_level_display(self) -> str: ...
        def get_out_of_scope_reason_display(self) -> str: ...

    class Action(models.TextChoices):
        REVOKE_AND_SUBSTITUTE = "revoke_and_substitute", "Revoke and substitute"
        AMEND_ADD = "amend_add", "Amend by adding"
        AMEND_STRIKE_SUB = "amend_strike_sub", "Amend by striking and substituting"
        REVOKE = "revoke", "Revoke"
        RENUMBER = "renumber", "Renumber"

    class TargetLevel(models.TextChoices):
        ARTICLE = "article", "Article"
        SENTENCE = "sentence", "Sentence"
        CODE_CLAUSE = "code_clause", "Clause"
        SUBCLAUSE = "subclause", "Subclause"
        SUBSECTION = "subsection", "Subsection"
        SECTION = "section", "Section"
        PART = "part", "Part"
        TABLE = "table", "Table"

    class OutOfScopeReason(models.TextChoices):
        COMMENCEMENT = "commencement", "Gives the date on which the regulation comes into force"
        REGULATION_TITLE = "regulation-title", "Changes the title of the regulation"
        TABLE_OF_CONTENTS = "table-of-contents", "Changes the Table of Contents"
        OTHER_REGULATION = "other-regulation", "Changes another regulation"

    regulation = models.ForeignKey(
        Regulation, on_delete=models.CASCADE, related_name="reg_clauses"
    )
    reg_clause_id = models.CharField(max_length=50)
    parent_reg_clause = models.CharField(max_length=50, blank=True, default="")
    action = models.CharField(
        max_length=50, choices=Action.choices, blank=True, default=""
    )
    target_level = models.CharField(
        max_length=50, choices=TargetLevel.choices, blank=True, default=""
    )
    target_id = models.CharField(max_length=200, blank=True, default="")
    target_division = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text=(
            "Division the target provision lives in, as a bare letter "
            "('A'/'B'/'C') matching CodeEditionProvision.division. Empty for "
            "division-less editions (OBC 1997) or clauses with no single "
            "division (meta-amendments)."
        ),
    )
    target_reg = models.CharField(max_length=50, blank=True, default="")
    effective_date = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "The clause's own commencement date — when this amending "
            "directive comes into force. Usually equal to the regulation's "
            "blanket effective_date, but Ontario regs routinely stagger "
            "commencement so a clause can come into force later (its date "
            "resolved by CCM from the regulation's commencement records)."
        ),
    )
    reg_clause_text = models.TextField(blank=True, default="")
    strike_text = models.TextField(null=True, blank=True)  # noqa: DJ001  # legacy nullable TextField
    sub_text = models.TextField(null=True, blank=True)  # noqa: DJ001  # legacy nullable TextField
    add_text = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Text inserted by an 'amend by adding' directive, anchored at "
            "``add_anchor``. Part of recording commencement at provision "
            "granularity: this is the content the clause brings into force "
            "on ``effective_date``."
        ),
    )
    add_anchor = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Where ``add_text`` is inserted, e.g. "
            "'after:CSA C22.2 No. 0.3, …'. The primary directive's anchor "
            "for a single-directive clause."
        ),
    )
    directives = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "Full decomposition of a clause that amends several targets — "
            "the list of {action, target_level, target_id, target_division, "
            "strike_text, sub_text, add_text, add_anchor, …} directives. The "
            "flat target_*/strike_*/sub_*/add_* fields mirror the primary "
            "(first) directive; this list carries them all so the clause's "
            "``effective_date`` (commencement) can be pinned onto every "
            "provision it touches, not just the primary target."
        ),
    )
    commencement = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "The single CommencementProvenance record that set this clause's "
            "``effective_date`` — the *why* behind the date: the verbatim "
            "commencement subsection, its ``source`` (parsed / "
            "commencement-input / regulations-act-default / catalog), and for "
            "derived dates the ``depends_on`` statute and ``computation``. "
            "Resolved at load from the regulation's commencement schedule via "
            "``resolved_reg_clauses`` (with the default entry as fallback); see "
            "load_edition._resolve_reg_clause_commencement. Mirrors one entry of "
            "``Regulation.commencement``."
        ),
    )
    out_of_scope_reason = models.CharField(
        max_length=50,
        choices=OutOfScopeReason.choices,
        blank=True,
        default="",
        help_text=(
            "Why the clause changes no provision. Empty for a clause that "
            "changes a provision."
        ),
    )
    amended_by = models.JSONField(null=True, blank=True)
    page = models.IntegerField(null=True, blank=True)
    bbox = models.JSONField(null=True, blank=True)
    overlay = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = "reg_clauses"
        indexes = [
            models.Index(fields=["regulation"]),
            models.Index(fields=["target_id"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["regulation", "reg_clause_id"],
                name="reg_clause_id_unique",
            ),
        ]

    def __str__(self):
        return f"{self.regulation.reg_id} cl. {self.reg_clause_id}"

class AssetManifestEntry(models.Model):
    """One mirrored binary that an e-Laws-derived HTML body references.

    Stored as a manifest only — the bytes live under the asset root at
    ``path`` (e.g. ``laws/images/en/R19088_e_files/image007.gif``), which
    ``sync_images`` publishes.  The same relative path is the URL path served
    at host root, so the inline ``<img src="/laws/images/...">`` references in
    ``versions[].html`` resolve without HTML rewriting.

    CCM emits the same five keys at two scopes, so this base holds them once
    and the two concrete models add only their owner.  See
    :class:`RegulationAsset` and :class:`ProvisionVersionAsset` for which
    scope answers which question.
    """

    path = models.CharField(max_length=500)
    original_url = models.CharField(max_length=500, blank=True, default="")
    sha256 = models.CharField(max_length=64, blank=True, default="")
    byte_size = models.BigIntegerField(null=True, blank=True)
    content_type = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        abstract = True

class RegulationAsset(AssetManifestEntry):
    """An inline asset a regulation's own filing carried.

    Mirrors ``regulations[].assets[]``.  This is the *source-filing* set: what
    the amending regulation shipped.  It is not the set a reader needs — the
    consolidated HTML a version stores names assets no single filing carried
    (:class:`ProvisionVersionAsset`).
    """

    regulation = models.ForeignKey(
        Regulation, on_delete=models.CASCADE, related_name="assets",
    )

    class Meta:
        db_table = "regulation_assets"
        constraints = [
            models.UniqueConstraint(
                fields=["regulation", "path"],
                name="regulation_asset_path_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["path"]),
        ]

    def __str__(self):
        return f"{self.regulation.reg_id} :: {self.path}"

class CorpusCurrency(models.Model):
    """Precomputed masthead provenance stamp — one row (a singleton).

    The masthead's job is to say *what corpus you're querying* (left) and
    *how current the consolidation is* (right).  The currency date is a real
    selling point for a forensic tool, so it must be genuine — never faked or
    hardcoded (design handoff README §"Masthead fix").  Deriving it means a
    ``MAX(effective_date)`` aggregate over the whole corpus; running that on
    every request would be wasteful, so we snapshot it whenever data is
    (re)loaded via :meth:`refresh` (called at the end of ``load_edition``).
    The context processor then serves it with a single PK read.
    """

    #: This model only ever holds one row; we pin it to this PK.
    SINGLETON_PK = 1

    corpus_label = models.CharField(max_length=200, default="Ontario Building Code")
    corpus_span = models.CharField(max_length=50, blank=True, default="")
    data_current_to = models.DateField(null=True, blank=True)
    #: The corpus's first covered date as a real date — the start of
    #: ``corpus_span`` (``MIN(effective_date)`` over the provenance corpus).
    #: Backs the search "as-of" picker's lower bound and the out-of-coverage
    #: date notice, so neither has to re-parse the formatted span string.
    coverage_start = models.DateField(null=True, blank=True)
    #: The corpus's last covered date as a real date — the end of
    #: ``corpus_span`` (last in-force day for a closed corpus, else the most
    #: recent amendment).  Backs the search "as-of" default so it matches the
    #: masthead end date without re-parsing the formatted span string.
    coverage_end = models.DateField(null=True, blank=True)
    refreshed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "corpus_currency"
        verbose_name = "Corpus Currency"
        verbose_name_plural = "Corpus Currency"

    def __str__(self) -> str:
        return f"{self.corpus_label} (current to {self.data_current_to})"

    @classmethod
    def get_solo(cls) -> "CorpusCurrency | None":
        """Return the singleton row, or ``None`` before the first load."""
        return cls.objects.filter(pk=cls.SINGLETON_PK).first()

    @classmethod
    def refresh(cls) -> "CorpusCurrency":
        """Recompute the masthead stamp from the *provenance* corpus and persist it.

        Scope is editions that actually carry regulation data — the
        version-tracked provenance system (currently OBC only).  The shared
        ``code_editions`` table also holds search-metadata-only editions for
        other codes (NBC, Quebec, …, back to 1997); those have no regulations
        and must NOT widen the corpus the regulation/provenance pages describe.

        - ``corpus_span`` = the precise window we cover: first in-force date →
          last covered date (``ineffective``/``superseded`` is exclusive, so we
          step back a day), or ``… – present`` if still current.  Full dates,
          derived from ``effective_date`` — not the edition-label ``year``.
        - ``data_current_to`` = how current the consolidation is.  Only set
          while the corpus is still in force (the most recent amendment we've
          ingested); for a closed/superseded corpus the span already states the
          end date, so this stays None and the masthead drops the redundant
          "current to" endpoint.
        - ``corpus_label`` = a provenance code's display name, else the Ontario
          default.
        """
        def _fmt(d: date) -> str:
            # ISO 8601 calendar date (e.g. "2014-01-01").
            return d.isoformat()

        prov_editions = CodeEdition.objects.annotate(
            _reg_count=Count("regulations")
        ).filter(_reg_count__gt=0)

        agg = prov_editions.aggregate(
            first_eff=Min("effective_date"),
            last_end=Max("ineffective_date"),
        )
        first_eff = agg["first_eff"]

        span = ""
        data_current_to = None
        coverage_end = None
        if first_eff:
            # The corpus's coverage closes when its latest edition ceased to be
            # in force; None on both means it's still the current edition.
            # ``Max`` ignores NULLs, so an open-ended current edition
            # (ineffective_date IS NULL) sitting alongside older, closed
            # editions would otherwise report the older end date and mark the
            # corpus closed — check for any still-open edition first.
            has_open_edition = prov_editions.filter(
                ineffective_date__isnull=True
            ).exists()
            end = None if has_open_edition else agg["last_end"]
            if end:
                last_covered = end - timedelta(days=1)  # exclusive boundary
                span = f"{_fmt(first_eff)} – {_fmt(last_covered)}"
                coverage_end = last_covered
            else:
                span = f"{_fmt(first_eff)} – present"
                data_current_to = Regulation.objects.filter(
                    edition__in=prov_editions
                ).aggregate(mx=Max("effective_date"))["mx"]
                coverage_end = data_current_to

        label = "Ontario Building Code"
        code = (
            Code.objects.filter(editions__in=prov_editions)
            .exclude(display_name="")
            .order_by("id")
            .distinct()
            .first()
        )
        if code:
            label = code.display_name

        obj, _ = cls.objects.update_or_create(
            pk=cls.SINGLETON_PK,
            defaults={
                "corpus_label": label,
                "corpus_span": span,
                "data_current_to": data_current_to,
                # ``first_eff`` is the same MIN that opens ``corpus_span``;
                # store it discretely so the search picker/notice never has to
                # parse it back out of the display string.
                "coverage_start": first_eff,
                "coverage_end": coverage_end,
            },
        )
        return obj
