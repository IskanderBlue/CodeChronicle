"""Provision identities, versioned texts, transition rules, tables, and version assets."""

from datetime import date
from typing import TYPE_CHECKING, Any

from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from core.models.corpus import (
    AssetManifestEntry,
    CodeEdition,
    RegClause,
    Regulation,
)
from data.provision_notes import GroupedNotes, group_notes

if TYPE_CHECKING:
    from core.models.lineage import ProvisionCrossReference


class CodeEditionProvision(models.Model):
    """Structural identity of a provision within an edition. No content."""

    # Reverse relations (see note on CodeEdition).
    versions: "models.Manager[CodeEditionProvisionVersion]"
    children: "models.Manager[CodeEditionProvision]"
    cited_by: "models.Manager[ProvisionCrossReference]"
    # FK id-shadows, plugin-only — declared for Pyright.
    edition_id: int
    parent_id: int | None

    if TYPE_CHECKING:
        # Choice-field display method (see RegClause): synthesised by
        # the mypy plugin, invisible to plain Pyright — declared so the call
        # in views.regulation._reg_clause_targets type-checks under both.
        def get_level_display(self) -> str: ...

    class Level(models.TextChoices):
        DIVISION = "division", "Division"
        PART = "part", "Part"
        SECTION = "section", "Section"
        SUBSECTION = "subsection", "Subsection"
        ARTICLE = "article", "Article"
        SENTENCE = "sentence", "Sentence"
        CODE_CLAUSE = "code_clause", "Clause"

    edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="provisions"
    )
    provision_id = models.CharField(max_length=200)
    level = models.CharField(max_length=20, choices=Level.choices)
    division = models.CharField(max_length=50, blank=True, default="")
    parent = models.ForeignKey(
        "self", null=True, blank=True,
        on_delete=models.CASCADE, related_name="children",
    )
    appendix_of = models.ForeignKey(
        "self", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="appendix_entries",
    )
    version_count = models.PositiveSmallIntegerField(default=1)

    class Meta:
        db_table = "code_edition_provisions"
        constraints = [
            models.UniqueConstraint(
                fields=["edition", "provision_id", "division"],
                name="provision_edition_id_division_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["edition", "division", "provision_id"]),
        ]

    def __str__(self):
        prefix = f"{self.division} " if self.division else ""
        return f"{prefix}{self.provision_id}"

    @property
    def base_version(self) -> "CodeEditionProvisionVersion | None":
        """The chain root — the lowest-numbered (v0) version, or None if empty.

        Reads ``versions.all()`` (warmed by the search prefetch and
        ``CodeEditionProvisionVersion.Meta.ordering``) and takes the minimum by
        version number so a reordered prefetch can't pick the wrong root.
        """
        versions = list(self.versions.all())
        return min(versions, key=lambda v: v.version) if versions else None

    @property
    def origin_regulation(self) -> "Regulation | None":
        """The regulation that first enacted *this provision*.

        For a provision present since the edition's enactment this is the
        edition's ``role="base"`` regulation.  For a provision **added by a later
        amending regulation** — an ``amend_add``-created v0, whose ``reg_clauses`` are
        non-empty (CCM contract) — it is that amending regulation: the base *for
        this provision*, not the edition's base reg.  The edition base reg never
        attested an added provision (it didn't exist at enactment), so showing it
        as the provision's base is the bug this avoids — e.g. OBC 1997 ``3.7.6.3.``
        was introduced by O. Reg. 593/99, not the edition base 403/97.
        """
        root = self.base_version
        if root is not None:
            if root.revision is not None:
                return root.revision
            origin_reg_clause = root.first_contributing_reg_clause
            if origin_reg_clause is not None:
                return origin_reg_clause.regulation
        # Genuine base original (v0 emits no clauses): the edition's base reg.
        for reg in self.edition.regulations.all():
            if reg.role == Regulation.Role.BASE:
                return reg
        return None

class TextPart(models.TextChoices):
    """A part of a text that can change, in ``changed`` and ``changed_unknown``."""

    WORDS = "words", "Words"
    TITLE = "title", "Title"
    TABLES = "tables", "Tables"
    #: Spacing, hyphens, punctuation, italics, a dropped "(1)" and the labels of a table.
    TRIVIAL = "trivial", "Trivial"

class CodeEditionProvisionVersionQuerySet(
    models.QuerySet["CodeEditionProvisionVersion"]
):
    """Custom queryset for ``CodeEditionProvisionVersion``."""

    def in_force_on(self, day: "date") -> "CodeEditionProvisionVersionQuerySet":
        """Filter to versions governing on ``day`` (half-open ``[effective, ineffective)``).

        Excludes zero-duration versions (``ineffective_date == effective_date``)
        which are legal in the JSON as-filed but never governed a day.
        """
        return (
            self.filter(effective_date__lte=day)
            .filter(Q(ineffective_date__isnull=True) | Q(ineffective_date__gt=day))
            .exclude(ineffective_date=F("effective_date"))
        )


class CodeEditionProvisionVersion(models.Model):
    """A frozen snapshot of a provision's content at a point in the amendment chain.

    Version-level kind-of-change is derived, not stored — see
    ``tasks/provenance/drop-version-action.md``.  A version may aggregate
    multiple clauses of different actions on the same effective date; any
    consumer that needs a kind label should project from
    ``contributing_reg_clauses``.
    """

    # Reverse relations (see note on CodeEdition).
    tables: "models.Manager[ProvisionVersionTable]"
    assets: "models.Manager[ProvisionVersionAsset]"
    cross_references: "models.Manager[ProvisionCrossReference]"
    # Render-time annotations, not DB fields: the body with within-edition
    # citations linked, and the list form of the same records
    # (``corpus.cross_refs.annotate_versions``).
    linked_html: str
    cross_ref_cites: list[dict[str, Any]]
    # The page images cropped to this provision, for the printable surfaces
    # only (``corpus.printing.page_crops.build_crops``).  Not on the reading page: there
    # a scan is shown whole with the region highlighted, because the reader
    # wants to see the provision in its setting.
    crops: list[dict[str, Any]]
    # Whether the printable surfaces repeat this version's tables as their own
    # figures (``corpus.printing.print_options``).  False for an image-rendered version,
    # whose scan already shows them.
    show_tables: bool
    codeeditionprovisionversionregclause_set: (
        "models.Manager[CodeEditionProvisionVersionRegClause]"
    )
    # FK id-shadow, plugin-only — declared for Pyright.
    provision_id: int

    provision = models.ForeignKey(
        CodeEditionProvision, on_delete=models.CASCADE, related_name="versions",
    )
    version = models.PositiveSmallIntegerField(default=0)
    # String annotation (not evaluated at runtime — ManyToManyField is not
    # subscriptable at runtime, unlike ForeignKey) so mypy learns the target
    # and through models without breaking Django's model import.
    contributing_reg_clauses: "models.ManyToManyField[RegClause, CodeEditionProvisionVersionRegClause]" = (
        models.ManyToManyField(
            RegClause,
            through="CodeEditionProvisionVersionRegClause",
            related_name="contributed_to_versions",
            blank=True,
        )
    )
    effective_date = models.DateField()
    ineffective_date = models.DateField(null=True, blank=True)
    transition_provision = models.ForeignKey(
        "self", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="transition_targets",
    )
    #: The ``rule_id`` of each ``TransitionRule`` that starts with this version.
    #: ``load_edition`` makes sure that each id has a rule in the edition.
    transition_rule_ids = models.JSONField(default=list, blank=True)

    title = models.CharField(max_length=500, blank=True, default="")
    html = models.TextField(blank=True, default="")
    page_images = models.JSONField(null=True, blank=True)
    keyword_counts = models.JSONField(null=True, blank=True)
    # Counts over the title *alone*, tokenized by CCM with the same function
    # that produced ``keyword_counts`` (which is the title + body + table-text
    # union).  The scorer scores title and body as separate BM25F fields and
    # recovers the body counts by subtracting these — see ``search.engine.engine``.
    # NULL for editions loaded before CCM began emitting the field; the scorer
    # then contributes nothing from the title, which is exactly single-field
    # BM25 — so an un-reloaded edition ranks as it did before, rather than
    # ranking wrongly.
    title_keyword_counts = models.JSONField(null=True, blank=True)
    # Provenance/annotation notes, shipped by CCM already tagged as
    # ``[{"kind": ..., "text": ...}]`` (CCM owns the kind taxonomy) and stored
    # verbatim — see ``data.provision_notes`` for the kind→display-tier map and
    # the ``grouped_notes`` property.
    notes = models.JSONField(default=list, blank=True)
    # Whole-provision revocation tombstone, derived once by CCM from the
    # e-Laws "Revoked: O. Reg. …" title marker (clause action can't tell a
    # full revoke from a substitution).  Absent in the source JSON for the
    # ~99% of versions that aren't revoked → defaults False on ingest.
    revoked = models.BooleanField(default=False)
    #: The ``TextPart`` values that changed from the version before this one, and
    #: those that CCM cannot compare.  Null: nobody compared the two texts.
    changed = models.JSONField(null=True, blank=True)
    changed_unknown = models.JSONField(null=True, blank=True)

    objects = CodeEditionProvisionVersionQuerySet.as_manager()

    class Meta:
        db_table = "code_edition_provision_versions"
        ordering = ["version"]
        constraints = [
            models.UniqueConstraint(
                fields=["provision", "version"],
                name="version_provision_version_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["provision", "effective_date"]),
            models.Index(fields=["effective_date", "ineffective_date"]),
            GinIndex(fields=["keyword_counts"], name="ver_kw_counts_gin"),
        ]

    def __str__(self):
        return f"{self.provision} v{self.version}"

    def in_force_on(self, day: "date") -> bool:
        """Is ``day`` within this version's half-open window ``[effective, ineffective)``?

        A zero-duration version (``ineffective_date == effective_date`` — see
        ``never_in_force``) contains no day, so this returns ``False`` for it.
        """
        return self.effective_date <= day and (
            self.ineffective_date is None or day < self.ineffective_date
        )

    def overlaps(self, other: "CodeEditionProvisionVersion") -> bool:
        """Do this version's in-force window and ``other``'s overlap?

        Half-open ``[effective, ineffective)``; ``None`` is an open end.  A
        *zero-duration* version (effective == ineffective, see
        :attr:`never_in_force`) is a window of length zero — it overlaps
        nothing under the plain test, so such a version would silently drop
        out of any overlap-driven surface.  These do occur: a base-edition v0
        superseded on the edition's own start date (e.g. OBC 2012 B 1.3.1.2.
        v0, 2014-01-01 → 2014-01-01).  Treat it as the instant {effective} and
        ask whether the other window contains it, so the base version still
        appears alongside its later siblings.

        Used by the permalink hierarchy nav (``corpus.subtrees.related_links``)
        and the cross-reference "cited by" panel (``corpus.cross_refs``) — both
        answer "could a reader of this version have been looking at that one".
        """
        self_point = (
            self.ineffective_date is not None
            and self.ineffective_date == self.effective_date
        )
        other_point = (
            other.ineffective_date is not None
            and other.ineffective_date == other.effective_date
        )
        if self_point and other_point:
            return self.effective_date == other.effective_date
        if self_point:
            return other.in_force_on(self.effective_date)
        if other_point:
            return self.in_force_on(other.effective_date)
        self_before = (
            self.ineffective_date is not None
            and self.ineffective_date <= other.effective_date
        )
        other_before = (
            other.ineffective_date is not None
            and other.ineffective_date <= self.effective_date
        )
        return not self_before and not other_before

    @property
    def never_in_force(self) -> bool:
        """This version never governed a single day.

        In-force windows are half-open ``[effective, ineffective)``, so a
        zero-duration window (superseded the day it was to commence — common
        for base v0s amended on the edition's own start date) or an inverted
        one (revoked before its deferred commencement arrived, e.g. OBC 2006
        1.10.2.4. v1: due 2016-01-01, edition replaced 2014-01-01) is empty.
        Both are emitted deliberately — the version is still a link in the
        amendment chain; it just never operated.  Surfaces must say "never
        in force" rather than rendering the dates as an in-force period.
        """
        return (
            self.ineffective_date is not None
            and self.ineffective_date <= self.effective_date
        )

    @property
    def force_state(self) -> str:
        """Whether this version governs today, governed once, or never did.

        One of ``"current"``, ``"past"``, ``"future"`` or ``"never"``.  The
        provenance band names the state and draws its period mark from it, so
        that a badge cannot say "in force" about a text that stopped governing
        in 2012.  Measured against **today**, not against the reader's query
        date: the badge carries no date of its own, so a reader resolves it
        against now, and the attestation rail beside it is what answers the
        query date.

        Every surface asks this property rather than comparing the dates
        itself.  Two private copies of the half-open rule would eventually
        disagree, and the disagreement would be a false statement about what
        the law is — the same reason ``corpus.seo.last_governed_day`` exists.

        Note that today no loaded version is ``"current"``: the corpus ends on
        31 March 2025, because the code in force now is Licensed Material this
        product does not host.  So the caching this enables is safe — a page
        cannot change its badge without a data load, and a load moves
        ``CorpusCurrency.refreshed_at``, which is the ``Last-Modified`` the
        read surfaces answer 304 against.  **Loading a version with an open
        end breaks that**, because such a page would then go stale on a date
        no load touches.
        """
        if self.never_in_force:
            return "never"
        today = timezone.localdate()
        if self.in_force_on(today):
            return "current"
        return "future" if self.effective_date > today else "past"

    @property
    def revision(self) -> "Regulation | None":
        """The complete revision that starts this version, or ``None``.

        A revision replaces the full text of the edition, so each version with
        its effective date has its text.  The clauses of such a version are
        those of the amendments that were republished with the revision.
        """
        for reg in self.provision.edition.regulations.all():
            if (
                reg.role == Regulation.Role.REVISION
                and reg.effective_date == self.effective_date
            ):
                return reg
        return None

    @property
    def source_reg_clause(self) -> "RegClause | None":
        """The clause that made this text; ``None`` for a base text or a revision."""
        return None if self.revision else self.last_contributing_reg_clause

    @property
    def enacting_regulation(self) -> "Regulation | None":
        """The regulation that the amendments of this version start from.

        The last revision in force on the effective date of the version, or
        :attr:`CodeEditionProvision.origin_regulation`.  A provision that an
        amendment added after the revision keeps its origin.
        """
        revisions = [
            reg
            for reg in self.provision.edition.regulations.all()
            if reg.role == Regulation.Role.REVISION
            and reg.effective_date <= self.effective_date
        ]
        if revisions:
            revision = max(revisions, key=lambda reg: reg.effective_date)
            root = self.provision.base_version
            if root is None or root.effective_date <= revision.effective_date:
                return revision
        return self.provision.origin_regulation

    @property
    def source_regulation(self) -> "Regulation | None":
        """The regulation that made this text: a revision, an amendment, or the base."""
        reg_clause = self.source_reg_clause
        return reg_clause.regulation if reg_clause else self.enacting_regulation

    @property
    def last_contributing_reg_clause(self) -> "RegClause | None":
        """The final clause applied to produce this version, in apply order.

        ``contributing_reg_clauses.all()`` orders by ``RegClause``'s
        (empty) ``Meta.ordering`` and so is non-deterministic — ``[-1]`` and
        ``.last()`` can disagree across queries (Postgres heap order vs.
        ``ORDER BY pk``).  The canonical order lives on the through model
        ``CodeEditionProvisionVersionRegClause.apply_order`` (its ``Meta.ordering``),
        so the last row of its reverse set is the last-applied clause —
        consistent across the header, amendment chain, and next-version rows.

        Reads ``.all()`` and takes the last element in Python rather than
        ``.last()``: ``.last()`` reverses the queryset, which discards any
        prefetched cache and fires a fresh ``ORDER BY apply_order DESC LIMIT 1``
        per call — an N+1 across the amendment chain (``_provenance_rail.html``
        renders one row per version).  The search path prefetches this reverse
        set with ``reg_clause__regulation`` (see ``search.engine.orchestration``), so
        the list access below hits the cache and the ``.clause`` joins are warm.
        """
        rows = list(self.codeeditionprovisionversionregclause_set.all())
        return rows[-1].reg_clause if rows else None

    @property
    def first_contributing_reg_clause(self) -> "RegClause | None":
        """The first clause applied to produce this version, in apply order.

        Symmetric to :attr:`last_contributing_reg_clause`.  ``apply_order`` on the
        through model is the 0-indexed position within the contract ordering
        ``(regulation.filed_date, reg_clause_id)`` (see
        ``CodeEditionProvisionVersionRegClause`` and ``load_edition``'s
        ``_load_version_reg_clause_links``), so the first row is the
        earliest-*filed* contributing regulation's clause — the right "this is
        what next brings in" anchor for the copy-reference line, and stable
        rather than the heap-order ``contributing_reg_clauses.all()[0]`` it
        replaces.  Uses ``.all()[0]`` (not ``.first()``) so a prefetched
        through set is reused instead of firing a query per call.
        """
        rows = list(self.codeeditionprovisionversionregclause_set.all())
        return rows[0].reg_clause if rows else None

    @property
    def is_added_origin(self) -> bool:
        """True when this v0 was *created* by an ``amend_add`` clause.

        The CCM contract's "added" derivation: ``version == 0`` whose single
        contributing clause is an ``amend_add`` that first materialises the
        provision (base originals emit no clauses; ``amend_add`` on a *later*
        version merely adds content to an existing provision, which is an
        amendment, not an enactment).  Lets surfaces label the creating clause
        "added" rather than "amended" — it enacted the provision; there was no
        predecessor to amend.  Pairs with
        :attr:`CodeEditionProvision.origin_regulation`.
        """
        if self.version != 0 or self.revision is not None:
            return False
        reg_clause = self.first_contributing_reg_clause
        return reg_clause is not None and reg_clause.action == RegClause.Action.AMEND_ADD

    @property
    def grouped_notes(self) -> GroupedNotes:
        """Notes bucketed into display tiers for ``_version_notes.html``.

        Cheap derivation over the small, pre-parsed ``notes`` list — the prefix
        parsing itself ran once at load time (see ``data.provision_notes``), so
        this only fans the tagged entries into annotation / integrity / record
        / sourcing for rendering.
        """
        return group_notes(self.notes)

class TransitionRule(models.Model):
    """A rule that lets an earlier text apply to work with an earlier permit.

    One row for each entry of CCM's ``transition_rules[]``.  The windows of the
    versions do not overlap: a window says which text applies by default, and a
    rule names the exception.  A version names its rules in
    ``transition_rule_ids``.

    A table, not a JSON field on ``CodeEdition``: the search joins the edition
    to each version row, so the quotations would repeat in each row.
    """

    class Scope(models.TextChoices):
        WHOLE_CODE = "whole_code", "The whole code"
        PROVISIONS = "provisions", "Named provisions"
        AMENDING_REGULATION = "amending_regulation", "The changes of one amending regulation"
        OTHER_LAW = "other_law", "Provisions that replace another law"

    class PriorKind(models.TextChoices):
        SAME_EDITION = "same_edition", "The earlier version in the same edition"
        PREVIOUS_EDITION = "previous_edition", "The previous edition"
        OTHER_LAW = "other_law", "Another law"

    # FK id-shadow, plugin-only — declared for Pyright.
    edition_id: int

    edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="transition_rules",
    )
    rule_id = models.CharField(max_length=100)
    # The source of the rule: exactly one of the two.
    article = models.ForeignKey(
        CodeEditionProvisionVersion, null=True, blank=True,
        on_delete=models.CASCADE, related_name="+",
    )
    reg_clause = models.ForeignKey(
        "RegClause", null=True, blank=True,
        on_delete=models.CASCADE, related_name="+",
    )
    # Empty when the article that contains the rule has no title.
    title = models.CharField(max_length=500, blank=True, default="")
    cutoff_date = models.DateField()
    as_read_on = models.DateField()
    # The conditions.  An empty field means that the rule does not have the
    # condition.  The earlier text applies when the permit was issued in time,
    # or the application meets each ``application_*`` field, and construction
    # started in time.  Each ``*_before`` date is the first day that is too
    # late.  ``corpus.permit_check`` asks the questions.
    #: "building", "demolition", "plumbing".  Empty: the rule tests no permit.
    permits = models.JSONField(default=list, blank=True)
    permit_issued_before = models.DateField(null=True, blank=True)
    application_before = models.DateField(null=True, blank=True)
    application_drawings_complete_before = models.DateField(null=True, blank=True)
    application_under_earlier_text = models.BooleanField(default=False)
    construction_start_months = models.PositiveSmallIntegerField(null=True, blank=True)
    #: The last day in time, not the first day that is too late.
    construction_start_by = models.DateField(null=True, blank=True)
    #: Later articles that limit this rule for some provisions, as CCM gives them.
    exceptions = models.JSONField(default=list, blank=True)
    scope = models.CharField(max_length=30, choices=Scope.choices)
    prior_kind = models.CharField(max_length=20, choices=PriorKind.choices)
    prior_law = models.CharField(max_length=300, blank=True, default="")
    targets = models.JSONField(default=list, blank=True)
    exclusions = models.JSONField(default=list, blank=True)
    provision_quote = models.TextField()

    class Meta:
        db_table = "transition_rules"
        ordering = ["edition", "cutoff_date", "rule_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["edition", "rule_id"], name="transition_rule_edition_rule_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(article__isnull=True) ^ models.Q(reg_clause__isnull=True),
                name="transition_rule_one_source",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.edition} {self.rule_id}"

class CodeEditionProvisionVersionRegClause(models.Model):
    """Through model for ``CodeEditionProvisionVersion.contributing_reg_clauses``.

    The contract orders contributing clauses by
    ``(regulation.filed_date, reg_clause_id)`` — the order the applicator
    actually processed them.  ``apply_order`` is the 0-indexed position
    within that ordering so consumers can reconstruct it without joining
    against ``Regulation.filed_date``.
    """

    version = models.ForeignKey(
        CodeEditionProvisionVersion, on_delete=models.CASCADE,
    )
    reg_clause = models.ForeignKey(
        RegClause, on_delete=models.CASCADE,
    )
    apply_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "code_edition_provision_version_reg_clauses"
        ordering = ["apply_order"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "reg_clause"],
                name="version_reg_clause_unique",
            ),
        ]

    def __str__(self):
        return f"{self.version} ← {self.reg_clause} (#{self.apply_order})"

class ProvisionVersionTable(models.Model):
    """Table content associated with a provision version."""

    # Render-time annotations, not DB fields: the same strings with
    # within-edition citations linked (``corpus.cross_refs.annotate_tables``).
    linked_html: str
    linked_notes: str
    # This table's images, cropped, on the printable surfaces only.
    crops: list[dict[str, Any]]

    version = models.ForeignKey(
        CodeEditionProvisionVersion, on_delete=models.CASCADE, related_name="tables",
    )
    table_id = models.CharField(max_length=200)
    #: Plain text, for an HTML attribute and for a text export.
    title = models.CharField(max_length=500, blank=True, default="")
    #: The same title for the page: CCM escapes it and permits only ``<sup>``,
    #: ``<sub>`` and ``<i>``, so a template shows it with ``|safe``.
    title_html = models.TextField(blank=True, default="")
    images = models.JSONField(default=list)
    html = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "provision_version_tables"
        ordering = ["order"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "table_id"],
                name="table_version_table_id_unique",
            ),
        ]

    def __str__(self):
        return f"{self.version} — {self.table_id}"

class ProvisionVersionAsset(AssetManifestEntry):
    """An inline asset that one provision version's HTML names.

    Mirrors ``provisions[].versions[].assets[]``.  The scope is the version,
    not the regulation, because e-Laws names an asset per consolidation
    version: OBC 2012 puts the version in the directory
    (``120332_eV020_files/image001.gif``) and OBC 2006 puts it in the filename
    (``elaws_regs_060350_ev003-14.gif``).  The same figure is a different path
    in every version, so a regulation-scoped union can hold the paths but
    cannot say which version needs which.

    CCM derives this array from the HTML it writes, so an asset the HTML names
    cannot be absent from the manifest.  That closes the hole this model
    exists for: the three OBC editions declared 45 regulation-scoped entries
    while their HTML named 157 images, and nothing could see the difference
    because no manifest described it.
    """

    version = models.ForeignKey(
        CodeEditionProvisionVersion, on_delete=models.CASCADE,
        related_name="assets",
    )

    class Meta:
        db_table = "provision_version_assets"
        constraints = [
            models.UniqueConstraint(
                fields=["version", "path"],
                name="provision_version_asset_path_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["path"]),
        ]

    def __str__(self):
        return f"{self.version} :: {self.path}"
