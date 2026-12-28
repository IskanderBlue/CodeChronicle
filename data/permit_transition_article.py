"""Which OBC 2006 versions the permit-transition article walks.

Every text on this page sits in OBC 2006 (the free-tier edition), so an
anonymous reader can open every provision permalink and every comparison link.
"""

from __future__ import annotations

from data.guard_height_article import Ref

#: Article 3.2.6.4. before 2010-04-01: "Sprinklered Buildings" (the wrong
#: subject a reader hits by opening the earlier version of the same number).
ELEVATOR_WRONG_SUBJECT: Ref = ("2006", "B", "3.2.6.4.", 0)

#: Article 3.2.6.8. before 2010-04-01: "Emergency Operation of Elevators"
#: (the text C 4.1.3.1. actually keeps in force for the example permit).
ELEVATOR_EARLIER_RULE: Ref = ("2006", "B", "3.2.6.8.", 0)

#: Division C 4.1.3.1. — the transition rule enacted by O. Reg. 205/08 cl. 14.
ELEVATOR_TRANSITION_RULE: Ref = ("2006", "C", "4.1.3.1.", 0)

#: Seven consecutive Articles in Subsection 3.2.6. whose subject changed on
#: 2010-04-01 when O. Reg. 205/08 renumbered the subsection.
RENUMBERED_326_ARTICLES: tuple[str, ...] = (
    "3.2.6.3.",
    "3.2.6.4.",
    "3.2.6.5.",
    "3.2.6.6.",
    "3.2.6.7.",
    "3.2.6.8.",
    "3.2.6.9.",
)

#: Second example: OBC 2006 Division B 3.3.4.7. (glass in guards) before and
#: after O. Reg. 159/12 (2012-07-01), with its overriding transition rule
#: C 4.1.5.1.(3).
GLASS_GUARD_BEFORE: Ref = ("2006", "B", "3.3.4.7.", 0)
GLASS_GUARD_AFTER: Ref = ("2006", "B", "3.3.4.7.", 1)
GLASS_GUARD_TRANSITION_RULE: Ref = ("2006", "C", "4.1.5.1.", 0)
