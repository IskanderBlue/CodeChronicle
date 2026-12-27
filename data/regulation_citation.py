"""The name of an Ontario regulation, from its id.

An id is the filing number and the year (``"350/06"``), or, for a regulation of
the Revised Regulations of Ontario, ``"RRO 61/1990"``.  Each surface that prints
a regulation uses one of these functions.
"""

import re

_REVISED_RE = re.compile(r"RRO (?P<number>\d+)/(?P<year>\d{4})")


def regulation_citation(reg_id: str) -> str:
    """The form of e-Laws: ``O. Reg. 350/06`` or ``R.R.O. 1990, Reg. 61``."""
    match = _REVISED_RE.fullmatch(str(reg_id))
    if match:
        return f"R.R.O. {match['year']}, Reg. {match['number']}"
    return f"O. Reg. {reg_id}"


def legal_regulation_citation(reg_id: str) -> str:
    """The form of the McGill Guide, with no periods: ``O Reg 350/06`` or ``RRO 1990, Reg 61``."""
    return regulation_citation(reg_id).replace(".", "")
