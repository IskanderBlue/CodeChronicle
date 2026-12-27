"""Per-article permit lines and batch line answers for search/article views."""

from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from time import monotonic
from typing import Any, cast

from core.models import CodeEditionProvisionVersion, TransitionRule
from corpus.lineage.compare import version_ref
from corpus.permit_check.flowchart import resolve_ends, say_why, texts_that_apply
from corpus.permit_check.rules import RuleLoader, check_permit, permits_of
from corpus.permit_check.types import MAX_EDITIONS, Check, EarlierText
from corpus.permits import APPLIED, Facts, Permit
from corpus.transition_rules import RuleNotice

#: A page of results must not keep one of the two workers busy for longer.
_LINES_SECONDS = 3.0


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
        if not is_single_outcome(version, told, loader, stop=stop):
            for day in _open_limits(version, told, loader):
                if monotonic() > stop:
                    break
                later = replace(told, answers={**told.answers, f"{APPLIED}:{day}": False})
                if not is_single_outcome(version, later, loader, stop=stop):
                    break
                limit, facts = day, later
            if limit is None:
                continue
        check = resolve_ends(version, facts, loader)[0].check
        say_why(check, told)
        answers[version.pk] = LineAnswer(check, limit)
    return answers


def is_single_outcome(
    version: CodeEditionProvisionVersion,
    facts: Facts,
    loader: RuleLoader,
    *,
    stop: float | None = None,
) -> bool:
    """Whether every way to answer the open questions leads to the same texts."""
    visited: set[Hashable] = set()
    first: frozenset[tuple[str, ...]] | None = None

    def _same(current: Facts) -> bool:
        nonlocal first
        if stop is not None and monotonic() > stop:
            return False
        key = current.gist
        if key in visited:
            return True
        visited.add(key)
        check = check_permit(version, current, loader)
        step = check.question
        if step is None:
            texts = texts_that_apply(version, check)
            if first is None:
                first = texts
                return True
            return texts == first
        for answer in (True, False):
            if not _same(replace(current, answers={**current.answers, step.key: answer})):
                return False
        return True

    # The first difference or deadline expiration ends it.
    return _same(facts)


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
            if text.version is not None and depth < MAX_EDITIONS:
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
