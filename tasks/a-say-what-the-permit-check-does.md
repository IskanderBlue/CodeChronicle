# Say what the permit check does on the pages that describe the product

Status (2026-12-27): **parts 1 to 4 are done.** Part 5 (optional) and part 6 (the new
article) wait. Part 5 needs a link to the new article.

The flowchart in part 2 uses OBC 2006 B 3.2.6.4. v1 with an application on 2010-03-10, an
issue on 2010-05-15 and a start of construction within 6 months (`PERMIT_SPECIMEN` in
`web/views/landing.py`).

"Check your permit" and the moves inside an edition are live since 2026-12-27
(`40cefe4`). The pages that describe the product do not name them. One sentence on the
landing page is also not correct now.

## 1. The landing page, "Coverage"

File: `templates/landing.html`, the paragraph below "No gaps between editions."

The present text: "during a transition two editions' versions genuinely co-exist, and a
search dated inside that window returns both."

- **The first part is correct.** In five rules, the applicant could apply under the
  earlier text for about three months after the change: OBC 1997 12.1.1.1., 12.1.3.1. and
  12.1.5.1., and OBC 2006 C 4.1.1.1. and C 4.1.2.1. (`application_under_earlier_text`).
- **The second part is not correct.** No version runs past the end of its edition now, so a
  search on one day finds one edition. The permit check gives the other text.

Proposed text:

> One edition ends the day the next begins, but for a time both can apply: a permit from
> around the change can keep the earlier text. We read the transition rules too, and
> tell you which text applies to yours.

`CLAUDE.md` also says that the in-force filter lets the versions of two editions co-exist,
and that eight versions run past their edition. Correct those sentences at the same time.

## 2. The landing page, "What that buys you"

**A new card, after "The chain, down to the clause":**

> **Which text applies to your permit.** When the Code changes, a permit that is already in
> progress can keep the old text. Answer yes, no or "I don't know", and see which version
> applies, with the rule that says so. Print the flowchart for your file.

- Show a real flowchart, not a drawing. Each specimen on this page is a component of the
  product with a real record.
- Use OBC 2006 B 3.3.4.7. or B 3.2.6.4. Both are in the free edition.
- nginx keeps this page for all anonymous readers. Do not put a form with a token on the
  page. Do not let the specimen write a permit in the browser of the reader.

**The card "The chain, down to the clause".** The word "clause" here is the clause of the
amending **regulation** (for example O. Reg. 205/08, cl. 7). That is correct. But a reader can
think of a Clause of an Article, and the product does not follow the Sentences and
Clauses of an Article separately.

- Proposed heading: "The chain, down to the regulation's clause".
- Check the sentence "the exact regulation — down to the clause —" for the same problem.
- Add: "When a rule moves to another number, the history follows the rule and not the
  number."

## 3. The pricing page

File: `web/views/pages.py`, `PRICING_FEATURES`.

| Plan | Line |
|---|---|
| Free | "Check which text applies to your permit — save one permit" |
| Pro | "Save as many permits as you need" |
| Pro | Replace "Compare across editions — lineage and transition diffs" |

The line about "Compare" must stay general, because the product can compare any two texts
(owner, 2026-12-27). Proposed: "Compare any two texts across editions, and follow a rule from
one edition to the next".

## 4. "How it works" on the search page

File: `templates/search.html`, the list "Exploring a result". Add:

> Check your permit — see if an earlier text applies to it.

## 5. The guard-height article

File: `templates/guard_height.html`.

The article says "A building is governed by the code in force when its permit was issued". It
agrees with the engineer, so keep it. Do not change the date in "Search your own date".

Optional: add that a transition rule can keep an earlier text, with
a link to the new article.

## 6. A new article: how a transition goes wrong

A second article, in the form of the guard-height article. It shows one permit, the easy
answers that are wrong, and the correct answer with its rule. All the texts are in OBC 2006,
so a free reader can open each link.

**Main example: the emergency operation of elevators, OBC 2006 Division B.** O. Reg. 205/08
gave new numbers to the Articles of 3.2.6. on 2010-04-01.

The permit: the application is on 2010-03-10, the issue is on 2010-05-15, and construction
starts within 6 months after the issue.

| Method | Text that the reader gets | Result |
|---|---|---|
| Search on the day of issue | 3.2.6.4. from 2010-04-01 | Wrong. C 4.1.3.1. keeps the text of 2010-03-31, because the application was before 2010-04-01. |
| Open the earlier version of the same number | 3.2.6.4. of 2010-03-31, "Sprinklered Buildings" | Wrong subject. This Article **waives** requirements, and it says nothing about the operation of elevators. |
| Follow the rule and the subject | 3.2.6.8. of 2010-03-31, "Emergency Operation of Elevators" | Correct |

Seven numbers in a row (3.2.6.3. to 3.2.6.9.) changed their subject on that day.

**Second example: an exception to the earlier text.** OBC 2006 B 3.3.4.7., glass in guards.
C 4.1.5.1.(3) applies the new requirements to a permit that is issued after 2012-06-30, "Despite
Subsections 4.1.1. to 4.1.4." An older rule keeps the earlier text for the rest of the Article. So one
Article can have two texts for one permit. This example also continues the subject of the guard-height
article.

Before you write:

- Check each step in the product, and get a compare link for each pair of texts.
- Find what is different in the words of 3.2.6.8. of 2010-03-31 and 3.2.6.4. of 2010-04-01. If the
  difference is small, say so. The wrong subject is the stronger point.
- Ask the engineer if the examples agree with practice.

## Do not change

- The sources page. One sentence can say that the transition rules come from the
  regulations too.
- The words "from 1997", until OBC 1990 is live.
- "Not legal advice". Do not write that the answer is guaranteed.
