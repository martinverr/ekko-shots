"""Tests for incremental backups of the state database."""

from datetime import datetime, timedelta
import stat

import pytest

from ekko.backup import backup
from ekko.db import STATE_MIGRATIONS, connect, migrate, write


def make_state(path):
    """Create and migrate a state database at path."""
    conn = connect(str(path))
    migrate(conn, STATE_MIGRATIONS)
    return conn


def test_first_run_writes_valid_copy(tmp_path, capsys):
    src = tmp_path / "state.sqlite3"
    dest = tmp_path / "backups"
    conn = make_state(src)
    with write(conn):
        conn.execute("INSERT INTO titles (sha256, title, folded) VALUES ('h1', 'First', 'first')")
    conn.close()

    out = backup(src, dest, now=datetime(2026, 11, 28, 3, 45, 0))
    assert out is not None
    assert out.exists()
    assert out.name == "state-20261128-034500.sqlite3"
    assert not (dest / ".state.partial").exists()
    assert stat.S_IMODE(out.stat().st_mode) == 0o640

    copied = connect(str(out), readonly=True)
    tables = {
        row[0]
        for row in copied.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    assert {"deleted", "titles", "schema_version"}.issubset(tables)
    row = copied.execute("SELECT title FROM titles WHERE sha256 = 'h1'").fetchone()
    assert row["title"] == "First"
    copied.close()

    stdout = capsys.readouterr().out
    assert f"shots/{out.name}" in stdout
    assert "bytes" in stdout


def test_second_run_no_change_writes_nothing(tmp_path, capsys):
    src = tmp_path / "state.sqlite3"
    dest = tmp_path / "backups"
    make_state(src).close()

    first = backup(src, dest, now=datetime(2026, 11, 28, 3, 45, 0))
    capsys.readouterr()

    second = backup(src, dest, now=datetime(2026, 11, 29, 3, 45, 0))
    assert second is None
    assert list(dest.glob("state-*.sqlite3")) == [first]
    assert not (dest / ".state.partial").exists()
    assert capsys.readouterr().out.strip() == "unchanged"


def test_change_writes_second_copy(tmp_path):
    src = tmp_path / "state.sqlite3"
    dest = tmp_path / "backups"
    conn = make_state(src)
    first = backup(src, dest, now=datetime(2026, 11, 28, 3, 45, 0))

    with write(conn):
        conn.execute("INSERT INTO titles (sha256, title, folded) VALUES ('h2', 'Rent', 'rent')")
    conn.close()

    second = backup(src, dest, now=datetime(2026, 11, 29, 3, 45, 0))
    assert second is not None
    assert second != first
    assert sorted(dest.glob("state-*.sqlite3")) == [first, second]


def test_keeps_newest_14_copies(tmp_path):
    src = tmp_path / "state.sqlite3"
    dest = tmp_path / "backups"
    conn = make_state(src)
    start = datetime(2026, 11, 1, 3, 45, 0)

    for i in range(15):
        with write(conn):
            conn.execute(
                "INSERT INTO titles (sha256, title, folded) VALUES (?, ?, ?)",
                (f"h{i}", f"Title {i}", f"title {i}"),
            )
        backup(src, dest, now=start + timedelta(days=i))
    conn.close()

    kept = sorted(p.name for p in dest.glob("state-*.sqlite3"))
    assert len(kept) == 14
    assert kept[0] == "state-20261102-034500.sqlite3"
    assert kept[-1] == "state-20261115-034500.sqlite3"


def test_corrupt_source_exits_1_and_leaves_no_partial(tmp_path):
    src = tmp_path / "state.sqlite3"
    dest = tmp_path / "backups"
    src.write_bytes(b"not a sqlite database")

    with pytest.raises(SystemExit) as exc:
        backup(src, dest)

    assert exc.value.code
    assert not (dest / ".state.partial").exists()
    assert list(dest.glob("state-*.sqlite3")) == []


def test_no_state_database_yet_is_not_an_error(tmp_path, capsys):
    assert backup(source=tmp_path / "missing.sqlite3", dest=tmp_path / "out") is None
    assert "no state database yet" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()

