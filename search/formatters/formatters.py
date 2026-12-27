"""
Format search results for frontend display.
"""

import difflib
import logging
import re
from collections.abc import Mapping
from datetime import date
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from django.db.models import Prefetch, Q

from accounts.access import edition_gate
from core.code_names import format_code_display_name, get_code_display_name
from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    EditionTransition,
    ProvisionCrossReference,
    Regulation,
)
from core.regulation_citation import regulation_citation
from corpus.cross_refs import (
    annotate_tables,
    cited_by_map,
    cites,
    in_container,
    linkify,
)
from corpus.lineage.compare import (
    PreparedPair,
    annotate_chain_comparisons,
    annotate_lineage_comparisons,
    prepared_pair,
    version_ref,
)
from corpus.lineage.provision_lineage import (
    annotate_lineage_locks,
    annotate_lineage_titles,
    resolve_lineage,
)
from corpus.permit_check import annotate_permit_lines
from corpus.provision_levels import CONTAINER_LEVELS
from corpus.verification.verification import base_input, build_rail, consolidations_for
from data.part_applicability import AREA_UNITS, OCCUPANCY_SHORT
from search.engine.engine import ref_parts
from search.formatters.band import parse_iso_date
from shared.html import HTML_TAG_RE

logger = logging.getLogger(__name__)

# Splits text into words and whitespace runs, preserving both.
_WORD_SPACE_RE = re.compile(r"(\S+)")

# Matches HTML character references (named, decimal, or hex) so highlighting
# never wraps keywords like "amp", "times", or "reg" inside entities.
_HTML_ENTITY_RE = re.compile(r"(&(?:#\d+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);)")

_APPENDIX_REF_RE = re.compile(
    r'\(See Note (A-[\d.]+(?:\.\)?\(\d+(?:-\d+|(?:,\d+)*)\))?)\)',
    re.IGNORECASE,
)


def _linkify_appendix_refs(html: str) -> str:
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


def _diff_words(html: str) -> list[str]:
    """The words a redline of this body would compare, in order."""
    return [t[0] for t in _tokenize_html_for_diff(html) if t[1] == "word"]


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


def _build_code_display_name(code_edition: str) -> str:
    """Turn 'OBC_2024' into 'Ontario Building Code 2024'."""
    parts = code_edition.split("_", 1)
    prefix = parts[0]
    year = parts[1] if len(parts) > 1 else ""
    display = get_code_display_name(prefix)
    return f"{display} {year}".strip()


def _resolve_code_display_name(
    provision: CodeEditionProvision,
    code_edition: str,
    code_display_memo: Dict[str, str] | None = None,
) -> str:
    """Resolve ``code_edition``'s display name without per-result DB queries.

    Reads ``provision.edition.code.display_name`` directly when those relations
    are already loaded (the ``select_related("provision__edition__code")`` path),
    and memoizes per ``code_edition`` across the result set.  Falls back to
    :func:`_build_code_display_name` when the relation wasn't preloaded or
    doesn't match ``code_edition``.
    """
    if code_display_memo is not None and code_edition in code_display_memo:
        return code_display_memo[code_edition]

    prefix, _, year = code_edition.partition("_")
    edition = provision._state.fields_cache.get("edition")
    code = edition._state.fields_cache.get("code") if edition is not None else None
    if code is not None and code.code == prefix:
        display = format_code_display_name(prefix, code.display_name)
        resolved = f"{display} {year}".strip()
    else:
        resolved = _build_code_display_name(code_edition)

    if code_display_memo is not None:
        code_display_memo[code_edition] = resolved
    return resolved


def code_order_key(value: str) -> Tuple[Any, ...]:
    parts = re.split(r"(\d+)", value or "")
    key: list[Any] = []
    for part in parts:
        if not part:
            continue
        key.append(int(part) if part.isdigit() else part.lower())
    return tuple(key)


def provenance_lines(
    *,
    version: Any,
    most_recent_reg_clause: Any,
    base_regulation: Any,
    next_version: Any,
    is_added: bool = False,
) -> list[str]:
    """The amendment chain, one line each: base, what amended it, what is next::

        Base: O. Reg. 403/97
        Amended by: O. Reg. 22/98, cl. 1.(1) (1998-04-06)
        Next amendment: O. Reg. 152/99 (1999-04-01) -- not in force at query date

    The in-force date sits with whatever regulation is currently *operative*:
    the amending clause when the provision has been amended, otherwise the base
    regulation. The base reg is always shown for provenance, labelled ``Base:``
    (undated unless it is itself the operative one).

    The chain only, with no heading above it.  The Reference citation
    (:mod:`corpus.citations`) is the one surface that prints it, and it names the
    provision with the same pinpoint helper the other citation formats use —
    so the chain is written once here and the provision is named once there.
    This function used to be the tail of ``_build_copy_text``, whose own
    heading said ``Div A, S 1.1.2.4.`` for an Article; that heading is gone
    rather than fixed, because the citation module already had a correct one.

    Dates here stay ISO on purpose.  They sit beside regulation numbers and
    clause ids in a block a reader scans as a record; the long-form spelling
    belongs to the prose formats, which are pasted into sentences.
    """
    lines: list[str] = []
    in_force = (
        version.effective_date.isoformat() if version.effective_date else None
    )
    in_force_suffix = f" ({in_force})" if in_force else ""

    if is_added and most_recent_reg_clause and most_recent_reg_clause.regulation:
        # Added (amend-add-created v0): the producing clause's reg IS this
        # provision's base, so a single dated "Added by" line — not Base +
        # Amended-by, which would print the same reg twice.
        reg = most_recent_reg_clause.regulation
        lines.append(
            f"Added by: {regulation_citation(reg.reg_id)}, "
            f"cl. {most_recent_reg_clause.reg_clause_id}{in_force_suffix}"
        )
    elif most_recent_reg_clause and most_recent_reg_clause.regulation:
        # Amended: the current text was put in force by this clause, so the
        # in-force date belongs on the "Amended by" line (not the regulation's
        # own filing date, which is a different event). The base reg is still
        # shown for provenance, labelled and undated — it isn't operative now.
        if base_regulation:
            lines.append(f"Base: {regulation_citation(base_regulation.reg_id)}")
        reg = most_recent_reg_clause.regulation
        lines.append(
            f"Amended by: {regulation_citation(reg.reg_id)}, "
            f"cl. {most_recent_reg_clause.reg_clause_id}{in_force_suffix}"
        )
    elif base_regulation:
        # Unamended: the base regulation is what's currently in force, so the
        # in-force date sits with it.
        lines.append(f"Base: {regulation_citation(base_regulation.reg_id)}{in_force_suffix}")
    elif in_force:
        # No linked regulation (e.g. a base-enactment gap): the date has no
        # operative reg to attach to, so it stands alone.
        lines.append(f"In force: {in_force}")
    if next_version:
        # Earliest-filed contributing clause (apply_order==0), not the
        # heap-order contributing_reg_clauses.all()[0] — see
        # CodeEditionProvisionVersion.first_contributing_reg_clause.
        first_reg_clause = next_version.first_contributing_reg_clause
        reg = next_version.revision or (first_reg_clause and first_reg_clause.regulation)
        if reg:
            date_part = (
                f" ({next_version.effective_date.isoformat()})"
                if next_version.effective_date else ""
            )
            label = "Next revision" if next_version.revision else "Next amendment"
            lines.append(
                f"{label}: {regulation_citation(reg.reg_id)}{date_part} "
                "-- not in force at query date"
            )
    return lines


def _join_terms(terms: Sequence[str]) -> str:
    """Join terms readably: 'a' · 'a and b' · 'a, b, and c'."""
    items = [t for t in terms if t]
    if not items:
        return "your search"
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _reference_label(ref: str) -> str:
    """Human label for a matched reference: 'table-3.1.4.7' -> 'Table 3.1.4.7'."""
    is_table, segs = ref_parts(ref)
    core = ".".join(segs)
    return f"Table {core}" if is_table else core


def _build_score_explanation(
    match_type: str | None,
    matched_terms: Sequence[str],
    matched_terms_indirect: Sequence[str] = (),
) -> str:
    """One plain-English sentence explaining why a result matched.

    Driven by the engine's ``match_type`` so the card can say *why* a provision
    ranked rather than show an opaque score the user can't calibrate.  Keyword
    results distinguish *direct* hits (terms the user typed) from *indirect*
    ones (LLM-added variants and synonyms), so the sentence never claims the
    user searched for a word they didn't type.
    """
    direct = list(matched_terms or [])
    indirect = list(matched_terms_indirect or [])
    first = direct[0] if direct else ""
    if match_type == "exact_id":
        return f"You referenced {_reference_label(first)} — this is that provision."
    if match_type == "ancestor_id":
        return f"A sub-provision of {_reference_label(first)}, which you referenced."
    if match_type == "table_ref":
        return f"Contains {_reference_label(first)}, the table you referenced."
    if match_type == "fuzzy":
        return f"Close approximate match on {_join_terms(direct or indirect)}."
    if match_type in ("exact", "synonym"):
        if direct and indirect:
            return (
                f"Directly matched your search for {_join_terms(direct)}; "
                f"indirectly matched {_join_terms(indirect)}."
            )
        if direct:
            return f"Directly matched your search for {_join_terms(direct)}."
        if indirect:
            return f"Indirectly matched {_join_terms(indirect)} (synonym of your search)."
    return "Matched your search."


def _describe_building(building: Mapping[str, Any]) -> str:
    """The reader's building, as a noun phrase.

    Their own figure in their own unit, not the converted ``area_m2``: the
    control, the address and this sentence should all show the number they
    typed, or the explanation is arithmetic they did not do.
    """
    label = OCCUPANCY_SHORT.get(str(building.get("occupancy", "")), "")
    if not label:
        return ""
    article = "an" if label[:1] in "aeiou" else "a"
    sizes = []
    storeys = building.get("storeys")
    if storeys:
        sizes.append(f"{storeys} storey" + ("" if storeys == 1 else "s"))
    if building.get("area"):
        unit = AREA_UNITS.get(str(building.get("area_unit", "")), "")
        sizes.append(f"{building['area']:g} {unit}".strip())
    measured = f" of {' and '.join(sizes)}" if sizes else ""
    return f"{article} {label} building{measured}"


def _build_part_explanation(
    result: Mapping[str, Any], building: Mapping[str, Any] | None
) -> str:
    """Why this result moved, and by how much.

    Returned only for a result the code's own applicability test decided.  A
    re-ordering the reader cannot check is worse than none — so the sentence
    names the multiplier, the part, the building it was measured against, and
    the article that says so.

    Empty for an ``unknown`` verdict, which is every result of a search that
    named no building, and every provision the applicability articles do not
    gate.
    """
    verdict = result.get("part_verdict")
    part = result.get("part_number")
    if verdict not in ("applies", "excluded") or not part:
        return ""
    described = _describe_building(building or {})
    if not described:
        return ""
    # Two decimals always: "×0.8" beside "×1.35" reads as a different kind
    # of number, and the pair is meant to be compared.
    factor = f"{float(result.get('part_factor') or 1):.2f}"
    direction = "Ranked up" if verdict == "applies" else "Ranked down"
    governs = "governs" if verdict == "applies" else "does not govern"
    source = result.get("part_source") or ""
    cite = f" ({source})" if source else ""
    return (
        f"{direction} ×{factor} — Part {part} {governs} "
        f"{described}{cite}."
    )


def _record_covers_provision(
    record: Dict[str, Any], provision_id: str, division: str
) -> bool:
    """Does a commencement record's ``resolved_provisions`` name this provision?

    Refs arrive as ``"<ref>|<division>"`` with the ref at whatever granularity
    the commencement clause resolved — a sentence (``1.10.2.3.(2)``), a whole
    article (``1.10.2.4.``) — and with an inconsistent trailing dot
    (``4.2.1.1.(1).|C`` vs ``1.10.2.3.(2)|C``).  Reduce the ref to its dotted
    address and prefix-match, so a record resolving a sentence also covers its
    article and a record resolving an article covers its containers.
    """
    target = provision_id.rstrip(".")
    if not target:
        return False
    for raw in record.get("resolved_provisions") or []:
        ref, _, ref_division = raw.partition("|")
        if ref_division != (division or ""):
            continue
        address = ref.split("(", 1)[0].rstrip(".")
        if address == target or address.startswith(target + "."):
            return True
    return False


def select_commencement_record(
    records: Any,
    provision_id: str,
    division: str,
    on_date: date | None,
) -> Dict[str, Any] | None:
    """The commencement record that explains why ``on_date`` is the date.

    A record can only explain a date it actually sets, so candidates are
    filtered to ``effective_date == on_date`` first — a schedule that doesn't
    mention the date yields None rather than a plausible-but-wrong popup.
    Among candidates, one naming this provision wins (staggered schedules pin
    later dates onto specific provisions), then the default record, then a
    sole survivor.
    """
    if not records or on_date is None:
        return None
    iso = on_date.isoformat()
    candidates = [r for r in records if r.get("effective_date") == iso]
    for record in candidates:
        if _record_covers_provision(record, provision_id, division):
            return record
    for record in candidates:
        if record.get("is_default"):
            return record
    return candidates[0] if len(candidates) == 1 else None


def replacement_commencement(
    edition: CodeEdition,
    provision_id: str,
    division: str,
    on_date: date | None,
    records_memo: Dict[int, Any] | None = None,
) -> Dict[str, Any] | None:
    """Why an edition-final version ends: the NEXT edition's base regulation.

    A provision's last version has no next version to prove its end — the
    edition itself was replaced.  ``EditionTransition`` names the replacing
    edition (it isn't derivable from the version chain), and that edition's
    base regulation's commencement schedule carries the record for the
    takeover date.  The same date guard as ``select_commencement_record``
    applies, so staggered old-edition endings (e.g. a 2016 ineffective date
    inside a 2014 replacement) simply yield no record rather than a wrong one.

    ``records_memo`` (old-edition pk → base-reg commencement records) lets a
    results page resolve many provisions with one lookup per edition.
    """
    if records_memo is not None and edition.pk in records_memo:
        records = records_memo[edition.pk]
    else:
        transition = (
            EditionTransition.objects.filter(old_edition=edition)
            .order_by("new_edition__effective_date")
            .first()
        )
        base = (
            Regulation.objects.filter(
                edition=transition.new_edition_id, role=Regulation.Role.BASE
            ).first()
            if transition is not None
            else None
        )
        records = base.commencement if base is not None else None
        if records_memo is not None:
            records_memo[edition.pk] = records
    return select_commencement_record(records, provision_id, division, on_date)


def _format_single_result(
    result: Dict[str, Any],
    query_date: date | None = None,
    terms: Iterable[str] | None = None,
    replacement_memo: Dict[int, Any] | None = None,
    consolidation_memo: Dict[int, Any] | None = None,
    building: Mapping[str, Any] | None = None,
    code_display_memo: Dict[str, str] | None = None,
) -> Dict[str, Any]:
    code_edition = result.get("code_edition", "Unknown")
    # Both required, not fetched with a default.  A result is built by walking
    # versions (``search.engine.engine``), which sets these two keys in one dict
    # literal, and a version's provision is a non-null FK.  A provision with no
    # version is a load failure ``load_edition`` refuses.  So neither is a case
    # to render around.
    provision = result["provision"]
    version = result["version"]
    parent_id = provision.parent.provision_id if provision.parent else ""

    # Derive provenance from prefetched relationships.
    # The provision's own base reg — the edition base for a base original,
    # but the introducing amendment for an amend-add-created provision (see
    # CodeEditionProvision.origin_regulation). Reads the prefetched v0 + its
    # contributing clause, falling back to prefetched edition.regulations.
    base_regulation = provision.origin_regulation
    # The text that the amendments of this version start from: the last complete
    # revision, or the origin.
    enacting_regulation = version.enacting_regulation
    # Full version chain: from prefetched provision.versions
    all_versions = list(provision.versions.all())
    # Appendix notes: from prefetched provision.appendix_entries__versions.
    # Pick the latest version in Python rather than calling .order_by("-version").first(),
    # which discards the prefetch cache and fires a query per appendix entry.
    appendix_notes = []
    for ap in provision.appendix_entries.all():
        ap_versions = list(ap.versions.all())
        latest = max(ap_versions, key=lambda v: v.version, default=None)
        appendix_notes.append({
            "id": ap.provision_id,
            "title": latest.title if latest else "",
            "html": latest.html if latest else "",
        })

    contributing_reg_clauses = list(version.contributing_reg_clauses.all())

    # Next-version-not-in-force: orchestration prefetches into
    # provision.next_versions (to_attr).
    next_version = None
    if hasattr(provision, "next_versions"):
        nexts = getattr(provision, "next_versions", []) or []
        next_version = nexts[0] if nexts else None
    # Fallback: pick the next version from the full chain when the
    # to_attr prefetch wasn't applied (e.g. test setups not going
    # through orchestration).
    if next_version is None and all_versions:
        for v in all_versions:
            if v.version > version.version:
                next_version = v
                break

    transition_provision_version = version.transition_provision

    # The representative "amended by" clause is the last one applied to this
    # version, ordered by the through model's apply_order (see
    # CodeEditionProvisionVersion.last_contributing_reg_clause). Using that
    # property keeps the header, amendment chain, and next-version rows
    # consistent — a plain contributing_reg_clauses[-1] is non-deterministic.
    # A complete revision has no clause: its full text made this version.
    revision = version.revision
    most_recent_reg_clause = (
        None if revision else version.last_contributing_reg_clause or result.get("reg_clause")
    )

    # A v0 created by an amend-add clause was *added* (enacted) by that reg, not
    # amended — so its base reg IS the producing clause's reg, and surfaces label
    # it "added" rather than "amended" (band chip, copy text).
    is_added = version.is_added_origin

    # Attestation rail: derive_status + geometry. The base regulation is added
    # as the enactment origin (and, for the base version, its first attestation).
    # The edition's consolidation calendar is identical for every result of an
    # edition, so fetch it once and memoize across the result set.
    cons = None
    if consolidation_memo is not None:
        cons = consolidation_memo.get(provision.edition_id)
        if cons is None:
            cons = consolidations_for(provision.edition_id)
            consolidation_memo[provision.edition_id] = cons
    rail = build_rail(
        version, query_date, date.today(),
        base=base_input(enacting_regulation), consolidations=cons,
    )

    # Within-edition citations, linked to the target as it read on the query
    # date (this surface HAS a date, unlike the version-pinned permalink, so
    # each citation resolves to a single version rather than fanning out).
    # Runs BEFORE highlight_terms: highlighting inserts <mark> mid-text and
    # would split a citation's surface string out from under the matcher.
    cross_ref_records = list(version.cross_references.all())
    cross_ref_cites: list[dict[str, Any]] = []
    html_content = result.get("html_content")
    if cross_ref_records:
        cross_ref_cites = cites(cross_ref_records, code_edition, on_date=query_date)
        if html_content:
            html_content = linkify(
                html_content,
                in_container(cross_ref_records, ProvisionCrossReference.Container.BODY),
                code_edition, on_date=query_date,
            )
        # Tables carry their own citation spans (separate emitted strings).
        annotate_tables(
            result.get("tables") or [], cross_ref_records, code_edition,
            on_date=query_date,
        )
    if html_content and appendix_notes:
        html_content = _linkify_appendix_refs(html_content)
    if html_content and terms:
        html_content = highlight_terms(html_content, terms)

    # Commencement provenance for the band's two edges, so every version can
    # show why it started AND ended — amended or not.
    #
    # From: the producing clause's resolved entry; a base version (no clause)
    # falls back to the base regulation's own commencement schedule, picking
    # the record for this provision (staggered schedules pin later dates onto
    # specific provisions).
    #
    # Until: this version ends exactly when the NEXT version comes into force,
    # so the proof is the next version's clause entry.  An edition-final
    # version (no next version, ineffective) ends because the next edition's
    # base regulation replaced it — that schedule carries the record.
    provision_ref = str(result.get("id", ""))
    division_ref = result.get("division", "")
    from_commencement = most_recent_reg_clause.commencement if most_recent_reg_clause else None
    if from_commencement is None and most_recent_reg_clause is None and enacting_regulation:
        from_commencement = select_commencement_record(
            enacting_regulation.commencement,
            provision_ref,
            division_ref,
            version.effective_date,
        )
    next_reg_clause = next_version.source_reg_clause if next_version else None
    until_commencement = next_reg_clause.commencement if next_reg_clause else None
    until_commencement_date = next_version.effective_date if next_version else None
    if (
        until_commencement is None
        and next_version is None
        and version.ineffective_date is not None
    ):
        until_commencement = replacement_commencement(
            provision.edition,
            provision_ref,
            division_ref,
            version.ineffective_date,
            replacement_memo,
        )
        until_commencement_date = version.ineffective_date if until_commencement else None

    return {
        "id": result.get("id"),
        "title": result.get("title", "No title"),
        "code": code_edition,
        "code_display_name": _resolve_code_display_name(
            provision, code_edition, code_display_memo
        ),
        "code_edition": code_edition,
        "parent_id": parent_id,
        "source_date": result.get("source_date"),
        "score": result.get("score", 0),
        "match_type": result.get("match_type"),
        "matched_terms": result.get("matched_terms") or [],
        "matched_terms_indirect": result.get("matched_terms_indirect") or [],
        # Term chips reinforce keyword matches; for reference matches the
        # sentence already names the provision/table, so chips are redundant.
        "show_matched_terms": result.get("match_type") in ("exact", "synonym", "fuzzy"),
        "score_explanation": _build_score_explanation(
            result.get("match_type"),
            result.get("matched_terms") or [],
            result.get("matched_terms_indirect") or [],
        ),
        # Why the result moved, when the reader named a building.  A second
        # sentence rather than a clause on the first: one answers "why did
        # this match", the other "why is it here", and a search that named no
        # building has only the first.
        "part_explanation": _build_part_explanation(result, building),
        "html_content": html_content,
        # List form of the same citations — the only cross-reference affordance
        # on a version rendered as page images (no html to link into).
        "cross_ref_cites": cross_ref_cites,
        "page_images": result.get("page_images") or [],
        "tables": result.get("tables") or [],
        "group_type": None,
        "result_type": None,
        "transition_context": result.get("transition_context"),
        "division": result.get("division", ""),
        # Single-clause back-compat for existing templates; most_recent_reg_clause
        # carries the same value via the contributing_reg_clauses[-1] selection.
        "reg_clause": most_recent_reg_clause,
        "most_recent_reg_clause": most_recent_reg_clause,
        "contributing_reg_clauses": contributing_reg_clauses,
        "is_base": result.get("is_base", True) and revision is None,
        # v0 enacted by an amend-add clause: the band chip reads "· added" (not
        # "· amended") and the copy text "Added by".
        "is_added": is_added,
        # Structural heading node (part/section/subsection/division): never
        # carries body text, so the document block suppresses the
        # "Content not yet available" notice rather than implying a data gap.
        "is_structural": provision.level in CONTAINER_LEVELS,
        "version": version,
        "provision": provision,
        "base_regulation": base_regulation,
        "next_version": next_version,
        "from_commencement": from_commencement,
        "until_commencement": until_commencement,
        "until_commencement_date": until_commencement_date,
        "amendment_chain": all_versions,
        "appendix_notes": appendix_notes,
        "transition_provision_version": transition_provision_version,
        # Attestation rail — the per-(provision, query-date) verification status
        # (rank + geometry), rendered by _attestation_rail.html in place of the
        # consolidation line. None when there's no rail to draw (never-in-force /
        # no query date), in which case the band omits the include.
        "rail": rail,
    }


def _build_group_lookup_key(result: Dict[str, Any]) -> tuple[str, str, str] | None:
    parent_id = result.get("parent_id")
    code = result.get("code")
    if not parent_id or not code:
        return None
    division = result.get("division", "")
    return str(code), str(parent_id), str(division)


def _in_force_title(
    versions: list[CodeEditionProvisionVersion],
    query_date: date | None,
    fallback_id: str,
    *,
    log_label: str,
) -> str:
    """Title of the version in force on ``query_date`` (for a group label).

    Group labels must read as the provision did on the queried date, not as
    it ends up — otherwise a provision that is later *revoked* shows its
    "Revoked: …" sentinel title even when the query lands while it was
    substantively in force (see ``order_by("-version")`` regression).

    Falls back to the latest version when there's no as-of date, or when
    *nothing* is in force on the date — the second case is a data anomaly for
    a provision search just surfaced, so it's logged as an error.  Zero-width
    "as-filed but superseded same day" versions (``ineffective == effective``)
    are skipped, mirroring the in-force search filter.
    """
    latest = max(versions, key=lambda v: v.version)
    if query_date is None:
        return latest.title or fallback_id
    in_force = next(
        (
            v
            for v in versions
            if v.effective_date <= query_date
            and (v.ineffective_date is None or query_date < v.ineffective_date)
            and v.ineffective_date != v.effective_date
        ),
        None,
    )
    if in_force is None:
        logger.error(
            "Group label: no version of %s in force on %s; "
            "falling back to latest (v%s) title.",
            log_label,
            query_date.isoformat(),
            latest.version,
        )
        return latest.title or fallback_id
    return in_force.title or fallback_id


def _load_group_parents(
    group_keys: Iterable[tuple[str, str, str]],
) -> Dict[tuple[str, str, str], CodeEditionProvision]:
    """The parent of each group, with its children and their titles.

    One batch for all the groups.  A query for each child made about 340 of the
    457 queries of one search, and each query is a trip to the database host.
    """
    wanted = Q()
    for code_edition, parent_id, division in group_keys:
        system_code, _, edition_id = code_edition.partition("_")
        wanted |= Q(
            edition__code__code=system_code, edition__edition_id=edition_id,
            provision_id=parent_id, **({"division": division} if division else {}),
        )
    if not wanted:
        return {}
    # A title needs no text, so the texts stay in the database.
    titles = CodeEditionProvisionVersion.objects.only(
        "provision_id", "version", "title", "effective_date", "ineffective_date"
    )
    parents: Dict[tuple[str, str, str], CodeEditionProvision] = {}
    for parent in (
        CodeEditionProvision.objects.filter(wanted).order_by("pk")
        .select_related("edition__code")
        .prefetch_related(
            Prefetch("versions", titles), "children", Prefetch("children__versions", titles)
        )
    ):
        for division in (parent.division, ""):
            parents.setdefault(
                (parent.edition.code_name, parent.provision_id, division), parent
            )
    return parents


def _load_group_hierarchy(
    formatted_results: Iterable[Dict[str, Any]],
    query_date: date | None = None,
) -> Dict[tuple[str, str, str], Dict[str, Any]]:
    group_keys = {
        key for result in formatted_results if (key := _build_group_lookup_key(result)) is not None
    }
    hierarchy: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    parents = _load_group_parents(group_keys)

    for code_edition, parent_id, division in group_keys:
        parent_prov = parents.get((code_edition, parent_id, division))
        # Title the group as the parent read on the query date — not its
        # latest (possibly "Revoked: …") version. See _in_force_title.
        parent_title = parent_id
        if parent_prov:
            parent_title = _in_force_title(
                list(parent_prov.versions.all()),
                query_date,
                parent_id,
                log_label=f"{code_edition} {division} {parent_id}".strip(),
            )

        child_provs = [
            child for child in parent_prov.children.all()
            if not division or child.division == division
        ] if parent_prov else []

        child_nodes = []
        for child in child_provs:
            child_nodes.append({
                "node_id": child.provision_id,
                "title": _in_force_title(
                    list(child.versions.all()),
                    query_date,
                    child.provision_id,
                    log_label=f"{code_edition} {division} {child.provision_id}".strip(),
                ),
                "page": None,
                "page_end": None,
            })
        child_nodes.sort(key=lambda item: code_order_key(str(item.get("node_id") or "")))

        hierarchy[(code_edition, parent_id, division)] = {
            "parent_title": parent_title,
            "children": child_nodes,
        }

    return hierarchy


def _build_grouped_result(
    matched_results: List[Dict[str, Any]],
    hierarchy: Dict[str, Any],
    group_key: tuple[str, str, str],
) -> Dict[str, Any] | None:
    if len(matched_results) <= 1:
        return None

    child_nodes = hierarchy.get("children") or []
    child_total_count = len(child_nodes)
    if child_total_count <= 1:
        return None

    matched_by_id = {str(item.get("id")): item for item in matched_results if item.get("id")}
    child_match_count = sum(
        1 for child in child_nodes if str(child.get("node_id")) in matched_by_id
    )
    if child_match_count <= 1:
        return None
    if (child_match_count / child_total_count) <= 0.8:
        return None

    top_scoring_child = max(
        matched_results,
        key=lambda item: (item.get("score", 0), -matched_results.index(item)),
    )
    parent_id = group_key[1]
    children = []
    for child in child_nodes:
        child_id = str(child.get("node_id"))
        matched = matched_by_id.get(child_id)
        children.append(
            {
                "id": child_id,
                "title": child.get("title") or child_id,
                "page": (matched or child).get("page"),
                "page_end": (matched or child).get("page_end"),
                "score": (matched or {}).get("score", 0),
                "is_match": matched is not None,
                "is_top_scoring": child_id == top_scoring_child.get("id"),
                # Full formatted result for matched children so the template can
                # accordion each open to its own content (provenance + body +
                # justification) — grouping is a UI aide, not a content drop.
                # Unmatched "context" children weren't search hits, so they have
                # no formatted body and stay label-only.
                "result": matched,
            }
        )

    grouped = dict(top_scoring_child)
    grouped.update(
        {
            "id": parent_id,
            "title": hierarchy.get("parent_title") or parent_id,
            "group_type": "parent_children",
            "parent_id": parent_id,
            "children": children,
            "top_scoring_child_id": top_scoring_child.get("id"),
            "active_child": {
                "id": top_scoring_child.get("id"),
                "title": top_scoring_child.get("title"),
            },
            "child_match_count": child_match_count,
            "child_total_count": child_total_count,
            "matched_child_ids": [item.get("id") for item in matched_results if item.get("id")],
        }
    )
    return grouped


def group_formatted_results(
    formatted_results: List[Dict[str, Any]],
    hierarchy_by_group: Dict[tuple[str, str, str], Dict[str, Any]] | None = None,
    query_date: date | None = None,
) -> List[Dict[str, Any]]:
    if hierarchy_by_group is None:
        hierarchy_by_group = _load_group_hierarchy(formatted_results, query_date)

    matched_results_by_group: Dict[tuple[str, str, str], List[Dict[str, Any]]] = {}
    for result in formatted_results:
        key = _build_group_lookup_key(result)
        if key is None:
            continue
        matched_results_by_group.setdefault(key, []).append(result)

    grouped_results_by_key: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for key, matched_results in matched_results_by_group.items():
        grouped = _build_grouped_result(matched_results, hierarchy_by_group.get(key, {}), key)
        if grouped is not None:
            grouped_results_by_key[key] = grouped

    collapsed_keys: set[tuple[str, str, str]] = set()
    output: List[Dict[str, Any]] = []
    for result in formatted_results:
        key = _build_group_lookup_key(result)
        if key in grouped_results_by_key:
            if key in collapsed_keys:
                continue
            output.append(grouped_results_by_key[key])
            collapsed_keys.add(key)
            continue
        # A provision that matches on its own AND is the parent of a built group
        # is already represented by that group card (id == parent_id).  Don't
        # leave it as a second standalone row — that duplicates the parent and
        # collides on the accordion key (code + id).  Instead absorb its match
        # onto the group as ``parent_result`` so the group can still surface the
        # parent provision's own title/provenance/content (it isn't lost, just
        # not a separate row).
        identity = (
            str(result.get("code") or ""),
            str(result.get("id") or ""),
            str(result.get("division") or ""),
        )
        if identity in grouped_results_by_key:
            group = grouped_results_by_key[identity]
            group["parent_result"] = result
            # The group card header shows the *parent's* score (the child it was
            # cloned from lent its score); each child keeps its own in its
            # accordion.  Phase-3 groups already carry the parent's score.
            group["score"] = result.get("score", group.get("score", 0))
            continue
        output.append(result)

    return output


def _transition_pane_label(version: Dict[str, Any]) -> str:
    """Name one pane of a transition-compare card by its introducing regulation.

    Falls back to the edition display name when the version has no contributing
    clause — a base-enactment version, whose enacting instrument the CCM payload
    does not carry.
    """
    reg_clause = version.get("reg_clause")
    regulation = getattr(reg_clause, "regulation", None) if reg_clause is not None else None
    reg_id = getattr(regulation, "reg_id", None)
    return str(reg_id or version.get("code_display_name") or "")


def _transition_compare_url(
    old_version: Dict[str, Any],
    new_version: Dict[str, Any],
) -> str:
    """The /compare/ link for the pair this card already holds.

    The card's inline panes and this link answer the same question two ways:
    the panes show both texts in the results list, the page shows them with the
    redline floor, the pairing basis and a URL to send somebody.  The pair is
    the card's own two versions, so no ladder runs here.

    Never gated: both editions have already passed the tier check, or neither
    pane would be on screen.

    Empty when either side carries no version object, which is what the
    template tests before rendering the link.
    """
    earlier = old_version.get("version")
    later = new_version.get("version")
    if earlier is None or later is None:
        return ""
    return PreparedPair(version_ref(earlier), version_ref(later)).url


def merge_transition_compare_results(
    formatted_results: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Collapse each transition pair into a single ``transition_compare`` card.

    Orchestration (``_group_transitions`` / ``_merge_provision_mapping_transitions``)
    is the authority on *which* two results form a pair — it stamps both members
    with a shared ``pair_key`` and an ``is_primary`` flag (True on the newer
    member).  We group on that token rather than re-deriving the pairing from
    ``id``/edition, so pairs whose members carry different provision ids
    (cross- or intra-edition renumbers) group correctly instead of colliding.
    """
    # Pass 1: bucket paired members by their upstream pair_key, split by role.
    pairs: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for result in formatted_results:
        transition_context = result.get("transition_context")
        if not transition_context or result.get("group_type") == "parent_children":
            continue
        pair_key = transition_context.get("pair_key")
        if not pair_key:
            continue
        role = "new" if transition_context.get("is_primary") else "old"
        pairs.setdefault(pair_key, {})[role] = result

    # Pass 2: emit one card per complete pair, at the first member's position.
    consumed_keys: set[str] = set()
    output: List[Dict[str, Any]] = []
    for result in formatted_results:
        transition_context = result.get("transition_context")
        if not transition_context or result.get("group_type") == "parent_children":
            output.append(result)
            continue

        pair_key = transition_context.get("pair_key")
        members = pairs.get(pair_key, {}) if pair_key else {}
        new_version = members.get("new")
        old_version = members.get("old")
        # Unpaired (only one member surfaced) or degenerate (both roles point at
        # the same result) -> render plainly rather than compare-to-self.
        if not new_version or not old_version or new_version is old_version:
            output.append(result)
            continue
        if pair_key in consumed_keys:
            continue

        consumed_keys.add(pair_key)
        # Pane labels.  Each version normally names its introducing regulation,
        # but one clause can produce both members — a cascading renumber amends
        # a run of articles in a single directive, so both panes resolve to the
        # same reg_id and the label stops telling them apart.  When that happens
        # lead with each pane's own provision id, which is what actually differs.
        old_label = _transition_pane_label(old_version)
        new_label = _transition_pane_label(new_version)
        if old_label == new_label:
            old_label = f"{old_version.get('id') or ''} · {old_label}".strip(" ·")
            new_label = f"{new_version.get('id') or ''} · {new_label}".strip(" ·")
        old_version["pane_label"] = old_label
        new_version["pane_label"] = new_label
        has_renderable_content = bool(
            old_version.get("html_content")
            or old_version.get("page_images")
            or new_version.get("html_content")
            or new_version.get("page_images")
        )
        old_diff, new_diff = diff_html_content(
            old_version.get("html_content"),
            new_version.get("html_content"),
        )
        if old_diff is not None:
            old_version["diff_html"] = old_diff
        if new_diff is not None:
            new_version["diff_html"] = new_diff
        # Explain the pair using whichever version actually earned the score.
        top_version = max(
            (old_version, new_version), key=lambda v: v.get("score", 0)
        )
        output.append(
            {
                "id": result.get("id"),
                "title": new_version.get("title")
                or old_version.get("title")
                or result.get("title"),
                "code": new_version.get("code")
                or old_version.get("code")
                or result.get("code"),
                "code_display_name": new_version.get("code_display_name")
                or result.get("code_display_name"),
                "score": max(new_version.get("score", 0), old_version.get("score", 0)),
                "match_type": top_version.get("match_type"),
                "matched_terms": top_version.get("matched_terms") or [],
                "matched_terms_indirect": top_version.get("matched_terms_indirect") or [],
                "show_matched_terms": top_version.get("show_matched_terms", False),
                "score_explanation": top_version.get("score_explanation"),
                "result_type": "transition_compare",
                "transition_context": transition_context,
                "has_renderable_content": has_renderable_content,
                # A transition pair whose text did not change is a real and
                # common outcome — the provision was renumbered, or carried
                # forward verbatim.  Say so, rather than leaving the reader to
                # prove the absence by reading both panes.
                "text_unchanged": diff_is_empty(
                    old_version.get("html_content"),
                    new_version.get("html_content"),
                ),
                "compare_url": _transition_compare_url(old_version, new_version),
                "versions": [old_version, new_version],
            }
        )

    return output


def _nest_result_key(
    result: Dict[str, Any],
) -> tuple[str, str, str]:
    """Build a (code, id, division) key that scopes nesting per edition."""
    return (
        str(result.get("code") or ""),
        str(result.get("id") or ""),
        str(result.get("division") or ""),
    )


def _nest_child_results(
    results: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Group child results under their parent when both appear in the result list.

    Unlike the >80% Phase 2 grouping which fills in context siblings, this only
    includes children that were actually returned by the search.

    Keys are scoped by (code, map_code, id, division) so that identically-numbered
    sections across different editions (OBC vs NBC, or transition pairs) never
    collide.
    """
    # Full composite key → result
    results_by_key: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for result in results:
        key = _nest_result_key(result)
        if key[1]:  # has an id
            results_by_key[key] = result

    # Collect children per parent (only when the parent itself is also a result)
    children_by_parent: Dict[tuple[str, str, str], List[Dict[str, Any]]] = {}
    for result in results:
        parent_id = result.get("parent_id")
        if not parent_id:
            continue
        result_id = str(result.get("id") or "")
        if str(parent_id) == result_id:
            continue
        if result.get("group_type") == "parent_children":
            continue
        parent_key = (
            str(result.get("code") or ""),
            str(parent_id),
            str(result.get("division") or ""),
        )
        if parent_key not in results_by_key:
            continue
        parent = results_by_key[parent_key]
        if parent.get("group_type") == "parent_children":
            continue
        children_by_parent.setdefault(parent_key, []).append(result)

    # Convert each parent + children set into a grouped card
    absorbed_child_keys: set[tuple[str, str, str]] = set()
    for parent_key, children in children_by_parent.items():
        parent = results_by_key[parent_key]
        # Snapshot the parent's own match before we mutate it into the group
        # card, so the template can still surface the parent provision (its
        # title/provenance/content) — parity with the Phase-2 ``parent_result``.
        parent_self = dict(parent)
        top_child = max(children, key=lambda c: (c.get("score", 0),))
        child_entries = []
        for child in sorted(children, key=lambda c: code_order_key(str(c.get("id", "")))):
            child_id = str(child.get("id", ""))
            child_entries.append({
                "id": child_id,
                "title": child.get("title") or child_id,
                "page": child.get("page"),
                "page_end": child.get("page_end"),
                "score": child.get("score", 0),
                "is_match": True,
                "is_top_scoring": child_id == str(top_child.get("id", "")),
                # Full formatted child so the template accordions it open to its
                # own content — parity with Phase-2 grouping.
                "result": child,
            })
            absorbed_child_keys.add(_nest_result_key(child))

        parent["group_type"] = "parent_children"
        parent["children"] = child_entries
        parent["parent_result"] = parent_self
        parent["top_scoring_child_id"] = str(top_child.get("id", ""))
        parent["active_child"] = {
            "id": top_child.get("id"),
            "title": top_child.get("title"),
        }
        parent["child_match_count"] = len(children)
        parent["child_total_count"] = len(children)
        parent["matched_child_ids"] = [str(c.get("id", "")) for c in children]
        # The card keeps the parent's own score (header) — its content is no
        # longer rendered at card level, so nothing is carried from the child;
        # each child shows its own body and score in its accordion.

    return [r for r in results if _nest_result_key(r) not in absorbed_child_keys]


def _attach_cited_by(formatted: List[Dict[str, Any]]) -> None:
    """Stamp the within-edition fan-in onto every result, in one query.

    Same batching rationale as :func:`_attach_lineage`, and the same placement
    on the still-flat list so transition panes and nested children see the key.
    Restricted per result to the citing versions in force alongside the version
    shown (``corpus.cross_refs.cited_by_map``).
    """
    versions = [r["version"] for r in formatted]
    fan_in = cited_by_map(versions)
    for result in formatted:
        result["cited_by"] = fan_in.get(result["version"].pk, [])


def _attach_lineage(formatted: List[Dict[str, Any]], user: Any = None) -> None:
    """Stamp lineage rows onto every result, one batched resolver call.

    Runs on the still-flat list, BEFORE grouping/pairing/nesting: transition
    panes and nested children keep references to these same dicts, so every
    rail render site (result rail, compare panes, banner) sees the keys
    without walking the grouped structure.  Kept as separate keys next to
    ``amendment_chain`` — never spliced into it (that list means "versions
    of this provision in this edition"; lineage entries carry their own
    edition/division/id and prebuilt URLs).
    """
    lineage = resolve_lineage([r["version"] for r in formatted])
    annotate_lineage_locks(lineage.values(), edition_gate(user))
    annotate_lineage_titles(lineage.values())
    for result in formatted:
        lin = lineage.get(result["version"].pk)
        result["lineage_predecessors"] = lin.predecessors if lin else None
        result["lineage_successors"] = lin.successors if lin else None
        _attach_compare_pair(result)


def _attach_compare_pair(result: Dict[str, Any]) -> None:
    """Stamp the comparison the "Compare versions" control opens.

    Runs inside ``_attach_lineage`` because it needs the keys that function
    has just written, and because the ladder is pure over data already on the
    result — the version, this edition's chain, and the two lineage
    directions.  So a page of results costs no query beyond the batched
    lineage resolve that was happening anyway.

    ``None`` when this version has no other version anywhere; the template
    then renders no control rather than one that fails on click.
    """
    version = result["version"]
    chain = result.get("amendment_chain") or [version]
    annotate_lineage_comparisons(
        version,
        result.get("lineage_predecessors"),
        result.get("lineage_successors"),
    )
    annotate_chain_comparisons(version, chain)
    result["compare_pair"] = prepared_pair(
        version=version,
        chain=chain,
        predecessors=result.get("lineage_predecessors"),
        successors=result.get("lineage_successors"),
    )


def format_search_results(
    results: List[Dict[str, Any]],
    query_date: date | str | None = None,
    terms: Iterable[str] | None = None,
    user: Any = None,
    building: Mapping[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """Transform raw search results into a format suitable for the frontend.

    ``query_date`` (a ``date`` or ISO string) drives the attestation rail's
    verification status (the query tick + coverage); omit it and the rail is
    suppressed.  ``terms`` (parsed query keywords) are highlighted in the
    provision body; omit or pass empty to skip highlighting.  ``user`` feeds the
    free-tier gate on lineage links (None reads as anonymous — most restrictive).
    ``building`` is what the search ranked for; it names the building in each
    moved result's explanation, and omitting it only drops that sentence.
    """
    parsed_query_date = parse_iso_date(query_date)
    # Shared per-call memos, both keyed by edition (not recomputed per result):
    # edition-final results resolve their replacing edition's base-reg
    # commencement once (replacement_memo), and the attestation rail reads each
    # edition's consolidation calendar once (consolidation_memo).
    replacement_memo: Dict[int, Any] = {}
    consolidation_memo: Dict[int, Any] = {}
    code_display_memo: Dict[str, str] = {}
    formatted = [
        _format_single_result(
            result,
            parsed_query_date,
            terms,
            replacement_memo,
            consolidation_memo,
            building,
            code_display_memo,
        )
        for result in results
    ]
    _attach_lineage(formatted, user)
    annotate_permit_lines([r["version"] for r in formatted], edition_gate(user))
    _attach_cited_by(formatted)
    formatted.sort(key=lambda item: item.get("score", 0), reverse=True)
    grouped = group_formatted_results(formatted, query_date=parsed_query_date)
    merged = merge_transition_compare_results(grouped)
    return _nest_child_results(merged)


def get_amendments_for_provision(provision_id: str, code_edition: str) -> List[Dict[str, Any]]:
    """Placeholder for amendment chain lookup. Will be populated from regulation data."""
    return []
