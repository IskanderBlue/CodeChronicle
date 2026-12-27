"""Data types and state constants for the permit check."""

from dataclasses import dataclass, field
from datetime import date

from core.models import CodeEditionProvisionVersion
from corpus.lineage.text_change import TextChange, in_words
from corpus.permits import DayField
from corpus.transition_rules import RuleNotice

# Where a step leads, when it does not lead to another step.
KEEP = "keep"
CHANGE = "change"
KEEP_REST = "keep_rest"

#: Editions are few, and each rule leads to an older one.  This stops a loop
#: that wrong data could make.
MAX_EDITIONS = 10

#: The state of a box or an arrow.  A box is known when it has an answer.  An
#: arrow is known when the permit goes that way, and open when it can go that way.
KNOWN = "known"
OPEN = "open"


@dataclass(frozen=True)
class Step:
    """One question.  ``yes`` and ``no`` name a step, or one of the ends."""

    key: str
    question: str
    yes: str
    no: str
    #: The part of the provision that the step decides, for a step that limits
    #: the rule ("glass in guards").
    subject: str = ""
    #: The answers "yes" and "no" as statements.
    condition: str = ""
    denial: str = ""

    @property
    def kind(self) -> str:
        return self.key.partition(":")[0]

    @property
    def day(self) -> date:
        """The limit of a step that tests a date."""
        return date.fromisoformat(self.key.partition(":")[2])


@dataclass(frozen=True)
class Walk:
    """The way through the steps of one rule, with the facts that we have."""

    #: ``KEEP``, ``CHANGE``, or ``""`` when a step has no answer.
    end: str
    #: The first step with no answer.
    open_step: Step | None = None
    #: ``{step key: answer}`` for each step on the way.
    taken: dict[str, bool] = field(default_factory=dict)
    #: The start of construction is not known.  The end is ``KEEP`` with a
    #: condition: the date of the permit cannot settle it.
    if_started: Step | None = None
    #: The limits of the rule: ``(step, answer or None)``.
    limits: list[tuple[Step, bool | None]] = field(default_factory=list)


@dataclass
class EarlierText:
    """One text that a rule keeps in effect."""

    label: str
    url: str = ""
    #: The version, when we have it.
    version: CodeEditionProvisionVersion | None = None
    #: The edition is outside the plan of the reader; ``url`` is then empty.
    locked: bool = False
    #: Why there is no version.
    missing: str = ""
    #: Where the page gets the text, when the reader may read it here.
    text_url: str = ""
    #: ``True`` when the walk fell back to same-number continuity inside an
    #: edition whose intra-edition moves are not yet loaded.
    unreliable: bool = False
    #: What changed from this text to the page.  ``None``: nobody compared them.
    change: TextChange | None = None

    @property
    def difference(self) -> str:
        """What changed, in words.  Empty when the words did, or nobody compared."""
        return in_words(self.change)


@dataclass(frozen=True)
class RuleUse:
    """One rule, and the way that a permit goes through its steps."""

    notice: RuleNotice
    steps: list[Step]
    walk: Walk


@dataclass
class Kept:
    """A rule that holds for this permit, with the text that it keeps."""

    #: Each rule on the way to the text, newest first, and this one last.
    uses: list[RuleUse]
    texts: list[EarlierText]
    #: The facts of the reader that decide, in words.
    because: str = ""

    @property
    def notice(self) -> RuleNotice:
        return self.uses[-1].notice

    @property
    def walk(self) -> Walk:
        return self.uses[-1].walk

    @property
    def through(self) -> list[RuleNotice]:
        """The rules of the newer editions that led to this one, newest first."""
        return [use.notice for use in self.uses[:-1]]

    @property
    def limits(self) -> list[str]:
        """A sentence for each part of the provision that the rule may not keep."""
        sentences = []
        for step, answer in self.walk.limits:
            limit = step.key.partition(":")[2]
            if answer is None:
                sentences.append(
                    f"For {step.subject}, the earlier text applies only if the permit was "
                    f"issued before {limit}."
                )
            elif not answer:
                sentences.append(
                    f"For {step.subject}, this text applies, because the permit was not "
                    f"issued before {limit}."
                )
        return sentences


@dataclass
class Check:
    """The answer for one version."""

    #: Empty: the present text applies, or the answer is open.
    kept: list[Kept] = field(default_factory=list)
    #: The first step of a rule that the facts do not settle.
    open_step: Step | None = None
    #: The kept rules name only parts of the provision, so the present text
    #: applies to the rest.
    partial: bool = False

    @property
    def question(self) -> Step | None:
        """The first question that the facts leave open."""
        if self.open_step is not None:
            return self.open_step
        for kept in self.kept:
            if kept.walk.if_started is not None:
                return kept.walk.if_started
        return next(
            (step for kept in self.kept for step, answer in kept.walk.limits if answer is None),
            None,
        )


@dataclass(frozen=True)
class Exit:
    label: str
    #: The fact that a click adds, for :meth:`Permit.told`.
    fact: str
    chosen: bool = False


@dataclass(frozen=True)
class EndLine:
    """One sentence, or one text with its link, at an end of the flowchart."""

    text: str
    url: str = ""
    note: str = ""


@dataclass
class Side:
    """Where "yes" or "no" leads from a box: to an end, a box, or a fold."""

    label: str
    state: str = ""
    #: What applies there.  Empty when more questions follow.
    end: list[EndLine] = field(default_factory=list)
    box: "Box | None" = None
    #: A fold: the most questions that can follow, and for :func:`branch_for` the
    #: answers that lead there.
    more: int = 0
    branch: str = ""
    #: The boxes of the fold, when a print shows it open.
    opened: "Box | None" = None
    #: The flowchart goes on this way, below the box.
    down: bool = False


@dataclass
class Box:
    text: str
    key: str
    #: The place in the flowchart.  A click does not change it.
    number: int = 0
    #: Empty in a branch that the reader only looks at.
    exits: list[Exit] = field(default_factory=list)
    sides: list[Side] = field(default_factory=list)
    #: The exact day, when the reader said on which side of the limit it is.
    day: DayField | None = None

    @property
    def kind(self) -> str:
        return self.key.partition(":")[0]

    @property
    def chosen(self) -> str:
        """The label of the exit that the reader took, or an empty string."""
        return next((e.label for e in self.exits if e.chosen), "")

    @property
    def state(self) -> str:
        return {"": "", "Yes": KNOWN, "No": KNOWN}.get(self.chosen, OPEN)

    @property
    def down(self) -> Side | None:
        return next((side for side in self.sides if side.down), None)

    @property
    def beside(self) -> list[Side]:
        return [side for side in self.sides if not side.down and side.box is None]

    @property
    def nested(self) -> list[Side]:
        """Another way that the permit can go, with its own boxes."""
        return [side for side in self.sides if not side.down and side.box is not None]


@dataclass
class Outcome:
    """One text that can apply, with the answers that lead to it."""

    check: Check
    #: Each way that leads here, in words.  Empty when there are too many to read.
    ways: list[str] = field(default_factory=list)
    #: This is the outcome of every way that the others do not name.
    otherwise: bool = False


@dataclass
class PermitWalk:
    """The flowchart as far as the reader went, and the result."""

    #: The first box.  ``None``: no answer changes the text.
    root: Box | None
    #: Empty until every box has an answer.  More than one: the reader did not
    #: know enough.
    outcomes: list[Outcome] = field(default_factory=list)
    #: The rules behind the flowchart, newest first.
    rules: list[RuleNotice] = field(default_factory=list)

    @property
    def several(self) -> bool:
        return len(self.outcomes) > 1

    @property
    def shows_result(self) -> bool:
        """``False`` when no rule applies: there is then nothing to say about the permit."""
        return self.several or any(outcome.check.kept for outcome in self.outcomes)

    @property
    def always_kept(self) -> bool:
        """Whether a rule keeps an earlier text on every way."""
        return all(outcome.check.kept for outcome in self.outcomes)

    @property
    def boxes(self) -> list[Box]:
        """Each question one time, from the top."""
        found: dict[str, Box] = {}
        waiting = [self.root] if self.root else []
        while waiting:
            box = waiting.pop(0)
            found.setdefault(box.key, box)
            waiting += [side.box for side in box.sides if side.box]
        return list(found.values())

    @property
    def next_box(self) -> Box | None:
        return next((box for box in self.boxes if not box.chosen), None)

    @property
    def has_open(self) -> bool:
        return any(box.state == OPEN for box in self.boxes)


@dataclass(frozen=True)
class PermitEnd:
    """One way through every rule, with no question left."""

    check: Check
    texts: frozenset[tuple[str, ...]]
    way: tuple[tuple[Step, bool], ...]
