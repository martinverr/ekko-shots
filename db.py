"""Database connections, transactions, and versioned schema migrations."""

from contextlib import contextmanager
import sqlite3
import time

SCHEMA_VERSION = """
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL,
    applied_at INTEGER NOT NULL
)
"""

MIGRATIONS: list[tuple[int, str, tuple[str, ...]]] = [
    (
        1,
        "initial",
        (
            """
            CREATE TABLE shots (
                id         INTEGER PRIMARY KEY,
                path       TEXT    NOT NULL UNIQUE,
                size       INTEGER NOT NULL,
                mtime_ns   INTEGER NOT NULL,
                taken_at   INTEGER NOT NULL,
                width      INTEGER NOT NULL,
                height     INTEGER NOT NULL,
                indexed_at INTEGER NOT NULL
            )
            """,
            "CREATE INDEX shots_taken_at ON shots (taken_at DESC)",
            """
            CREATE TABLE lines (
                shot_id INTEGER NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
                seq     INTEGER NOT NULL,
                text    TEXT    NOT NULL,
                x       REAL    NOT NULL,
                y       REAL    NOT NULL,
                w       REAL    NOT NULL,
                h       REAL    NOT NULL,
                score   REAL    NOT NULL,
                PRIMARY KEY (shot_id, seq)
            ) WITHOUT ROWID
            """,
            "CREATE VIRTUAL TABLE shots_fts USING fts5(folded, loose, tokenize='trigram')",
        ),
    ),
]


def connect(path: str, readonly: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection configured for the application."""
    target = f"file:{path}?mode=ro" if readonly else path
    # web opens, uses and closes a request's connection on different pool threads, one at a time
    conn = sqlite3.connect(target, uri=readonly, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def write(conn: sqlite3.Connection):
    """Run statements in an immediate transaction, committing or rolling back."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply any pending schema migrations in order."""
    conn.execute(SCHEMA_VERSION)
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_version")}
    done = []
    for version, name, statements in MIGRATIONS:
        if version in applied:
            continue
        with write(conn):
            conn.execute(
                "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, int(time.time())),
            )
            for statement in statements:
                conn.execute(statement)
        done.append(version)
    return done
