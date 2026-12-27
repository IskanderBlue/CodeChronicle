"""The transition rules that a reader must know about, for a set of versions.

The window of a version says which text applies by default.  A transition rule
is the exception: it lets an earlier text apply to work with an earlier permit.
A sentence here says "may", because this module does not know the permit.
``corpus.permit_check`` asks for the permit and gives the answer.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from django.urls import reverse

from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    TransitionRule,
)
from core.regulation_citation import regulation_citation
from corpus.permalinks import provision_permalink_url


@dataclass(frozen=True)
class RuleNotice:
    """One rule, in the words that the page and the API show."""

    rule: TransitionRule
    summary: str
    #: The other conditions of the rule, one sentence each.
    conditions: list[str]
    source_label: str
    source_url: str
    #: Which part of the provision the rule names ("Sentence 8.6.2.2.(5)").
    qualifiers: list[str] = field(default_factory=list)


def _newest_first(notice: RuleNotice) -> tuple[int, str]:
    return -notice.rule.cutoff_date.toordinal(), notice.rule.rule_id


def edition_label(edition: CodeEdition) -> str:
    return f"{edition.code.code} {edition.edition_id}"


def provision_label(edition: CodeEdition, provision: CodeEditionProvision) -> str:
    """"OBC 2012, Division B, 3.1.1.1."  The caller gives the edition, already loaded."""
    division = f"Division {provision.division}, " if provision.division else ""
    return f"{edition_label(edition)}, {division}{provision.provision_id}"


def earlier_law(rule: TransitionRule) -> str:
    """The name of the law that the rule keeps, as the rule gives it."""
    return rule.prior_law or "the earlier text"


def kept_law(rule: TransitionRule) -> str:
    """The law that the rule keeps, with the day of its text."""
    return f"{earlier_law(rule)}, as it read on {rule.as_read_on.isoformat()}"


def _permit_condition(rule: TransitionRule) -> str:
    """The first way to meet the rule: "a building permit issued before 2012-07-01"."""
    permit = f"a {' or '.join(rule.permits)} permit"
    issued, applied = rule.permit_issued_before, rule.application_before
    if issued is None:
        if applied is None:
            raise ValueError(
                f"TransitionRule {rule.rule_id!r} names permits without "
                "permit_issued_before or application_before."
            )
        return f"{permit} applied for before {applied.isoformat()}"
    if applied == issued and not rule.application_drawings_complete_before:
        return f"{permit} applied for or issued before {issued.isoformat()}"
    return f"{permit} issued before {issued.isoformat()}"


def _summary(rule: TransitionRule) -> str:
    keeps = kept_law(rule)
    if not rule.permits:
        return f"Work that meets the conditions of this rule may still be governed by {keeps}."
    return f"Construction with {_permit_condition(rule)} may still be governed by {keeps}."


def _conditions(rule: TransitionRule) -> list[str]:
    sentences = []
    drawings = rule.application_drawings_complete_before
    if rule.application_before and drawings:
        under = (
            f" under {earlier_law(rule)}" if rule.application_under_earlier_text else ""
        )
        sentences.append(
            f"The rule can also apply if the permit was applied for{under} before "
            f"{rule.application_before.isoformat()} and the drawings were substantially "
            f"complete before {drawings.isoformat()}."
        )
    if rule.construction_start_months:
        sentences.append(
            f"Construction must start within {rule.construction_start_months} months "
            "after the permit is issued."
        )
    if rule.construction_start_by:
        sentences.append(
            f"Construction must start on or before {rule.construction_start_by.isoformat()}."
        )
    return sentences


def _source(rule: TransitionRule) -> tuple[str, str]:
    """The label and the URL of the text that contains the rule."""
    if rule.article is not None:
        provision = rule.article.provision
        return (
            provision_label(rule.edition, provision),
            provision_permalink_url(
                rule.edition.code_name, provision.division, provision.provision_id,
                rule.article.version,
            ),
        )
    clause = rule.reg_clause
    if clause is None:
        raise ValueError(
            f"TransitionRule {rule.rule_id!r} has neither article nor reg_clause."
        )
    return (
        f"{regulation_citation(clause.regulation.reg_id)}, cl. {clause.reg_clause_id}",
        f"{reverse('web:regulation_detail', args=[clause.regulation.pk])}"
        f"#reg-clause-{clause.pk}",
    )


def _qualifiers(rule: TransitionRule, provision_id: str, division: str) -> list[str]:
    """The parts of this provision that the rule names.  Empty: all of it.

    A ``prefix`` target ("Section 3.1.") and "Article 3.3.4.7." on 3.3.4.7.
    itself name the whole provision, so they limit nothing here.
    """
    return [
        target["qualifier"]
        for target in rule.targets
        if target["match"] == "exact"
        and (target["division"], target["provision_id"]) == (division, provision_id)
        and target["qualifier"] not in ("", f"Article {provision_id}")
    ]


def load_rules(
    versions: Iterable[CodeEditionProvisionVersion],
) -> dict[int, list[TransitionRule]]:
    """``{version pk: its rules}``, in one query for the batch."""
    linked = [version for version in versions if version.transition_rule_ids]
    if not linked:
        return {}
    rules = {
        (rule.edition_id, rule.rule_id): rule
        for rule in TransitionRule.objects.filter(
            edition__in={version.provision.edition_id for version in linked},
            rule_id__in={rule_id for v in linked for rule_id in v.transition_rule_ids},
        ).select_related(
            "edition__code", "article__provision", "reg_clause__regulation"
        )
    }
    return {
        version.pk: [
            rules[(version.provision.edition_id, rule_id)]
            for rule_id in version.transition_rule_ids
        ]
        for version in linked
    }


def notice_for(rule: TransitionRule, version: CodeEditionProvisionVersion) -> RuleNotice:
    label, url = _source(rule)
    return RuleNotice(
        rule=rule,
        summary=_summary(rule),
        conditions=_conditions(rule),
        source_label=label,
        source_url=url,
        qualifiers=_qualifiers(
            rule, version.provision.provision_id, version.provision.division
        ),
    )


def notices_for(
    versions: Sequence[CodeEditionProvisionVersion],
    rules: Mapping[int, Sequence[TransitionRule]] | None = None,
) -> dict[int, list[RuleNotice]]:
    """``{version pk: notices}`` for a batch, newest rule first.

    ``rules`` is the answer of :func:`load_rules`, when the caller has it.
    """
    if rules is None:
        rules = load_rules(versions)
    return {
        version.pk: sorted(
            (notice_for(rule, version) for rule in rules[version.pk]), key=_newest_first
        )
        for version in versions
        if version.pk in rules
    }


def merge_notices(per_version: Iterable[Sequence[RuleNotice]]) -> list[RuleNotice]:
    """Each rule one time, newest first, from the notices of every version shown."""
    grouped: dict[int, list[RuleNotice]] = {}
    for notices in per_version:
        for notice in notices:
            grouped.setdefault(notice.rule.pk, []).append(notice)
    merged = [
        replace(
            group[0],
            qualifiers=list(dict.fromkeys(q for n in group for q in n.qualifiers)),
        )
        for group in grouped.values()
    ]
    return sorted(merged, key=_newest_first)
