"""Trash retention, content-verified unlinking, and state database helper."""

from contextlib import contextmanager
import hashlib
import logging
from pathlib import Path
import threading
import time

from ekko import config, db

TRASH_SECONDS = 30 * 86400


@contextmanager
def state_db():
    """Open the state database and close it on exit."""
    conn = db.connect(str(config.STATE / "state.sqlite3"))
    try:
        yield conn
    finally:
        conn.close()


def same_file(rel: str, sha256: str) -> Path | None:
    """Resolve rel under originals and return it only if its bytes match sha256."""
    file_path = config.resolve_original(rel)
    if file_path is None:
        return None
    try:
        with file_path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != sha256:
                return None
    except OSError:
        return None
    return file_path


def remove_file(rel: str, sha256: str) -> bool:
    """Unlink a file under the originals, only if it still holds these bytes."""
    file_path = same_file(rel, sha256)
    if file_path is None:
        return False
    try:
        file_path.unlink()
    except OSError:
        return False
    logging.info(f"removed {rel}")
    return True


def sweep(now: float | None = None) -> None:
    """Purge trash older than a month and drop deleted content that synced back."""
    if now is None:
        now = time.time()
    index_path = config.INDEX / "shots.sqlite3"
    state_path = config.STATE / "state.sqlite3"
    if index_path.is_file() and state_path.is_file():
        conn = db.connect(str(index_path), readonly=True)
        try:
            db.attach_state(conn, str(state_path))
            copies = conn.execute(
                """
                SELECT s.path, s.sha256, d.path AS trashed, d.purged_at
                FROM shots s
                JOIN st.deleted d ON d.sha256 = s.sha256
                WHERE d.purged_at IS NOT NULL OR s.path != d.path
                """
            ).fetchall()
        finally:
            conn.close()
        for row in copies:
            # while in the trash one copy must live out the month: keep this one if the trashed file is gone
            if row["purged_at"] is None and same_file(row["trashed"], row["sha256"]) is None:
                continue
            remove_file(row["path"], row["sha256"])

    if state_path.is_file():
        with state_db() as st:
            expired = st.execute(
                "SELECT sha256, path FROM deleted WHERE purged_at IS NULL AND deleted_at <= ?",
                (now - TRASH_SECONDS,),
            ).fetchall()
            for row in expired:
                remove_file(row["path"], row["sha256"])
            if expired:
                purged_ts = int(now)
                with db.write(st):
                    st.executemany(
                        "UPDATE deleted SET purged_at = ? WHERE sha256 = ? AND purged_at IS NULL",
                        [(purged_ts, row["sha256"]) for row in expired],
                    )


def _sweep_loop(stop: threading.Event) -> None:
    """Run sweep every minute until stopped, logging errors so one failure does not kill it."""
    while not stop.is_set():
        try:
            sweep()
        except Exception:
            logging.exception("unexpected error during trash sweep")
        stop.wait(60)
