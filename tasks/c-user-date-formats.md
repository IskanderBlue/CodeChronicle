# User date formats

**Prefix:** `c-`: low priority, actionable now.

## What

A signed-in reader can choose the format of the dates on the website. The
default is `yyyy-mm-dd`. A reader who is not signed in always gets the default.

## Decisions (owner, 2026-12-24)

- `yyyy-mm-dd` is the default for every date.
- The Legal citation keeps "1 July 2007".
- A reader who is not signed in gets the default. The shared copies of a page
  (nginx, Cloudflare) are for these readers only, so the setting does not
  change the caches.

## State

Every full date in a template uses `|date:"Y-m-d"`: about 70 places in 26 files.
Python code uses `.isoformat()`.

## Work

1. Add `User.date_format`, with a short list of choices. Put the control in
   `templates/settings.html`.
2. Add one template filter for a date. Replace each `|date:"Y-m-d"` that a
   reader sees. The filter needs the format of the reader, so a template tag or
   a context value must supply it.
3. Python code writes some dates into sentences. A template cannot change these
   dates later, so the code must get the format when it writes the sentence:
   - `corpus/transition_rules.py`: the transition notice.
   - `corpus/verification/verification.py`: the text and the labels of the
     attestation rail. This is the largest part.

## Do not change

- The citations, the page titles, the metadata and the JSON-LD. Other people
  read them.
- The exhibit and the CSV. Two readers must get the same document.
- The API.
- `<input type="date">`: the value must be `yyyy-mm-dd`, and the browser
  chooses how to show it.
- A date in quoted regulation text.

## Open questions

- Which formats does the list have? `07/01/2007` has two meanings in Canada. A
  format with the month as a word ("1 Jul 2007") has one.
- Did a reader ask for this? No request is on record.

## Done when

- A test changes the setting and finds the new format on a search page and on a
  provision page.
- A test finds the default in the citation, the exhibit, the CSV and the API.
