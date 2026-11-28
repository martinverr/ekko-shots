# shots

Find a phone screenshot again by typing words it contains.

The phone's sync app uploads the Screenshots folder over WebDAV; a worker reads the text
of each image on this machine (no cloud) and indexes it (images can also be added from the
browser, with the Add button or by dropping them on the page); a small web page searches it and
outlines the matching lines on the image.

- Why it is built this way: [docs/DESIGN.md](docs/DESIGN.md)
- How fast and how accurate the OCR is: [bench/RESULTS.md](bench/RESULTS.md)

## Searching

Type one or more words. Every word must be in the screenshot; a piece of a word is enough;
accents and capitals do not matter (`perche` finds `Perché`). When few screenshots match
exactly, look-alike readings are tried too (`0`/`o`, `1`/`l`/`i`, `rn`/`m`).

## Code

| File | Does |
|---|---|
| `worker.py` | watches the originals folder, reads new or changed images, forgets removed ones |
| `ocr.py` | image to lines of text with their boxes; cuts scrolling captures into tiles |
| `search.py`, `text.py` | the query and the two text normalisations |
| `web.py`, `templates/`, `static/` | the pages, uploads from the browser; two small scripts (copy, upload) |
| `access.py` | checks Cloudflare Access's signed token on every request |
| `db.py` | SQLite schema and migrations |

One Docker image runs both `python worker.py` and `uvicorn web:app`.

## Tests

`./run-tests.sh` builds the image and runs pytest inside it, with the network off.
