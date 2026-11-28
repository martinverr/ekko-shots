# Backlog

Requests not designed yet. Notes are starting points, not decisions.

## 1. Edit the extracted text

Fix what OCR got wrong, or add words of your own so an image can be found by them (a stopgap
until tags exist).

- Store the edited text in the state database by SHA-256, like titles, so it survives an index
  rebuild and a re-read never overwrites it.
- Search uses the edited text instead of the OCR lines; the viewer shows it, with no outlines for
  lines that no longer match a box.
- A way back to the original OCR text.

## 2. Join several screenshots into one long one

Paste (Ctrl+V) or upload more than one image at once and get the choice: join them top to bottom
into one long screenshot, or keep them separate.

- Join in the browser (canvas, PNG) in the order given and upload the result as one file; the
  worker already cuts tall captures into tiles for OCR.
- Different widths: scale to a common width.
- Open: keep the single pieces too, or only the joined image.

## 3. Censor part of an image

A freehand brush in the viewer that paints over credentials, numbers, faces before keeping or
sharing an image.

- Saving writes a new image (new SHA-256) and reads it again, so the hidden text also leaves the
  search index and the thumbnail.
- The uncensored original must not linger: purge it at once (tombstone by SHA-256, so the phone
  sync cannot bring it back) instead of the 30-day trash. To be decided.
