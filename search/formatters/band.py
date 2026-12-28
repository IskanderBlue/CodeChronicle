"""Date coercion shared by the result formatters.

Re-exports ``parse_iso_date`` from ``shared.dates``.
(This module also used to compute the IN FORCE band's timeline-rail geometry;
that was superseded by the attestation rail — see ``corpus.verification.verification``.)
"""

from shared.dates import parse_iso_date

__all__ = ["parse_iso_date"]
