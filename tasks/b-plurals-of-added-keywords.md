# Search for the plural of each keyword that the model adds

## Problem

The question "how often must a septic system be inspected" does not put the
best provision first. The best provision is `1.10.2.4.`, "Time Periods for
Maintenance Inspections".

| Keywords | Rank of `1.10.2.4.` |
|---|---|
| The words that Haiku 5.5 gives | 9 |
| The same words and "inspections" | 1 |

Sonnet 5.6 gives the same fault. A better model does not correct it.

## Cause

The word counts have no stemming, so "inspection" does not match
"Inspections". `plural_variants` in `data/query_keywords.py` adds the other
form of a word that the user typed. It does not run on a word that the model
adds. Here the user typed "inspected" and the model added "inspection". Thus
nothing added "inspections".

## Fix to try

In `parse_user_query` (`search/llm/llm_parser.py`), run `plural_variants` on the
words of the model also, after the filter with `KEYWORD_SET`. Keep these words
as added words, not as typed words, because typed words have a higher weight.

## Risk

More keywords can change the order of the results of each search. A saved parse
in `QueryCache` keeps its old keywords until the prompt text changes. Decide how
to replace the saved parses.

## Test

`.tmp/parser-comparison/` has 30 questions, the answers of each model, and the
scripts. The folder is not in git. `score2.py` runs the search with each set of
keywords and prints the first three results.

- The local database did not have the newest migrations on 2026-12-25, so the
  script replaces the missing columns with empty values.
- Two runs can give a different order for the same keywords, possibly because
  of equal scores. Examine this first, because it makes a comparison less
  reliable.

## Done when

- `1.10.2.4.` is first for the septic question, on 2015-06-01.
- A person compared the first three results of the 30 questions, before and
  after the change, and found no question that became worse.
- A test covers a plural of a word that the model adds.
