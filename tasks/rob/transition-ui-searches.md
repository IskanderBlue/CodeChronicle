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
| 2 | `3.3.4.7.` | 2013-01-01 | "No" | The next box asks for an application before 2010-04-01. Click "No": this text applies. |
| 3 | `3.3.4.7.` | 2013-01-01 | "Yes", "No", "I don't know" | Two texts, each with its condition. The box with no answer and its two ways have dashed grey lines. The bar shows "Started within 6 months?". Click it to answer. |
| 4 | `3.1.20.1.` | 2015-01-01 | "Yes", then the date of application 2010-03-10 and "Use this date" | The next box asks for the issue, before 2012-07-01. |
| 5 | `8.6.2.2.` | 2018-01-01 | "Yes", "No", "Yes" | The earlier text applies to a part of the provision only |
| 6 | `3.2.2.11.` | 2023-01-01 | "Yes", "No" | "No transition rule covers this change" |
| 7 | `9.32.4.3.` | 1989-06-01 | "Demolition" | The first box asks for the kind of permit |
| 8 | `8.6.2.1.` | 1999-01-01 | Nothing | The line says "An earlier law may apply to earlier work". "earlier work" opens the words of the rule. There are no boxes. |
| 9 | `9.3.2.5.` | 2015-01-01 | Nothing | No line, because the text did not change |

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
- **The exhibit.** Log in and open `/provision/OBC_2006/B/3.3.4.7./v1/print/`. The
  flowcharts are after the text.

## Questions for you

The line that these questions are about reads: "An earlier text may apply to your
permit".

### 2a. When does the line show?

Most new editions have a rule that covers the whole code. Thus 18,837 of 19,495
versions have a rule. In many of them the text did not change, and the permit
makes no difference. The line shows only in these cases:

- The earlier text has different words.
- One of the two texts has a table. The product does not compare tables, so the
  line can show when nothing changed.
- The provision was not in the earlier text.
- The earlier law is not a building code that we have. An example is the
  Environmental Protection Act.

The result is 12,805 versions with the line. Search 1 shows the line, and
search 9 does not.

**Is this correct, or do you want the line on every version that has a rule?**
Recommendation: keep the present behaviour.

Answer:

### 2c. Where is the line?

You moved the first notice below the main text, because it was too prominent.
The new line is one sentence, and it is above the text:

- In a search result, the line is between the in-force dates and the text.
- On a provision page, the line is between the heading and the text.

A reader must know that a different text can apply before they read a long
provision.

**Is above the text correct, or do you want the line below the text?**
Recommendation: above.

Answer:

### 3. What do you want on OBC 1986?

OBC 1986 has a rule that keeps the previous code, O. Reg. 583/83, for some
earlier permits. The rule is for a permit issued before 1986-10-20. It is also
for an application made before 1987-01-21, if the drawings were substantially
complete before 1986-10-20.

We do not have the text of O. Reg. 583/83. Thus the product cannot tell which
provisions changed. The line shows on 1,953 of the 1,954 original provisions
that have text. The panel can say that the earlier code applies, but it cannot
show the earlier text.

- **A. Keep the line on each provision.** No reader misses the rule. But the
  line repeats on almost every result, and often the text did not change.
- **B. Show one notice for the page or the search.** This agrees with your
  decision "Relevant to all? One notice for all." This is not built.
- **C. Show no line.** The page is clean. But a reader with a 1986 permit does
  not learn that the previous code can apply.

Recommendation: B. If you get the text of O. Reg. 583/83 at the Archives, the
product can compare the texts, and this question goes away.

Answer:
