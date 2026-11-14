"""Pytest fixtures and test helpers for shots."""

import pytest

from db import connect, migrate, write
from text import fold, loose


@pytest.fixture
def conn(tmp_path):
    """Provide a migrated SQLite connection backed by a temporary file."""
    db_file = str(tmp_path / "test.sqlite3")
    connection = connect(db_file)
    migrate(connection)
    yield connection
    connection.close()


def insert_shot(
    conn,
    path: str,
    taken_at: int,
    lines: list[str],
    width: int = 1080,
    height: int = 2400,
) -> int:
    """Insert a shot, its OCR lines, and its FTS entry."""
    with write(conn):
        cur = conn.execute(
            """
            INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (path, 1000, 1000, taken_at, width, height, 1000),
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
