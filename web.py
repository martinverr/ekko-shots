"""FastAPI application for searching and viewing screenshots."""

from contextlib import asynccontextmanager
from datetime import datetime
import os
from pathlib import Path
import re
import secrets
import sqlite3
import unicodedata
from urllib.parse import quote_plus, unquote, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

import access
import db
import search
import text

ORIGINALS = Path(os.environ.get("SHOTS_ORIGINALS", "/originals"))
INDEX = Path(os.environ.get("SHOTS_INDEX", "/index"))
STATE = Path(os.environ.get("SHOTS_STATE", "/state"))
MAX_UPLOAD = 25 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Migrate the state database on startup."""
    STATE.mkdir(parents=True, exist_ok=True)
    state_conn = db.connect(str(STATE / "state.sqlite3"))
    try:
        db.migrate(state_conn, db.STATE_MIGRATIONS)
    finally:
        state_conn.close()
    yield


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


def format_date(ts: int) -> str:
    """27 Nov 2026, local time; the image has no locale, so months are English."""
    return f"{datetime.fromtimestamp(ts):%-d %b %Y}"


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
        conn = db.connect(str(INDEX / "shots.sqlite3"), readonly=True)
    except sqlite3.OperationalError:
        raise HTTPException(status_code=503, detail="The index is not ready yet")
    try:
        db.attach_state(conn, str(STATE / "state.sqlite3"))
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
    conn=Depends(get_db),
):
    """Search screenshots or browse newest captures."""
    if page < 1:
        page = 1
    found_shots, has_more = search.find(conn, q, page)
    items = []
    for row in found_shots:
        w = row["width"]
        h = row["height"]
        kind = row["kind"]
        pages = row["pages"]
        fn = Path(row["path"]).name
        thumb_w = min(w, 360) if w > 0 else 0
        thumb_h = min(800, round(h * thumb_w / w)) if w > 0 else 0
        dt = datetime.fromtimestamp(row["taken_at"])

        preview = ""
        first_line = ""
        if kind == "text":
            text_rows = conn.execute(
                "SELECT text FROM lines WHERE shot_id = ? ORDER BY seq LIMIT 300",
                (row["id"],),
            ).fetchall()
            if text_rows:
                first_line = text_rows[0]["text"]
                preview = "\n".join(r["text"] for r in text_rows)[:600]

        if q:
            matches = search.matching_lines(conn, row["id"], q)
            if matches:
                fallback = matches[0]["text"]
            elif kind == "text":
                fallback = first_line or fn
            elif kind == "pdf":
                fallback = fn
            else:
                fallback = format_date(row["taken_at"])
            href = f"/s/{row['id']}?q={quote_plus(q)}"
        else:
            fallback = shot_fallback(conn, row, first_line)
            href = f"/s/{row['id']}"

        title = row["title"] or ""
        items.append({
            "id": row["id"],
            "filename": fn,
            "kind": kind,
            "pages": pages,
            "preview": preview,
            "width": w,
            "height": h,
            "thumb_w": thumb_w,
            "thumb_h": thumb_h,
            "title": title,
            "caption": title or fallback,
            "fallback": fallback,
            "href": href,
            "month": f"{dt:%B %Y}",
            "month_id": f"m-{dt:%Y-%m}",
        })

    newer_url = None
    if page > 1:
        newer_url = f"/?page={page - 1}&q={quote_plus(q)}" if q else f"/?page={page - 1}"

    older_url = None
    if has_more:
        older_url = f"/?page={page + 1}&q={quote_plus(q)}" if q else f"/?page={page + 1}"

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "q": q,
            "shots": items,
            "newer_url": newer_url,
            "older_url": older_url,
        },
    )


@app.get("/s/{shot_id}", response_class=HTMLResponse)
def view_shot(
    shot_id: int,
    request: Request,
    q: str = "",
    conn=Depends(get_db),
):
    """View a single screenshot with highlighted query matches."""
    shot = conn.execute(
        f"""
        SELECT s.id, s.path, s.taken_at, s.width, s.height, t.title
        FROM shots s
        LEFT JOIN st.titles t ON t.sha256 = s.sha256
        WHERE s.id = ? AND {search.VISIBLE}
        """,
        (shot_id,),
    ).fetchone()
    if shot is None:
        raise HTTPException(status_code=404, detail="Not Found")

    matching = search.matching_lines(conn, shot_id, q) if q else []
    rects = [
        {
            "x": f"{row['x']:.5f}",
            "y": f"{row['y']:.5f}",
            "width": f"{row['w']:.5f}",
            "height": f"{row['h']:.5f}",
        }
        for row in matching
    ]

    line_rows = conn.execute(
        "SELECT text FROM lines WHERE shot_id = ? ORDER BY seq",
        (shot_id,),
    ).fetchall()
    all_lines = [r["text"] for r in line_rows]

    back_url = f"/?q={quote_plus(q)}" if q else "/"
    fn = Path(shot["path"]).name
    shot_data = {
        "id": shot["id"],
        "filename": fn,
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
            "shot": shot_data,
            "rects": rects,
            "all_lines": all_lines,
            "back_url": back_url,
        },
    )


@app.get("/file/{shot_id}")
def get_file(shot_id: int, conn=Depends(get_db)):
    """Serve the original screenshot image file."""
    row = conn.execute(
        f"SELECT s.path FROM shots s WHERE s.id = ? AND {search.VISIBLE}",
        (shot_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")

    orig_root = ORIGINALS.resolve()
    file_path = (ORIGINALS / row["path"]).resolve()
    if not file_path.is_relative_to(orig_root) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(file_path, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/thumb/{shot_id}")
def get_thumb(shot_id: int, conn=Depends(get_db)):
    """Serve the generated webp thumbnail."""
    row = conn.execute(
        f"SELECT 1 FROM shots s WHERE s.id = ? AND {search.VISIBLE}",
        (shot_id,),
    ).fetchone()
    thumb_path = INDEX / "thumbs" / f"{shot_id}.webp"
    if row is None or not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(thumb_path, headers={"Cache-Control": "private, max-age=86400"})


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

    state_conn = db.connect(str(STATE / "state.sqlite3"))
    try:
        with db.write(state_conn):
            if not clean:
                state_conn.execute("DELETE FROM titles WHERE sha256 = ?", (row["sha256"],))
            else:
                state_conn.execute(
                    """
                    INSERT INTO titles (sha256, title, folded) VALUES (?, ?, ?)
                    ON CONFLICT(sha256) DO UPDATE SET title = excluded.title, folded = excluded.folded
                    """,
                    (row["sha256"], clean, text.fold(clean)),
                )
    finally:
        state_conn.close()

    return {"title": clean, "caption": clean or shot_fallback(conn, row)}


@app.post("/upload", response_class=PlainTextResponse, status_code=201)
async def upload(request: Request):
    """Add one image from the browser; the worker finds it like any other file."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="Too large")
    suffix = image_suffix(bytes(body[:12]))
    if suffix is None:
        raise HTTPException(status_code=400, detail="Not a PNG, JPEG or WebP image")

    # the name is only a label: no folders, no odd characters, the extension the content calls for
    stem = Path(unquote(request.headers.get("x-filename", "")).replace("\\", "/")).stem
    stem = re.sub(r"[^\w .-]", "_", stem).strip(" .")[:100] or "screenshot"
    folder = ORIGINALS / "uploads"
    folder.mkdir(exist_ok=True)
    target, n = folder / f"{stem}{suffix}", 1
    while target.exists():
        n += 1
        target = folder / f"{stem}-{n}{suffix}"
    # a dot name until it is complete: the worker skips those
    part = folder / f".{secrets.token_hex(8)}.part"
    part.write_bytes(body)
    os.replace(part, target)
    return target.name
