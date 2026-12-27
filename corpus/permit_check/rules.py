"""Rule steps, batch rule/source loading, and permit rule evaluation."""

from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import chain
from typing import Any

from django.db.models import Exists, OuterRef, Q

from core.models import (
    CodeEditionProvisionVersion,
    EditionTransition,
    ProvisionMapping,
    ProvisionVersionTable,
    TransitionRule,
)
from corpus.lineage.subject_walk import WalkHit, walk_back_to_day
from corpus.lineage.text_change import join
from corpus.permalinks import provision_permalink_url
from corpus.permit_check.types import (
    CHANGE,
    KEEP,
    KEEP_REST,
    MAX_EDITIONS,
    Check,
    EarlierText,
    Kept,
    PermitEnd,
    RuleUse,
    Step,
    Walk,
)
from corpus.permits import (
    APPLIED,
    BUILDING,
    DRAWINGS,
    ISSUED,
    START,
    START_BY,
    UNDER,
    Facts,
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
        #: The answers of :func:`resolve_ends`, by version and by what the facts say.
        self.ends: dict[tuple[int, Hashable], list[PermitEnd]] = {}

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
            if text.version is None or same_edition or _depth >= MAX_EDITIONS:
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
        return walk_back_to_day(
            self.entry(version),
            rule.as_read_on,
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


def permits_of(version: CodeEditionProvisionVersion, loader: RuleLoader) -> list[str]:
    """The kinds of permit that the rules of this version test, in a fixed order."""
    return in_order(permit for rule in loader.rules(version) for permit in rule.permits)
