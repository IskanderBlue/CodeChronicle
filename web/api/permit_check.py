"""Direct API endpoint for permit transition checks (``POST /api/permit-check``).

Wraps :mod:`corpus.permit_check` and :mod:`corpus.permits` so API callers and
MCP clients can evaluate whether a transition rule keeps an earlier Building
Code text in force for a given permit.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ninja import Router, Schema

from accounts.access import edition_allowed, edition_gate
from corpus.lineage.compare import parse_version_ref, resolve_version_ref, version_ref
from corpus.permit_check import RuleLoader, permits_of, walk_permit
from corpus.permits import (
    APPLIED,
    BUILDING,
    ISSUED,
    KINDS,
    NO,
    ON,
    UNKNOWN,
    YES,
    Permit,
    is_step_key,
)
from web.api.auth import require_api_key
from web.api.compare import COMPARE_HELP, CompareErrorResponse
from web.api.schemas import TransitionRuleOut, transition_rule_out

permit_check_router = Router(tags=["permit-check"])


class PermitCheckPayload(Schema):
    """Input for ``POST /api/permit-check``."""

    #: Version reference such as ``OBC_2006/B/3.2.6.4./v1``.
    version_ref: str
    #: Permit kind: ``building``, ``demolition``, or ``plumbing``.
    permit_kind: str = BUILDING
    #: Exact application date, if known.
    applied_on: date | None = None
    #: Exact issue date, if known.
    issued_on: date | None = None
    #: Optional answers keyed by step key (e.g. ``{"start:6": true}``).
    answers: dict[str, bool | None] = {}
    #: Optional compact permit facts string (same format as the web flowchart).
    facts: str = ""


class PermitQuestionOut(Schema):
    """Next unanswered factual question in the permit flowchart."""

    key: str
    question: str
    kind: str


class EarlierTextOut(Schema):
    """An earlier provision version kept in force by a transition rule."""

    label: str
    url: str = ""
    version_ref: str = ""
    locked: bool = False
    missing: str = ""
    difference: str = ""


class KeptRuleOut(Schema):
    """A transition rule that applies to this permit and the text(s) it keeps."""

    rule_id: str
    source: str
    source_url: str
    because: str = ""
    limits: list[str] = []
    texts: list[EarlierTextOut] = []


class PermitOutcomeOut(Schema):
    """One branch outcome of the permit check."""

    ways: list[str] = []
    otherwise: bool = False
    partial: bool = False
    kept: list[KeptRuleOut] = []


class PermitCheckDataOut(Schema):
    """Result payload for ``POST /api/permit-check``."""

    version_ref: str
    permit_kind: str
    applicable_permit_kinds: list[str]
    has_transition_rules: bool
    shows_result: bool
    always_kept: bool
    next_question: PermitQuestionOut | None = None
    outcomes: list[PermitOutcomeOut] = []
    rules: list[TransitionRuleOut] = []


class PermitCheckMetaOut(Schema):
    """Normalised permit facts string that can be passed back in follow-up calls."""

    permit_facts: str


class PermitCheckResponse(Schema):
    """Envelope for ``POST /api/permit-check``."""

    success: bool
    data: PermitCheckDataOut
    error: str | None = None
    meta: PermitCheckMetaOut


def _build_permit(payload: PermitCheckPayload) -> tuple[Permit | None, str | None]:
    if payload.permit_kind not in KINDS:
        return None, f"permit_kind must be one of: {', '.join(KINDS)}."

    permit = Permit.read(payload.permit_kind, payload.facts)
    if payload.applied_on is not None:
        permit = permit.told(f"{ON}.{APPLIED}:{payload.applied_on.isoformat()}")
    if payload.issued_on is not None:
        permit = permit.told(f"{ON}.{ISSUED}:{payload.issued_on.isoformat()}")

    for key, answer in payload.answers.items():
        if not is_step_key(key):
            return None, f"Invalid answer step key: {key!r}."
        word = UNKNOWN if answer is None else YES if answer else NO
        permit = permit.told(f"{word}.{key}")

    return permit, None


@permit_check_router.post(
    "/permit-check",
    response={
        200: PermitCheckResponse,
        400: CompareErrorResponse,
        401: CompareErrorResponse,
        403: CompareErrorResponse,
        404: CompareErrorResponse,
    },
)
def api_permit_check(request: Any, payload: PermitCheckPayload) -> Any:
    """Evaluate which code text applies to a permit for a given provision version."""
    denied = require_api_key(request)
    if denied:
        return denied

    ref = parse_version_ref(payload.version_ref)
    if ref is None:
        return 400, {
            "success": False,
            "data": None,
            "error": (
                "version_ref must be a permalink reference such as "
                "'OBC_2006/B/3.2.6.4./v1'."
            ),
            "meta": COMPARE_HELP,
        }

    permit, err = _build_permit(payload)
    if err is not None or permit is None:
        return 400, {
            "success": False,
            "data": None,
            "error": err or "Invalid permit facts.",
            "meta": COMPARE_HELP,
        }

    version = resolve_version_ref(ref)
    if version is None:
        return 404, {
            "success": False,
            "data": None,
            "error": f"{ref.provision_id} v{ref.version} is not in {ref.code_edition}.",
            "meta": COMPARE_HELP,
        }

    code_name = version.provision.edition.code_name
    if not edition_allowed(request.user, code_name):
        return 403, {
            "success": False,
            "data": None,
            "error": f"{code_name} is not included in this plan.",
            "meta": COMPARE_HELP,
        }

    loader = RuleLoader([version], edition_gate(request.user))
    applicable_kinds = permits_of(version, loader)
    if not applicable_kinds:
        return {
            "success": True,
            "data": {
                "version_ref": version_ref(version).path,
                "permit_kind": permit.kind,
                "applicable_permit_kinds": [],
                "has_transition_rules": False,
                "shows_result": False,
                "always_kept": False,
                "next_question": None,
                "outcomes": [],
                "rules": [],
            },
            "error": None,
            "meta": {"permit_facts": permit.write()},
        }

    walk = walk_permit(version, permit, loader)
    next_box = walk.next_box
    next_question = (
        {
            "key": next_box.key,
            "question": next_box.text,
            "kind": next_box.kind,
        }
        if next_box is not None
        else None
    )

    outcomes_out: list[dict[str, Any]] = []
    for outcome in walk.outcomes:
        kept_out: list[dict[str, Any]] = []
        for kept in outcome.check.kept:
            texts_out = [
                {
                    "label": text.label,
                    "url": text.url,
                    "version_ref": (
                        version_ref(text.version).path
                        if text.version is not None and not text.locked
                        else ""
                    ),
                    "locked": text.locked,
                    "missing": text.missing,
                    "difference": text.difference,
                }
                for text in kept.texts
            ]
            kept_out.append(
                {
                    "rule_id": kept.notice.rule.rule_id,
                    "source": kept.notice.source_label,
                    "source_url": kept.notice.source_url,
                    "because": kept.because,
                    "limits": kept.limits,
                    "texts": texts_out,
                }
            )
        outcomes_out.append(
            {
                "ways": outcome.ways,
                "otherwise": outcome.otherwise,
                "partial": outcome.check.partial,
                "kept": kept_out,
            }
        )

    return {
        "success": True,
        "data": {
            "version_ref": version_ref(version).path,
            "permit_kind": permit.kind,
            "applicable_permit_kinds": applicable_kinds,
            "has_transition_rules": True,
            "shows_result": walk.shows_result,
            "always_kept": walk.always_kept,
            "next_question": next_question,
            "outcomes": outcomes_out,
            "rules": [transition_rule_out(notice) for notice in walk.rules],
        },
        "error": None,
        "meta": {"permit_facts": permit.write()},
    }
