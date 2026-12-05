# The gazette page image of a regulation clause does not load

Found on 2026-12-05, during the `source_pdf` → `source_doc` rename (CCM
`tasks/c-source-pdf-field-name.md`).

## Problem

The regulation page (`templates/regulation/detail.html`, the "Source · p."
control) shows the gazette page of a clause. The template builds the image
path from the full file name of the source:

```django
{% with img_entry_image="/documents/"|add:regulation.source_doc|add:"/"|add:clause.page|add:".webp" %}
```

This gives `/documents/ont_reg_1998_v1.pdf/12.webp`. CCM renders the page
under the **stem** of the file name, with no extension:
`documents/ont_reg_1998_v1/12.webp` (CCM `docs/cc-provenance-contract.md`,
"Regulation clauses share this format"). Thus the image does not load.

The template also writes the path into `src` directly. Each other page image
goes through the `asset_url` filter (`corpus/asset_signing.py`), which signs
a key under `documents/`. The Worker protects that prefix, so an unsigned
URL also fails.

## Scope

The control shows only for a clause that has a `page`, and only a regulation
with a `.pdf` source has a page. On 2026-12-05:

| Edition | Clauses with a page | Clauses |
|---|---|---|
| OBC 1997 | 138 | 343 |
| OBC 2006 | 0 | 494 |
| OBC 2012 | 0 | 1541 |

## Work

1. Build the key from the stem of `regulation.source_doc`:
   `documents/<stem>/<page>.webp`. Put the stem rule in one place, for
   example a `Regulation` property, and do not repeat it in the template.
2. Write the `src` through `asset_url`, as `_document_image.html` does.
3. Add a test that renders the regulation page for a clause with a page. The
   test checks the signed URL of `documents/<stem>/<page>.webp`.

## Done when

- The page image of each OBC 1997 clause with a page loads on the regulation
  page.
- The tests pass.
