"""The corpus stamp, read one time for each process and then kept.

Each page shows the coverage dates in its header, so a page with no other
query still woke the Neon compute, and a signed-in reader waited for one more
query.  The row changes only at a corpus load and at the start of a container.

After a load the web workers must start again, or they show the old dates and
answer 304 for pages that changed.  ``docs/architecture.md``, "Commands", has
the command.  A deploy starts new workers itself.
"""

from core.models import CorpusCurrency

_kept: CorpusCurrency | None = None


def kept_corpus_currency() -> CorpusCurrency | None:
    """The stamp, or ``None`` before the first load (which is not kept)."""
    global _kept
    if _kept is None:
        _kept = CorpusCurrency.get_solo()
    return _kept


def forget_corpus_currency() -> None:
    """Read the row again at the next call.  For the tests."""
    global _kept
    _kept = None
