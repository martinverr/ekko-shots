"""Browser upload and indexing status routes."""

import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ekko import config, db
from ekko.search import query
from ekko.web.deps import get_db
from ekko.web.trash import same_file, state_db

MAX_UPLOAD = {
    "image": 25 * 1024 * 1024,
    "pdf": 50 * 1024 * 1024,
    "text": 1024 * 1024,
}

router = APIRouter()


def image_suffix(head: bytes) -> str | None:
    """The extension the first bytes of a file call for, None when it is not an image we read."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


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


@router.get("/status")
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
        WHERE s.path IN ({placeholders}) AND {query.VISIBLE}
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


@router.post("/upload", status_code=201)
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
    state_path = config.STATE / "state.sqlite3"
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
    folder = config.ORIGINALS / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    rel = f"uploads/{stem}{suffix}"
    target, n = config.ORIGINALS / rel, 1
    index_path = config.INDEX / "shots.sqlite3"
    idx_conn = db.connect(str(index_path), readonly=True) if index_path.is_file() else None
    try:
        # skip paths already in the index too so /status by path always refers to one upload
        while target.exists() or (idx_conn is not None and _path_in_index(idx_conn, rel)):
            n += 1
            rel = f"uploads/{stem}-{n}{suffix}"
            target = config.ORIGINALS / rel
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
