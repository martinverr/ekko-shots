"""Shared FastAPI dependencies and query helpers."""

from datetime import datetime
from pathlib import Path
import sqlite3

from fastapi import HTTPException, Request

from ekko import config, db


def get_db():
    """Provide a read-only database connection per request."""
    try:
        conn = db.connect(str(config.INDEX / "shots.sqlite3"), readonly=True)
    except sqlite3.OperationalError:
        raise HTTPException(status_code=503, detail="The index is not ready yet")
    try:
        db.attach_state(conn, str(config.STATE / "state.sqlite3"))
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
