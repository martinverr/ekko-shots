"""FastAPI application for searching and viewing screenshots."""

from datetime import datetime
import os
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import quote_plus, unquote, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import access
import db
import search

ORIGINALS = Path(os.environ.get("SHOTS_ORIGINALS", "/originals"))
INDEX = Path(os.environ.get("SHOTS_INDEX", "/index"))
MAX_UPLOAD = 25 * 1024 * 1024

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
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
        yield conn
    finally:
        conn.close()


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
            if kind == "text":
                fallback = first_line or fn
            elif kind == "pdf":
                fallback = fn
            else:
                fallback = f"{dt:%-d %b, %H:%M}"
            href = f"/s/{row['id']}"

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
            "caption": fallback,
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
        "SELECT id, path, taken_at, width, height FROM shots WHERE id = ?",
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
    row = conn.execute("SELECT path FROM shots WHERE id = ?", (shot_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")

    orig_root = ORIGINALS.resolve()
    file_path = (ORIGINALS / row["path"]).resolve()
    if not file_path.is_relative_to(orig_root) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(file_path, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/thumb/{shot_id}")
def get_thumb(shot_id: int):
    """Serve the generated webp thumbnail."""
    thumb_path = INDEX / "thumbs" / f"{shot_id}.webp"
    if not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(thumb_path, headers={"Cache-Control": "private, max-age=86400"})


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
