"""
HTML highlighting, appendix-note linkification, and word-level HTML diffing.
"""

import difflib
import re
from typing import Iterable, Sequence, Tuple

from shared.html import HTML_TAG_RE

# Splits text into words and whitespace runs, preserving both.
_WORD_SPACE_RE = re.compile(r"(\S+)")

# Matches HTML character references (named, decimal, or hex) so highlighting
# never wraps keywords like "amp", "times", or "reg" inside entities.
_HTML_ENTITY_RE = re.compile(r"(&(?:#\d+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);)")

_APPENDIX_REF_RE = re.compile(
    r'\(See Note (A-[\d.]+(?:\.\)?\(\d+(?:-\d+|(?:,\d+)*)\))?)\)',
    re.IGNORECASE,
)


def linkify_appendix_refs(html: str) -> str:
    """Replace (See Note A-X.X.X.X.(N)) with clickable anchors."""
    def _replace(match: re.Match[str]) -> str:
        ref_id = match.group(1)
        return (
            f'(<a href="#" @click.prevent="'
            f"$dispatch('expand-appendix'); "
            f'document.getElementById(\'appendix-{ref_id}\')?.scrollIntoView({{behavior: \'smooth\'}})"'
            f' class="text-secondary hover:text-secondary-2 hover:underline">'
            f'See Note {ref_id}</a>)'
        )
    return _APPENDIX_REF_RE.sub(_replace, html)


def highlight_terms(html: str, terms: Iterable[str]) -> str:
    """Wrap occurrences of query ``terms`` in provision HTML with ``<mark>``.

    Phrase-aware and case-insensitive. Only the text *between* tags is
    processed (via the same tag split used for diffing), so tags and their
    attributes are never corrupted. Longer terms match first, so
    "fire-resistance rating" wins over a bare "rating". ``\\w`` lookarounds
    give word boundaries that respect hyphens inside a term.

    The emitted ``mark.match-highlight`` class is styled by a role-variable
    CSS rule in base.html (paper-yellow in light, amber in dark).
    """
    cleaned = sorted(
        {t.strip() for t in terms if t and t.strip()},
        key=len,
        reverse=True,
    )
    if not html or not cleaned:
        return html
    pattern = re.compile(
        r"(?<!\w)(" + "|".join(re.escape(t) for t in cleaned) + r")(?!\w)",
        re.IGNORECASE,
    )
    parts = HTML_TAG_RE.split(html)
    out: list[str] = []
    for part in parts:
        if HTML_TAG_RE.fullmatch(part):
            out.append(part)  # tag — leave untouched
        else:
            for chunk in _HTML_ENTITY_RE.split(part):
                if _HTML_ENTITY_RE.fullmatch(chunk):
                    out.append(chunk)  # HTML entity — leave untouched
                else:
                    out.append(
                        pattern.sub(r'<mark class="match-highlight">\1</mark>', chunk)
                    )
    return "".join(out)


def _tokenize_html_for_diff(html: str) -> list[tuple[str, str]]:
    """Split HTML into (token_text, token_type) pairs.

    token_type is one of: "tag", "word", "space".
    Tags and whitespace are pass-through; only words participate in the diff.
    """
    tag_parts = HTML_TAG_RE.split(html)
    tokens: list[tuple[str, str]] = []
    for part in tag_parts:
        if HTML_TAG_RE.fullmatch(part):
            tokens.append((part, "tag"))
        else:
            # Split into alternating whitespace and word runs
            segments = _WORD_SPACE_RE.split(part)
            for seg in segments:
                if not seg:
                    continue
                if _WORD_SPACE_RE.fullmatch(seg):
                    tokens.append((seg, "word"))
                else:
                    tokens.append((seg, "space"))
    return tokens


def diff_html_content(
    old_html: str | None,
    new_html: str | None,
) -> Tuple[str | None, str | None]:
    """Word-diff two HTML strings, wrapping every word on each side.

    Four classes, styled in ``base.html``: ``diff-old-changed`` /
    ``diff-new-changed`` carry a band and a rule, and ``diff-old-unchanged`` /
    ``diff-new-unchanged`` dim to recede.

    **Changed words are marked, not merely un-dimmed.**  This used to be
    inverted — only the unchanged words were wrapped, dimmed to 0.7 opacity,
    and the changed words were left completely bare.  The whole signal was a
    30% opacity step carried by the words the reader is *not* looking for,
    which is the hardest possible visual search: on OBC 2012 B 9.8.8.4. v0→v1
    neither the 150→140 mm change nor a rewritten sentence was findable.  The
    original reason for inverting — that a heavily rewritten provision would
    read as a wall of marks — is now answered upstream by the redline floor
    (``corpus.lineage.compare``), which suppresses the redline entirely below a
    similarity threshold and says so.

    **A changed run is one mark, not one per word.**  Adjacent changed words
    and the whitespace between them coalesce into a single span, so a struck
    phrase reads as a phrase.  Marked per word it came out as stripes.  A
    whitespace run joins a run only when the words on *both* sides of it
    changed, and a tag always breaks a run, since a span straddling
    ``</p><p>`` is not valid HTML.

    The opcodes are shared but each side is walked on its own index range, so
    the old pane marks deletions and the new pane marks insertions, and the CSS
    tells them apart: struck on the left, underlined on the right.

    All HTML tags and original whitespace are preserved.
    Returns (annotated_old, annotated_new); both None if either input is empty.
    """
    if not old_html or not new_html:
        return (None, None)

    old_tokens = _tokenize_html_for_diff(old_html)
    new_tokens = _tokenize_html_for_diff(new_html)

    # Extract just the words for diffing
    old_words = [t[0] for t in old_tokens if t[1] == "word"]
    new_words = [t[0] for t in new_tokens if t[1] == "word"]

    matcher = difflib.SequenceMatcher(None, old_words, new_words)
    opcodes = list(matcher.get_opcodes())

    def _render_side(
        tokens: list[tuple[str, str]],
        words: list[str],
        opcodes: Sequence[tuple[str, int, int, int, int]],
        *,
        is_old: bool,
    ) -> str:
        word_status: list[str] = ["equal"] * len(words)
        for op, i1, i2, j1, j2 in opcodes:
            if is_old:
                for idx in range(i1, i2):
                    word_status[idx] = op
            else:
                for idx in range(j1, j2):
                    word_status[idx] = op

        side = "old" if is_old else "new"

        # Pass 1 — a role per token. A tag never takes one, which is what stops
        # a run straddling it.
        roles: list[str | None] = []
        word_idx = 0
        for _, token_type in tokens:
            if token_type == "tag":
                roles.append(None)
            elif token_type == "word":
                status = word_status[word_idx] if word_idx < len(word_status) else "equal"
                word_idx += 1
                roles.append("changed" if status != "equal" else "unchanged")
            else:
                roles.append("space")

        # A whitespace run joins a changed run only when the words on BOTH
        # sides of it changed, so the mark closes at the edge of the change
        # rather than eating the space before an unchanged word. Both
        # neighbour lookups are single passes: the texts are long enough that
        # scanning back from each space would be quadratic.
        before: list[str | None] = [None] * len(roles)
        seen: str | None = None
        for idx, role in enumerate(roles):
            before[idx] = seen
            if role != "space":
                seen = role
        after: list[str | None] = [None] * len(roles)
        seen = None
        for idx in range(len(roles) - 1, -1, -1):
            after[idx] = seen
            if roles[idx] != "space":
                seen = roles[idx]
        for idx, role in enumerate(roles):
            if role == "space":
                roles[idx] = (
                    "changed"
                    if before[idx] == "changed" and after[idx] == "changed"
                    else None
                )

        # Pass 2 — merge neighbours sharing a role, so a changed PHRASE is one
        # continuous mark rather than one band per word.
        parts: list[str] = []
        run: list[str] = []
        run_role: str | None = None

        def flush() -> None:
            if not run:
                return
            text = "".join(run)
            parts.append(
                text
                if run_role is None
                else f'<span class="diff-{side}-{run_role}">{text}</span>'
            )
            run.clear()

        for (token_text, _), role in zip(tokens, roles, strict=True):
            if role != run_role:
                flush()
                run_role = role
            run.append(token_text)
        flush()
        return "".join(parts)

    old_result = _render_side(old_tokens, old_words, opcodes, is_old=True)
    new_result = _render_side(new_tokens, new_words, opcodes, is_old=False)
    return (old_result, new_result)


def _diff_words(html: str) -> list[str]:
    """The words a redline of this body would compare, in order."""
    return [t[0] for t in _tokenize_html_for_diff(html) if t[1] == "word"]


def diff_similarity(old_html: str | None, new_html: str | None) -> float:
    """How much of the two texts is shared, from 0.0 to 1.0.

    The same words, tokenized the same way, that ``diff_html_content``
    diffs — so a caller deciding whether a redline is worth drawing measures
    exactly what the redline would draw.  A separate pass rather than a
    second return value, because the existing callers want the annotated
    HTML and nothing else.

    Returns 0.0 when either side is empty, which is also what
    ``diff_html_content`` treats as undiffable.
    """
    if not old_html or not new_html:
        return 0.0
    old_words = _diff_words(old_html)
    new_words = _diff_words(new_html)
    if not old_words or not new_words:
        return 0.0
    return difflib.SequenceMatcher(None, old_words, new_words).ratio()


def diff_is_empty(old_html: str | None, new_html: str | None) -> bool:
    """True when a redline of these two bodies would mark nothing.

    Not a string comparison: two versions can differ in tags, attributes and
    whitespace and still read identically, and the redline already ignores all
    three.  So this asks the question the redline answers.

    The answer earns a line of copy on every comparison surface.  Without it a
    reader who finds no highlight has to scan both columns to the end, twice,
    to be sure the absence is the answer and not a miss.

    False when either side is empty, matching ``diff_html_content``: nothing
    was compared, so nothing can be reported as unchanged.
    """
    if not old_html or not new_html:
        return False
    return _diff_words(old_html) == _diff_words(new_html)
