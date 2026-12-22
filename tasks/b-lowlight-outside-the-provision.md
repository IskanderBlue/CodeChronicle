# Grey out the page outside the provision or table that the reader looks at

## State (2026-12-22)

Done for tables (owner: "Do this for tables specifically"), not committed:

- `templates/partials/_document_image.html` puts a grey layer (black, alpha
  0.3) on the page outside the boxes, if `dim_outside` is set. The two table
  templates set it. The mask has one hole for each box.
- Tests: `tests/web/test_templates.py`.
- CCM now gives one box for each column of the page, also on a composite. On a
  composite, the boxes also hold the title and the notes. The loaded editions
  keep the old, wider boxes until CC loads the new edition files.

Decisions (owner, 2026-12-22): alpha 0.3 is right. No line of text below the
image: the grey is clear without it.

Open: the page image of a provision (not a table).

## Problem

A page image shows the whole printed page. Only one part of the page is the
provision or table that the reader opened. The rest of the page can be wrong
on the lookup date, and nothing tells the reader so.

Two cases (found in CodeChronicleMapping, Work step 5.9.8 of
`tasks/b-landscape-zone-frames.md`, 2026-11-16):

- **The composite image of an amended table** (OBC 1997, before e-Laws
  coverage: `documents/OBC1997-amended-<table>-<date>/<page>.webp`). CCM
  paints the amendments of one table only. Another table or a provision on
  the same page stays as printed. Example: Table 8.2.1.3.B. of 1998-04-06
  (1997 edition, 1998 v1 PDF 38) shows Table 8.2.1.3.A. on the same page
  without the 122/98 s. 3 change.
- **The base page image of a provision.** Another provision on the same
  page can have a later version. The page shows the text as printed.

Today `templates/partials/_document_images.html` shows the page in a 500 px
scroll box and draws the boxes of the provision (`bboxes`) as a light
highlight that the reader can switch on.

## Change

1. Put a grey overlay (alpha 0.3) on the page image
   outside the boxes of the provision or table. One way: an SVG over the
   image with a mask (the whole image minus each box), filled with the grey.
   The mask handles two or more boxes on one page, and boxes that touch.
2. Decide the relation to the "Show highlights" switch: the grey overlay is
   on by default; the switch keeps the boxes as today.

## Needs from CCM first

CCM must give each composite image the box of its table, in the pixel space
of the composite (the composite can be taller than the base page). Today
`assemble-edition` writes no boxes for a composite. Without the box, the
whole composite would be greyed out. CCM card: Work step 5.9.8 of
`tasks/b-landscape-zone-frames.md` in CodeChronicleMapping.

## Done when

- A provision page image greys out all of the page outside the boxes of the
  provision.
- A composite table image greys out all of the page outside the table, and
  opens scrolled to the table.
