"""Flowchart tree search, box drawing, folds, and outcome explanations."""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from typing import Any, cast

from core.models import CodeEditionProvisionVersion
from corpus.permit_check.rules import RuleLoader, check_permit
from corpus.permit_check.types import (
    KNOWN,
    OPEN,
    Box,
    Check,
    EndLine,
    Exit,
    Kept,
    Outcome,
    PermitEnd,
    PermitWalk,
    Side,
    Step,
)
from corpus.permits import (
    APPLIED,
    DATED,
    DRAWINGS,
    ISSUED,
    NO,
    START,
    START_BY,
    UNDER,
    UNKNOWN,
    YES,
    Facts,
    Permit,
)
from corpus.transition_rules import RuleNotice

#: More ways than this to one text are hard to read as sentences.
_MOST_WAYS = 2

#: For limits on one day: a late application settles the issue too.
_KIND_ORDER = (APPLIED, ISSUED, DRAWINGS, UNDER)

#: The boxes that the ways after "I don't know" can open.  More of them stay folded.
_MOST_BOXES = 16

#: Each open fold costs the server one more drawing.
_MOST_FOLDS = 30


class _Drawing:
    """The boxes of one flowchart, from the top down."""

    def __init__(
        self,
        version: CodeEditionProvisionVersion,
        loader: RuleLoader,
        permit: Permit | None = None,
    ) -> None:
        self._version, self._loader = version, loader
        #: ``None``: a branch that the reader only looks at.
        self._permit = permit
        self._told = permit.facts() if permit else Facts()
        self._count = 0

    def ends(self, facts: Facts) -> list[PermitEnd]:
        return resolve_ends(self._version, facts, self._loader)

    def box(self, facts: Facts, ends: Sequence[PermitEnd], sure: bool = True) -> Box | None:
        """The next box after ``facts``, or ``None`` when one text is left.

        ``sure``: the permit gets here, whatever the facts are that are not known.
        """
        step = self._step(facts, ends)
        if step is None:
            return None
        self._count += 1
        answer = self._told.knows(step.key)
        settled = answer is not None
        unknown = not settled and self._permit is not None and step.key in self._permit.answers
        box = Box(step.question, step.key, self._count)
        if self._permit is not None:
            box.exits = _exits(step.key, answer, settled or unknown)
        after = {
            given: replace(facts, answers={**facts.answers, step.key: given})
            for given in (True, False)
        }
        found = {given: self.ends(then) for given, then in after.items()}
        size = {given: _most_questions(found[given]) for given in after}
        if settled:
            ways, down = [cast(bool, answer)], answer
        elif unknown:
            # The way with more questions goes down, and an end goes beside it.
            down = size[True] >= size[False]
            ways = [down, not down]
        elif self._permit is None:
            # The shorter way opens, and the longer one stays folded.
            down = not size[False] or 0 < size[True] <= size[False]
            ways = [down]
        else:
            ways, down = [], None
        sides = {}
        for given in (*ways, *(given for given in after if given not in ways)):
            taken = given in ways
            side = sides[given] = Side("Yes" if given else "No", down=given is down)
            if taken and self._permit is not None:
                side.state = KNOWN if sure and settled else OPEN
            if not size[given]:
                side.end = _end_lines(self.ends(self._with_told(after[given]))[0].check)
            elif taken and (given is down or self._count < _MOST_BOXES):
                side.box = self.box(after[given], found[given], sure and settled)
            else:
                side.more = size[given]
                side.branch = Permit(answers=after[given].answers).write()
        box.sides = [sides[True], sides[False]]
        return box

    def _with_told(self, facts: Facts) -> Facts:
        """``facts`` with all that the reader said, on a way that agrees with it."""
        told = self._told
        if any(told.knows(key) not in (None, value) for key, value in facts.answers.items()):
            return facts
        return replace(told, answers={**told.answers, **facts.answers})

    def _step(self, facts: Facts, ends: Sequence[PermitEnd]) -> Step | None:
        """The next question that matters to the reader, who said more than ``facts``."""
        if self._permit is None:
            return _next_step(ends)
        said = self._permit.answers
        everything = replace(self._told, answers={**self._told.answers, **facts.answers})
        still_open = {step.key for end in self.ends(everything) for step, _ in end.way}
        return _next_step(
            ends, lambda step: (
                step.key in still_open or step.key in said
                or self._told.knows(step.key) is not None
            ),
        ) or _next_step(ends)

    def fold(self, kind: str, branch: str) -> Box | None:
        """The boxes behind a fold, from the ``branch`` of its :class:`Side`."""
        facts = Permit.read(kind, branch).facts()
        return self.box(facts, self.ends(facts))


def _exits(key: str, answer: bool | None, settled: bool) -> list[Exit]:
    return [
        Exit(label, f"{word}.{key}", settled and answer is value)
        for label, word, value in (
            ("Yes", YES, True), ("No", NO, False), ("I don't know", UNKNOWN, None)
        )
    ]


def _most_questions(ends: Iterable[PermitEnd]) -> int:
    return max(len(end.way) for end in ends)


def branch_for(
    version: CodeEditionProvisionVersion,
    kind: str,
    branch: str,
    loader: RuleLoader,
) -> Box | None:
    """The boxes behind a fold: a way that the permit of the reader does not take.

    One way goes down to its end.  Each other way is an end, or a fold again.
    """
    return _Drawing(version, loader).fold(kind, branch)


def walk_permit(
    version: CodeEditionProvisionVersion,
    permit: Permit,
    loader: RuleLoader,
) -> PermitWalk:
    """Follow the answers through the flowchart, to the next box or to the result.

    The facts can come from another provision.  The walk uses each one that it
    meets, and stops at the first box that they do not settle.
    """
    told = permit.facts()
    drawing = _Drawing(version, loader, permit)
    # The walk adds the facts one at a time, so that a box shows for each one
    # that matters here.
    facts = Facts(told.permit)
    every = drawing.ends(facts)
    permit_walk = PermitWalk(drawing.box(facts, every), rules=_rules_of(every))
    _add_day_fields(permit_walk.boxes, permit)
    if permit_walk.next_box is None:
        ends = drawing.ends(told)
        permit_walk.outcomes = _outcomes(ends, version)
        if not permit_walk.several:
            say_why(ends[0].check, told)
    return permit_walk


def open_folds(
    permit_walk: PermitWalk,
    ways: Sequence[str],
    version: CodeEditionProvisionVersion,
    kind: str,
    loader: RuleLoader,
) -> None:
    """Open the folds of a print, each one named by its ``branch``."""
    wanted = set(ways[:_MOST_FOLDS])
    drawing = _Drawing(version, loader)
    for box in _every_box(permit_walk):
        for side in box.sides:
            if side.more and side.branch in wanted:
                side.opened = drawing.fold(kind, side.branch)


def _every_box(permit_walk: PermitWalk) -> Iterator[Box]:
    """Each box that shows.  The caller can open a fold of the box that it has."""
    waiting = [permit_walk.root] if permit_walk.root else []
    while waiting:
        box = waiting.pop()
        yield box
        waiting += [
            child for side in box.sides for child in (side.box, side.opened) if child
        ]


def without_answers(permit_walk: PermitWalk) -> None:
    """The same boxes, with nothing about the permit of the reader."""
    permit_walk.outcomes = []
    for box in _every_box(permit_walk):
        box.exits, box.day = [], None
        for side in box.sides:
            side.state = ""


def _rules_of(ends: Iterable[PermitEnd]) -> list[RuleNotice]:
    found = {
        use.notice.rule.pk: use.notice
        for end in ends for kept in end.check.kept for use in kept.uses
    }
    return sorted(found.values(), key=lambda notice: notice.rule.cutoff_date, reverse=True)


def say_why(check: Check, told: Facts) -> None:
    """Populate ``because`` on every kept rule in ``check``."""
    for kept in check.kept:
        kept.because = _because(kept, told)


def _because(kept: Kept, told: Facts) -> str:
    """The facts that lead to this text: "the permit was issued before ...".

    An answer that the reader did not give is left out: the check can go one of
    two ways that end at the same text.  So is a fact that another one proves.
    """
    found: dict[str, tuple[bool, str]] = {}
    for use in kept.uses:
        for step in use.steps:
            answer = use.walk.taken.get(step.key)
            if answer is not None and told.knows(step.key) is answer:
                found.setdefault(step.key, (answer, step.condition if answer else step.denial))
    return ", and ".join(
        words for key, (answer, words) in found.items()
        if not any(
            Facts(answers={other: given}).knows(key) is answer
            for other, (given, _) in found.items() if other != key
        )
    )


def _end_lines(check: Check) -> list[EndLine]:
    """What applies at one end of the flowchart.

    Without a rule, it names no text and no day: the date of the search decides,
    and the permit has no part in it.
    """
    lines = []
    for kept in check.kept:
        parts = ", ".join(kept.notice.qualifiers)
        lines += [
            EndLine(
                f"For {parts}: {text.label}" if parts else text.label, text.url,
                " ".join(filter(None, (
                    "Available on Pro." if text.locked else text.missing, text.difference,
                ))),
            )
            for text in kept.texts
        ]
        lines += [EndLine(limit) for limit in kept.limits]
    if check.partial:
        lines.append(EndLine("For the rest: this text"))
    return lines or [EndLine("No transition rule applies")]


def _add_day_fields(boxes: Sequence[Box], permit: Permit) -> None:
    """The field for the exact day, one time, on the last box about that day."""
    fields = {kind: permit.day_field(kind) for kind in DATED}
    for box in reversed(boxes):
        if box.state == KNOWN:
            box.day = fields.pop(box.kind, None)


def _next_step(
    ends: Sequence[PermitEnd], matters: Callable[[Step], bool] = lambda step: True
) -> Step | None:
    """The next box: the newest limit first, and the start of construction last.

    A permit from after the newest limit is then done after one answer, because
    "no" settles each older limit too.
    """
    steps: dict[str, Step] = {}
    for end in ends:
        for step, _answer in end.way:
            # The words for one part of a provision give way to the plain ones.
            if step.key not in steps or steps[step.key].subject:
                steps[step.key] = step

    def _order(step: Step) -> tuple[int, int, str]:
        if step.kind in (START, START_BY):
            return (1, 0, step.key)
        return (0, -step.day.toordinal(), str(_KIND_ORDER.index(step.kind)))

    return min(filter(matters, steps.values()), key=_order, default=None)


def resolve_ends(
    version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader
) -> list[PermitEnd]:
    """Each way to answer the open questions.

    A question that leads to the same version on both sides does not matter, so
    its ways become one and nobody is asked.
    """
    key = (version.pk, facts.gist)
    if key not in loader.ends:
        loader.ends[key] = _find_ends(version, facts, loader)
    return loader.ends[key]


def _find_ends(
    version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader
) -> list[PermitEnd]:
    check = check_permit(version, facts, loader)
    step = check.question
    if step is None:
        return [PermitEnd(check, texts_that_apply(version, check), ())]
    after_yes, after_no = (
        resolve_ends(
            version, replace(facts, answers={**facts.answers, step.key: answer}), loader
        )
        for answer in (True, False)
    )
    ends = [*after_yes, *after_no]
    if len({end.texts for end in ends}) == 1:
        return [replace(_plainest(version, ends), way=())]
    if _ways_to_texts(after_yes) == _ways_to_texts(after_no):
        # Later questions matter, and this one does not.  See :func:`_plainest`.
        return after_no
    return [
        replace(end, way=((step, answer), *end.way))
        for answer, side in ((True, after_yes), (False, after_no)) for end in side
    ]


def _plainest(version: CodeEditionProvisionVersion, ends: Sequence[PermitEnd]) -> PermitEnd:
    """One of the ends that lead to the same texts.

    For the text of the page, one without a rule.  For an earlier text, one with
    the rule that keeps it, so that the reader hears about it.

    The last of them answers "no" to what the reader did not say.  Its rule is the
    newest one, and it needs no fact that nobody gave.
    """
    pick = min if ends[0].texts == {(str(version.pk),)} else max
    return pick(reversed(ends), key=lambda end: len(end.check.kept))


def _ways_to_texts(ends: Iterable[PermitEnd]) -> set[tuple[Any, ...]]:
    return {(tuple((step.key, yes) for step, yes in end.way), end.texts) for end in ends}


def texts_that_apply(
    version: CodeEditionProvisionVersion, check: Check
) -> frozenset[tuple[str, ...]]:
    """What the reader has to follow, in a form that two answers can compare.

    Without a rule, that is the version that the reader opened.

    Two versions are two texts, also when their words are the same: the reader
    must see the version that applies to the permit.
    """
    found: set[tuple[str, ...]] = {
        (
            str(text.version.pk) if text.version else f"{text.label} {text.missing}",
            *kept.notice.qualifiers, *kept.limits,
        )
        for kept in check.kept for text in kept.texts
    }
    if check.partial or not check.kept:
        found.add((str(version.pk),))
    return frozenset(found)


def _outcomes(
    ends: Sequence[PermitEnd], version: CodeEditionProvisionVersion
) -> list[Outcome]:
    """The texts that can apply, each with its conditions where they are few."""
    groups: dict[frozenset[tuple[str, ...]], list[PermitEnd]] = {}
    for end in ends:
        groups.setdefault(end.texts, []).append(end)
    checks = {texts: _plainest(version, group).check for texts, group in groups.items()}

    if len(groups) == 1:
        return [Outcome(checks[ends[0].texts])]
    # What remains when no rule holds.
    rest = min(groups, key=lambda texts: (len(checks[texts].kept), -len(groups[texts])))
    outcomes = [
        Outcome(checks[texts], ways=[
            ", and ".join(step.condition if answer else step.denial for step, answer in end.way)
            for end in group
        ] if len(group) <= _MOST_WAYS else [])
        for texts, group in groups.items() if texts != rest
    ]
    # "In every other case" is clear only when the others say their case.
    clear = all(outcome.ways for outcome in outcomes)
    return [*outcomes, Outcome(checks[rest], otherwise=clear)]
