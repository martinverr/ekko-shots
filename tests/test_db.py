"""Tests for database connections, transactions, and migrations."""

import sqlite3
import pytest

from db import connect, migrate, write


def test_migrations_applied_once_and_idempotent(tmp_path):
    db_file = str(tmp_path / "app.sqlite3")
    conn = connect(db_file)

    first = migrate(conn)
    assert first == [1]

    # second call must be a no-op
    second = migrate(conn)
    assert second == []

    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        ).fetchall()
    }
    assert {"shots", "lines", "shots_fts", "schema_version"}.issubset(tables)

    index_names = {
        row[1] for row in conn.execute("PRAGMA index_list('shots')").fetchall()
    }
    assert "shots_taken_at" in index_names
    conn.close()


def test_write_rollback_on_error(conn):
    with pytest.raises(RuntimeError):
        with write(conn):
            conn.execute(
                """
                INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at)
                VALUES ('fail.png', 10, 10, 100, 100, 100, 100)
                """
            )
            raise RuntimeError("forcing rollback")

    row = conn.execute("SELECT * FROM shots WHERE path = 'fail.png'").fetchone()
    assert row is None


def test_readonly_connection(tmp_path, conn):
    db_file = str(tmp_path / "test.sqlite3")
    ro_conn = connect(db_file, readonly=True)
    with pytest.raises(sqlite3.OperationalError):
        ro_conn.execute(
            """
            INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at)
            VALUES ('readonly.png', 10, 10, 100, 100, 100, 100)
            """
        )
    ro_conn.close()


def test_a_connection_can_move_between_threads(tmp_path):
    import threading

    path = str(tmp_path / "threads.sqlite3")
    migrate(connect(path))
    conn = connect(path, readonly=True)
    errors = []

    def use():
        try:
            conn.execute("SELECT count(*) FROM shots").fetchone()
            conn.close()
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=use)
    thread.start()
    thread.join()
    assert errors == []

