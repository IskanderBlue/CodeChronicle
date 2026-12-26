"""What changed from an earlier text to a later one, as CCM states it.

CCM compares each text with the one before it (contract, ``changed`` and
``changed_unknown``).  One statement describes one step: to the next version at
the same number, or along a mapping row.  The permit check goes back more than
one step, so :func:`join` adds up the statements.

``None`` in the place of a :class:`TextChange` says that nobody compared the
texts.  It is not the same as "nothing changed".
"""

from dataclasses import dataclass

from core.models import CodeEditionProvisionVersion, ProvisionMapping, TextPart


@dataclass(frozen=True)
class TextChange:
    """The parts that changed, and the parts that CCM cannot compare."""

    changed: frozenset[str] = frozenset()
    unknown: frozenset[str] = frozenset()

    @property
    def same_words(self) -> bool:
        return TextPart.WORDS not in self.changed | self.unknown


NOTHING = TextChange()


def change_of(row: CodeEditionProvisionVersion | ProvisionMapping) -> TextChange | None:
    """The change that leads to this version, or along this mapping row."""
    if row.changed is None or row.changed_unknown is None:
        return None
    return TextChange(frozenset(row.changed), frozenset(row.changed_unknown))


def join(one: TextChange | None, other: TextChange | None) -> TextChange | None:
    """Two steps as one change.  ``None`` when nobody compared one of them."""
    if one is None or other is None:
        return None
    changed = one.changed | other.changed
    return TextChange(changed, (one.unknown | other.unknown) - changed)


def in_words(change: TextChange | None) -> str:
    """The note for the reader.

    Empty when the words are different or nobody compared them: the reader has
    to compare the texts.
    """
    if change is None or not change.same_words:
        return ""
    if change == NOTHING:
        return "The text did not change."
    changed, unknown = change.changed - _TRIVIAL, change.unknown - _TRIVIAL
    if not change.unknown:
        if not changed:
            return f"Only {_TRIVIAL_CHANGES}."
        also = f", apart from {_TRIVIAL_CHANGES}" if change.changed & _TRIVIAL else ""
        return f"Only the {_are(changed)} different{also}."
    notes = ["The words are the same."]
    if changed:
        notes.append(f"The {_are(changed)} different.")
    if unknown:
        notes.append(f"The {_named(unknown)} can be different.")
    if change.changed & _TRIVIAL:
        notes.append(f"There are {_TRIVIAL_CHANGES}.")
    elif change.unknown & _TRIVIAL:
        notes.append(f"There can be {_TRIVIAL_CHANGES}.")
    return " ".join(notes)


_TRIVIAL = frozenset({TextPart.TRIVIAL.value})
_TRIVIAL_CHANGES = (
    "trivial changes, such as spacing, hyphens, italics, markers or table headers"
)


def _named(parts: frozenset[str]) -> str:
    """``title and the tables``, in the order of :class:`TextPart`."""
    return " and the ".join(part.value for part in TextPart if part.value in parts)


def _are(parts: frozenset[str]) -> str:
    return f"{_named(parts)} {'is' if parts == {TextPart.TITLE} else 'are'}"
