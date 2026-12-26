"""Follow a rule's subject backward in time across intra-edition moves and editions.

Shared by provision lineage (``corpus.lineage.provision_lineage``) and permit
checks (``corpus.permit_check``) so both surfaces agree on what earlier text
belongs to the same subject.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from core.models import CodeEditionProvisionVersion, ProvisionMapping
from corpus.lineage.text_change import NOTHING, TextChange, change_of, join


@dataclass(frozen=True)
class WalkHit:
    """One earlier version reached by walking a subject back to a target day."""

    version: CodeEditionProvisionVersion
    #: ``True`` when the walk stepped across an intra-edition amendment
    #: boundary in an edition whose intra-edition moves are not yet loaded
    #: (no ``EditionTransition(old=ed, new=ed)`` row), so same-number
    #: continuity could not be verified.
    unreliable: bool = False
    #: What changed from this version to the start of the walk, all steps
    #: together.  ``None``: nobody compared the texts of one of the steps.
    change: TextChange | None = None


def in_force(
    chain: Sequence[CodeEditionProvisionVersion],
) -> list[CodeEditionProvisionVersion]:
    """The versions of ``chain`` that applied to somebody.

    A version that never governed a day is no step of the history: the text as
    filed, replaced on the first day of the edition, or an amendment that was
    cancelled before its date.  CCM compares and maps the versions without it.
    """
    return [version for version in chain if not version.never_in_force]


def version_before_move(
    chain: Sequence[CodeEditionProvisionVersion],
    move_date: date,
) -> CodeEditionProvisionVersion | None:
    """The version in ``chain`` that was in force on the day before ``move_date``.

    Iterates newest-first so minimal fixtures without ``ineffective_date`` still
    pick the latest version whose ``effective_date <= day_before``.

    A move on the first day of an edition has no day before it in that edition.
    The text that moved is then the version that ended on the day of the move,
    without one day in force (OBC 1997 9.23.9.6.).
    """
    day_before = move_date - timedelta(days=1)
    for version in reversed(chain):
        if version.in_force_on(day_before):
            return version
    return next((v for v in reversed(chain) if v.ineffective_date == move_date), None)


def walk_back_to_day(
    start: CodeEditionProvisionVersion,
    day: date,
    *,
    chains: Mapping[int, Sequence[CodeEditionProvisionVersion]],
    incoming_intra: Mapping[int, Sequence[ProvisionMapping]],
    incoming_cross: Mapping[int, Sequence[ProvisionMapping]],
    intra_covered: set[int],
) -> list[WalkHit]:
    """Walk ``start``'s subject back to the version(s) in force on ``day``.

    Steps:
    1. Start at ``start``.
    2. If the current version was in force on ``day`` (and not revoked), stop
       and collect it.
    3. If an intra-edition move arrived at this version (non-``replaced``),
       branch to each ``old_provision`` in the version in force on the day
       before the move.
    4. If the only incoming row at this version is ``replaced``, or the version
       before has no text (absent or revoked), stop this branch.
    5. Otherwise step to the previous version at the same provision number that
       was in force.
       If this edition has no intra-edition coverage, mark the branch
       ``unreliable``, unless CCM says that the words are the same.
    6. At the first version in force of an edition, cross to the previous edition
       via non-``replaced`` cross-edition mappings (joining the last version in
       force of the old provision to it).  A ``start`` from before that version
       has no earlier text.
    7. Repeat steps 2–6 for each branch.

    Each step adds what CCM says about it to ``WalkHit.change``.
    """
    hits: dict[int, WalkHit] = {}
    visited: set[tuple[int, bool]] = set()
    stack: list[tuple[CodeEditionProvisionVersion, bool, TextChange | None]] = [
        (start, False, NOTHING)
    ]

    while stack:
        cur, unreliable, change = stack.pop()
        state_key = (cur.pk, unreliable)
        if state_key in visited:
            continue
        visited.add(state_key)

        if cur.in_force_on(day):
            if not cur.revoked:
                existing = hits.get(cur.pk)
                if existing is None or (existing.unreliable and not unreliable):
                    hits[cur.pk] = WalkHit(cur, unreliable, change)
            continue

        # If ``day`` is on or after ``cur.effective_date`` yet ``cur`` is not
        # in force on ``day``, ``day`` lies after ``cur.ineffective_date`` —
        # walking further backward cannot reach ``day``.
        if cur.effective_date <= day:
            continue

        moves = incoming_intra.get(cur.pk, ())
        if moves:
            real_moves = [
                m for m in moves
                if m.mapping_type != ProvisionMapping.MappingType.REPLACED
            ]
            if not real_moves:
                continue
            for mapping in reversed(real_moves):
                prev_v = version_before_move(
                    chains.get(mapping.old_provision_id, ()),
                    cur.effective_date,
                )
                if prev_v is not None and not prev_v.revoked:
                    stack.append((prev_v, unreliable, join(change_of(mapping), change)))
            continue

        before = [
            v for v in in_force(chains.get(cur.provision_id, ())) if v.version < cur.version
        ]
        # Two regulations can act on one day.  The first version is then never in
        # force, but the subject can have come to the number with it.
        after = before[-1].version if before else -1
        arrival = next(
            (
                v for v in reversed(chains.get(cur.provision_id, ()))
                if after < v.version < cur.version and v.pk in incoming_intra
            ),
            None,
        )
        if arrival is not None:
            stack.append((arrival, unreliable, None))
            continue
        if before:
            prev_v = before[-1]
            if not prev_v.revoked:
                edition_id = cur.provision.edition_id
                step = change_of(cur)
                next_unreliable = unreliable or (
                    edition_id not in intra_covered
                    and not (step is not None and step.same_words)
                )
                stack.append((prev_v, next_unreliable, join(step, change)))
            continue

        if cur.pk == start.pk and cur.never_in_force:
            continue
        # First version in force of this edition: follow cross-edition mappings.
        cross = incoming_cross.get(cur.provision_id, ())
        real_cross = [
            m for m in cross
            if m.mapping_type != ProvisionMapping.MappingType.REPLACED
        ]
        for mapping in reversed(real_cross):
            old_chain = in_force(chains.get(mapping.old_provision_id, ()))
            if not old_chain:
                continue
            prev_v = old_chain[-1]
            if not prev_v.revoked:
                stack.append((prev_v, unreliable, join(change_of(mapping), change)))

    return list(hits.values())
