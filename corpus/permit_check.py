"""Which text applies to a permit: the reader walks through the flowchart.

A window of a version gives the text that applies by default.  A transition
rule is the exception, and it depends on the permit.

:func:`steps_for` makes the steps of one rule from its fields.  The reader
clicks through them in :func:`walk_permit`, which joins the rules of every
edition, and leaves out each box that cannot change the version that applies.
:func:`branch_for` opens the ways that the
reader does not take.

``corpus.permits`` holds the facts of the reader, and says what a key means.
"""

from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from itertools import chain
from time import monotonic
from typing import Any, cast

from django.db.models import Exists, OuterRef, Q

from core.models import (
    CodeEditionProvisionVersion,
    EditionTransition,
    ProvisionMapping,
    ProvisionVersionTable,
    TransitionRule,
)
from corpus.lineage.compare import version_ref
from corpus.lineage.subject_walk import WalkHit, walk_back_to_day
from corpus.lineage.text_change import TextChange, in_words, join
from corpus.permalinks import provision_permalink_url
from corpus.permits import (
    APPLIED,
    BUILDING,
    DATED,
    DRAWINGS,
    ISSUED,
    NO,
    START,
    START_BY,
    UNDER,
    UNKNOWN,
    YES,
    DayField,
    Facts,
    Permit,
    fact_words,
    in_order,
)
from corpus.transition_rules import (
    RuleNotice,
    earlier_law,
    kept_law,
    load_rules,
    notice_for,
    notices_for,
    provision_label,
)

# Where a step leads, when it does not lead to another step.
KEEP = "keep"
CHANGE = "change"
KEEP_REST = "keep_rest"

#: Editions are few, and each rule leads to an older one.  This stops a loop
#: that wrong data could make.
_MAX_EDITIONS = 10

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


def _index_of(steps: Sequence[Step], target: str, after: int) -> int:
    """The place of the step that a target names.  Every target is a later step."""
    return next(i for i in range(after + 1, len(steps)) if steps[i].key == target)


def _applied_question(limit: date, permit: str = "permit") -> str:
    return f"Was the {permit} applied for before {limit}?"


def _permit_name(rule: TransitionRule, permit: str) -> str:
    return f"{permit if permit in rule.permits else rule.permits[0]} permit"


def steps_for(
    rule: TransitionRule,
    version: CodeEditionProvisionVersion | None = None,
    permit: str = BUILDING,
) -> list[Step]:
    """The steps of one rule, in the order that the reader meets them.

    The rule holds when the permit was issued in time, or the application meets
    each condition, and construction started in time.

    ``version`` adds the exceptions that limit the rule on that version.
    """
    if not rule.permits:
        return []
    permit = _permit_name(rule, permit)
    routes: list[list[tuple[str, str]]] = []
    #: The law has a name here.  The key has only its day.
    named: dict[str, tuple[str, str]] = {}
    if rule.permit_issued_before:
        limit = rule.permit_issued_before.isoformat()
        routes.append([(f"{ISSUED}:{limit}", f"Was the {permit} issued before {limit}?")])
    if rule.application_before:
        applied = rule.application_before
        route = [(f"{APPLIED}:{applied}", _applied_question(applied, permit))]
        if rule.application_drawings_complete_before:
            drawn = rule.application_drawings_complete_before.isoformat()
            route.append((
                f"{DRAWINGS}:{drawn}",
                f"Were the drawings and specifications substantially complete before {drawn}?",
            ))
        if rule.application_under_earlier_text:
            law, key = earlier_law(rule), f"{UNDER}:{rule.cutoff_date.isoformat()}"
            route.append((key, f"Was the application made under {law}?"))
            named[key] = (
                f"the application was made under {law}",
                f"the application was not made under {law}",
            )
        routes.append(route)

    last: list[tuple[str, str]] = []
    if rule.construction_start_months:
        months = rule.construction_start_months
        last.append((
            f"{START}:{months}",
            f"Did construction start within {months} months after the permit was issued?",
        ))
    if rule.construction_start_by:
        limit = rule.construction_start_by.isoformat()
        last.append((
            f"{START_BY}:{limit}", f"Did construction start on or before {limit}?",
        ))

    limits = _exceptions(rule, version) if version is not None else []
    tail = [
        *(
            Step(key, question, "", CHANGE, "", *fact_words(key))
            for key, question in last
        ),
        *(
            Step(
                f"{ISSUED}:{limit}",
                f"For {subject} only: was the {permit} issued before {limit}?",
                "", KEEP_REST, subject, *fact_words(f"{ISSUED}:{limit}"),
            )
            for subject, limit in limits
        ),
    ]
    tail = [
        replace(step, yes=tail[i + 1].key if i + 1 < len(tail) else KEEP)
        for i, step in enumerate(tail)
    ]
    after = tail[0].key if tail else KEEP

    steps: list[Step] = []
    for number, route in enumerate(routes):
        other = routes[number + 1][0][0] if number + 1 < len(routes) else CHANGE
        for i, (key, question) in enumerate(route):
            steps.append(Step(
                key, question, route[i + 1][0] if i + 1 < len(route) else after, other,
                "", *(named.get(key) or fact_words(key)),
            ))
    return [*steps, *tail]


def _exceptions(
    rule: TransitionRule, version: CodeEditionProvisionVersion
) -> list[tuple[str, str]]:
    """``(subject, first day that is too late)`` for each limit on this version."""
    provision = version.provision
    return [
        (
            limit["subject"],
            str(date.fromisoformat(limit["permit_issued_after"]) + timedelta(days=1)),
        )
        for limit in rule.exceptions
        if version.effective_date > date.fromisoformat(limit["as_read_after"])
        and any(
            _covers(target, provision.division, provision.provision_id)
            for target in limit["targets"]
        )
    ]


def _covers(target: Mapping[str, str], division: str, provision_id: str) -> bool:
    if target["division"] != division:
        return False
    if target["match"] == "prefix":
        return provision_id.startswith(target["provision_id"])
    return provision_id == target["provision_id"]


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


def walk(steps: Sequence[Step], facts: Facts) -> Walk:
    """Follow the steps until an end, or until a step that has no answer."""
    taken: dict[str, bool] = {}
    if_started: Step | None = None
    limits: list[tuple[Step, bool | None]] = []
    position = 0
    while True:
        step = steps[position]
        answer = facts.knows(step.key)
        if step.subject:
            # A limit changes a part of the provision, not the end.
            limits.append((step, answer))
            target = step.yes
        elif answer is None and step.kind in (START, START_BY):
            # With two such steps, the reader answers the first one first.
            if_started = if_started or step
            target = step.yes
        elif answer is None:
            return Walk("", step, taken)
        else:
            taken[step.key] = answer
            target = step.yes if answer else step.no
        if target in (KEEP, CHANGE):
            return Walk(target, None, taken, if_started, limits)
        position = _index_of(steps, target, position)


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
    #: The facts of the reader that decide, in words.  See :func:`_because`.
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


class RuleLoader:
    """The rules and the texts, read one time for all the ways through.

    The boxes try every answer, so one flowchart asks for the same rule on the
    same version many times.  What a rule says there does not depend on the
    permit, and it is made one time.
    """

    def __init__(
        self,
        versions: Sequence[CodeEditionProvisionVersion],
        may_read: Callable[[str], bool],
        every_edition: bool = True,
    ) -> None:
        """The same queries for many versions as for one.

        ``every_edition``: also the texts that the rules of the earlier texts
        keep.  A line without a permit needs only the first of them.
        """
        self._may_read = may_read
        self._sources = _load_sources(versions, every_edition)
        self._rules = load_rules(
            [*versions, *self._sources.versions()] if every_edition else versions)
        self._has_previous: dict[int, bool] = {}
        self._notices: dict[tuple[int, int], RuleNotice] = {}
        self._steps: dict[tuple[int, int, str], list[Step]] = {}
        self._texts: dict[tuple[int, int], list[EarlierText]] = {}
        self._on_day: dict[tuple[int, date], list[EarlierText]] = {}
        #: The answers of :func:`_ends`, by version and by what the facts say.
        self.ends: dict[tuple[int, Hashable], list[_End]] = {}

    def rules(self, version: CodeEditionProvisionVersion) -> list[TransitionRule]:
        return self._rules.get(version.pk, [])

    def notices(
        self, versions: Sequence[CodeEditionProvisionVersion]
    ) -> dict[int, list[RuleNotice]]:
        return notices_for(versions, self._rules)

    def entry(self, version: CodeEditionProvisionVersion) -> Any:
        """The same version, as the batch query gave it."""
        return self._sources.entry(version)

    def earlier(
        self, rule: TransitionRule, version: CodeEditionProvisionVersion
    ) -> list[CodeEditionProvisionVersion]:
        return self._sources.earlier(rule, version)

    def earlier_hits(
        self, rule: TransitionRule, version: CodeEditionProvisionVersion
    ) -> list[WalkHit]:
        return self._sources.earlier_hits(rule, version)

    def notice(self, rule: TransitionRule, version: CodeEditionProvisionVersion) -> RuleNotice:
        key = (rule.pk, version.pk)
        if key not in self._notices:
            self._notices[key] = notice_for(rule, version)
        return self._notices[key]

    def steps(
        self, rule: TransitionRule, version: CodeEditionProvisionVersion, permit: str
    ) -> list[Step]:
        key = (rule.pk, version.pk, permit)
        if key not in self._steps:
            self._steps[key] = steps_for(rule, version, permit)
        return self._steps[key]

    def kept_texts(
        self, rule: TransitionRule, version: CodeEditionProvisionVersion
    ) -> list[EarlierText]:
        """The texts that the rule keeps in the place of this version."""
        key = (rule.pk, version.pk)
        if key not in self._texts:
            self._texts[key] = _kept_texts(rule, version, self._may_read, self)
        return self._texts[key]

    def on_day(self, version: CodeEditionProvisionVersion, day: date) -> list[EarlierText]:
        """The text of the provision that was in force on ``day``."""
        key = (version.pk, day)
        if key not in self._on_day:
            self._on_day[key] = [
                _earlier_text(hit, day, self._may_read)
                for hit in self._sources.on_day(version, day)
            ]
        return self._on_day[key]

    def has_previous(self, edition_pk: int) -> bool:
        """Whether we have the edition before this one."""
        if edition_pk not in self._has_previous:
            self._has_previous[edition_pk] = (
                EditionTransition.objects.filter(new_edition=edition_pk)
                .exclude(old_edition=edition_pk)
                .exists()
            )
        return self._has_previous[edition_pk]


def check_permit(
    version: CodeEditionProvisionVersion,
    facts: Facts,
    loader: RuleLoader,
    _depth: int = 0,
) -> Check:
    """The text that applies to a permit, in place of ``version``.

    When more than one rule holds, the one with the oldest ``cutoff_date``
    decides: the text that a newer rule keeps already contains the older rule.
    A rule that names a part of the provision decides that part only.

    A rule can keep a text of the previous edition.  The rules of that edition
    apply to that text too, so the same check runs on it.
    """
    check = Check()
    rules = sorted(
        loader.rules(version), key=lambda r: (r.cutoff_date, r.rule_id)
    )
    parts: set[str] = set()
    whole = False
    for rule in rules:
        if facts.permit not in rule.permits:
            continue
        steps = loader.steps(rule, version, facts.permit)
        way = walk(steps, facts)
        notice = loader.notice(rule, version)
        use = RuleUse(notice, steps, way)
        if way.open_step is not None:
            check.open_step = way.open_step
            return check
        if way.end == CHANGE:
            continue
        if notice.qualifiers and set(notice.qualifiers) <= parts:
            continue
        # The texts that stay as this rule gives them, and those that an older
        # rule changes again.
        texts: list[EarlierText] = []
        older_kept: list[Kept] = []
        for text in loader.kept_texts(rule, version):
            same_edition = rule.prior_kind == TransitionRule.PriorKind.SAME_EDITION
            if text.version is None or same_edition or _depth >= _MAX_EDITIONS:
                texts.append(text)
                continue
            older = check_permit(text.version, facts, loader, _depth + 1)
            if older.open_step is not None:
                check.open_step = older.open_step
                return check
            for item in older.kept:
                item.uses.insert(0, use)
                # An older text is more steps away from the page.
                item.texts = [
                    replace(old, change=join(old.change, text.change)) for old in item.texts
                ]
            older_kept += older.kept
            if not older.kept or older.partial:
                texts.append(text)
        if texts:
            check.kept.append(Kept([use], texts))
        check.kept += _same_rules_together(older_kept)
        if not notice.qualifiers:
            whole = True
            break
        parts |= set(notice.qualifiers)
    check.partial = bool(check.kept) and not whole
    return check


# ── The flowchart that the reader clicks through ─────────────────────────


#: The state of a box or an arrow.  A box is known when it has an answer.  An
#: arrow is known when the permit goes that way, and open when it can go that way.
KNOWN = "known"
OPEN = "open"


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
    #: Without an earlier text: what applies.
    end: list[EndLine] = field(default_factory=list)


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
class _End:
    """One way through every rule, with no question left."""

    check: Check
    texts: frozenset[tuple[str, ...]]
    way: tuple[tuple[Step, bool], ...]


#: More ways than this to one text are hard to read as sentences.
_MOST_WAYS = 2

#: For limits on one day: a late application settles the issue too.
_KIND_ORDER = (APPLIED, ISSUED, DRAWINGS, UNDER)

#: The boxes that the ways after "I don't know" can open.  More of them stay folded.
_MOST_BOXES = 16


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

    def ends(self, facts: Facts) -> list[_End]:
        return _ends(self._version, facts, self._loader)

    def box(self, facts: Facts, ends: Sequence[_End], sure: bool = True) -> Box | None:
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
                there = self._with_told(after[given])
                side.end = _end_lines(
                    self.ends(there)[0].check, self._version, there, self._loader)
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

    def _step(self, facts: Facts, ends: Sequence[_End]) -> Step | None:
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


def _most_questions(ends: Iterable[_End]) -> int:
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
    walk = PermitWalk(drawing.box(facts, every), rules=_rules_of(every))
    _add_day_fields(walk.boxes, permit)
    if walk.next_box is None:
        ends = drawing.ends(told)
        walk.outcomes = _outcomes(ends, version, told, loader)
        if not walk.several:
            _say_why(ends[0].check, told)
    return walk


#: Each open fold costs the server one more drawing.
_MOST_FOLDS = 30


def open_folds(
    walk: PermitWalk,
    ways: Sequence[str],
    version: CodeEditionProvisionVersion,
    kind: str,
    loader: RuleLoader,
) -> None:
    """Open the folds of a print, each one named by its ``branch``."""
    wanted = set(ways[:_MOST_FOLDS])
    drawing = _Drawing(version, loader)
    for box in _every_box(walk):
        for side in box.sides:
            if side.more and side.branch in wanted:
                side.opened = drawing.fold(kind, side.branch)


def _every_box(walk: PermitWalk) -> Iterator[Box]:
    """Each box that shows.  The caller can open a fold of the box that it has."""
    waiting = [walk.root] if walk.root else []
    while waiting:
        box = waiting.pop()
        yield box
        waiting += [
            child for side in box.sides for child in (side.box, side.opened) if child
        ]


def without_answers(walk: PermitWalk) -> None:
    """The same boxes, with nothing about the permit of the reader."""
    walk.outcomes = []
    for box in _every_box(walk):
        box.exits, box.day = [], None
        for side in box.sides:
            side.state = ""


def _rules_of(ends: Iterable[_End]) -> list[RuleNotice]:
    found = {
        use.notice.rule.pk: use.notice
        for end in ends for kept in end.check.kept for use in kept.uses
    }
    return sorted(found.values(), key=lambda notice: notice.rule.cutoff_date, reverse=True)


def _say_why(check: Check, told: Facts) -> None:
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


def _in_force(
    version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader
) -> tuple[frozenset[tuple[str, ...]], list[EndLine]]:
    """The text for a permit that no rule keeps on an earlier text, and its words.

    The version of the page can be the wrong one: it can start after the date of
    the newest rule, and after the application.  An application from before that
    date gets the text that the rule made way for.  The facts do not always give
    the day, and then the words name no version.
    """
    page = frozenset({(str(version.pk),)})
    this = page, [EndLine(f"This text, from {version.effective_date}")]
    changed = max(
        (rule.cutoff_date for rule in loader.rules(version) if facts.permit in rule.permits),
        default=version.effective_date,
    )
    if facts.applied_on:
        day = max(facts.applied_on, changed)
    elif facts.knows(f"{APPLIED}:{changed}"):
        day = changed
    else:
        after = facts.knows(f"{APPLIED}:{version.effective_date}") is False
        end = version.ineffective_date
        if after and (end is None or facts.knows(f"{APPLIED}:{end}")):
            return this
        return page, [EndLine("The version in force on the date of the application")]
    if version.in_force_on(day):
        return this
    texts = loader.on_day(version, day)
    if not texts:
        return frozenset({(str(day),)}), [EndLine(f"The version in force on {day}")]
    return (
        frozenset((str(text.version.pk),) for text in texts if text.version),
        [
            EndLine(text.label, text.url, "Available on Pro." if text.locked else "")
            for text in texts
        ],
    )


def _end_lines(
    check: Check, version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader
) -> list[EndLine]:
    """What applies at one end of the flowchart."""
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
    return lines or _in_force(version, facts, loader)[1]


def _add_day_fields(boxes: Sequence[Box], permit: Permit) -> None:
    """The field for the exact day, one time, on the last box about that day."""
    fields = {kind: permit.day_field(kind) for kind in DATED}
    for box in reversed(boxes):
        if box.state == KNOWN:
            box.day = fields.pop(box.kind, None)


def _next_step(
    ends: Sequence[_End], matters: Callable[[Step], bool] = lambda step: True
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


def _ends(
    version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader
) -> list[_End]:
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
) -> list[_End]:
    check = check_permit(version, facts, loader)
    step = check.question
    if step is None:
        return [_End(check, _texts_that_apply(version, check, facts, loader), ())]
    after_yes, after_no = (
        _ends(version, replace(facts, answers={**facts.answers, step.key: answer}), loader)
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


def _plainest(version: CodeEditionProvisionVersion, ends: Sequence[_End]) -> _End:
    """One of the ends that lead to the same texts.

    For the text of the page, one without a rule.  For an earlier text, one with
    the rule that keeps it, so that the reader hears about it.

    The last of them answers "no" to what the reader did not say.  Its rule is the
    newest one, and it needs no fact that nobody gave.
    """
    pick = min if ends[0].texts == {(str(version.pk),)} else max
    return pick(reversed(ends), key=lambda end: len(end.check.kept))


def _ways_to_texts(ends: Iterable[_End]) -> set[tuple[Any, ...]]:
    return {(tuple((step.key, yes) for step, yes in end.way), end.texts) for end in ends}


def _texts_that_apply(
    version: CodeEditionProvisionVersion, check: Check, facts: Facts, loader: RuleLoader
) -> frozenset[tuple[str, ...]]:
    """What the reader has to follow, in a form that two answers can compare.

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
    if not check.kept:
        return _in_force(version, facts, loader)[0]
    if check.partial:
        found.add((str(version.pk),))
    return frozenset(found)


def _outcomes(
    ends: Sequence[_End],
    version: CodeEditionProvisionVersion,
    told: Facts,
    loader: RuleLoader,
) -> list[Outcome]:
    """The texts that can apply, each with its conditions where they are few."""
    groups: dict[frozenset[tuple[str, ...]], list[_End]] = {}
    for end in ends:
        groups.setdefault(end.texts, []).append(end)
    checks = {texts: _plainest(version, group).check for texts, group in groups.items()}

    def _outcome(texts: frozenset[tuple[str, ...]], **how: Any) -> Outcome:
        check, lines = checks[texts], []
        if not check.kept:
            # Each way adds its own answers.  They can name the version together.
            named = [
                _in_force(
                    version,
                    replace(told, answers={
                        **told.answers, **{step.key: answer for step, answer in end.way}}),
                    loader,
                )[1]
                for end in groups[texts]
            ]
            same = all(one == named[0] for one in named)
            lines = named[0] if same else _in_force(version, told, loader)[1]
        return Outcome(check, end=lines, **how)

    if len(groups) == 1:
        return [_outcome(ends[0].texts)]
    # What remains when no rule holds.
    rest = min(groups, key=lambda texts: (len(checks[texts].kept), -len(groups[texts])))
    outcomes = [
        _outcome(texts, ways=[
            ", and ".join(step.condition if answer else step.denial for step, answer in end.way)
            for end in group
        ] if len(group) <= _MOST_WAYS else [])
        for texts, group in groups.items() if texts != rest
    ]
    # "In every other case" is clear only when the others say their case.
    clear = all(outcome.ways for outcome in outcomes)
    return [*outcomes, _outcome(rest, otherwise=clear)]


def _same_rules_together(items: Iterable[Kept]) -> list[Kept]:
    """One entry for the texts that the same rules keep.

    A provision that was merged has a text for each of its predecessors.
    """
    grouped: dict[tuple[int, ...], Kept] = {}
    for item in items:
        key = tuple(use.notice.rule.pk for use in item.uses)
        if key in grouped:
            seen = {text.label for text in grouped[key].texts}
            grouped[key].texts += [text for text in item.texts if text.label not in seen]
        else:
            grouped[key] = item
    return list(grouped.values())


# ── The earlier text ─────────────────────────────────────────────────────

@dataclass
class _Sources:
    """The versions that can hold the earlier text of a batch of provisions."""

    #: ``{provision pk: its versions}``, for each provision and its predecessors.
    chains: dict[int, list[CodeEditionProvisionVersion]]
    #: ``{introduced_by_version pk: intra-edition mappings arriving at that version}``.
    incoming_intra: dict[int, list[ProvisionMapping]]
    #: ``{new_provision pk: cross-edition mappings arriving at that provision}``.
    incoming_cross: dict[int, list[ProvisionMapping]]
    #: Edition PKs that have an intra-edition ``EditionTransition`` row.
    intra_covered: set[int]

    def entry(self, version: CodeEditionProvisionVersion) -> CodeEditionProvisionVersion:
        """The same version, as the batch query gave it."""
        return next(e for e in self.chains[version.provision_id] if e.pk == version.pk)

    def versions(self) -> Iterable[CodeEditionProvisionVersion]:
        return chain.from_iterable(self.chains.values())

    def earlier_hits(
        self, rule: TransitionRule, version: CodeEditionProvisionVersion
    ) -> list[WalkHit]:
        """Walk ``version``'s subject back to ``rule.as_read_on``."""
        if rule.prior_kind not in (
            TransitionRule.PriorKind.SAME_EDITION,
            TransitionRule.PriorKind.PREVIOUS_EDITION,
        ):
            return []
        return self._back_to(version, rule.as_read_on)

    def on_day(self, version: CodeEditionProvisionVersion, day: date) -> list[WalkHit]:
        """The version in force on ``day``: at the same number, or before a move."""
        if day < version.effective_date:
            return self._back_to(version, day)
        return [
            WalkHit(entry) for entry in self.chains[version.provision_id]
            if entry.in_force_on(day) and not entry.revoked
        ]

    def _back_to(self, version: CodeEditionProvisionVersion, day: date) -> list[WalkHit]:
        return walk_back_to_day(
            self.entry(version),
            day,
            chains=self.chains,
            incoming_intra=self.incoming_intra,
            incoming_cross=self.incoming_cross,
            intra_covered=self.intra_covered,
        )

    def earlier(
        self, rule: TransitionRule, version: CodeEditionProvisionVersion
    ) -> list[CodeEditionProvisionVersion]:
        """The text of the provision on ``as_read_on``, in the edition of the rule."""
        return [hit.version for hit in self.earlier_hits(rule, version)]


def _load_sources(
    versions: Sequence[CodeEditionProvisionVersion], every_edition: bool
) -> _Sources:
    """The mapping rows, intra-edition coverage, and versions in a fixed number of queries.

    Follows the predecessor graph hop-by-hop (one ``ProvisionMapping`` query per
    hop, independent of result count) so multi-hop chains across intra-edition
    moves and edition boundaries are loaded before walking.

    The versions come without their text, so that a page of results does not read
    two texts for each provision.
    """
    pks = {version.provision_id for version in versions}
    incoming_intra: dict[int, list[ProvisionMapping]] = {}
    incoming_cross: dict[int, list[ProvisionMapping]] = {}
    wanted, latest = set(pks), pks
    while latest:
        found: set[int] = set()
        for mapping in (
            ProvisionMapping.objects.filter(new_provision__in=latest)
            .select_related("old_provision", "new_provision")
            .order_by("old_provision__division", "old_provision__provision_id")
        ):
            if mapping.old_provision.edition_id == mapping.new_provision.edition_id:
                if mapping.introduced_by_version_id is not None:
                    incoming_intra.setdefault(
                        mapping.introduced_by_version_id, []
                    ).append(mapping)
            else:
                incoming_cross.setdefault(mapping.new_provision_id, []).append(mapping)
            if mapping.mapping_type != ProvisionMapping.MappingType.REPLACED:
                found.add(mapping.old_provision_id)
        latest = found - wanted
        wanted |= found
    chains: dict[int, list[CodeEditionProvisionVersion]] = {}
    intra_covered: set[int] = set()
    for entry in (
        CodeEditionProvisionVersion.objects.filter(provision__in=wanted)
        .select_related("provision__edition__code")
        .only(
            "version", "effective_date", "ineffective_date", "revoked",
            "transition_rule_ids",
            "changed", "changed_unknown",
            "provision__provision_id", "provision__division",
            "provision__edition_id",
            "provision__edition__edition_id", "provision__edition__code__code",
        )
        .annotate(
            has_text=~Q(html=""),
            has_tables=Exists(
                ProvisionVersionTable.objects.filter(version=OuterRef("pk"))
            ),
            has_intra_coverage=Exists(
                EditionTransition.objects.filter(
                    old_edition_id=OuterRef("provision__edition_id"),
                    new_edition_id=OuterRef("provision__edition_id"),
                )
            ),
        )
        .order_by("version")
    ):
        chains.setdefault(entry.provision_id, []).append(entry)
        if getattr(entry, "has_intra_coverage", False):
            intra_covered.add(entry.provision.edition_id)
    return _Sources(chains, incoming_intra, incoming_cross, intra_covered)


def _earlier_text(hit: WalkHit, day: date, may_read: Callable[[str], bool]) -> EarlierText:
    provision = hit.version.provision
    code_name = provision.edition.code_name
    locked = not may_read(code_name)
    return EarlierText(
        label=f"{provision_label(provision.edition, provision)}, as it read on {day}",
        url="" if locked else provision_permalink_url(
            code_name, provision.division, provision.provision_id, hit.version.version
        ),
        version=hit.version,
        locked=locked,
        unreliable=hit.unreliable,
        change=hit.change,
    )


def _kept_texts(
    rule: TransitionRule,
    version: CodeEditionProvisionVersion,
    may_read: Callable[[str], bool],
    loader: RuleLoader,
) -> list[EarlierText]:
    if rule.prior_kind == TransitionRule.PriorKind.OTHER_LAW:
        return [EarlierText(
            label=kept_law(rule),
            missing="We do not have the text of this law.",
        )]
    texts = [
        _earlier_text(hit, rule.as_read_on, may_read)
        for hit in loader.earlier_hits(rule, version)
    ]
    return texts or [EarlierText(
        label=(
            f"{rule.prior_law or 'The earlier text'}, "
            f"as it read on {rule.as_read_on.isoformat()}"
        ),
        missing=_why_missing(rule, loader),
    )]


def _why_missing(rule: TransitionRule, loader: RuleLoader) -> str:
    """No text: the provision was new, or we do not have the earlier edition."""
    if rule.prior_kind == TransitionRule.PriorKind.PREVIOUS_EDITION and not (
        loader.has_previous(rule.edition_id)
    ):
        return "We do not have the text of this edition."
    return "This provision was not in the earlier text."


# ── The line on an article ───────────────────────────────────────────────


@dataclass(frozen=True)
class PermitLine:
    """The line that opens the check: "An earlier text may apply to your permit"."""

    #: ``OBC_2006/B/3.2.5.7./v0``.
    version_ref: str
    #: Whether a rule tests a permit.  If not, the panel asks for no date.
    asks_permit: bool
    #: The earlier texts that the rules can keep, newest first.
    texts: list[EarlierText] = field(default_factory=list)
    rules: list[RuleNotice] = field(default_factory=list)

    @property
    def difference(self) -> str:
        return _shared_difference(self.texts)


def _shared_difference(texts: Sequence[EarlierText]) -> str:
    """One sentence for all the texts.  Empty: the words of one are different."""
    found = {text.difference for text in texts}
    if len(found) == 1:
        return found.pop()
    return "The words are the same." if found and all(found) else ""


def annotate_permit_lines(
    versions: Iterable[CodeEditionProvisionVersion], may_read: Callable[[str], bool]
) -> None:
    """Set ``permit_line`` on each version: ``None`` without a relevant rule.

    A rule is relevant when it keeps another version, also one with the same
    words: the line then says that they are the same.  A heading has no text of
    its own, so it has no line.
    """
    batch = []
    for version in versions:
        version.permit_line = None  # type: ignore[attr-defined]
        if version.transition_rule_ids:
            batch.append(version)
    if not batch:
        return
    loader = RuleLoader(batch, may_read, every_edition=False)
    for version in batch:
        relevant = sorted(
            (rule for rule in loader.rules(version) if _keeps_another(rule, version, loader)),
            key=lambda rule: rule.cutoff_date, reverse=True,
        )
        if relevant:
            texts = {
                text.label: text for rule in relevant
                for text in loader.kept_texts(rule, version)
            }
            version.permit_line = PermitLine(  # type: ignore[attr-defined]
                # The entry of the batch has its edition; the caller's row may not.
                version_ref=version_ref(loader.entry(version)).path,
                asks_permit=any(rule.permits for rule in relevant),
                texts=list(texts.values()),
                rules=[loader.notice(rule, version) for rule in relevant],
            )


#: A page of results must not keep one of the two workers busy for longer.
_LINES_SECONDS = 3.0


@dataclass(frozen=True)
class LineAnswer:
    """The answer on the line of one provision."""

    check: Check
    #: The answer is not for an application before this day, which nobody asked about.
    older: date | None = None

    @property
    def no_rule_applies(self) -> bool:
        return not self.check.kept and self.older is None

    @property
    def texts(self) -> list[EarlierText]:
        return [text for kept in self.check.kept for text in kept.texts]

    @property
    def difference(self) -> str:
        return _shared_difference(self.texts)

    @property
    def rules(self) -> list[RuleNotice]:
        """Each rule that leads to the texts, one time."""
        return list({
            notice.rule.pk: notice
            for kept in self.check.kept for notice in (use.notice for use in kept.uses)
        }.values())


def answer_lines(
    versions: Sequence[CodeEditionProvisionVersion],
    permit: Permit,
    may_read: Callable[[str], bool],
) -> dict[int, LineAnswer]:
    """``{version pk: answer}``, for the lines of a page.

    A line cannot ask.  When only the time of the application is open, the answer
    is for an application after the newest limit that matters, and it names that
    day.  A version that needs another fact is left out: its line stays as it
    is.  So is each version that is left when the time is over.
    """
    stop = monotonic() + _LINES_SECONDS
    loader = RuleLoader(versions, may_read)
    answers = {}
    for version in versions:
        if monotonic() > stop:
            break
        kinds = permits_of(version, loader)
        if not permit.kind and len(kinds) != 1:
            continue
        told = replace(permit, kind=permit.kind or kinds[0]).facts()
        limit, facts = None, told
        if not _one_text(version, told, loader):
            for day in _open_limits(version, told, loader):
                later = replace(told, answers={**told.answers, f"{APPLIED}:{day}": False})
                if not _one_text(version, later, loader):
                    break
                limit, facts = day, later
            if limit is None:
                continue
        check = _ends(version, facts, loader)[0].check
        _say_why(check, told)
        answers[version.pk] = LineAnswer(check, limit)
    return answers


def _one_text(version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader) -> bool:
    """Whether every way to answer the open questions leads to the same texts."""

    def _texts(facts: Facts) -> Iterator[frozenset[tuple[str, ...]]]:
        check = check_permit(version, facts, loader)
        step = check.question
        if step is None:
            yield _texts_that_apply(version, check, facts, loader)
            return
        for answer in (True, False):
            yield from _texts(replace(facts, answers={**facts.answers, step.key: answer}))

    # The first difference ends it: a full tree can have hundreds of ways.
    found = _texts(facts)
    first = next(found)
    return all(texts == first for texts in found)


def _open_limits(
    version: CodeEditionProvisionVersion, facts: Facts, loader: RuleLoader
) -> list[date]:
    """The days that the application can still be before, newest first."""
    if not facts.has_day:
        return []
    return sorted(
        (day for day in _limits(version, loader) if facts.knows(f"{APPLIED}:{day}") is None),
        reverse=True,
    )


def _limits(
    version: CodeEditionProvisionVersion, loader: RuleLoader, depth: int = 0
) -> set[date]:
    """Each day that can decide, for this text and for the ones before it."""
    days: set[date] = set()
    for rule in loader.rules(version):
        days |= {day for day in (rule.permit_issued_before, rule.application_before) if day}
        for text in loader.kept_texts(rule, version):
            if text.version is not None and depth < _MAX_EDITIONS:
                days |= _limits(text.version, loader, depth + 1)
    return days


def _keeps_another(
    rule: TransitionRule, version: CodeEditionProvisionVersion, loader: RuleLoader
) -> bool:
    """Whether the rule keeps a text that is not this version.

    No earlier version: the rule keeps another law, or the provision is new.
    """
    earlier = loader.earlier(rule, version)
    own = loader.entry(version)
    return (not earlier or any(entry.pk != own.pk for entry in earlier)) and any(
        entry.has_text or entry.has_tables
        for entry in cast("list[Any]", [own, *earlier])
    )


def permits_of(version: CodeEditionProvisionVersion, loader: RuleLoader) -> list[str]:
    """The kinds of permit that the rules of this version test, in a fixed order."""
    return in_order(permit for rule in loader.rules(version) for permit in rule.permits)
