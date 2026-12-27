"""What the API returns, stated once and in full.

Until now ``/api/search`` declared its results as ``list[dict]``.  Two things
were wrong with that.  A caller reading ``/api/docs`` learnt nothing about a
result beyond the word "object".  And the dicts it meant to send are the ones
``search.formatters.formatters`` builds for the **templates**, which carry live Django model
instances under keys like ``version`` and ``provision`` — the JSON encoder
raises ``TypeError`` on the first one, so the endpoint could not answer a
search that matched anything.  Every test mocked the formatter to ``[]``, so
nothing caught it.

The schemas below are a deliberate projection, not a dump.  Adding a field is
a decision made here, in one place, and ``/api/docs`` states the result of that
decision to the caller without anybody writing it down twice.

**A card on the page is not a result here.**  The page groups matches into
cards — a parent with its matching children, or the two sides of an edition
transition — because that is how a person reads them.  A card has no single
identity: a group card carries a parent's number over its top child's text.
:func:`flatten` unpicks those into one entry per matched provision version,
which is the thing a caller can cite, count and loop over.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from ninja import Schema

from corpus.code_names import edition_display_name
from corpus.permalinks import provision_permalink_url
from corpus.seo import last_governed_day
from corpus.transition_rules import RuleNotice


class TableOut(Schema):
    """A table belonging to the provision version."""

    id: str
    title: str
    #: The title with its superscripts, subscripts and italics.  The only tags
    #: are ``<sup>``, ``<sub>`` and ``<i>``.
    title_html: str
    #: The table as e-Laws marks it up.  Empty when the edition ships the table
    #: only as a page scan.
    html: str
    #: Notes below the table.  Standalone content that ``html`` does not carry,
    #: so a caller that drops this loses text the regulation contains.
    notes: str


class VersionOut(Schema):
    """Which text this is, and the days it governs."""

    number: int
    effective_date: date | None
    #: The day the version stops governing — **exclusive**.  The stored window
    #: is half-open, so this date is the first day the *next* text applies.
    ineffective_date: date | None
    #: The last day this text actually governs, for a citation that says "to".
    #: ``corpus.seo.last_governed_day`` computes it for the whole product, so an
    #: API caller and a printed exhibit cannot disagree by a day.  ``null``
    #: means the text is still in force.
    last_governed_day: date | None
    #: ``true`` for the text as the edition was made; ``false`` once an
    #: amending regulation has changed it.
    is_base: bool
    #: The amending regulation that produced this text, as it is cited.
    #: ``null`` on a base version.
    amended_by: str | None


class TransitionRuleOut(Schema):
    """A rule that may keep an earlier text in effect for an earlier permit.

    The version windows give the text that applies by default.  The API does
    not know the permit, so a rule says what *may* apply and changes no result.
    """

    #: Unique in its edition. ``transition_rule_ids`` of a result names it.
    rule_id: str
    edition: str
    #: Empty when the article that contains the rule has no title.
    title: str
    #: The rule in one sentence.
    summary: str
    #: The other conditions of the rule, one sentence each.
    conditions: list[str]
    #: The first day of the new text. The rule is for work from before it.
    cutoff_date: date
    #: The earlier text applies as it read on this day.
    as_read_on: date
    # The conditions. The earlier text applies when the permit was issued in
    # time, **or** the application meets each ``application_*`` condition,
    # **and** construction started in time. ``null`` (or ``false``): the rule
    # does not have the condition. Each ``*_before`` date is the first day that
    # is too late.
    #: "building", "demolition", "plumbing". Empty: the rule tests no permit.
    permits: list[str]
    permit_issued_before: date | None
    application_before: date | None
    #: The drawings must be substantially complete before this date.
    application_drawings_complete_before: date | None
    #: The application must be made under the earlier text.
    application_under_earlier_text: bool
    #: Construction must start within this many months of the permit.
    construction_start_months: int | None
    #: Construction must start on or before this day.
    construction_start_by: date | None
    #: "whole_code", "provisions", "amending_regulation" or "other_law".
    scope: str
    #: "same_edition", "previous_edition" or "other_law".
    prior_kind: str
    #: The earlier law, when it is not this edition.
    prior_law: str
    #: The citation of the rule, and the path to it on the website.
    source: str
    source_url: str


class ProvisionTransitionRuleOut(TransitionRuleOut):
    """A transition rule with its text, for one provision."""

    #: The parts of this provision that the rule names. Empty: all of it.
    qualifiers: list[str]
    #: The words of the rule.
    quote: str


class ResultOut(Schema):
    """One match: which provision, which version, and why it ranked.

    **The map, not the territory.**  A search says where to look; it does not
    hand over the text.  That mirrors how the page is read — a reader scans
    numbers, titles and dates, and opens the two or three that look right —
    and it is what makes the text countable, because a text then leaves this
    product one provision at a time through ``/api/provision`` and every one
    is recorded.  Bundled a hundred to a call, nothing could say which
    provisions an account had taken.

    The fields here are exactly the arguments ``/api/provision`` takes, so a
    caller loops over these rows and fetches without composing anything.
    """

    id: str
    title: str
    #: "A", "B" or "C"; empty for an edition published without divisions.
    division: str
    #: The edition key, e.g. "OBC_2006" — what ``/api/codes`` lists.
    edition: str
    edition_name: str
    #: The provision that contains this one. Empty at the top of the tree.
    parent_id: str
    #: Path to this exact version on the website. It names the version rather
    #: than the provision, so it keeps pointing at the text that matched.
    url: str
    score: float
    #: How it matched: "exact", "synonym", "fuzzy" or "reference".
    match_type: str | None
    #: Query words that matched, as the caller typed them.
    matched_terms: list[str]
    #: Words the query parser added — a synonym, a plural. Scored lower.
    matched_terms_indirect: list[str]
    version: VersionOut
    #: The rules in ``transition_rules`` of this response that apply to this
    #: version. A rule id is unique in one ``edition``.
    transition_rule_ids: list[str]


class SearchMetaOut(Schema):
    """What the search actually ran, which is not always what was asked."""

    query: str
    #: The date the search ran at. The ``date`` field of the request when it
    #: was sent; otherwise the date the parser read out of the query text.
    date: str | None
    province: str
    #: The keywords the parser resolved the query to.
    keywords: list[str]
    #: The editions searched, by the same keys ``/api/codes`` lists.
    editions_searched: list[str]
    result_count: int


def reg_clause_citation(reg_clause: Any) -> str | None:
    """How the amending regulation is cited, from the clause that applied it."""
    regulation = getattr(reg_clause, "regulation", None)
    if regulation is None:
        return None
    return getattr(regulation, "citation", None) or getattr(regulation, "reg_id", None)


def _rule_fields(notice: RuleNotice) -> dict[str, Any]:
    rule = notice.rule
    return {
        "rule_id": rule.rule_id,
        "edition": rule.edition.code_name,
        "title": rule.title,
        "summary": notice.summary,
        "conditions": notice.conditions,
        "cutoff_date": rule.cutoff_date,
        "as_read_on": rule.as_read_on,
        "permits": rule.permits,
        "permit_issued_before": rule.permit_issued_before,
        "application_before": rule.application_before,
        "application_drawings_complete_before": rule.application_drawings_complete_before,
        "application_under_earlier_text": rule.application_under_earlier_text,
        "construction_start_months": rule.construction_start_months,
        "construction_start_by": rule.construction_start_by,
        "scope": rule.scope,
        "prior_kind": rule.prior_kind,
        "prior_law": rule.prior_law,
        "source": notice.source_label,
        "source_url": notice.source_url,
    }


def transition_rule_out(notice: RuleNotice) -> TransitionRuleOut:
    """A rule for ``/api/search``: no quotation, because a search serves no text."""
    return TransitionRuleOut(**_rule_fields(notice))


def provision_transition_rule_out(notice: RuleNotice) -> ProvisionTransitionRuleOut:
    """A rule for ``/api/provision``, with its words."""
    return ProvisionTransitionRuleOut(
        **_rule_fields(notice),
        qualifiers=notice.qualifiers,
        quote=notice.rule.provision_quote,
    )


def _version_out(card: dict[str, Any]) -> VersionOut:
    version = card["version"]
    return VersionOut(
        number=version.version,
        effective_date=version.effective_date,
        ineffective_date=version.ineffective_date,
        last_governed_day=last_governed_day(version.ineffective_date),
        is_base=version.version == 0,
        amended_by=reg_clause_citation(card.get("most_recent_reg_clause") or card.get("reg_clause")),
    )


def result_out(card: dict[str, Any], rules: Sequence[RuleNotice] = ()) -> ResultOut:
    """Project one formatted result onto the API's shape.

    Reads the formatted card rather than the raw search hit, so the API and the
    page agree about what matched and about which text was in force.  It takes
    only named keys: a field reaches a caller because somebody put it here.
    """
    edition = str(card.get("code_edition") or card.get("code") or "")
    version = card["version"]
    division = str(card.get("division") or "")
    provision_id = str(card.get("id") or "")
    url = (
        provision_permalink_url(edition, division, provision_id, version.version)
        if edition and provision_id
        else ""
    )
    return ResultOut(
        id=provision_id,
        title=str(card.get("title") or ""),
        division=division,
        edition=edition,
        edition_name=edition_display_name(edition) if edition else "",
        parent_id=str(card.get("parent_id") or ""),
        url=url,
        score=float(card.get("score") or 0),
        match_type=card.get("match_type"),
        matched_terms=list(card.get("matched_terms") or []),
        matched_terms_indirect=list(card.get("matched_terms_indirect") or []),
        version=_version_out(card),
        transition_rule_ids=[notice.rule.rule_id for notice in rules],
    )


def flatten(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per matched provision version, in score order.

    The page's two grouping shapes come apart here:

    - **A parent with matching children.** The card itself is skipped, because
      its identity is mixed — it prints the parent's number above the top
      child's text, which reads correctly as a heading and would be a lie as a
      record. Its parts are emitted instead: the parent's own match when the
      parent was itself a hit, and every matched child. A context child that
      was not a hit carries no result and is not one.
    - **A transition pair.** Both sides are emitted, because both are real
      texts that governed on real days, and which one the caller wants is not
      ours to decide.

    Anything else is already one provision and passes through.
    """
    flat: list[dict[str, Any]] = []
    for card in cards:
        if card.get("result_type") == "transition_compare":
            flat.extend(card.get("versions") or [])
            continue
        if card.get("group_type") == "parent_children":
            parent_self = card.get("parent_result")
            if parent_self is not None:
                flat.append(parent_self)
            for child in card.get("children") or []:
                if child.get("result") is not None:
                    flat.append(child["result"])
            continue
        flat.append(card)
    flat.sort(key=lambda card: card.get("score") or 0, reverse=True)
    return flat


class ProvisionOut(Schema):
    """One provision version, with its text.

    What ``/api/provision`` answers with, and the only place the text leaves
    this product through the API.  It carries the same identity fields a
    search result does, so a caller can hold the two side by side, plus the
    body and the tables.
    """

    id: str
    title: str
    division: str
    edition: str
    edition_name: str
    parent_id: str
    url: str
    #: The provision text, as e-Laws marks it up.  Empty when the edition
    #: ships this provision only as a page scan, and empty on a part, section
    #: or division, which are headings and carry no text of their own.
    html: str
    #: ``true`` when this provision is a container — a part, section,
    #: subsection or division.  An empty ``html`` on one of these is correct
    #: and is not missing data.
    is_container: bool
    tables: list[TableOut]
    version: VersionOut
    #: The rules that may keep an earlier text in effect.
    transition_rules: list[ProvisionTransitionRuleOut]


class ProvisionMetaOut(Schema):
    """Which version was served, and why that one."""

    #: The date asked for, when the request named one instead of a version.
    on: str | None
    #: How the version was chosen: "in_force_on" (the date) or "requested"
    #: (an explicit version number).
    resolved_by: str
    #: How many versions of this provision exist, so a caller knows whether
    #: there is history to walk.
    version_count: int
