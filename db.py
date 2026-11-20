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
    (
        2,
        "kinds and content hash",
        (
            "ALTER TABLE shots ADD COLUMN kind TEXT NOT NULL DEFAULT 'image'",
            "ALTER TABLE shots ADD COLUMN pages INTEGER NOT NULL DEFAULT 0",
            # sha256 of the file: tombstones and titles follow content, not paths
            "ALTER TABLE shots ADD COLUMN sha256 TEXT NOT NULL DEFAULT ''",
            "CREATE INDEX shots_sha256 ON shots (sha256)",
        ),
    ),
]

STATE_MIGRATIONS: list[tuple[int, str, tuple[str, ...]]] = [
    (
        1,
        "trash and titles",
        (
            """
            CREATE TABLE deleted (
                sha256     TEXT    PRIMARY KEY,
                path       TEXT    NOT NULL,
                batch      TEXT    NOT NULL,
                deleted_at INTEGER NOT NULL,
                purged_at  INTEGER
            )
            """,
            "CREATE INDEX deleted_batch ON deleted (batch)",
            """
            CREATE TABLE titles (
                sha256 TEXT PRIMARY KEY,
                title  TEXT NOT NULL,
                folded TEXT NOT NULL
            )
            """,
        ),
    ),
]


def connect(path: str, readonly: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection configured for the application."""
    target = f"file:{path}?mode=ro" if readonly else path
    # web opens, uses and closes a request's connection on different pool threads, one at a time
    # uri=True so ATTACH with ?mode=ro works on read-write connections too
    conn = sqlite3.connect(target, uri=True, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def attach_state(conn: sqlite3.Connection, path: str) -> None:
    """Make the trash and titles visible to queries on the index as st.*."""
    conn.execute("ATTACH DATABASE ? AS st", (f"file:{path}?mode=ro",))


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


def migrate(
    conn: sqlite3.Connection,
    migrations: list[tuple[int, str, tuple[str, ...]]] = MIGRATIONS,
) -> list[int]:
    """Apply any pending schema migrations in order."""
    conn.execute(SCHEMA_VERSION)
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_version")}
    done = []
    for version, name, statements in migrations:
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
