"""Trash and title mutation routes."""

import secrets
import time
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from ekko import db
from ekko.search import query, text
from ekko.web.deps import get_db, require_json, shot_fallback
from ekko.web.trash import remove_file, state_db

router = APIRouter()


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


@router.post("/delete", dependencies=[Depends(require_json)])
def delete_shots(body: IdsBody, conn=Depends(get_db)):
    """Move visible items to the trash by recording tombstones in the state database."""
    placeholders = ",".join("?" * len(body.ids))
    rows = conn.execute(
        f"SELECT s.id, s.path, s.sha256 FROM shots s WHERE s.id IN ({placeholders}) AND {query.VISIBLE}",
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


@router.post("/restore", dependencies=[Depends(require_json)])
def restore_shots(body: RestoreBody, conn=Depends(get_db)):
    """Restore trashed items by ID list or undo batch."""
    if body.ids is not None:
        placeholders = ",".join("?" * len(body.ids))
        rows = conn.execute(
            f"SELECT DISTINCT s.sha256 FROM shots s WHERE s.id IN ({placeholders}) AND {query.IN_TRASH}",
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


@router.post("/purge", dependencies=[Depends(require_json)])
def purge_shots(body: IdsBody, conn=Depends(get_db)):
    """Permanently delete trashed items and unlink their files."""
    placeholders = ",".join("?" * len(body.ids))
    rows = conn.execute(
        f"SELECT s.path, s.sha256 FROM shots s WHERE s.id IN ({placeholders}) AND {query.IN_TRASH}",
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


@router.post("/title/{shot_id}", dependencies=[Depends(require_json)])
def set_title(shot_id: int, body: TitleBody, conn=Depends(get_db)):
    """Set, update, or clear a title stored against the item's content hash."""
    # spaces first, then only true control characters: format characters like the emoji joiner stay
    clean = "".join(c for c in " ".join(body.title.split()) if unicodedata.category(c) != "Cc")
    if len(clean) > 120:
        raise HTTPException(status_code=400, detail="Title too long")

    row = conn.execute(
        f"SELECT s.id, s.path, s.taken_at, s.kind, s.sha256 FROM shots s WHERE s.id = ? AND {query.VISIBLE}",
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
