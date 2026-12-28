"""Version comparison: reference parsing, the prepared pair, and the basis.

A comparison names two provision versions and nothing else.  The reference
form is the permalink path form minus the ``/provision/`` prefix, so a reader
builds one by copying two URLs::

    /compare/?a=OBC_1997/3.2.5.7./v3&b=OBC_2006/B/3.2.5.7./v0

Division-less editions (OBC 1997 stores ``division=""``) drop the segment
entirely, exactly as ``corpus.permalinks`` does for the permalink itself — no
sentinel in the URL.  So a reference has three parts or four, and the count is
what tells them apart.

Three things live here rather than in the view:

- **Parsing and building references**, so the two directions cannot drift.
- **The prepared pair** — what "Compare versions" opens when the reader has
  named only one side.  Every entry point uses this one ladder.
- **The pairing basis** — whether the two provisions are the same provision,
  counterparts we mapped, or two provisions with no mapping between them.
  A cross-edition redline asserts an equivalence nobody enacted, so the page
  must be able to say where the equivalence came from.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from core.models import CodeEditionProvisionVersion
from corpus.lineage.compare_timeline import (
    TICK_LANE_GAP,
    TimelineRow,
    TimelineTick,
    VersionTimeline,
    is_between,
    subject_breaks,
    version_timeline,
)
from corpus.lineage.provision_lineage import LineageDirection, LineageLink, resolve_lineage
from corpus.lineage.version_refs import (
    PreparedPair,
    VersionRef,
    parse_version_ref,
    resolve_version_ref,
    resolve_version_refs,
    version_ref,
)

#: A redline of two texts that share less than this fraction of their words is
#: noise — the reader gets two panes of almost entirely marked text and learns
#: nothing.  Below the floor the page shows the two texts side by side and says
#: why, with an escape for a reader who disagrees.  The value is a judgement,
#: not a measurement: a third of the words in common is about where a redline
#: stops reading as "these changed" and starts reading as "these are different
#: texts".
REDLINE_FLOOR = 0.35

__all__ = [
    "REDLINE_FLOOR",
    "TICK_LANE_GAP",
    "PairingBasis",
    "PreparedPair",
    "TimelineRow",
    "TimelineTick",
    "VersionRef",
    "VersionTimeline",
    "annotate_chain_comparisons",
    "annotate_lineage_comparisons",
    "is_between",
    "pairing_basis",
    "parse_version_ref",
    "prepared_pair",
    "resolve_version_ref",
    "resolve_version_refs",
    "subject_breaks",
    "version_ref",
    "version_timeline",
]

def _link_ref(link: LineageLink) -> VersionRef:
    """A reference to what a lineage link points at, without a query.

    ``LineageLink`` already carries the target provision, its edition and the
    hand-off version, which is everything a reference names.
    """
    return VersionRef(
        link.edition.code_name,
        link.provision.division,
        link.provision.provision_id,
        link.version,
    )


def prepared_pair(
    *,
    version: CodeEditionProvisionVersion,
    chain: Sequence[CodeEditionProvisionVersion],
    predecessors: LineageDirection | None = None,
    successors: LineageDirection | None = None,
) -> PreparedPair | None:
    """The comparison "Compare versions" opens for ``version``.

    Pure over data the caller already has — the version, the other versions of
    it in this edition, and the resolved lineage — so a page of search results
    costs no extra query.  ``search.formatters.formatters`` stamps all three onto every
    result before this runs.

    Returns ``None`` when this version has no other version anywhere, in which
    case the control is not rendered at all.  An affordance that fails on
    click is worse than no affordance.

    The ladder, in order:

    1. **The previous version in this edition.** The tightest answerable
       question: what the last amendment did.  A whole-life v0-to-v3 diff on a
       long provision is the case most likely to fall through the redline
       floor, which is a poor first contact with the feature.
    2. **A mapped predecessor in an earlier edition.**  A provision with no
       local history reaches across the boundary by itself, which is exactly
       the provision whose interesting comparison is cross-edition.
    3. **The next version in this edition**, for a reader sitting on v0 of a
       provision that was amended later.  Not when the subject left the number,
       or ended, after this version: the next one is about something else.
    4. **A mapped successor.**

    Steps 3 and 4 put ``version`` on the *earlier* side, because a comparison
    reads earlier-to-later regardless of which end the reader named.
    """
    here = version_ref(version)
    numbers = {v.version for v in chain}

    pred_links = [
        link for link in (predecessors.links if predecessors is not None else ())
        if not link.is_replaced
    ]
    succ_links = [
        link for link in (successors.links if successors is not None else ())
        if not link.is_replaced
    ]
    # A later version keeps the link to the move that brought its subject here,
    # so the day says whether the subject came with this version.
    arrived_here = predecessors is not None and any(
        link.moved_on == version.effective_date for link in predecessors.links
    )
    ends_here = successors is not None and version.ineffective_date is not None and (
        successors.discontinued_on == version.ineffective_date
        or any(link.moved_on == version.ineffective_date for link in successors.links)
    )
    # A part of a split can stay at the number, and a merge can keep it.
    goes_on = not ends_here or any(
        link.same_edition and link.provision.pk == version.provision_id for link in succ_links
    )

    if version.version - 1 in numbers and not arrived_here:
        return PreparedPair(_at_version(here, version.version - 1), here)

    if pred_links:
        link = pred_links[0]
        return PreparedPair(_link_ref(link), here, locked=link.locked)

    if version.version + 1 in numbers and goes_on:
        return PreparedPair(here, _at_version(here, version.version + 1))

    if succ_links:
        link = succ_links[0]
        return PreparedPair(here, _link_ref(link), locked=link.locked)

    return None


def _at_version(ref: VersionRef, number: int) -> VersionRef:
    """The same provision at a different version number."""
    return VersionRef(ref.code_edition, ref.division, ref.provision_id, number)


def annotate_chain_comparisons(
    version: CodeEditionProvisionVersion,
    chain: Sequence[CodeEditionProvisionVersion],
) -> None:
    """Stamp ``compare_url`` on every other version in this edition's chain.

    The rail's per-row ``compare`` affordance used to hang ``?compare=<n>`` off
    the permalink and render a second comparison in place.  That was the same
    feature twice: it could not cross an edition, had no redline floor, and its
    URL said "this permalink, plus a comparison" rather than naming a
    comparison.  The rows now point at ``/compare/`` and there is one.

    Stamped in Python for the reason the lineage rows are: the template must
    not rebuild a URL, and the order (earlier first) is a rule, not a layout
    choice.
    """
    here = version_ref(version)
    for entry in chain:
        if entry.pk == version.pk:
            continue
        there = _at_version(here, entry.version)
        pair = (
            PreparedPair(there, here)
            if entry.version < version.version
            else PreparedPair(here, there)
        )
        entry.compare_url = pair.url  # type: ignore[attr-defined]


def annotate_lineage_comparisons(
    version: CodeEditionProvisionVersion,
    predecessors: LineageDirection | None,
    successors: LineageDirection | None,
) -> None:
    """Stamp ``compare_url`` on every lineage link, against ``version``.

    The prepared pair reaches a counterpart only for a provision with no local
    history — it is one rung of a ladder, and the earlier rungs win.  A
    provision that was amended twice *and* renumbered into the next edition
    therefore gets the local comparison from the control and would have no way
    to ask for the cross-edition one.  This is that way.

    A predecessor goes on the earlier side and a successor on the later side,
    so the comparison reads earlier-to-later in both directions.

    Mutates the links in place, matching :func:`annotate_lineage_locks`, so
    every render site sees the field without the templates rebuilding a URL —
    the target's edition, division and id all differ from the reader's.
    """
    here = version_ref(version)
    for direction, target_is_earlier in (
        (predecessors, True),
        (successors, False),
    ):
        if direction is None:
            continue
        for link in direction.links:
            if link.locked or link.is_replaced:
                continue
            there = _link_ref(link)
            pair = (
                PreparedPair(there, here)
                if target_is_earlier
                else PreparedPair(here, there)
            )
            link.compare_url = pair.url


@dataclass(frozen=True)
class PairingBasis:
    """Why these two texts are shown together.

    ``state`` is one of:

    ``same_provision``
        Two versions of one provision.  The succession is the statute's own,
        so the page says nothing — and that silence is what teaches the reader
        what the other two states mean.
    ``mapped``
        Different provisions, linked by a ``ProvisionMapping``.  The page must
        say the pairing comes from the mapping, or it asserts an equivalence
        nobody enacted.
    ``unmapped``
        Different provisions with no mapping between them.  Reachable only by
        a hand-built URL.  The page says plainly that we did not pair these.

    ``reversed_`` says the mapping runs from ``later`` to ``earlier`` rather
    than the other way about.  The two arguments arrive in date order, and a
    mapping runs in edition order, and those are not always the same order —
    see ``pairing_basis``.  The sentence on the page names a source and a
    target, so it has to know which is which.
    """

    state: str
    verb: str = ""
    reversed_: bool = False


def pairing_basis(
    earlier: CodeEditionProvisionVersion,
    later: CodeEditionProvisionVersion,
) -> PairingBasis:
    """Establish how ``earlier`` and ``later`` come to be shown together.

    A ``ProvisionMapping`` has a direction: the older edition's provision
    continues as the newer one's.  The two arguments do NOT: the view hands
    them over in date order, and a version can outlive the edition that
    carries it, so the newer edition's provision sometimes arrives first.
    OBC 2006 A 1.4.1.2. v6 is dated 2016-01-01 against an edition that ended
    in 2014, which puts it after OBC 2012 A 1.4.1.2. v0.

    So the question is asked both ways.  Asking it once, forwards, reported
    "no mapping links them" for a pair the rail on either provision was
    already naming as counterparts — the two surfaces contradicted each other
    about the same mapping row.
    """
    if earlier.provision_id == later.provision_id:
        breaks = subject_breaks([earlier.provision_id]).get(earlier.provision_id, set())
        if is_between(breaks, earlier.version, later.version):
            return PairingBasis("unmapped")
        return PairingBasis("same_provision")

    lineages = resolve_lineage([earlier, later])
    for source, target, is_reversed in (
        (earlier, later, False),
        (later, earlier, True),
    ):
        lineage = lineages.get(source.pk)
        if lineage is None:
            continue
        for link in lineage.successors.links:
            if link.is_replaced:
                continue
            if link.provision.pk == target.provision.pk:
                # The number can have another subject by the version that is shown.
                breaks = subject_breaks([target.provision_id]).get(target.provision_id, set())
                if is_between(breaks, link.version, target.version):
                    continue
                return PairingBasis("mapped", verb=link.verb, reversed_=is_reversed)

    return PairingBasis("unmapped")
