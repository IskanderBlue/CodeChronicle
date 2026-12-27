"""Which text applies to a permit: the reader walks through the flowchart.

A window of a version gives the text that applies by default.  A transition
rule is the exception, and it depends on the permit.

:func:`steps_for` makes the steps of one rule from its fields.  The reader
clicks through them in :func:`walk_permit`, which joins the rules of every
edition, and leaves out each box that cannot change the version that applies.
:func:`branch_for` opens the ways that the reader does not take.

``corpus.permits`` holds the facts of the reader, and says what a key means.
"""

from corpus.permit_check.flowchart import (
    branch_for,
    open_folds,
    walk_permit,
    without_answers,
)
from corpus.permit_check.flowchart import (
    resolve_ends as _ends,
)
from corpus.permit_check.lines import (
    LineAnswer,
    PermitLine,
    annotate_permit_lines,
    answer_lines,
)
from corpus.permit_check.lines import (
    is_single_outcome as _one_text,
)
from corpus.permit_check.rules import (
    RuleLoader,
    check_permit,
    permits_of,
    steps_for,
    walk,
)
from corpus.permit_check.types import (
    CHANGE,
    KEEP,
    KEEP_REST,
    KNOWN,
    OPEN,
    Box,
    Check,
    EarlierText,
    EndLine,
    Exit,
    Kept,
    Outcome,
    PermitWalk,
    RuleUse,
    Side,
    Step,
    Walk,
)

__all__ = [
    "CHANGE",
    "KEEP",
    "KEEP_REST",
    "KNOWN",
    "OPEN",
    "Box",
    "Check",
    "EarlierText",
    "EndLine",
    "Exit",
    "Kept",
    "LineAnswer",
    "Outcome",
    "PermitLine",
    "PermitWalk",
    "RuleLoader",
    "RuleUse",
    "Side",
    "Step",
    "Walk",
    "_ends",
    "_one_text",
    "annotate_permit_lines",
    "answer_lines",
    "branch_for",
    "check_permit",
    "open_folds",
    "permits_of",
    "steps_for",
    "walk",
    "walk_permit",
    "without_answers",
]
