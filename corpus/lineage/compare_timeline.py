"""Version timeline and lane layout for comparison views."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from django.db.models import F

from core.models import CodeEditionProvisionVersion, ProvisionMapping
from corpus.lineage.provision_lineage import resolve_lineage
from corpus.lineage.version_refs import PreparedPair, version_ref

#: The second one moves down a lane rather than sitting on top of the first.
#: A percentage and not a pixel count because the axis is fluid; at the page's
#: measure this is a little over one mark width, which is what "collide" means.
TICK_LANE_GAP = 3.5


@dataclass(frozen=True)
class TimelineTick:
    """One version, on one row of the comparison's date axis."""

    version: CodeEditionProvisionVersion
    edition_name: str
    #: Position along the axis, 0–100, from the real dates — so a decade of
    #: silence looks like a decade of silence.  Even spacing would draw the
    #: sequence and throw away the fact the axis exists to carry.
    offset: float
    #: Which stacked lane the mark sits in.  Nearly-simultaneous versions would
    #: otherwise be drawn on top of each other, and a mark half-covering
    #: another mark is not a drawing of anything.
    lane: int
    #: This row's own pin — the version this side of the comparison is on.
    is_pin: bool
    #: The *other* row's pin.  Not offerable: choosing it would ask for a
    #: version compared with itself, which the view refuses.
    is_other_pin: bool
    #: The comparison that moving *this row's* pin to this version opens.
    #: Empty on either pin.
    url: str = ""

    @property
    def state(self) -> str:
        """``selected`` | ``taken`` | ``open`` — the mark's three appearances.

        ``taken`` is the version the other row already holds: it would be a
        legitimate choice but for that, so it is drawn in the quiet outline an
        unavailable-but-real option deserves.  ``open`` gets the strong outline
        because it is the only one of the three a click does anything to.
        """
        if self.is_pin:
            return "selected"
        if self.is_other_pin:
            return "taken"
        return "open"


@dataclass(frozen=True)
class TimelineRow:
    """One side of the comparison, as a row of ticks.

    A row is a pin.  Clicking within it moves that pin and leaves the other
    alone, which is the whole reason there are two rows — see
    :class:`VersionTimeline`.
    """

    label: str
    version: CodeEditionProvisionVersion
    ticks: list[TimelineTick]
    #: Where this row's pin sits, so the template can put the date label beside
    #: the mark it names rather than at the end of the row.  A date at the far
    #: end labels the row, and a row is not what a reader is reading.
    pin_offset: float = 0.0
    #: Lane of this row's pin, so the label sits on the pin's own line.
    pin_lane: int = 0
    #: The two ends of this row's dotted connector.  It runs between the marks
    #: the row actually draws, not the full width — a line continuing past the
    #: last mark promises a choice that is not there.
    line_start: float = 0.0
    line_end: float = 100.0

    @property
    def line_width(self) -> float:
        """Length of the connector, since CSS wants a width and not two ends."""
        return self.line_end - self.line_start


@dataclass(frozen=True)
class VersionTimeline:
    """Every version behind a comparison, on a date axis, once per side.

    The axis is what makes a *prepared* pair safe to offer.  The ladder guesses
    which comparison the reader wanted, and a guess the reader cannot see is a
    guess they cannot correct: the timeline draws every version that was
    available, marks the two the page chose, and puts every other choice one
    click away.

    **Two rows, not one.**  A single row has to decide which pin a click moves,
    and every rule for deciding leaves pairs unreachable.  "Move the nearer
    pin" cannot reach two ticks that are both nearer the same pin: each click
    replaces the one that just moved, so the far pin never leaves.  A reader
    asking for exactly that — the two most recent versions of a long-lived
    provision — could not get there.  One row per pin has no rule to get wrong:
    the row you click in is the pin that moves.
    """

    rows: list[TimelineRow]
    #: Editions on the axis, earliest first — the axis legend.
    editions: list[str]
    #: How many lanes the marks stack into, so the template can size the rows.
    lanes: int = 1
    #: Versions on the axis, before either row drops its unusable end.
    version_count: int = 0

    @property
    def is_useful(self) -> bool:
        """False when the axis would draw only the two pins already on screen."""
        return self.version_count > 2


def subject_breaks(provision_pks: Iterable[int]) -> dict[int, set[int]]:
    """``{provision pk: the versions that start another subject at that number}``.

    A move inside an edition brought the subject, and nothing of the text that
    was at the number before it stayed.
    """
    arrivals: dict[tuple[int, int], list[ProvisionMapping]] = {}
    for row in ProvisionMapping.objects.filter(
        new_provision__in=provision_pks,
        new_provision__edition=F("old_provision__edition"),
        introduced_by_version__isnull=False,
    ).select_related("introduced_by_version"):
        if row.introduced_by_version is None:
            continue
        arrivals.setdefault(
            (row.new_provision_id, row.introduced_by_version.version), []
        ).append(row)
    breaks: dict[int, set[int]] = {}
    for (provision_pk, number), rows in arrivals.items():
        if not any(
            row.old_provision_id == provision_pk
            and row.mapping_type != ProvisionMapping.MappingType.REPLACED
            for row in rows
        ):
            breaks.setdefault(provision_pk, set()).add(number)
    return breaks


def is_between(breaks: Iterable[int], one: int, other: int) -> bool:
    """Whether a break separates two versions of one provision."""
    low, high = sorted((one, other))
    return any(low < number <= high for number in breaks)


def version_timeline(
    earlier: CodeEditionProvisionVersion,
    later: CodeEditionProvisionVersion,
    may_read: Callable[[str], bool],
) -> VersionTimeline:
    """Build the axis for the comparison of ``earlier`` and ``later``.

    The version set is both pinned provisions plus every provision one mapping
    hop away from either.  One hop is the whole reach there is: mapping rows
    are only ever emitted between adjacent editions (see
    ``corpus.lineage.provision_lineage``), so a longer walk would be inventing links the
    data does not assert.

    Editions the reader cannot open are left off entirely rather than drawn and
    locked.  A tick is a control, and a control that fails on click is worse
    than no control — the same rule the ladder's last rung follows.

    Every version has an ``effective_date``; a version that never governed a
    day is a zero-length window, not a missing one, so nothing falls off the
    axis for want of a date.
    """
    provisions = {earlier.provision.pk: earlier.provision,
                  later.provision.pk: later.provision}
    for lineage in resolve_lineage([earlier, later]).values():
        for direction in (lineage.predecessors, lineage.successors):
            for link in direction.links:
                if not link.is_replaced:
                    provisions.setdefault(link.provision.pk, link.provision)

    all_versions = [
        version
        for version in (
            CodeEditionProvisionVersion.objects
            .select_related("provision__edition__code")
            .filter(provision__in=provisions.values())
            .order_by("effective_date", "version")
        )
        if may_read(version.provision.edition.code_name)
    ]
    # Keep each pinned provision's timeline scoped to the subject being
    # compared (do not mix versions across a reused-number subject break).
    pinned_by_prov: dict[int, list[CodeEditionProvisionVersion]] = {}
    for pinned in (earlier, later):
        pinned_by_prov.setdefault(pinned.provision_id, []).append(pinned)
    break_versions = subject_breaks(pinned_by_prov)

    def _same_subject_as_pinned(v: CodeEditionProvisionVersion) -> bool:
        pinned_list = pinned_by_prov.get(v.provision_id)
        if not pinned_list:
            return True
        breaks = break_versions.get(v.provision_id, set())
        return any(not is_between(breaks, v.version, p.version) for p in pinned_list)

    versions = [v for v in all_versions if _same_subject_as_pinned(v)]
    if not versions:
        return VersionTimeline(rows=[], editions=[])

    first = versions[0].effective_date
    span = (versions[-1].effective_date - first).days
    # A span of zero means every version commenced on one day.  Stacking them
    # at the middle is the honest drawing of that.
    offsets = [
        50.0 if span == 0
        else (version.effective_date - first).days * 100.0 / span
        for version in versions
    ]
    lanes = _lanes(offsets)

    editions: list[str] = []
    for version in versions:
        edition = version.provision.edition
        name = f"{edition.code.code} {edition.edition_id}".strip()
        if name not in editions:
            editions.append(name)

    # The labels match the twin header: A is the earlier side, B the later.
    # Each row drops the one version it can never hold: the earlier side cannot
    # be the newest version and the later side cannot be the oldest, because
    # either would leave the other side nothing to be.  Drawing an option that
    # cannot be taken is the same mistake as an affordance that fails on click.
    rows = [
        _timeline_row(label, pin, other, versions, offsets, lanes, skip=skip)
        for label, pin, other, skip in (
            ("A", earlier, later, len(versions) - 1),
            ("B", later, earlier, 0),
        )
    ]
    return VersionTimeline(
        rows=rows,
        editions=editions,
        lanes=max(lanes) + 1,
        version_count=len(versions),
    )


def _lanes(offsets: Sequence[float]) -> list[int]:
    """Stack marks that would otherwise be drawn on top of each other.

    Walks the offsets in order and drops a mark into the next lane down when it
    lands within :data:`TICK_LANE_GAP` of the last mark in the lane above.  Two
    amendments a month apart are a real fact about the provision, and two
    overlapping circles state it as an accident.
    """
    lanes: list[int] = []
    lane_ends: list[float] = []
    for offset in offsets:
        for lane, end in enumerate(lane_ends):
            if offset - end >= TICK_LANE_GAP:
                lanes.append(lane)
                lane_ends[lane] = offset
                break
        else:
            lanes.append(len(lane_ends))
            lane_ends.append(offset)
    return lanes


def _timeline_row(
    label: str,
    pin: CodeEditionProvisionVersion,
    other: CodeEditionProvisionVersion,
    versions: Sequence[CodeEditionProvisionVersion],
    offsets: Sequence[float],
    lanes: Sequence[int],
    *,
    skip: int,
) -> TimelineRow:
    """One pin's row.  Every tick moves this pin and leaves ``other`` alone.

    ``skip`` is the index this side can never hold — the newest version for the
    earlier side, the oldest for the later one.  It is left out rather than
    drawn and refused: an option that cannot be taken is noise on a row whose
    whole content is the options.
    """
    ticks: list[TimelineTick] = []
    pin_offset = 0.0
    pin_lane = 0
    for index, (version, offset, lane) in enumerate(
        zip(versions, offsets, lanes, strict=True)
    ):
        if index == skip:
            continue
        is_pin = version.pk == pin.pk
        if is_pin:
            pin_offset = offset
            pin_lane = lane
        is_other_pin = version.pk == other.pk
        edition = version.provision.edition
        ticks.append(
            TimelineTick(
                version=version,
                edition_name=f"{edition.code.code} {edition.edition_id}".strip(),
                offset=offset,
                lane=lane,
                is_pin=is_pin,
                is_other_pin=is_other_pin,
                url=(
                    ""
                    if is_pin or is_other_pin
                    else _pair_url(version, other)
                ),
            )
        )
    return TimelineRow(
        label=label,
        version=pin,
        ticks=ticks,
        pin_offset=pin_offset,
        pin_lane=pin_lane,
        # A single-version axis leaves a row with nothing after the skip.  The
        # timeline is not useful at that size and is never drawn, but the row
        # is still built, so the connector needs a length that is not min() of
        # an empty list.
        line_start=min((tick.offset for tick in ticks), default=0.0),
        line_end=max((tick.offset for tick in ticks), default=0.0),
    )


def _pair_url(
    moved: CodeEditionProvisionVersion,
    kept: CodeEditionProvisionVersion,
) -> str:
    """The comparison of the two, ordered earlier-first.

    The page re-sorts by date anyway; the order is built here only so the URL
    reads the way the page will.
    """
    pair = (
        PreparedPair(version_ref(moved), version_ref(kept))
        if (moved.effective_date, moved.version)
        <= (kept.effective_date, kept.version)
        else PreparedPair(version_ref(kept), version_ref(moved))
    )
    return pair.url
