"""Pytest fixtures and test helpers for shots."""

import hashlib
import pytest

from ekko.db import STATE_MIGRATIONS, attach_state, connect, migrate, write
from ekko.search.text import fold, loose


@pytest.fixture
def conn(tmp_path):
    """Provide a migrated SQLite connection backed by a temporary file."""
    state_file = str(tmp_path / "state.sqlite3")
    state_conn = connect(state_file)
    migrate(state_conn, STATE_MIGRATIONS)
    state_conn.close()

    db_file = str(tmp_path / "test.sqlite3")
    connection = connect(db_file)
    migrate(connection)
    attach_state(connection, state_file)
    yield connection
    connection.close()


def insert_shot(
    conn,
    path: str,
    taken_at: int,
    lines: list[str],
    width: int = 1080,
    height: int = 2400,
    kind: str = "image",
    pages: int = 0,
    sha256: str | None = None,
) -> int:
    """Insert a shot, its OCR lines, and its FTS entry."""
    if sha256 is None:
        sha256 = hashlib.sha256(path.encode("utf-8")).hexdigest()
    with write(conn):
        cur = conn.execute(
            """
            INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at, kind, pages, sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (path, 1000, 1000, taken_at, width, height, 1000, kind, pages, sha256),
        )
        shot_id = cur.lastrowid
        for seq, text in enumerate(lines):
            conn.execute(
                """
                INSERT INTO lines (shot_id, seq, text, x, y, w, h, score)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (shot_id, seq, text, 0.1, 0.1 * seq, 0.8, 0.05, 0.95),
            )
        joined = "\n".join(lines)
        conn.execute(
            "INSERT INTO shots_fts (rowid, folded, loose) VALUES (?, ?, ?)",
            (shot_id, fold(joined), loose(joined)),
        )
    return shot_id
