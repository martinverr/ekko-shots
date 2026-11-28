"""Incremental nightly backup of the state database."""

from contextlib import closing
from datetime import datetime
import hashlib
import os
from pathlib import Path
import sqlite3

SOURCE = Path("/state/state.sqlite3")
DEST = Path("/backups")
KEEP = 14


def fingerprint(path: Path) -> str:
    """Hash the SQL dump of a SQLite database."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        dump = "\n".join(conn.iterdump())
    return hashlib.sha256(dump.encode("utf-8")).hexdigest()


def backup(
    source: Path = SOURCE,
    dest: Path = DEST,
    keep: int = KEEP,
    now: datetime | None = None,
) -> Path | None:
    """Back up source into dest if its SQL dump changed, keeping the newest copies."""
    source, dest = Path(source), Path(dest)
    # web creates it on first start: until prod has run once there is nothing to copy
    if not source.is_file():
        print("no state database yet")
        return None
    dest.mkdir(parents=True, exist_ok=True)
    partial = dest / ".state.partial"
    partial.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src, closing(
            sqlite3.connect(partial)
        ) as dst:
            src.backup(dst)
            # self-contained copy without WAL sidecars so mode=ro needs no -shm
            dst.execute("PRAGMA journal_mode=DELETE")
            verdict = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if verdict != "ok":
            raise SystemExit(f"the copy failed its integrity check: {verdict}")
        existing = sorted(dest.glob("state-*.sqlite3"))
        if existing and fingerprint(partial) == fingerprint(existing[-1]):
            partial.unlink()
            print("unchanged")
            return None
        stamp = (now or datetime.now()).astimezone()
        final = dest / f"state-{stamp.strftime('%Y%m%d-%H%M%S')}.sqlite3"
        os.chmod(partial, 0o640)
        os.replace(partial, final)
    except sqlite3.Error as err:
        partial.unlink(missing_ok=True)
        raise SystemExit(f"the copy failed: {err}") from err
    except BaseException:
        partial.unlink(missing_ok=True)
        raise

    copies = sorted(dest.glob("state-*.sqlite3"))
    for old in copies[:-keep] if keep > 0 else copies:
        old.unlink()
    print(f"{stamp.isoformat(timespec='seconds')}  shots/{final.name}  {final.stat().st_size} bytes")
    return final


if __name__ == "__main__":
    backup()
