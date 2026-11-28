"""FastAPI application for searching and viewing screenshots."""

from contextlib import asynccontextmanager
from pathlib import Path
import threading
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ekko import auth, config, db
from ekko.web.routes import files, items, pages, upload
from ekko.web.trash import _sweep_loop, state_db

FRONTEND = Path(__file__).resolve().parents[3] / "frontend"

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self'; style-src 'self'; font-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Migrate the state database on startup and run the periodic trash sweep."""
    config.STATE.mkdir(parents=True, exist_ok=True)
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
app.mount("/static", StaticFiles(directory=str(FRONTEND / "static")), name="static")
app.state.templates = Jinja2Templates(directory=str(FRONTEND / "templates"))


@app.middleware("http")
async def gate_and_headers(request: Request, call_next):
    """Check Cloudflare Access token and attach security headers."""
    allowed = request.url.path == "/health" or auth.email(request.headers.get("cf-access-jwt-assertion"))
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


app.include_router(pages.router)
app.include_router(files.router)
app.include_router(items.router)
app.include_router(upload.router)
