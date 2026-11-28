"""FastAPI application for searching and viewing screenshots."""

from contextlib import asynccontextmanager
from datetime import datetime
import hashlib
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from urllib.parse import quote, unquote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, model_validator

import access
import db
import paths
import search
import text
from trash import TRASH_SECONDS, _sweep_loop, remove_file, same_file, state_db

MAX_UPLOAD = {
    "image": 25 * 1024 * 1024,
    "pdf": 50 * 1024 * 1024,
    "text": 1024 * 1024,
}
VALID_KINDS = ("image", "text", "pdf")
FILTERS = (
    ("all", "All", "layout-grid"),
    ("image", "Images", "image"),
    ("text", "Text", "text"),
    ("pdf", "PDF", "file-text"),
    ("trash", "Trash", "trash"),
)
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Migrate the state database on startup and run the periodic trash sweep."""
    paths.STATE.mkdir(parents=True, exist_ok=True)
    with state_db() as st:
        db.migrate(st, db.STATE_MIGRATIONS)
    stop = threading.Event()
    thread = threading.Thread(target=_sweep_loop, args=(stop,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
# mount static files before routes
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self'; style-src 'self'; font-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
}


def image_suffix(head: bytes) -> str | None:
    """The extension the first bytes of a file call for, None when it is not an image we read."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def format_datetime(ts: int) -> str:
    """27 Nov 2026, 01:02"""
    return f"{datetime.fromtimestamp(ts):%-d %b %Y, %H:%M}"


@app.middleware("http")
async def gate_and_headers(request: Request, call_next):
    """Check Cloudflare Access token and attach security headers."""
    allowed = request.url.path == "/health" or access.email(request.headers.get("cf-access-jwt-assertion"))
    # a page on another site must not be able to make the browser add files here
    if request.method not in ("GET", "HEAD"):
        allowed = allowed and urlsplit(request.headers.get("origin", "")).netloc == request.headers.get("host")
    if not allowed:
        resp = PlainTextResponse("Forbidden", status_code=403)
        for k, v in SECURITY_HEADERS.items():
            resp.headers[k] = v
        resp.headers["Cache-Control"] = "no-store"
        return resp

    resp = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        resp.headers[k] = v
    if "cache-control" not in resp.headers:
        if request.url.path.startswith("/static/") and resp.status_code < 400:
            resp.headers["Cache-Control"] = "private, no-cache"
        else:
            resp.headers["Cache-Control"] = "no-store"
    return resp


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Render HTTP errors as plain text responses."""
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


def get_db():
    """Provide a read-only database connection per request."""
    try:
        conn = db.connect(str(paths.INDEX / "shots.sqlite3"), readonly=True)
    except sqlite3.OperationalError:
        raise HTTPException(status_code=503, detail="The index is not ready yet")
    try:
        db.attach_state(conn, str(paths.STATE / "state.sqlite3"))
    except sqlite3.OperationalError:
        conn.close()
        raise HTTPException(status_code=503, detail="The index is not ready yet")
    try:
        yield conn
    finally:
        conn.close()


def require_json(request: Request) -> None:
    """Reject non-JSON write requests so cross-site forms cannot reach them."""
    ct = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ct != "application/json":
        raise HTTPException(status_code=415, detail="Unsupported Media Type")


class TitleBody(BaseModel):
    """JSON payload for setting or clearing an item title."""

    title: str = Field(max_length=500)


class IdsBody(BaseModel):
    """JSON payload carrying a non-empty list of item IDs."""

    ids: list[int] = Field(min_length=1, max_length=200)


class RestoreBody(BaseModel):
    """JSON payload for restoring trashed items by ID list or undo batch."""

    ids: list[int] | None = Field(default=None, min_length=1, max_length=200)
    batch: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

    @model_validator(mode="after")
    def check_one_of(self):
        if (self.ids is None) == (self.batch is None):
            raise ValueError("Specify either ids or batch")
        return self


def clean_kind(kind: str) -> str | None:
    """Return kind if it is one of the known item kinds, else None."""
    return kind if kind in VALID_KINDS else None


def page_url(q: str = "", kind: str | None = None, trash: bool = False, page: int | None = None) -> str:
    """Build a grid URL preserving active search, kind, and trash parameters."""
    params: list[tuple[str, str]] = []
    if page is not None:
        params.append(("page", str(page)))
    if trash:
        params.append(("in", "trash"))
    if kind:
        params.append(("kind", kind))
    if q:
        params.append(("q", q))
    return f"/?{urlencode(params)}" if params else "/"


def shot_fallback(conn: sqlite3.Connection, row: sqlite3.Row, first_line: str | None = None) -> str:
    """Default caption when a shot has no user title."""
    kind = row["kind"]
    if kind == "text":
        if first_line is None:
            first = conn.execute(
                "SELECT text FROM lines WHERE shot_id = ? ORDER BY seq LIMIT 1",
                (row["id"],),
            ).fetchone()
            first_line = first["text"] if first else ""
        return first_line or Path(row["path"]).name
    if kind == "pdf":
        return Path(row["path"]).name
    return f"{datetime.fromtimestamp(row['taken_at']):%-d %b, %H:%M}"


@app.get("/health", response_class=PlainTextResponse)
def health():
    """Health check endpoint reachable without authentication."""
    return "ok"


@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    q: str = Query(default="", max_length=200),
    page: int = 1,
    kind: str = "",
    in_: str = Query(default="", alias="in"),
    conn=Depends(get_db),
):
    """Search screenshots or browse newest captures."""
    if page < 1:
        page = 1
    kind_val = clean_kind(kind)
    trash = in_ == "trash"
    found_shots, has_more = search.find(conn, q, page, kind=kind_val, trash=trash)
    base = page_url(q, kind_val, trash)
    qs = "" if base == "/" else base[1:]
    now = time.time()
    items = []
    months = []
    seen_months: set[str] = set()
    for row in found_shots:
        w = row["width"]
        h = row["height"]
        row_kind = row["kind"]
        pages = row["pages"]
        fn = Path(row["path"]).name
        thumb_w = min(w, 360) if w > 0 else 0
        thumb_h = min(800, round(h * thumb_w / w)) if w > 0 else 0
        dt = datetime.fromtimestamp(row["taken_at"])

        preview = ""
        first_line = ""
        if row_kind == "text":
            text_rows = conn.execute(
                "SELECT text FROM lines WHERE shot_id = ? ORDER BY seq LIMIT 300",
                (row["id"],),
            ).fetchall()
            if text_rows:
                first_line = text_rows[0]["text"]
                preview = "\n".join(r["text"] for r in text_rows)[:600]

        days_left = None
        if trash:
            days_left = math.ceil((row["deleted_at"] + TRASH_SECONDS - now) / 86400)
            fallback = "Last day" if days_left <= 1 else f"{days_left} days left"
        elif q:
            matches = search.matching_lines(conn, row["id"], q)
            fallback = matches[0]["text"] if matches else shot_fallback(conn, row, first_line)
        else:
            fallback = shot_fallback(conn, row, first_line)

        title = row["title"] or ""
        month_id = f"m-{dt:%Y-%m}"
        if not trash and month_id not in seen_months:
            seen_months.add(month_id)
            months.append({"id": month_id, "short": f"{dt:%b %Y}"})
        items.append({
            "id": row["id"],
            "filename": fn,
            "kind": row_kind,
            "pages": pages,
            "preview": preview,
            "width": w,
            "height": h,
            "thumb_w": thumb_w,
            "thumb_h": thumb_h,
            "title": title,
            "caption": title or fallback,
            "fallback": fallback,
            "days_left": days_left,
            "href": f"/s/{row['id']}{qs}",
            "month": f"{dt:%B %Y}",
            "month_id": month_id,
        })

    newer_url = page_url(q, kind_val, trash, page - 1) if page > 1 else None
    older_url = page_url(q, kind_val, trash, page + 1) if has_more else None

    counts = search.kind_counts(conn) if not q else None
    filters = [
        {
            "key": key,
            "label": label,
            "icon": icon,
            "href": page_url(q) if key == "all" else page_url(q, kind_val, not trash) if key == "trash" else page_url(q, key, trash),
            "count": counts[key] if counts is not None else None,
            "active": (kind_val is None and not trash) if key == "all" else trash if key == "trash" else kind_val == key,
        }
        for key, label, icon in FILTERS
    ]
    # trash is last, so reversing gives it precedence on the chip
    active_filter = next((f for f in reversed(filters) if f["active"] and f["key"] != "all"), None)

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "q": q,
            "kind": kind_val,
            "trash": trash,
            "filters": filters,
            "active_filter": active_filter,
            "months": months,
            "shots": items,
            "newer_url": newer_url,
            "older_url": older_url,
        },
    )


@app.get("/s/{shot_id}", response_class=HTMLResponse)
def view_shot(
    shot_id: int,
    request: Request,
    q: str = Query(default="", max_length=200),
    kind: str = "",
    in_: str = Query(default="", alias="in"),
    conn=Depends(get_db),
):
    """View a single item with highlighted query matches."""
    kind_val = clean_kind(kind)
    trash = in_ == "trash"
    scope = search.IN_TRASH if trash else search.VISIBLE
    shot = conn.execute(
        f"""
        SELECT s.id, s.path, s.taken_at, s.width, s.height, s.kind, s.pages, t.title
        FROM shots s
        LEFT JOIN st.titles t ON t.sha256 = s.sha256
        WHERE s.id = ? AND {scope}
        """,
        (shot_id,),
    ).fetchone()
    if shot is None:
        raise HTTPException(status_code=404, detail="Not Found")

    matching = search.matching_lines(conn, shot_id, q) if q else []
    rects = (
        [
            {
                "x": f"{row['x']:.5f}",
                "y": f"{row['y']:.5f}",
                "width": f"{row['w']:.5f}",
                "height": f"{row['h']:.5f}",
            }
            for row in matching
        ]
        if shot["kind"] == "image"
        else []
    )

    line_rows = conn.execute(
        "SELECT seq, text FROM lines WHERE shot_id = ? ORDER BY seq",
        (shot_id,),
    ).fetchall()
    all_lines = [r["text"] for r in line_rows]
    matched_seqs = {row["seq"] for row in matching}
    text_lines = [{"text": r["text"], "match": r["seq"] in matched_seqs} for r in line_rows]

    back_url = page_url(q, kind_val, trash)
    fn = Path(shot["path"]).name
    shot_data = {
        "id": shot["id"],
        "filename": fn,
        "kind": shot["kind"],
        "pages": shot["pages"],
        "width": shot["width"],
        "height": shot["height"],
        "title": shot["title"] or "",
        "formatted_time": format_datetime(shot["taken_at"]),
    }

    return templates.TemplateResponse(
        request,
        "shot.html",
        {
            "q": q,
            "trash": trash,
            "shot": shot_data,
            "rects": rects,
            "all_lines": all_lines,
            "text_lines": text_lines,
            "back_url": back_url,
        },
    )


@app.get("/file/{shot_id}")
def get_file(shot_id: int, conn=Depends(get_db)):
    """Serve the original file with content type and disposition per kind."""
    row = conn.execute(
        f"SELECT s.path, s.kind FROM shots s WHERE s.id = ? AND {search.SERVABLE}",
        (shot_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")

    file_path = paths.resolve_original(row["path"])
    if file_path is None:
        raise HTTPException(status_code=404, detail="Not Found")

    headers = {"Cache-Control": "private, max-age=86400"}
    row_kind = row["kind"]
    if row_kind == "pdf":
        media_type = "application/pdf"
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(file_path.name)}"
    elif row_kind == "text":
        media_type = "text/plain; charset=utf-8"
    else:
        media_type = IMAGE_TYPES.get(file_path.suffix.lower(), "application/octet-stream")

    return FileResponse(file_path, media_type=media_type, headers=headers)


@app.get("/thumb/{shot_id}")
def get_thumb(shot_id: int, conn=Depends(get_db)):
    """Serve the generated webp thumbnail."""
    row = conn.execute(
        f"SELECT s.kind FROM shots s WHERE s.id = ? AND {search.SERVABLE}",
        (shot_id,),
    ).fetchone()
    thumb_path = paths.INDEX / "thumbs" / f"{shot_id}.webp"
    if row is None or row["kind"] != "image" or not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(thumb_path, headers={"Cache-Control": "private, max-age=86400"})


@app.post("/delete", dependencies=[Depends(require_json)])
def delete_shots(body: IdsBody, conn=Depends(get_db)):
    """Move visible items to the trash by recording tombstones in the state database."""
    placeholders = ",".join("?" * len(body.ids))
    rows = conn.execute(
        f"SELECT s.id, s.path, s.sha256 FROM shots s WHERE s.id IN ({placeholders}) AND {search.VISIBLE}",
        body.ids,
    ).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="Not Found")
    if any(not row["sha256"] for row in rows):
        raise HTTPException(status_code=503, detail="Still indexing, try again in a minute")

    batch = secrets.token_hex(16)
    now = int(time.time())
    with state_db() as st, db.write(st):
        st.executemany(
            "INSERT OR IGNORE INTO deleted (sha256, path, batch, deleted_at) VALUES (?, ?, ?, ?)",
            [(row["sha256"], row["path"], batch, now) for row in rows],
        )
    return {"batch": batch, "deleted": [row["id"] for row in rows]}


@app.post("/restore", dependencies=[Depends(require_json)])
def restore_shots(body: RestoreBody, conn=Depends(get_db)):
    """Restore trashed items by ID list or undo batch."""
    if body.ids is not None:
        placeholders = ",".join("?" * len(body.ids))
        rows = conn.execute(
            f"SELECT DISTINCT s.sha256 FROM shots s WHERE s.id IN ({placeholders}) AND {search.IN_TRASH}",
            body.ids,
        ).fetchall()
        shas = [row["sha256"] for row in rows]
        if not shas:
            raise HTTPException(status_code=404, detail="Nothing to restore")
        sha_placeholders = ",".join("?" * len(shas))
        where, params = f"sha256 IN ({sha_placeholders})", shas
    else:
        where, params = "batch = ?", (body.batch,)

    with state_db() as st, db.write(st):
        restored = st.execute(
            f"DELETE FROM deleted WHERE {where} AND purged_at IS NULL",
            params,
        ).rowcount
    if restored == 0:
        raise HTTPException(status_code=404, detail="Nothing to restore")
    return {"restored": restored}


@app.post("/purge", dependencies=[Depends(require_json)])
def purge_shots(body: IdsBody, conn=Depends(get_db)):
    """Permanently delete trashed items and unlink their files."""
    placeholders = ",".join("?" * len(body.ids))
    rows = conn.execute(
        f"SELECT s.path, s.sha256 FROM shots s WHERE s.id IN ({placeholders}) AND {search.IN_TRASH}",
        body.ids,
    ).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="Not Found")

    now = int(time.time())
    for row in rows:
        remove_file(row["path"], row["sha256"])

    with state_db() as st, db.write(st):
        st.executemany(
            "UPDATE deleted SET purged_at = ? WHERE sha256 = ? AND purged_at IS NULL",
            [(now, row["sha256"]) for row in rows],
        )
    return {"purged": len(rows)}


@app.post("/title/{shot_id}", dependencies=[Depends(require_json)])
def set_title(shot_id: int, body: TitleBody, conn=Depends(get_db)):
    """Set, update, or clear a title stored against the item's content hash."""
    # spaces first, then only true control characters: format characters like the emoji joiner stay
    clean = "".join(c for c in " ".join(body.title.split()) if unicodedata.category(c) != "Cc")
    if len(clean) > 120:
        raise HTTPException(status_code=400, detail="Title too long")

    row = conn.execute(
        f"SELECT s.id, s.path, s.taken_at, s.kind, s.sha256 FROM shots s WHERE s.id = ? AND {search.VISIBLE}",
        (shot_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")
    if not row["sha256"]:
        raise HTTPException(status_code=503, detail="Still indexing, try again in a minute")

    with state_db() as st, db.write(st):
        if not clean:
            st.execute("DELETE FROM titles WHERE sha256 = ?", (row["sha256"],))
        else:
            st.execute(
                """
                INSERT INTO titles (sha256, title, folded) VALUES (?, ?, ?)
                ON CONFLICT(sha256) DO UPDATE SET title = excluded.title, folded = excluded.folded
                """,
                (row["sha256"], clean, text.fold(clean)),
            )

    return {"title": clean, "caption": clean or shot_fallback(conn, row)}


def detect_upload(body: bytes, filename: str) -> tuple[str, str] | None:
    """Decide item kind and stored extension from uploaded bytes, never from headers."""
    if not body:
        return None
    img_ext = image_suffix(body[:12])
    if img_ext is not None:
        return "image", img_ext
    if body.startswith(b"%PDF-"):
        return "pdf", ".pdf"
    if b"\x00" in body:
        return None
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    ext = ".md" if Path(filename.replace("\\", "/")).suffix.lower() == ".md" else ".txt"
    return "text", ext


def _path_in_index(conn: sqlite3.Connection, rel: str) -> bool:
    """Return True if the index already holds a row for rel."""
    try:
        return conn.execute("SELECT 1 FROM shots WHERE path = ?", (rel,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


@app.get("/status")
def upload_status(path: list[str] = Query(default=[]), conn=Depends(get_db)):
    """Return indexing state for up to 60 uploaded paths in request order."""
    if not 1 <= len(path) <= 60 or any(len(p) > 300 for p in path):
        raise HTTPException(status_code=400, detail="Invalid paths")

    unique = list(dict.fromkeys(path))
    placeholders = ",".join("?" * len(unique))
    rows = conn.execute(
        f"""
        SELECT s.id, s.path, s.kind, s.width, s.pages,
               (SELECT COUNT(*) FROM lines l WHERE l.shot_id = s.id) AS line_count
        FROM shots s
        WHERE s.path IN ({placeholders}) AND {search.VISIBLE}
        """,
        unique,
    ).fetchall()
    by_path = {row["path"]: row for row in rows}

    items = []
    for p in path:
        row = by_path.get(p)
        if row is None:
            items.append({"path": p, "state": "waiting"})
        elif (row["kind"] == "image" and row["width"] == 0) or (row["kind"] == "pdf" and row["pages"] == 0):
            items.append({"path": p, "state": "unreadable", "id": row["id"]})
        else:
            items.append({
                "path": p,
                "state": "read",
                "id": row["id"],
                "kind": row["kind"],
                "lines": row["line_count"],
            })
    return {"items": items}


@app.post("/upload", status_code=201)
async def upload(request: Request):
    """Add one image, PDF or text file from the browser; the worker indexes it."""
    stream_limit = max(MAX_UPLOAD.values())
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > stream_limit:
            raise HTTPException(status_code=413, detail="Too large")
    raw = bytes(body)
    raw_name = unquote(request.headers.get("x-filename", ""))
    detected = detect_upload(raw, raw_name)
    if detected is None:
        raise HTTPException(status_code=400, detail="Not an image, PDF or text file")
    kind, suffix = detected
    if len(raw) > MAX_UPLOAD[kind]:
        raise HTTPException(status_code=413, detail="Too large")

    digest = hashlib.sha256(raw).hexdigest()
    state_path = paths.STATE / "state.sqlite3"
    if state_path.is_file():
        with state_db() as st:
            tomb = st.execute(
                "SELECT path, purged_at FROM deleted WHERE sha256 = ?",
                (digest,),
            ).fetchone()
            if tomb is not None:
                restoring = tomb["purged_at"] is None and same_file(tomb["path"], digest) is not None
                with db.write(st):
                    st.execute("DELETE FROM deleted WHERE sha256 = ?", (digest,))
                if restoring:
                    return JSONResponse(
                        {
                            "name": Path(tomb["path"]).name,
                            "path": tomb["path"],
                            "kind": kind,
                            "restored": True,
                        },
                        status_code=200,
                    )

    # the name is only a label: no folders, no odd characters, the extension the content calls for
    stem = Path(raw_name.replace("\\", "/")).stem
    stem = re.sub(r"[^\w .-]", "_", stem).strip(" .")[:100] or "screenshot"
    folder = paths.ORIGINALS / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    rel = f"uploads/{stem}{suffix}"
    target, n = paths.ORIGINALS / rel, 1
    index_path = paths.INDEX / "shots.sqlite3"
    idx_conn = db.connect(str(index_path), readonly=True) if index_path.is_file() else None
    try:
        # skip paths already in the index too so /status by path always refers to one upload
        while target.exists() or (idx_conn is not None and _path_in_index(idx_conn, rel)):
            n += 1
            rel = f"uploads/{stem}-{n}{suffix}"
            target = paths.ORIGINALS / rel
    finally:
        if idx_conn is not None:
            idx_conn.close()
    # a dot name until it is complete: the worker skips those
    part = folder / f".{secrets.token_hex(8)}.part"
    part.write_bytes(raw)
    os.replace(part, target)
    return JSONResponse(
        {
            "name": target.name,
            "path": rel,
            "kind": kind,
            "restored": False,
        },
        status_code=201,
    )
