"""HTML page and health routes."""

from datetime import datetime
import math
from pathlib import Path
import time
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from ekko.search import query
from ekko.web.deps import get_db, shot_fallback
from ekko.web.trash import TRASH_SECONDS

VALID_KINDS = ("image", "text", "pdf")
FILTERS = (
    ("all", "All", "layout-grid"),
    ("image", "Images", "image"),
    ("text", "Text", "text"),
    ("pdf", "PDF", "file-text"),
    ("trash", "Trash", "trash"),
)

router = APIRouter()


def format_datetime(ts: int) -> str:
    """27 Nov 2026, 01:02"""
    return f"{datetime.fromtimestamp(ts):%-d %b %Y, %H:%M}"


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


@router.get("/health", response_class=PlainTextResponse)
def health():
    """Health check endpoint reachable without authentication."""
    return "ok"


@router.get("/", response_class=HTMLResponse)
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
    found_shots, has_more = query.find(conn, q, page, kind=kind_val, trash=trash)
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
            matches = query.matching_lines(conn, row["id"], q)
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

    counts = query.kind_counts(conn) if not q else None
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

    return request.app.state.templates.TemplateResponse(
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


@router.get("/s/{shot_id}", response_class=HTMLResponse)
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
    scope = query.IN_TRASH if trash else query.VISIBLE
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

    matching = query.matching_lines(conn, shot_id, q) if q else []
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

    return request.app.state.templates.TemplateResponse(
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
