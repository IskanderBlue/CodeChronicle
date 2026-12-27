"""Cross-references, cross-edition mappings, dispositions, and edition transitions."""


from django.db import models

from core.models.corpus import CodeEdition
from core.models.provisions import CodeEditionProvision, CodeEditionProvisionVersion


class ProvisionCrossReference(models.Model):
    """One internal citation in a provision version's body, resolved upstream.

    A provision's text cites others of the same code ("Sentence 3.2.1.1.(2)",
    "Table 9.10.14.4.", "Subsection 3.2.6.").  CCM detects each citation and —
    with the whole edition's version timeline in hand at assembly — resolves it
    to the *specific target version(s) in force while the citing version stood*
    (contract §"Top-level: ``cross_references[]``").

    ``targets`` is that resolution, stored exactly as shipped: a list of
    ``{"version": int, "effective_date": iso, "ineffective_date": iso|""}``
    already clipped to the citing version's window.  It is **not** re-derived
    here — the producer answered it once, authoritatively, and a second
    derivation is the divergence :class:`EditionTransition`'s ``pair_key`` rule
    exists to prevent.  Several entries mean the referent was amended while the
    citing version stood still (39% of OBC 2012 records); the surface picks the
    one in force on the date on screen.

    ``to_provision`` is **what the Code printed** — the citation's literal id,
    resolved.  On a record carrying a curator ``note`` this used to be our
    corrected reading; the producer moved that reading into ``alternates`` and
    leads with the printed id (contract §``cross_references[]``), because the
    Crown's words outrank our reading of them and the reader should see both.
    It is null only for a **no-link** correction: the printed id was never
    enacted, so there is nothing to point at, but ``surface_text`` and ``note``
    still ship so the citation is disclosed rather than silently dropped.

    ``alternates`` (reverse of :class:`ProvisionCrossReferenceAlternate`) holds
    the curator's *intended* reading when the printed id resolves but a human
    judged a different provision was meant — a transposed standard reference, a
    renumber the row never caught up with.  The renderer links the printed id
    as the primary anchor and hangs each alternate off it as a chip, the
    ``note`` explaining the divergence; ignoring it would silently link ~150
    corrected citations to the uncorrected provision, with no error to catch it.

    ``container`` names which emitted string the citation sits in — the
    version's own ``html``, or a table's ``html`` / ``notes`` (``table_id``
    identifies which).  ``start``/``end`` are character offsets into that
    string, shipped by the producer, which is what makes the anchor exact: a
    span may legitimately contain markup when the printed citation straddles a
    block boundary (``Section</p><p>9.38.``), and the renderer splits the
    anchor across the runs rather than dropping the link.

    ``occurrence`` is the pre-span fallback: for a payload built before CCM
    shipped spans, the load derives which literal occurrence of
    ``surface_text`` this record anchors to (:func:`corpus.cross_refs.assign_occurrences`).
    ``None`` there means the text could not be located — the citation still
    counts for the "cites"/"cited by" lists but is not linked inline.  Records
    carrying ``start``/``end`` never consult it.
    """

    # FK id-shadows, plugin-only — declared for Pyright.
    from_version_id: int
    to_provision_id: int | None
    # Reverse relation — declared for Pyright.
    alternates: "models.Manager[ProvisionCrossReferenceAlternate]"

    class Container(models.TextChoices):
        BODY = "body", "Body"
        TABLE = "table", "Table"
        NOTE = "note", "Table note"

    from_version = models.ForeignKey(
        CodeEditionProvisionVersion,
        on_delete=models.CASCADE,
        related_name="cross_references",
    )
    to_provision = models.ForeignKey(
        CodeEditionProvision,
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cited_by",
    )
    surface_text = models.CharField(max_length=200)
    container = models.CharField(
        max_length=10, choices=Container.choices, default=Container.BODY,
    )
    #: Owning table for a ``table``/``note`` record, in the shipped
    #: ``Table-4.1.8.6.`` form (matches ``ProvisionVersionTable.table_id``).
    table_id = models.CharField(max_length=200, blank=True, default="")
    start = models.PositiveIntegerField(null=True, blank=True)
    end = models.PositiveIntegerField(null=True, blank=True)
    occurrence = models.PositiveSmallIntegerField(null=True, blank=True)
    targets = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True, default="")
    #: Emission order within the citing version — a stable render order for
    #: the "cites" list, and the tiebreak when two records share a surface.
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "provision_cross_references"
        ordering = ["order"]
        indexes = [
            models.Index(fields=["to_provision"]),
            models.Index(fields=["from_version"]),
        ]

    def __str__(self):
        target = self.to_provision or "(no link)"
        return f"{self.from_version} → {target} ({self.surface_text})"

class ProvisionCrossReferenceAlternate(models.Model):
    """A curator's *intended* reading of a citation whose printed id resolves.

    The parent :class:`ProvisionCrossReference` leads with what the Code
    printed; when a human judged a different provision was actually meant — and
    the printed id nonetheless resolves, so a redirect would break a link that
    was never wrong and a no-link would drop one that resolves fine — the
    intended reading rides here instead of replacing the primary.  The reader
    gets both: printed target as the anchor, this as a chip, the parent's
    ``note`` saying why two appear (contract §``cross_references[]`` →
    ``alternates[]``).

    ``targets`` is stored verbatim, exactly as the primary's is — the producer
    date-sliced it against the citing version's window with the same code path,
    so it is never re-derived here.  ``to_provision`` may be null on the same
    terms as the primary (an intended id that does not itself resolve), though
    in practice the intended reading is the one that does.  The field is a list
    because "printed vs intended" is unlikely to be the only case, but nothing
    yet emits more than one (``len(alternates) <= 1`` today).
    """

    # FK id-shadows, plugin-only — declared for Pyright.
    cross_reference_id: int
    to_provision_id: int | None

    cross_reference = models.ForeignKey(
        ProvisionCrossReference,
        on_delete=models.CASCADE,
        related_name="alternates",
    )
    to_provision = models.ForeignKey(
        CodeEditionProvision,
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cited_as_alternate",
    )
    targets = models.JSONField(default=list, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "provision_cross_reference_alternates"
        ordering = ["order"]
        indexes = [models.Index(fields=["cross_reference"])]

    def __str__(self):
        return f"{self.cross_reference_id} alt→ {self.to_provision or '(no link)'}"

class ProvisionMapping(models.Model):
    """Old↔new provision identity mapping.

    The two endpoints may share an edition (intra-edition renumber
    triggered by a gazette amendment) or differ (cross-edition migration
    produced by CCM's edition matcher).  ``introduced_by_version`` is
    populated only for intra-edition rows — the version whose
    ``action == "renumbered"`` is the structural origin of the mapping.
    """

    # FK id-shadows, plugin-only — declared for Pyright.
    old_provision_id: int
    new_provision_id: int
    introduced_by_version_id: int | None

    class MappingType(models.TextChoices):
        RENUMBERED = "renumbered", "Renumbered"
        SPLIT = "split", "Split"
        MERGED = "merged", "Merged"
        REPLACED = "replaced", "Replaced"

    old_provision = models.ForeignKey(
        CodeEditionProvision, on_delete=models.CASCADE, related_name="mapped_forward",
    )
    new_provision = models.ForeignKey(
        CodeEditionProvision, on_delete=models.CASCADE, related_name="mapped_back",
    )
    mapping_type = models.CharField(max_length=20, choices=MappingType.choices)
    introduced_by_version = models.ForeignKey(
        CodeEditionProvisionVersion,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="introduced_mappings",
    )
    what_moved = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    #: What changed from the old text to the new one, as on a version.
    changed = models.JSONField(null=True, blank=True)
    changed_unknown = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = "provision_mappings"
        constraints = [
            models.UniqueConstraint(
                fields=["old_provision", "new_provision", "introduced_by_version"],
                nulls_distinct=False,
                name="provision_mapping_unique",
            ),
        ]

    def __str__(self):
        return f"{self.old_provision} → {self.new_provision} ({self.mapping_type})"

class ProvisionDisposition(models.Model):
    """Per-provision override of the covered-transition default.

    On a covered transition the absence of a mapping row already reads
    "no successor" (CCM emits a total mapping; see ``EditionTransition``).
    A disposition says more than absence can:

    - ``discontinued`` — an authoritative tombstone with provenance
      (``source``/``reasoning``), valuable where a reader might assume
      continuity (id reuse: 2006 C 1.3.5.4. is an edition-specific
      transition rule; the 2012 article at the same number is unrelated
      content).
    - ``not_processed`` — the content's fate lies outside our corpus
      (e.g. OBC 2006 Part 12 delegated to Supplementary Standard SB-12);
      rendered as the existing "not yet covered" marker, not a new state.

    Ingested by ``load_edition`` from the payload's
    ``provision_discontinuations`` key and from ``provision_mappings``
    rows carrying the ``"not_processed"`` sentinel.  The lineage resolver
    (``corpus.lineage.provision_lineage``) uses these to refine the covered-no-row
    marker; a ``not_processed`` record coexisting with mapping rows is a
    multi-leg verdict (e.g. a split with one leg outside the corpus), not
    a contradiction — the resolver surfaces it as an extra leg row.
    """

    # FK id-shadows, plugin-only — declared for Pyright.
    provision_id: int
    new_edition_id: int
    introduced_by_version_id: int | None

    class Status(models.TextChoices):
        DISCONTINUED = "discontinued", "Discontinued"
        NOT_PROCESSED = "not_processed", "Not processed"

    provision = models.ForeignKey(
        CodeEditionProvision, on_delete=models.CASCADE, related_name="dispositions",
    )
    new_edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="incoming_dispositions",
    )
    introduced_by_version = models.ForeignKey(
        CodeEditionProvisionVersion,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="introduced_dispositions",
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    #: Where the content went, when known and outside the corpus — a
    #: document reference like "SB-10" ("" when unknown).  Sentinel
    #: mapping rows carry it in ``new_division`` (the field is document
    #: abuse there, never a real division); explicit entries in an
    #: optional ``target_reference`` key.  Named in the not-yet-covered
    #: lineage markers ("Some content moved to SB-10, not yet covered").
    target_reference = models.CharField(max_length=50, blank=True, default="")
    source = models.CharField(max_length=50, blank=True, default="")
    reasoning = models.TextField(blank=True, default="")

    class Meta:
        db_table = "provision_dispositions"
        constraints = [
            models.UniqueConstraint(
                fields=["provision", "new_edition", "introduced_by_version"],
                nulls_distinct=False,
                name="provision_disposition_unique",
            ),
        ]

    def __str__(self):
        return f"{self.provision} -> {self.new_edition}: {self.status}"

class EditionTransition(models.Model):
    """Declares that an old→new edition transition's provision mapping is covered.

    Written by ``load_edition`` from the CCM payload's ``mapping_coverage``
    key.  CCM emits a **total** mapping for a covered transition — every
    carried-forward provision gets a row, identity carries included — so
    the absence of a row, tombstone, and sentinel positively asserts "no
    successor".  But only if we know the transition was mapped at all;
    this row is that knowledge: it lets the lineage resolver
    (``corpus.lineage.provision_lineage``) distinguish **discontinued** (covered, no
    row) from **no data yet** (transition never mapped).

    Coverage is declared explicitly rather than inferred from mapping-row
    existence: inference conflates "not mapped yet" with "mapped, zero
    identity changes", and a partial/failed load would silently read as
    covered.
    """

    # FK id-shadow, plugin-only — declared for Pyright (see CodeEdition).
    new_edition_id: int

    old_edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="transitions_forward",
    )
    new_edition = models.ForeignKey(
        CodeEdition, on_delete=models.CASCADE, related_name="transitions_back",
    )
    loaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "edition_transitions"
        verbose_name = "Edition Transition"
        verbose_name_plural = "Edition Transitions"
        constraints = [
            models.UniqueConstraint(
                fields=["old_edition", "new_edition"],
                name="edition_transition_unique",
            ),
        ]

    def __str__(self):
        return f"{self.old_edition} → {self.new_edition}"
