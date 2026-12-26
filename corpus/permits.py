"""What a reader told us about one permit.  No database, and no rule.

The key of a fact names the fact, not a rule: ``applied:2014-01-01`` is "the
permit was applied for before 2014-01-01".  One answer thus holds for each rule
that asks for the same fact, in each edition and on each provision.

A permit travels as its kind and one string, ``yes.issued:2012-07-01,
on.issued:2012-06-20,unknown.start:6``.  The browser, the saved row and each
link hold the same string.
"""

import re
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from django.utils.text import capfirst

APPLIED = "applied"
ISSUED = "issued"
DRAWINGS = "drawings"
UNDER = "under"
START = "start"
START_BY = "start_by"

BUILDING = "building"
#: Every kind that a rule can test, in the order that the pages use.
KINDS = (BUILDING, "demolition", "plumbing")

YES, NO, UNKNOWN, ON = "yes", "no", "unknown", "on"
#: "I don't know the day" removes an exact day.  A permit never holds it.
NO_DAY = "off"

#: The kinds of fact that have a day the reader can know.
DATED = (ISSUED, APPLIED)

#: The longest string that we read.  A permit with an answer for each rule of
#: the corpus is shorter than this.
MAX_LENGTH = 2000

_KEY = re.compile(r"(applied|issued|drawings|under|start|start_by):[0-9-]{1,10}")
_DAY = timedelta(days=1)


def is_step_key(value: str) -> bool:
    """Whether a value from a URL has the form of a fact."""
    if not _KEY.fullmatch(value):
        return False
    kind, _, rest = value.partition(":")
    if kind == START:
        return rest.isdigit()
    return _day(rest) is not None


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def fact_words(key: str) -> tuple[str, str]:
    """A fact, and its opposite, as statements."""
    kind, _, value = key.partition(":")
    if kind == ISSUED:
        return (f"the permit was issued before {value}",
                f"the permit was not issued before {value}")
    if kind == APPLIED:
        return f"the application was before {value}", f"the application was not before {value}"
    if kind == DRAWINGS:
        return (f"the drawings were substantially complete before {value}",
                f"the drawings were not substantially complete before {value}")
    if kind == UNDER:
        law = f"the text from before {value}"
        return (f"the application was made under {law}",
                f"the application was not made under {law}")
    if kind == START:
        when = f"within {value} months after the permit was issued"
        return f"construction started {when}", f"construction did not start {when}"
    return (f"construction started on or before {value}",
            f"construction did not start on or before {value}")


def _short_words(key: str, answer: bool = True) -> str:
    """A fact in a few words, for the permit bar."""
    kind, _, value = key.partition(":")
    if kind in (ISSUED, APPLIED, DRAWINGS):
        word = {ISSUED: "Issued", APPLIED: "Applied for", DRAWINGS: "Drawings"}[kind]
        return f"{word} {'before' if answer else 'from'} {value}"
    if kind == UNDER:
        return f"{'Under' if answer else 'Not under'} the text before {value}"
    when = f"within {value} months" if kind == START else f"by {value}"
    return f"{'Started' if answer else 'Not started'} {when}"


@dataclass(frozen=True)
class Facts:
    """The facts that a check uses."""

    permit: str = BUILDING
    #: ``{key: yes or no}``.
    answers: Mapping[str, bool] = field(default_factory=dict)
    applied_on: date | None = None
    issued_on: date | None = None

    def knows(self, key: str) -> bool | None:
        """The answer to a question, or ``None`` when the facts do not give it."""
        kind, _, value = key.partition(":")
        if kind in DATED:
            exact = self._from_days(kind, date.fromisoformat(value))
            if exact is not None:
                return exact
        if key in self.answers:
            return self.answers[key]
        if kind == UNDER:
            # Before the change there was no newer text to apply under.
            return True if self.knows(f"{APPLIED}:{value}") else None
        if kind not in (APPLIED, ISSUED, DRAWINGS):
            return None
        for other, answer in self.answers.items():
            other_kind, _, other_value = other.partition(":")
            # The application comes before the issue, so an early issue proves
            # an early application, and a late application a late issue.
            if answer and other_value <= value and (
                other_kind == kind or (kind == APPLIED and other_kind == ISSUED)
            ):
                return True
            if not answer and other_value >= value and (
                other_kind == kind or (kind == ISSUED and other_kind == APPLIED)
            ):
                return False
        return None

    def _from_days(self, kind: str, limit: date) -> bool | None:
        own, other = (
            (self.issued_on, self.applied_on) if kind == ISSUED
            else (self.applied_on, self.issued_on)
        )
        if own:
            return own < limit
        if other and kind == ISSUED and other >= limit:
            return False
        if other and kind == APPLIED and other < limit:
            return True
        return None

    @property
    def gist(self) -> Hashable:
        """The same value for facts that say the same.

        "Not before 1998, and not before 2010" says no more than the last part.
        """
        nearest: dict[tuple[str, bool], str] = {}
        others = []
        for key, answer in self.answers.items():
            kind, _, value = key.partition(":")
            if kind in (APPLIED, ISSUED, DRAWINGS):
                pick = min if answer else max
                nearest[kind, answer] = pick(value, nearest.get((kind, answer), value))
            else:
                others.append((key, answer))
        return (
            self.permit, self.applied_on, self.issued_on,
            frozenset(nearest.items()), frozenset(others),
        )

    @property
    def has_day(self) -> bool:
        """Whether a fact says something about the day of the issue or the application."""
        return bool(self.applied_on or self.issued_on) or any(
            key.partition(":")[0] in DATED for key in self.answers
        )


@dataclass(frozen=True)
class DayField:
    """The field for an exact day.  It allows the days that agree with the answers."""

    kind: str
    first: date | None
    last: date | None
    #: The day that the field opens at.
    value: date | None

    @property
    def label(self) -> str:
        return "Date of issue" if self.kind == ISSUED else "Date of application"


@dataclass(frozen=True)
class Ask:
    """One answer of the reader, which the bar can change."""

    key: str
    #: The fact as a statement.  "Yes" agrees with it.
    text: str
    #: ``yes``, ``no`` or ``unknown``.
    answer: str


@dataclass(frozen=True)
class FactRow:
    """One fact, as the permit bar shows it, and what the reader can change."""

    text: str
    #: The same fact in a few words.
    short: str
    #: The answers that the fact comes from.  An exact day has none.
    asks: tuple[Ask, ...] = ()
    day: DayField | None = None
    #: The change that removes the exact day.
    forget_day: str = ""
    unknown: bool = False


@dataclass(frozen=True)
class Permit:
    #: Empty until the reader said it, or a rule has only one kind.
    kind: str = ""
    #: ``None`` is "I don't know".
    answers: Mapping[str, bool | None] = field(default_factory=dict)
    applied_on: date | None = None
    issued_on: date | None = None

    @classmethod
    def read(cls, kind: str, value: str) -> "Permit":
        """A permit from its string.  A part with another form is left out."""
        permit = cls(kind if kind in KINDS else "")
        for part in value[:MAX_LENGTH].split(","):
            permit = permit.told(part)
        return permit

    def told(self, part: str) -> "Permit":
        """The permit with one more fact.  A fact that cannot also be true goes."""
        answer, _, key = part.partition(".")
        if not is_step_key(key):
            return self
        kind, _, value = key.partition(":")
        if answer == ON and kind in DATED:
            return self._dated(kind, date.fromisoformat(value))
        if answer == NO_DAY and kind == APPLIED:
            return replace(self, applied_on=None)
        if answer == NO_DAY and kind == ISSUED:
            return replace(self, issued_on=None)
        if answer in (YES, NO, UNKNOWN):
            return self._answered(key, None if answer == UNKNOWN else answer == YES)
        return self

    def _answered(self, key: str, answer: bool | None) -> "Permit":
        def _agrees(other: Facts) -> bool:
            """An earlier fact stays when it does not settle ``key`` another way."""
            return other.knows(key) in ((None,) if answer is None else (None, answer))

        def _stays(other: str, value: bool | None) -> bool:
            if other == key:
                return False
            if value is None:
                return answer is None or Facts(answers={key: answer}).knows(other) is None
            return _agrees(Facts(answers={other: value}))

        return replace(
            self,
            answers={k: v for k, v in self.answers.items() if _stays(k, v)} | {key: answer},
            applied_on=self.applied_on if _agrees(Facts(applied_on=self.applied_on)) else None,
            issued_on=self.issued_on if _agrees(Facts(issued_on=self.issued_on)) else None,
        )

    def _dated(self, kind: str, day: date) -> "Permit":
        applied_on = day if kind == APPLIED else self.applied_on
        issued_on = day if kind == ISSUED else self.issued_on
        if applied_on and issued_on and issued_on < applied_on:
            # The application comes first, so the older of the two facts is wrong.
            applied_on, issued_on = (day, None) if kind == APPLIED else (None, day)
        settled = Facts(applied_on=applied_on, issued_on=issued_on)
        return replace(
            self, applied_on=applied_on, issued_on=issued_on,
            answers={k: v for k, v in self.answers.items() if settled.knows(k) is None},
        )

    def write(self) -> str:
        parts = [
            f"{_word(answer)}.{key}"
            for key, answer in self.answers.items()
        ]
        parts += [
            f"{ON}.{kind}:{day}"
            for kind, day in ((APPLIED, self.applied_on), (ISSUED, self.issued_on)) if day
        ]
        return ",".join(parts)

    @property
    def is_empty(self) -> bool:
        return not (self.answers or self.applied_on or self.issued_on)

    def facts(self) -> Facts:
        return Facts(
            self.kind or BUILDING, {k: v for k, v in self.answers.items() if v is not None},
            self.applied_on, self.issued_on,
        )

    # ── For the bar and the fields ───────────────────────────────────────

    def _limits(self, kind: str) -> tuple[str, str]:
        """``(on or after, before)`` from the answers about one kind of fact."""
        prefix = f"{kind}:"
        found: dict[bool, list[str]] = {True: [], False: []}
        for key, answer in self.answers.items():
            if key.startswith(prefix) and answer is not None:
                found[answer].append(key.removeprefix(prefix))
        return max(found[False], default=""), min(found[True], default="")

    def day_field(self, kind: str) -> DayField | None:
        """The field for the exact day, when a fact limits that day."""
        since, before = self._limits(kind)
        exact = self.issued_on if kind == ISSUED else self.applied_on
        firsts = [_day(since)]
        lasts = [_before(before)]
        if kind == ISSUED:
            firsts += [_day(self._limits(APPLIED)[0]), self.applied_on]
        else:
            lasts += [_before(self._limits(ISSUED)[1]), self.issued_on]
        first = max((day for day in firsts if day), default=None)
        last = min((day for day in lasts if day), default=None)
        value = exact or last or first
        return DayField(kind, first, last, value) if value else None

    def _ask(self, key: str) -> Ask:
        return Ask(key, capfirst(fact_words(key)[0]), _word(self.answers[key]))

    def _asks(self, kind: str) -> tuple[Ask, ...]:
        """The answers about one kind of fact, without "I don't know"."""
        return tuple(
            self._ask(key) for key, answer in self.answers.items()
            if answer is not None and key.partition(":")[0] == kind
        )

    def _unknown_row(self, key: str) -> FactRow:
        kind, _, value = key.partition(":")
        day = None
        if kind in DATED:
            day = self.day_field(kind) or DayField(kind, None, None, _before(value))
        ask = self._ask(key)
        return FactRow(ask.text, f"{_short_words(key)}?", (ask,), day, unknown=True)

    @property
    def rows(self) -> list[FactRow]:
        """Each fact in words, and then the facts that the reader does not know."""
        rows = []
        for kind, exact in ((ISSUED, self.issued_on), (APPLIED, self.applied_on)):
            word = "Issued" if kind == ISSUED else "Applied for"
            limits = self._limits(kind)
            when = f"on {exact}" if exact else _range_words(*limits)
            if when:
                rows.append(FactRow(
                    f"{word} {when}",
                    f"{word} {when if exact else _short_range(*limits)}",
                    self._asks(kind), self.day_field(kind),
                    forget_day=f"{NO_DAY}.{kind}:{exact}" if exact else "",
                ))
        since, before = self._limits(DRAWINGS)
        if since or before:
            rows.append(FactRow(
                f"Drawings complete {_range_words(since, before)}",
                f"Drawings {_short_range(since, before)}", self._asks(DRAWINGS),
            ))
        rows += [
            FactRow(
                capfirst(fact_words(key)[0 if answer else 1]),
                _short_words(key, answer), (self._ask(key),),
            )
            for key, answer in self.answers.items()
            if answer is not None and key.partition(":")[0] in (UNDER, START, START_BY)
        ]
        known = self.facts()
        return rows + [
            self._unknown_row(key)
            for key, answer in self.answers.items()
            if answer is None and known.knows(key) is None
        ]

    @property
    def default_name(self) -> str:
        """``permit-issued-2012-06-20-const-within-6m``."""
        parts = ["permit" if self.kind in ("", BUILDING) else f"{self.kind}-permit"]
        for word, exact in (
            (ISSUED, self.issued_on), (APPLIED, self.applied_on), (DRAWINGS, None)
        ):
            since, before = self._limits(word)
            if exact or since or before:
                parts.append(word)
            if exact:
                parts.append(str(exact))
            else:
                parts += [f"from-{since}"] if since else []
                parts += [f"before-{before}"] if before else []
        for key, answer in self.answers.items():
            kind, _, value = key.partition(":")
            if answer is not None and kind in (START, START_BY):
                when = f"within-{value}m" if kind == START else f"by-{value}"
                parts.append(f"const-{'' if answer else 'not-'}{when}")
        return "-".join(parts)[:120]


def _word(answer: bool | None) -> str:
    return UNKNOWN if answer is None else YES if answer else NO


def _before(limit: str) -> date | None:
    day = _day(limit)
    return day - _DAY if day else None


def _range_words(since: str, before: str) -> str:
    return ", ".join(
        [f"on or after {since}"] * bool(since) + [f"before {before}"] * bool(before)
    )


def _short_range(since: str, before: str) -> str:
    if since and before:
        return f"{since} to {_before(before)}"
    return f"from {since}" if since else f"before {before}"


def in_order(kinds: Iterable[str]) -> list[str]:
    """Kinds of permit in the order that the pages use."""
    found = set(kinds)
    return [kind for kind in KINDS if kind in found]
