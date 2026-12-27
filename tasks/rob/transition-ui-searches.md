# Transition rules: searches to test "Check your permit"

The design is in [a-transition-rules-notice.md](../a-transition-rules-notice.md).

## Start

Use your development database `code_chronicle`. It has the five editions and the
new table for saved permits. In PowerShell:

```powershell
venv\Scripts\python.exe manage.py runserver
```

Log in with your usual local account. It has Pro access. Load the page again with
Ctrl+F5 one time, because the site has a new script.

## Searches

1. Click "New" or "Delete" in the permit bar, if a permit is in use.
2. Search for the article with the as-of date.
3. Click "your permit" in the sentence "An earlier text may apply to your permit".
4. Click the answers.

| # | Search | As-of date | Click | Result |
|---|---|---|---|---|
| 1 | `3.3.4.7.` | 2013-01-01 | "Yes", "No", "Yes" | The questions go from the newest limit to the oldest, and the first "No" ends that. The earlier text applies. The bar shows three facts. The line says "An earlier text applies to your permit". Each of the three parts is a link. Move the pointer to a link to see the name of the text, or the rule and the reason. Your way has the accent colour. |
| 2 | `3.3.4.7.` | 2013-01-01 | "No" | The next box asks for an application before 2010-04-01. Click "No": no rule applies. The panel shows no result, and the line goes away. |
| 3 | `3.3.4.7.` | 2013-01-01 | "Yes", "No", "I don't know" | Two texts, each with its condition. The box with no answer and its two ways have dashed grey lines. The bar shows "Started within 6 months?". Click it to answer. |
| 4 | `3.1.20.1.` | 2015-01-01 | "Yes", then the date of application 2010-03-10 and "Use this date" | The next box asks for the issue, before 2012-07-01. |
| 5 | `8.6.2.2.` | 2018-01-01 | "Yes", "No", "Yes" | The earlier text applies to a part of the provision only |
| 6 | `3.2.2.11.` | 2023-01-01 | Nothing | The first box asks about the date of a rule, and not about 2022-07-01, which has no rule |
| 7 | `9.32.4.3.` | 1989-06-01 | "Demolition" | The first box asks for the kind of permit |
| 8 | `8.6.2.1.` | 1999-01-01 | Nothing | The line says "An earlier law may apply to earlier work". "earlier work" opens the words of the rule. There are no boxes. |
| 9 | `9.3.2.5.` | 2015-01-01 | Nothing | The line says "An earlier text may apply to your permit. The text did not change." |
| 10 | `3.4.6.2.` | 2023-01-01 | Nothing | The line says "Only trivial changes, such as spacing, hyphens, italics, markers or table headers." |
| 11 | `3.2.2.51.` | 2016-01-01 | Nothing | The line says "The words are the same." Two earlier texts can apply. The OBC 2012 text has only a different title. The OBC 2006 text also has trivial changes. |
| 12 | `9.8.1.1.` | 1993-01-01 | Point to "earlier text" | The popover does not say what changed yet. The OBC 1990 file does not have that data. |

**Searches 9 to 11:** the sentence about what changed shows now (load of 2026-12-27).
**Search 12:** it shows after CodeChronicleMapping sends the fields `changed` and
`changed_unknown` for OBC 1990.

## The permit bar

- **Another provision.** Do search 1, and then open search 4. The panel already
  uses the facts.
- **Save.** Click "Save" in the panel or in the bar. The name is selected, so you
  can type a new one. Press Enter, or click again in the same place.
- **Rename.** Click "Rename" in the bar. It operates as "Save" does.
- **New.** Click "New", answer a box, and select the first permit again. The
  unsaved permit starts with the first answer.
- **Clear.** "Clear" in the panel stops the use of the permit. "Delete" in the bar
  deletes the permit.
- **The other ways.** In the panel, click "1 more question" or "Up to 11 more
  questions" on the right of a box. The boxes of that way open below it, and your
  permit does not change. A second click closes them.
- **The flowchart page.** Click "Full page" in the foot of the panel. Change
  an answer, open and close a fold, and change a fact in the permit bar. Below the
  flowchart, hide the answers or the words of the rules, and print.
- **Many facts.** The bar stays one row. Make the window narrow: the facts that do
  not fit go behind "+1 more", and a click there shows all of them.
- **Change a fact.** Click a fact in the bar. A small modal has "Yes", "No" and "I
  don't know". For the issue and the application it also has the date.
- **Cancel.** Click "Cancel", click outside the modal, or press Escape. Nothing
  changes.
- **No account.** Log out and open `/provision/OBC_2006/B/3.3.4.7./v1/`. Answer the
  boxes, and click "Save". After the login, the product saves the permit.
- **A free account.** It can save one permit. "New" then opens the pricing page.
- **The exhibit.** Log in and open `/provision/OBC_2006/B/3.3.4.7./v1/print/`. One
  sentence after the text names the rules. The flowchart prints from its own page.

## Your decisions (2026-12-26)

- **2a.** The line shows on each provision for which a rule keeps an earlier
  version, also when the words are the same. A note then says what changed,
  when CodeChronicleMapping gives that data. A
  heading with no text and no table has no line.
- **2c.** The line stays above the text.
- **3.** OBC 1986 keeps the line on each relevant provision.
