# ekko-shots

Find a screenshot, note or PDF again by typing words it contains.

A phone's sync app uploads its Screenshots folder over WebDAV; a worker extracts text locally
(no cloud) from images (`.png`, `.jpg`, `.jpeg`, `.webp`), UTF-8 text/Markdown
(`.txt`, `.md`) and text-layer PDFs (`.pdf`). Items can also be added from the browser via the
Add box (`+`), by dropping files on the page, or by pasting images or text with `Ctrl+V`. A web
page searches everything, outlines or marks matching lines, lets you rename items with titles,
filter by type, and move unwanted items to a 30-day trash.

- Why it is built this way: [docs/DESIGN.md](docs/DESIGN.md)
- How fast and how accurate the OCR is: [bench/RESULTS.md](bench/RESULTS.md)

## Running it

Docker and one machine are enough; the OCR models are baked into the image, nothing is downloaded at
run time.

```
cp .env.example .env            # WebDAV user and password, and how web checks who is signing in
docker compose up -d --build    # web on http://127.0.0.1:8097, WebDAV on 127.0.0.1:5245
docker compose logs -f worker   # one line per item read
```

- **Sign-in.** `web` verifies Cloudflare Access's signed token on every request (`ACCESS_TEAM`,
  `ACCESS_AUD`, `ACCESS_EMAILS`) and refuses to start without them. Behind a different proxy that
  signs people in, or for a quick local try, set `SHOTS_AUTH=off` and keep the port on loopback.
- **Phone.** Any app that mirrors a folder to WebDAV works (FolderSync on Android, for example).
  Set `WEBDAV_BIND` to the machine's LAN address so the phone can reach it at home; keep it off the
  internet.
- **Backups.** `docker compose run --rm backup` copies the state database (titles, trash) into
  `./backups` when it changed, keeping 14 copies; run it from cron. The original files are not
  backed up: the phone keeps them, and the index is rebuilt from them.

Mine runs on a small always-on PC, reached through a Cloudflare tunnel with an Access application
in front, with the phone syncing over WebDAV on the home network.

## Searching

Type one or more words. Every word must appear in the item's text or its user-set title (a mix
across text and title works); accents and capitals do not matter (`perche` finds `Perché`). When
few items match exactly, look-alike OCR readings are tried too (`0`/`o`, `1`/`l`/`i`, `rn`/`m`),
while titles still match exact folded characters.

Use the left-edge filter panel (or the top-bar Filter button) to narrow by **All**, **Images**,
**Text**, **PDF**, or open the **Trash**.

## Adding and deleting

- **Add**: click the `+` icon in the top bar, drag files onto the window, or press `Ctrl+V` on
  the home page with an image or plain text in the clipboard. An upload tray at the bottom right
  tracks upload progress and indexing status; on the unfiltered first page new items drop into
the grid when ready, elsewhere each row links to its item.
- **Delete**: click the bin icon on a tile (or long-press on touch) to enter selection mode and
  delete one or more items, or delete from the viewer. Deleted items move to the **Trash** for
  30 days (with a 10-second Undo toast) and are purged after a month. Inside the Trash you can
  restore items or click **Delete forever** twice within 4 seconds to unlink the file at once.

## Code

| File / Folder | Does |
|---|---|
| `worker.py` | watches `originals`, indexes images/text/PDFs, stubs tombstoned content, forgets missing paths |
| `ocr.py` | image to lines of text with their boxes; cuts scrolling captures into tiles |
| `search.py`, `text.py` | the query, visibility/trash scopes, kind counts, and the two text normalisations |
| `web.py`, `templates/`, `static/style.css` | FastAPI app, Jinja2 pages, theme tokens and motion |
| `trash.py`, `paths.py` | 30-day purge sweep and guarded file removal; the three volume roots |
| `static/js/lib.js` | JSON fetch helper, `#results` grid refresh, announcements, storage/timer/auto-hide helpers |
| `static/js/toast.js` | dock popover placement and auto-hiding toast |
| `static/js/rename.js` | inline title editor shared by grid captions and the viewer |
| `static/js/theme.js` | light/dark theme toggle backed by the `theme` cookie |
| `static/js/add.js` | Add box popover, file picker, window drag-and-drop, clipboard paste |
| `static/js/tray.js` | XHR upload queue, `/status` polling, dock tray, `sessionStorage` resume |
| `static/js/grid.js` | cell actions, selection mode, bulk delete/restore/purge, undo handoff |
| `static/js/preview.js` | modal preview: open/close with history, arrow keys, actions inside it |
| `static/js/scrubber.js` | right-edge month scrubber and dock clearance |
| `static/js/filters.js` | left-edge filter panel, edge dwell reveal, pinned drawer/scrim |
| `static/js/viewer.js` | copy text, inline rename, delete, restore, armed delete-forever, Esc/empty close |
| `access.py` | checks Cloudflare Access's signed token on every request |
| `db.py` | SQLite schema and migrations for the index and state databases |
| `backup.py` | incremental backup of `state.sqlite3` (integrity check, dump fingerprint, keeps 14) |
| `e2e/` | browser suite and before/after screenshot diff against a throwaway dev stack (see `e2e/README.md`) |

One Docker image runs `python worker.py`, `uvicorn web:app`, and `python backup.py`; `compose.yaml` wires them up.

## Tests

`./run-tests.sh` builds the image and runs pytest inside it, with the network off. The browser suite
in `e2e/` drives a real Chromium against a throwaway stack.
