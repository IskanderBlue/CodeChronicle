# Reject an edition that has an UNCONFIRMED editor's note

## Problem

CCM builds an edition even when a value in it is not yet verified against
the print. CCM marks each such value with an editor's note that starts with
`UNCONFIRMED:`. The CCM user does not publish an edition with such a note.
Today nothing in CodeChronicle stops the load of such an edition.

The first case is the OBC 1990 edition (O. Reg. 413/90). Three numbers on
printed pages 1561 and 1639 are hidden in the source photographs. CCM reads
the values from R.R.O. 1990, Reg. 61, and marks them `UNCONFIRMED:` until
the user verifies them at the Archives of Ontario. The CCM card is
`tasks/n-archives-verify-unconfirmed-413-90.md` in CodeChronicleMapping.

## Change

In `core/provision_notes.py`, `normalize_loaded_notes` already raises an
error on a note with an anomaly kind (`ANOMALY_KINDS`). Add one more check
there: raise a `ValueError` when the text of a note starts with
`UNCONFIRMED:`. The message must give the note text and say that the value
needs a check against the print before the load.

Check the note text, not the kind. CCM writes these notes with the normal
editor's note kind (`editor`).

## Done when

- The load of an edition with a note that starts with `UNCONFIRMED:` raises
  an error.
- A test covers the error, and a test shows that a normal editor's note
  still loads.
