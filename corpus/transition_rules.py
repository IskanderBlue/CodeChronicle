"""The transition rules that a reader must know about, for a set of versions.

The window of a version says which text applies by default.  A transition rule
is the exception: it lets an earlier text apply to work with an earlier permit.
The product does not know the permit, so every sentence here says "may", and a
rule never changes a search result.

:func:`notices_for` gives the rules of each version, in one query for the
whole batch.  :func:`place_rules` then puts each rule where it is relevant: one
time for the page when it applies to every provision shown, and on its own
provisions when it does not.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from django.urls import reverse

from core.models import CodeEdition, CodeEditionProvisionVersion, TransitionRule
from core.regulation_citation import regulation_citation
from corpus.lineage.provision_lineage import LineageDirection
from corpus.permalinks import provision_permalink_url


@dataclass(frozen=True)
class EarlierText:
    """A link to the text that the rule may keep in effect."""

    label: str
    url: str
    #: The edition is outside the plan of the reader; ``url`` is then empty.
    locked: bool = False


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
    earlier: list[EarlierText] = field(default_factory=list)


def _newest_first(notice: RuleNotice) -> tuple[int, str]:
    return -notice.rule.cutoff_date.toordinal(), notice.rule.rule_id


def _edition_label(edition: CodeEdition) -> str:
    return f"{edition.code.code} {edition.edition_id}"


def _summary(rule: TransitionRule) -> str:
    cutoff, as_read_on = rule.cutoff_date.isoformat(), rule.as_read_on.isoformat()
    if rule.prior_kind == TransitionRule.PriorKind.OTHER_LAW:
        # The sewage rules turn on an approval, an order or an appeal, and the
        # plumbing rule on a permit.  The payload does not say which.
        return (
            f"Work with a permit, an approval, an order or an appeal from before {cutoff} "
            f"may still be governed by another law, as it read on {as_read_on}: "
            f"{rule.prior_law}."
        )
    if rule.prior_kind == TransitionRule.PriorKind.PREVIOUS_EDITION:
        prior = rule.prior_law
    elif rule.scope == TransitionRule.Scope.WHOLE_CODE:
        prior = _edition_label(rule.edition)
    else:
        prior = "the earlier text"
    # With a deadline, the rule names an issued permit and the drawings route.
    # Without one, some rules name the application and some the issued permit;
    # the payload does not say which, so the quotation settles it.
    permit = "permit" if rule.application_deadline else "permit or a permit application"
    return (
        f"Construction with a {permit} from before {cutoff} may still be governed by "
        f"{prior}, as it read on {as_read_on}."
    )


def _conditions(rule: TransitionRule) -> list[str]:
    sentences = []
    if rule.application_deadline:
        sentences.append(
            "The rule can also apply if the drawings were substantially completed before "
            f"{rule.cutoff_date.isoformat()} and the permit application was made before "
            f"{rule.application_deadline.isoformat()}."
        )
    if rule.construction_start_months:
        sentences.append(
            f"Construction must start within {rule.construction_start_months} months "
            "after the permit is issued."
        )
    if rule.period_end:
        sentences.append(f"The period in the rule ends on {rule.period_end.isoformat()}.")
    return sentences


def _source(rule: TransitionRule) -> tuple[str, str]:
    """The label and the URL of the text that contains the rule."""
    if rule.article is not None:
        provision = rule.article.provision
        division = f"Division {provision.division}, " if provision.division else ""
        return (
            f"{_edition_label(rule.edition)}, {division}{provision.provision_id}",
            provision_permalink_url(
                rule.edition.code_name, provision.division, provision.provision_id,
                rule.article.version,
            ),
        )
    clause = rule.reg_clause
    assert clause is not None  # the constraint transition_rule_one_source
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


def _earlier_texts(
    rule: TransitionRule,
    version: CodeEditionProvisionVersion,
    chain: Iterable[CodeEditionProvisionVersion],
    predecessors: LineageDirection | None,
) -> list[EarlierText]:
    """The text of this provision that the rule may keep in effect.

    In the same edition, that is the version in force on ``as_read_on``.  A
    provision that is new has none, and then there is no link.
    """
    if rule.prior_kind == TransitionRule.PriorKind.SAME_EDITION:
        provision = version.provision
        return [
            EarlierText(
                label=f"{provision.provision_id} v{entry.version}",
                url=provision_permalink_url(
                    rule.edition.code_name, provision.division, provision.provision_id,
                    entry.version,
                ),
            )
            for entry in chain
            if entry.effective_date <= rule.as_read_on
            and (entry.ineffective_date is None or rule.as_read_on < entry.ineffective_date)
        ]
    if rule.prior_kind == TransitionRule.PriorKind.PREVIOUS_EDITION and predecessors:
        return [
            EarlierText(
                label=(
                    f"{_edition_label(link.edition)} "
                    f"{link.provision.provision_id}"
                ),
                url="" if link.locked else link.url,
                locked=link.locked,
            )
            for link in predecessors.links
            if not link.same_edition
        ]
    return []


def _applies(
    rule: TransitionRule, version: CodeEditionProvisionVersion, on_date: date | None
) -> bool:
    """Whether to show the rule on this date.  With no date, always."""
    if on_date is None:
        return True
    if on_date < version.effective_date:
        return False
    # The last day is in the period: "commenced by October 5, 1998".
    return rule.period_end is None or on_date <= rule.period_end


def notices_for(
    versions: Iterable[CodeEditionProvisionVersion],
    *,
    on_date: date | None = None,
    chains: Mapping[int, Sequence[CodeEditionProvisionVersion]] | None = None,
    predecessors: Mapping[int, LineageDirection | None] | None = None,
) -> dict[int, list[RuleNotice]]:
    """``{version pk: notices}`` for a batch, newest rule first.

    ``chains`` and ``predecessors`` are keyed by provision pk.  They supply the
    links to the earlier text.  Without ``chains``, this function reads the
    chains itself, in one more query.
    """
    linked = [version for version in versions if version.transition_rule_ids]
    if not linked:
        return {}
    rules: dict[tuple[int, str], TransitionRule] = {
        (rule.edition_id, rule.rule_id): rule
        for rule in TransitionRule.objects.filter(
            edition__in={version.provision.edition_id for version in linked},
            rule_id__in={rule_id for v in linked for rule_id in v.transition_rule_ids},
        ).select_related(
            "edition__code", "article__provision", "reg_clause__regulation"
        )
    }
    if chains is None:
        chains = _load_chains(linked)

    notices: dict[int, list[RuleNotice]] = {}
    for version in linked:
        provision = version.provision
        found = [
            rules[(provision.edition_id, rule_id)] for rule_id in version.transition_rule_ids
        ]
        notices[version.pk] = sorted(
            (
                _notice(
                    rule,
                    version,
                    chains.get(provision.pk, ()),
                    (predecessors or {}).get(provision.pk),
                )
                for rule in found
                if _applies(rule, version, on_date)
            ),
            key=_newest_first,
        )
    return notices


def _load_chains(
    versions: Iterable[CodeEditionProvisionVersion],
) -> dict[int, list[CodeEditionProvisionVersion]]:
    chains: dict[int, list[CodeEditionProvisionVersion]] = {}
    for entry in CodeEditionProvisionVersion.objects.filter(
        provision__in={version.provision_id for version in versions}
    ).only("provision_id", "version", "effective_date", "ineffective_date").order_by("version"):
        chains.setdefault(entry.provision_id, []).append(entry)
    return chains


def _notice(
    rule: TransitionRule,
    version: CodeEditionProvisionVersion,
    chain: Iterable[CodeEditionProvisionVersion],
    predecessors: LineageDirection | None,
) -> RuleNotice:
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
        earlier=_earlier_texts(rule, version, chain, predecessors),
    )


def merge_notices(per_version: Iterable[Sequence[RuleNotice]]) -> list[RuleNotice]:
    """Each rule one time, newest first, from the notices of every version shown.

    The merged notice keeps the link of each provision to its earlier text.
    """
    grouped: dict[int, list[RuleNotice]] = {}
    for notices in per_version:
        for notice in notices:
            grouped.setdefault(notice.rule.pk, []).append(notice)
    merged = [
        replace(
            group[0],
            qualifiers=list(dict.fromkeys(q for n in group for q in n.qualifiers)),
            earlier=list(dict.fromkeys(text for n in group for text in n.earlier)),
        )
        for group in grouped.values()
    ]
    return sorted(merged, key=_newest_first)


def place_rules(
    versions: Sequence[CodeEditionProvisionVersion],
    notices: Mapping[int, Sequence[RuleNotice]],
) -> tuple[list[RuleNotice], dict[int, list[RuleNotice]]]:
    """``(rules of the page, {version pk: its own rules})``.

    A rule that applies to every provision shown is stated one time, for the
    page.  Any other rule is stated on the provisions that it applies to.  The
    page decides this, not the scope of the rule: a rule of the whole code does
    not apply to a provision that did not change.

    A rule that names a part of a provision stays with that provision.  A
    heading has no text to govern, so a heading without the rule does not count.
    """
    must_have = {version.pk for version in versions if version.html}
    holders: dict[int, set[int]] = {}
    partial: set[int] = set()
    for version in versions:
        for notice in notices.get(version.pk, ()):
            holders.setdefault(notice.rule.pk, set()).add(version.pk)
            if notice.qualifiers:
                partial.add(notice.rule.pk)
    shared = {
        rule for rule, pks in holders.items() if must_have <= pks and rule not in partial
    }
    page = merge_notices(
        [n for n in notices.get(version.pk, ()) if n.rule.pk in shared]
        for version in versions
    )
    own = {
        version.pk: [n for n in notices.get(version.pk, ()) if n.rule.pk not in shared]
        for version in versions
    }
    return page, own


def section_rules(
    sections: list[dict[str, Any]],
    *,
    on_date: date | None = None,
    predecessors: Mapping[int, LineageDirection | None] | None = None,
) -> list[RuleNotice]:
    """Put its own rules on each section, and return the rules of the page.

    ``sections`` is the list that ``_viewer_section_content.html`` shows.  The
    notice is not part of the body, because the body can arrive later.
    """
    versions = [version for section in sections for version in section["active_versions"]]
    page, own = place_rules(
        versions, notices_for(versions, on_date=on_date, predecessors=predecessors)
    )
    for section in sections:
        section["transition_rules"] = merge_notices(
            own[version.pk] for version in section["active_versions"]
        )
    return page


def card_rules(cards: Sequence[dict[str, Any]]) -> list[RuleNotice]:
    """Put its own rules on each search card, and return the rules of the search.

    ``cards`` has one entry for each matched version, with ``transition_rules``.
    """
    page, own = place_rules(
        [card["version"] for card in cards],
        {card["version"].pk: card["transition_rules"] for card in cards},
    )
    for card in cards:
        card["card_transition_rules"] = own[card["version"].pk]
    return page
