# shots: design

Find a phone screenshot again by typing words it contains.
The numbers in "OCR" come from `bench/` on this machine.

## Scope of v1

- In: screenshots from one Android phone, Italian and English, search by text, the
  matching lines outlined on the image.
- Out: web pages, PDFs, photos, tags, summaries, semantic search, accounts, an API.
- Everything runs on one machine. No image or text leaves it.
- The server holds a copy. The phone keeps the originals, so nothing here is backed up:
  the index can be rebuilt from the files, the files can be uploaded again.

## Pieces

One repo, three containers, two named volumes.

```
phone ── sync app ──> webdav ──> [originals] ──> worker ──> [index: sqlite + thumbs]
                        (LAN only)       │                          │
                                         └──────── read-only ───────┴──> web ──> tunnel + Access
```

| Container | Does | Reachable from | originals | index |
|---|---|---|---|---|
| `webdav` (rclone) | receives the phone's Screenshots folder | LAN address only | read-write | none |
| `worker` | OCR, thumbnails, index | nothing | read-only | read-write |
| `web` | search page, viewer, uploads from the browser | loopback, then a tunnel | read-write, it only adds files under `uploads/` | read-write mount, database opened `mode=ro` |

- `originals` is a mirror of the phone's folder: plain files with their own names. The
  worker never moves, renames or deletes them, so any sync tool can be used.
- The index follows the folder. A file that appears is indexed, one that changes is
  indexed again, one that disappears loses its row and thumbnail. Deleting a screenshot
  (from the phone with deletions synced, or over WebDAV) removes its text from search.
- Guard: a scan that finds no file at all removes nothing. An empty mount must not wipe
  hours of OCR.
- `web` needs a writable mount of `index` only because SQLite readers write the WAL's
  `-shm` file. It never writes rows.

## Files

```
db.py        schema, versioned migrations (same shape as yt-summarizer/db.py), connections
text.py      fold() and loose(): the two normalisations used by index and query
search.py    query -> shots, and the lines to outline for a shot
ocr.py       image -> lines with boxes; tiling of tall captures
worker.py    scan loop: add, change, remove
access.py    Cloudflare Access token check
web.py       FastAPI app
templates/   Jinja2
static/      one stylesheet
tests/       pytest
docker/      Dockerfile: one image, `web` and `worker` are two commands of it
bench/       OCR benchmark: pages, rendered screenshots, bench.py
```

## Database

SQLite, WAL, `BEGIN IMMEDIATE` for writes, `busy_timeout` 5000.

```sql
CREATE TABLE shots (
    id        INTEGER PRIMARY KEY,
    path      TEXT    NOT NULL UNIQUE,  -- relative to the originals root, forward slashes
    size      INTEGER NOT NULL,
    mtime_ns  INTEGER NOT NULL,         -- size + mtime_ns unchanged = not indexed again
    taken_at  INTEGER NOT NULL,         -- unix seconds: from the file name, else mtime
    width     INTEGER NOT NULL,
    height    INTEGER NOT NULL,
    indexed_at INTEGER NOT NULL
);
CREATE INDEX shots_taken_at ON shots (taken_at DESC);

CREATE TABLE lines (
    shot_id INTEGER NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
    seq     INTEGER NOT NULL,           -- reading order
    text    TEXT    NOT NULL,           -- as recognised
    x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL, h REAL NOT NULL,  -- 0..1 of the image
    score   REAL    NOT NULL,
    PRIMARY KEY (shot_id, seq)
) WITHOUT ROWID;

-- rowid = shots.id. One row per shot, lines joined by "\n".
CREATE VIRTUAL TABLE shots_fts USING fts5(folded, loose, tokenize='trigram');
```

A shot with no text still gets a `shots` row (it shows when browsing) and an empty
`shots_fts` row.

`taken_at`: the first `YYYYMMDD[-_]HHMMSS` in the file name (`Screenshot_20261127-010203.png`),
read as local time; otherwise the file's mtime. Uploads do not always keep mtime.

## Text

- `fold(s)`: lowercase, NFKD, combining marks dropped, typographic apostrophes and quotes
  to ASCII. `Perché` -> `perche`.
- `loose(s)`: `fold`, then the pairs OCR confuses, each mapped to one form:
  `0`->`o`, `1 i | !`->`l`, `5 $`->`s`, `8`->`b`, `rn`->`m`, `vv`->`w`, `cl`->`d`.
  Applied the same way to the indexed text and to the query.

## Search

- The query is split on whitespace into terms. Every term must be in the shot, anywhere,
  as a piece of a word too. No operators, no quoting.
- Exact pass: each term as a quoted FTS5 string against `folded`, joined with `AND`.
  A term shorter than 3 characters cannot use trigrams: it becomes `folded LIKE '%t%'`
  (escape `%`, `_` and the escape character).
- Loose pass, only when the exact pass does not fill the page: the same with `loose(term)`
  against `loose`, excluding shots already found. Loose results come after exact ones.
  No edit-distance check on loose hits yet; worth adding if false positives show up.
- Order within a pass: `taken_at DESC, id DESC`. Trigram bm25 says nothing useful.
- Empty query: every shot, newest first.
- Pages of 60, `?page=N`.
- Lines to outline in the viewer: those whose `fold(text)` contains any folded term, or
  whose `loose(text)` contains any loose term.

## OCR

RapidOCR on ONNX Runtime, CPU, PP-OCRv6 multilingual models baked into the worker image at
build time (the package downloads them from modelscope.cn and checks their SHA-256; at run
time the container needs no network).

- No orientation classifier: screenshots are upright.
- Never upscale. The engine shrinks anything over 2000 px on a side, which makes a
  scrolling capture unreadable, so tall images are cut into tiles first.
- Tiling: an image taller than `TILE_H` is cut into tiles `TILE_H` high that overlap by
  `OVERLAP`. A line belongs to the tile whose band contains the line's vertical centre.
  Bands split each overlap in the middle; the first and last bands reach the image edges.
  Every line is then kept exactly once, from a tile where it is whole.
- A line is kept when its recognition score is at least 0.5 and it has more than one
  character. Its box is the bounding rectangle of the engine's quadrilateral, divided by
  the image size.
- One image at a time, `OCR_THREADS` threads, so the other services on the machine stay
  responsive.

Measured values, model choice, `TILE_H` and `OVERLAP`: see `bench/RESULTS.md`.

## Worker

Loop, every `SCAN_SECONDS` (30):

1. Walk the originals root. Keep files with an image extension (`.png .jpg .jpeg .webp`),
   skip names starting with `.` and files modified in the last 10 seconds (still uploading).
2. New path, or `size`/`mtime_ns` differ from the row: OCR, write `shots`, `lines`,
   `shots_fts` and the thumbnail in one transaction per shot (thumbnail file written
   first, to a temp name, then renamed).
3. Rows whose path is gone: delete row, lines, FTS row and thumbnail. Skipped when the
   walk found no file.
4. A file that cannot be decoded gets a row with no lines, so it is not retried forever;
   the error is logged with the path.

A pass reads at most 20 images, newest first, then scans again without waiting: a
screenshot taken during a backlog is searchable in about a minute, not after the backlog.

Thumbnails: `thumbs/<id>.webp`, 360 px wide, height capped at 800 px (cropped from the
top for tall captures).

## Web

Server-rendered pages. Two small scripts: `static/copy.js` for the Copy button on the recognised
text and `static/upload.js` for adding images from the browser.

| Route | Returns |
|---|---|
| `GET /` `?q=&page=` | search box and the grid of thumbnails; each links to the viewer |
| `GET /s/{id}` `?q=` | the image with the matching lines outlined, its date and file name |
| `GET /file/{id}` | the original |
| `GET /thumb/{id}` | the thumbnail |
| `POST /upload` | stores the request body as one image under `uploads/`; the name comes from `X-Filename` |
| `GET /health` | `ok`, no auth |

- Outlines are `<rect>` elements in an SVG laid over the image (`viewBox="0 0 1 1"`,
  `preserveAspectRatio="none"`): no inline styles, so the CSP can stay strict.
- Headers on every response: `Content-Security-Policy: default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self';
  style-src 'self'; font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex`,
  `Cache-Control: private` on images and `no-store` on pages.
- File paths come from the database by id, never from the request.

### Adding from the browser

The `Add` button and dropping files on the home page send each image to `POST /upload`,
for screenshots taken on a computer. The worker then finds the file like any other.

- The body is the file itself, at most 25 MB, and must start like a PNG, JPEG or WebP;
  the stored extension follows the content, not the name.
- The name is a label only: no folders, anything but letters, digits, space, `.`, `-`, `_`
  becomes `_`, a taken name gets `-2`, `-3`… The file is written under a dot name and
  renamed when complete, so the worker never reads half of it.
- Requests that change something must carry an `Origin` equal to the `Host`: another site
  cannot make the browser upload here.
- A phone sync that mirrors deletions would remove `uploads/`, which the phone does not
  have: keep deletions off in the sync app, or exclude that folder there.

### Look and motion

No rules or boxes around parts of the page: they are told apart by the space between them
and by three type roles (small-caps label, body, quiet secondary text). The only line is a
hairline on the pictures themselves, because a white screenshot on a white page has no edge.

Motion only where it answers the user: the Copy button and the drop overlay fade (150 ms),
the upload message eases in (200 ms), a pressed thumbnail or button gives by 2-3%. Nothing
moves on navigation or while typing. `prefers-reduced-motion` keeps the fades and drops the
movement.

## Access

Meant to sit behind a Cloudflare Access application, reached through a Cloudflare tunnel. Cloudflare signs the user in (Google or a mailed code) and adds
`Cf-Access-Jwt-Assertion` to each request.

- `web` checks that token on every route but `/health`: RS256 signature against
  `https://<ACCESS_TEAM>.cloudflareaccess.com/cdn-cgi/access/certs`, `aud` equal to
  `ACCESS_AUD`, issuer equal to the team URL, not expired, and `email` in `ACCESS_EMAILS`.
- It fails closed: without `ACCESS_TEAM`, `ACCESS_AUD` and `ACCESS_EMAILS` the app refuses
  to start, unless `SHOTS_AUTH=off`, meant for local use.
- The port is published on loopback only. The WebDAV port is published on the
  LAN address only, with its own user and password, and cannot be reached from the tunnel.

## Later, not now

Web pages and PDFs, tags, the PC as a second source, a Telegram note when the worker
stops, backups if the server ever becomes the only copy.
