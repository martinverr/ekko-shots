# ekko-shots: design

Find a screenshot, note or PDF again by typing words it contains.
The numbers in "OCR" come from `bench/` on this machine.

## Scope

- In: images (`.png`, `.jpg`, `.jpeg`, `.webp`), UTF-8 text/Markdown (`.txt`, `.md`), and
  text-layer PDFs (`.pdf`), Italian and English; search by text or title; matching lines
  outlined on images or highlighted in text items; 30-day trash; incremental backup of state.
- Out: OCR of scanned PDFs, PDF page previews or thumbnails, Markdown or HTML rendering, web
  pages, Office documents, encodings other than UTF-8, editing text items, tags, summaries,
  semantic search, accounts, an API.
- Everything runs on one machine. No image, text or PDF leaves it.
- The state database (trash tombstones and titles) is backed up nightly, incrementally. The
  original files (in the trash or not) are not backed up: the phone keeps its own originals, and
  the index can be rebuilt from the files without losing titles or trash.

## Pieces

One repo, four always-on containers plus a one-off backup service, three named volumes.

```
phone ── sync app ──> webdav ──> [originals] <── read/write (uploads + delete) ── web ──> tunnel + Access
                                        │                                           ▲  ▲
                                    read-only                                       │  │
                                        ▼                                           │  │
                                     worker ──> [index: sqlite + thumbs] ───────────┘  │
                                        │                                              │
                                    read-only ──> [state: sqlite] <── read/write ──────┘
                                                      ▲
                                                  read-only ── backup (nightly cron)
```

| Container | Does | Reachable from | originals | index | state |
|---|---|---|---|---|---|
| `webdav` (rclone) | receives the phone's Screenshots folder | LAN address only | read-write | none | none |
| `worker` | OCR, text/PDF extraction, thumbnails, index | nothing | read-only | read-write | read-write mount, opened `mode=ro` |
| `web` | search page, preview/viewer, uploads, trash sweep | loopback, then a tunnel | read-write (adds to `uploads/`, deletes purged/tombstoned files) | read-write mount, opened `mode=ro` | read-write |
| `backup` (one-off) | nightly incremental copy of `state.sqlite3` | nothing | none | none | read-write mount, opened `mode=ro` |

- `originals` keeps plain files with their own names. `worker` never moves, renames or deletes
  them; `web` is the only app container that deletes files (on "Delete forever", trash expiry,
  or synced-back tombstoned copies).
- The index follows `originals`: a new file is indexed, a changed file is indexed again, a
  removed file loses its row, lines, FTS entry and thumbnail.
- Guard: a scan that finds no file at all removes nothing. An empty mount must not wipe hours of
  OCR.
- `web` mounts `index` read-write and `worker`/`backup` mount `state` read-write only because
  SQLite WAL readers write the `-shm` file. They open those databases `mode=ro` and never write
  rows to them.

## Files

```
db.py        schema, versioned migrations for index and state, connections, ATTACH helper
text.py      fold() and loose(): the two normalisations used by index, titles and query
search.py    query -> items, visibility scopes, kind counts, and lines to match
ocr.py       image -> lines with boxes; tiling of tall captures
worker.py    scan loop: images, text, PDFs, tombstoned stubs, hash backfill, removals
access.py    Cloudflare Access token check
web.py       FastAPI app: routes, uploads, security headers
trash.py     30-day purge sweep, guarded file removal, state db helper
paths.py     originals, index and state roots
backup.py    incremental backup of state.sqlite3 with integrity check and dump fingerprint
templates/   Jinja2 (base.html, index.html, shot.html, macros.html, icons.svg)
static/      style.css, fonts/, and 11 vanilla ES modules under js/
tests/       pytest
e2e/         Playwright browser suite and screenshot diff against dev
docker/      Dockerfile: one image, used by web, worker and backup
bench/       OCR benchmark: pages, rendered screenshots, bench.py
```

## Database

SQLite, WAL, `BEGIN IMMEDIATE` for writes, `busy_timeout` 5000.

### Index database (`/index/shots.sqlite3`)

Written by `worker`, opened `mode=ro` by `web`. Can be rebuilt from `originals` at any time.

```sql
CREATE TABLE shots (
    id         INTEGER PRIMARY KEY,
    path       TEXT    NOT NULL UNIQUE,  -- relative to originals root, forward slashes
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,         -- size + mtime_ns unchanged = not indexed again
    taken_at   INTEGER NOT NULL,         -- unix seconds: from file name, else mtime
    width      INTEGER NOT NULL,         -- 0 for text, PDF and undecodable images
    height     INTEGER NOT NULL,         -- 0 for text, PDF and undecodable images
    indexed_at INTEGER NOT NULL,         -- 0 marks a stub for tombstoned content
    kind       TEXT    NOT NULL DEFAULT 'image',
    pages      INTEGER NOT NULL DEFAULT 0,   -- PDF page count, else 0
    sha256     TEXT    NOT NULL DEFAULT ''   -- content hash followed by tombstones and titles
);
CREATE INDEX shots_taken_at ON shots (taken_at DESC);
CREATE INDEX shots_sha256 ON shots (sha256);

CREATE TABLE lines (
    shot_id INTEGER NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
    seq     INTEGER NOT NULL,           -- reading order
    text    TEXT    NOT NULL,           -- as extracted
    x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL, h REAL NOT NULL,  -- 0..1 of image, 0 for text/PDF
    score   REAL    NOT NULL,           -- 1.0 for text/PDF
    PRIMARY KEY (shot_id, seq)
) WITHOUT ROWID;

-- rowid = shots.id. One row per item, lines joined by "\n".
CREATE VIRTUAL TABLE shots_fts USING fts5(folded, loose, tokenize='trigram');
```

An item with no text (or an undecodable image) still gets a `shots` row and an empty `shots_fts`
row. `taken_at`: the first `YYYYMMDD[-_]HHMMSS` in the file name (`Screenshot_20261127-010203.png`),
read as local time; otherwise the file's mtime.

### State database (`/state/state.sqlite3`)

Stored in its own named volume `state` because tombstones and titles are user data that must
survive an index rebuild. Migrated at `web` startup (`STATE_MIGRATIONS`), opened read-write per
write request in `web`, and attached read-only (`ATTACH DATABASE ... AS st`) on index read
connections.

```sql
CREATE TABLE deleted (
    sha256     TEXT    PRIMARY KEY,
    path       TEXT    NOT NULL,
    batch      TEXT    NOT NULL,
    deleted_at INTEGER NOT NULL,
    purged_at  INTEGER               -- NULL while in trash; set when permanently purged
);
CREATE INDEX deleted_batch ON deleted (batch);

CREATE TABLE titles (
    sha256 TEXT PRIMARY KEY,
    title  TEXT NOT NULL,
    folded TEXT NOT NULL
);
```

Three scopes in `search.py` (all queries alias `shots` as `s`):
- `VISIBLE`: `s.sha256 NOT IN (SELECT sha256 FROM st.deleted)` (main grid, search, titles, status).
- `IN_TRASH`: `EXISTS (SELECT 1 FROM st.deleted d WHERE d.sha256 = s.sha256 AND d.path = s.path AND d.purged_at IS NULL)` (trash grid and trash viewer; ignores synced-back duplicates at other paths).
- `SERVABLE`: `VISIBLE OR IN_TRASH` (`/file` and `/thumb`).

Backup: `backup.py` backs up `state.sqlite3` via SQLite's online backup API, resets the copy to
`journal_mode=DELETE` so it is self-contained, checks `PRAGMA integrity_check`, compares the
SHA-256 of its SQL dump (`iterdump()`) against the newest existing copy, and writes a new
`state-YYYYMMDD-HHMMSS.sqlite3` (mode `640`, keeping the newest 14) only when data changed.

## Text

- `fold(s)`: lowercase, NFKD, combining marks dropped, typographic apostrophes and quotes
  to ASCII. `Perché` -> `perche`.
- `loose(s)`: `fold`, then the pairs OCR confuses, each mapped to one form:
  `0`->`o`, `1 i | !`->`l`, `5 $`->`s`, `8`->`b`, `rn`->`m`, `vv`->`w`, `cl`->`d`.
  Applied the same way to the indexed text and to the query.

## Search

- The query is split on whitespace into terms. Every term must be in the item's text or its
  title, anywhere, as a piece of a word too (a mix across text and title matches). No operators,
  no quoting.
- Exact pass: each term against `folded` in `shots_fts` (quoted FTS5 `MATCH` for 3+ chars,
  `LIKE '%t%'` below 3 chars) **or** `folded LIKE '%t%'` on `st.titles`.
- Loose pass, only when the exact pass does not fill the page: the same with `loose(term)`
  against `loose` in `shots_fts`, while titles still match `fold(term)` only (titles are typed,
  not OCR'd). Loose results come after exact ones.
  No edit-distance check on loose hits yet; worth adding if false positives show up.
- Filters: optional `kind` (`image`, `text`, `pdf`) and `in=trash`.
- Order within a pass: `taken_at DESC, id DESC` on the main grid; `deleted_at DESC, id DESC` in
  the trash.
- Empty query: every item in scope, newest first (or most recently deleted first in the trash).
- Pages of 60, `?page=N`.
- Matching lines in the viewer: those whose `fold(text)` contains any folded term, or whose
  `loose(text)` contains any loose term (outlined with `<rect>` on images, wrapped in `<mark>`
  in text items).

## OCR

Images only. RapidOCR on ONNX Runtime, CPU, PP-OCRv6 multilingual models baked into the image at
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

1. Backfill `sha256` on any existing rows with an empty hash, and read all `sha256` values from
   `/state/state.sqlite3` (`mode=ro`; missing file = empty set).
2. Walk `originals`. Keep supported extensions (`.png .jpg .jpeg .webp`, `.txt .md`, `.pdf`),
   skip names starting with `.` and files modified in the last 10 seconds (still uploading).
3. New path, `size`/`mtime_ns` changed, or a stub (`indexed_at = 0`) whose hash is no longer
   tombstoned:
   - If the file's SHA-256 is in `deleted`: insert a stub row (`indexed_at = 0`, empty lines and
     FTS row, no thumbnail, no OCR) for new paths, or skip changed existing paths, until `web`
     unlinks the file.
   - Otherwise extract content and write `shots`, `lines`, `shots_fts` (and thumbnail for
     images, via temp file + `os.replace`) in one transaction:
     - Images: decode with OpenCV, OCR, 360 × up-to-800 WebP thumbnail cropped from the top.
       Undecodable image = `width = 0, height = 0`, no lines, no thumbnail.
     - Text (`.txt`, `.md`): UTF-8 (`errors="replace"`, BOM stripped), first 1 MB only, up to
       20 000 non-blank lines.
     - PDF (`.pdf`): text layer extracted with `pypdf` 7.2.0 (pure Python, no system libraries),
       first 300 pages, up to 20 000 non-blank lines. Encrypted PDFs are tried with an empty
       password; unparseable or locked PDFs store `pages = 0` and no lines (distinct from scanned
       PDFs, which store `pages > 0` and no lines).
4. Rows whose path is gone: delete row, lines, FTS row and thumbnail. Skipped when the walk found
   no file.

A pass reads at most 20 items, newest `st_mtime` first, then scans again without waiting: a
screenshot taken during a backlog is searchable in about a minute, not after the backlog.

## Web

FastAPI + Jinja2 server-rendered pages, plus 11 vanilla ES modules under `static/js/` with no
build step. React/Preact/Lit would add a Node build stage, client routing or dual renderers for
two pages; Alpine needs `unsafe-eval` or a CSP build. Markup lives in Jinja and `<template>`
elements (JS never writes `innerHTML` with data); grid events delegate on `main` so swapping
`#results` needs no re-binding.

| Module | Job |
|---|---|
| `lib.js` | `send()` JSON fetch, `refreshGrid()` `#results` swap, `announce()` live region, `stash()`/`unstash()`, `wait()`, `timer()`, `pausable()` auto-hide |
| `toast.js` | dock popover placement (`homeDock()`) and auto-hiding `toast()` |
| `rename.js` | inline title editor (`editTitle()`) shared by grid captions and viewer |
| `theme.js` | light/dark toggle backed by `theme` cookie |
| `add.js` | Add box popover, file picker, window drag-and-drop, clipboard paste |
| `tray.js` | XHR upload queue, `/status` polling, dock tray, `sessionStorage` resume |
| `grid.js` | hover actions, selection mode, bulk delete/restore/purge, undo handoff |
| `preview.js` | modal preview: fetch `/s/{id}` fragment, history entry, arrow keys, close and refresh after actions |
| `scrubber.js` | right-edge month scrubber, drag/jump, `--dock-h` clearance |
| `filters.js` | left-edge file-type/trash filter panel, dwell reveal, pinned drawer/scrim |
| `viewer.js` | copy text, inline rename, delete, restore, armed delete-forever, Esc/empty close |

| Route | Returns / Does |
|---|---|
| `GET /` `?q=&page=&kind=&in=` | search box, filter panel, month scrubber, uniform grid (or trash view with `in=trash`) |
| `GET /s/{id}` `?q=&kind=&in=` | standalone viewer (also fetched as a fragment for the modal preview); stage by kind, outlines/marks, actions |
| `GET /file/{id}` | original file for `SERVABLE` items: image inline, text/Markdown as `text/plain; charset=utf-8`, PDF as `attachment` |
| `GET /thumb/{id}` | thumbnail for `SERVABLE` images (404 for text, PDF or missing) |
| `POST /upload` | sniffs bytes, enforces per-kind size limits, restores or clears tombstones, stores under `uploads/`, returns JSON |
| `GET /status` `?path=…` | indexing state (`waiting`, `read`, `unreadable`) for 1 to 60 paths (`no-store`) |
| `POST /delete` | moves 1–200 `VISIBLE` items to the trash (`state.deleted`) and returns `{batch, deleted}` |
| `POST /restore` | restores `IN_TRASH` items by `ids` or `batch` (deletes unpurged tombstones) |
| `POST /purge` | unlinks `IN_TRASH` files via `remove_file` and sets `purged_at` |
| `POST /title/{id}` | sets, updates or clears a title (max 120 cleaned chars) keyed by `sha256` |
| `GET /health` | `ok`, no auth |

- Outlines on images are `<rect>` elements in an SVG laid over the image (`viewBox="0 0 1 1"`,
  `preserveAspectRatio="none"`): no inline styles, so the CSP stays strict.
- Headers on every response: `Content-Security-Policy: default-src 'none'; script-src 'self';
  connect-src 'self'; img-src 'self'; style-src 'self'; font-src 'self'; form-action 'self';
  base-uri 'none'; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex`.
- Cache headers: `private, max-age=86400` on `/file/*` and `/thumb/*`; `private, no-cache` on
  `/static/*` (revalidated by ETag); `no-store` on HTML pages and JSON endpoints.
- Non-GET requests must carry an `Origin` equal to `Host`; JSON endpoints also enforce
  `Content-Type: application/json` (415 otherwise) so cross-site forms cannot reach them.
- File paths come from the database by id, never from the request.

### Trash, purge and sweep

- `POST /delete` writes a tombstone in `state.deleted` (`purged_at IS NULL`) with a shared
  32-hex `batch`. Files stay in place, so restoring brings them back immediately with the same
  id. Deleting gives a 10-second Undo toast (`POST /restore` by `batch`).
- Items in the trash (`/?in=trash`) stay for 30 days (`TRASH_SECONDS = 30 * 86400`), sorted
  newest deleted first, showing days left (or user title). No confirmation dialogs: "Delete
  forever" (`POST /purge`) arms on the first click (red "Delete forever?" for 4 s) and runs on
  the second.
- `web` runs `sweep()` in a daemon thread at startup and every 60 s (`web` is the only app
  container that deletes files):
  - Removes files whose tombstone is older than 30 days (re-checking path containment and SHA-256
    via `remove_file`) and sets `purged_at`.
  - Removes synced-back or duplicate copies matching `state.deleted` (`purged_at IS NOT NULL` or
    `s.path != d.path`). While the item is in the trash, a copy at another path goes only if the
    trashed original still holds those bytes; if the trashed file has vanished, the copy is kept,
    so one copy always lives out the 30 days.
- Permanent tombstones (`purged_at` set) stay forever so WebDAV re-uploads of deleted content are
  stubbed by `worker` and unlinked by `web` within a minute.
- Deliberate browser uploads (`POST /upload`) of tombstoned bytes delete the tombstone: if still
  in the trash on disk, the original returns in place (`200`, `restored: true`) without storing
  a second copy; if already purged, the tombstone clears and the upload is stored normally.

### Titles

- "Rename" sets a title in `state.titles` keyed by `sha256` instead of renaming the file, because
  renaming on disk would make phone sync re-upload the old name and would lose the `taken_at`
  timestamp in the filename. Titles survive index rebuilds and re-syncs.
- Cleaned before saving: whitespace collapsed, Unicode control characters (`Cc`) dropped, up to
  120 characters; an empty string deletes the title row.

### Adding, tray and paste

- The top-bar icon opens a native `popover` Add box (`#add-box`). Dragging files anywhere over
  the window opens and highlights it; dropping uploads them.
- On the home page, `paste` (outside text inputs) uploads pasted image files (renamed
  `pasted-YYYYMMDD-HHMMSS.<ext>` so `taken_at` works) or non-blank `text/plain` (saved as
  `pasted-YYYYMMDD-HHMMSS.txt`, max 1 MB).
- `POST /upload` streams up to 50 MB and detects kind from bytes: PNG/JPEG/WebP magic -> image
  (max 25 MB), `%PDF-` -> `.pdf` (max 50 MB), valid UTF-8 with no NUL byte -> `.md` or `.txt`
  (max 1 MB). Stored under `uploads/` at a path absent from both disk and the index so `/status`
  maps one path to one upload. Written via a dotfile and renamed when complete.
- `tray.js` uploads one file at a time via `XMLHttpRequest` for progress, warns on `beforeunload`
  while uploading, polls `/status` every 2 s (up to 15 min -> `"Not read yet"`), resumes
  in-flight reads across navigations via `sessionStorage["shots.reading"]`, refreshes the grid
  on the unfiltered first page when rows finish, and auto-hides 6 s after settling with no
  errors.

### Preview, selection, filter bar and scrubber

- **Preview**: plain left-click on a cell fetches `/s/<id>` and displays its `main.viewer` inside
  a modal `<dialog id="preview">` (`history.pushState`), preserving grid scroll and search. Esc,
  the close icon, clicking empty space around the stage/text, or browser Back closes it
  (`history.back()`); ArrowLeft/ArrowRight step through neighbours on the page (`replaceState`).
  Reloading or middle-clicking opens the standalone `/s/<id>` page, which works without JS.
- **Selection mode**: entered from a cell's bin button or touch long-press (`contextmenu`). Check
  badges appear top-left over a subtle dark top gradient; picked cells shrink to `0.9` on
  `--accent-soft`. A bulk bar in the dock offers Select all and Delete (or Restore and armed
  Delete forever in the trash). `history.pushState` lets browser Back leave selection mode
  before leaving the page.
- **Left-edge filter bar**: lists All, Images, Text, PDF and Trash (with archive counts when `q`
  is empty). On pointer devices, hovering within 32 px of the left edge for 80 ms slides it in
  (closing 400 ms after leaving the panel + 48 px margin); disabled during selection mode,
  preview or mouse drag. On touch or keyboard, the top-bar filter button/chip opens it pinned
  (with a backdrop scrim on touch/narrow screens).
- **Right-edge month scrubber**: shown on the main grid (not in Trash) when a page has at least
  two month headings or is taller than twice the viewport; hides the native scrollbar on desktop
  when active. Scrolling shows the accent thumb and current month bubble (hiding after 1 s);
  moving the pointer within 72 px of the right edge also reveals month jump pills. Ends above
  the dock using `--dock-h` measured by `ResizeObserver`.

### Look and motion

- Colour tokens in `light-dark()` pairs; a cookie (`theme=light|dark`) lets the server
  render `data-theme` on `<html>` with no flash and no inline script (follows system when unset).
  One blue accent for actions, focus, selection and progress; green and red only for done and
  error/delete; cool grey surfaces. Parts are told apart by spacing and three type roles (label,
  body, quiet secondary), with a 1 px hairline on tiles.
- Uniform 9:16 tiles cropped from the top (`object-fit: cover; object-position: top`); text tiles
  show the first 600 chars with a bottom fade mask; PDF tiles show an icon and page count. Icons
  come from one inline Lucide SVG sprite (`templates/icons.svg`, ISC); icon-only buttons carry
  matching `aria-label` and `data-tip` tooltips (500 ms hover delay, immediate on keyboard
  focus). Floating layers (dock bar/toast/tray, Add box, filter panel, scrubber labels) sit on
  `--float` with `--shadow-float`; only the sticky top bar uses `backdrop-filter: blur(16px)`.
- Motion stays within 240 ms (`--ease-out` and `--ease-drawer`): pointer hover lift `1.03`
  (200 ms), press `0.98`/`0.97` (140 ms), selection shrink `0.9` (200 ms), floating enter/exit
  with `@starting-style` and `allow-discrete` (240 ms / 150 ms), Add box scale from top-right
  (180 ms / 120 ms), preview fade + `0.98` scale (180 ms / 120 ms), filter panel slide
  (240 ms / 180 ms), scrubber fade/slide (200 ms / 150 ms), arriving/leaving cell fades
  (240 ms / 160 ms), copy icon swap (150 ms), and spinner rotation. `prefers-reduced-motion`
  keeps opacity fades, drops movement/scaling, and pulses the spinner instead of rotating. No
  theme colour fade, no grid stagger on load, no sibling reflow on delete, no tray collapse
  height animation, no scrubber thumb easing, and no `will-change`.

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

OCR of scanned PDFs, PDF page previews, web pages, tags, the PC as a second source, a
notification when the worker stops, backups of original files if the server ever becomes the only copy.
