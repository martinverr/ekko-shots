"""Background worker to scan, extract text, and index files."""

from datetime import datetime
import hashlib
import logging
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import time

import cv2

import db
import ocr
import text

ORIGINALS = Path(os.environ.get("SHOTS_ORIGINALS", "/originals"))
INDEX = Path(os.environ.get("SHOTS_INDEX", "/index"))  # shots.sqlite3 and thumbs/ live here
STATE = Path(os.environ.get("SHOTS_STATE", "/state"))  # state.sqlite3 lives here
SCAN_SECONDS = int(os.environ.get("SCAN_SECONDS", "30"))
SETTLE_SECONDS = 10  # a file touched more recently may still be uploading
KINDS = {
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".txt": "text",
    ".md": "text",
    ".pdf": "pdf",
}
EXTENSIONS = set(KINDS)
MAX_TEXT_BYTES = 1024 * 1024
MAX_PDF_PAGES = 300
MAX_LINES = 20_000
BATCH = 20  # shots per pass: a screenshot taken during a backlog does not wait for its end


def taken_at(name: str, mtime: float) -> int:
    """Timestamp from the file name if YYYYMMDD[-_]HHMMSS is valid, else mtime."""
    match = re.search(r"(\d{8})[-_](\d{6})", Path(name).name)
    if match:
        try:
            dt = datetime.strptime(f"{match.group(1)}{match.group(2)}", "%Y%m%d%H%M%S")
            return int(dt.timestamp())
        except ValueError:
            pass
    return int(mtime)


def scan(root: Path) -> dict[str, os.stat_result]:
    """Scan root recursively for supported files, skipping hidden files and folders."""
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            if f.startswith("."):
                continue
            path = Path(dirpath) / f
            if path.suffix.lower() not in EXTENSIONS:
                continue
            try:
                found[path.relative_to(root).as_posix()] = path.stat()
            except OSError:
                continue
    return found


def file_sha256(path: Path) -> str:
    """Return the hex SHA-256 digest of a file."""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load_deleted(state: Path = STATE) -> set[str]:
    """Read all tombstoned content hashes from the state database."""
    db_path = state / "state.sqlite3"
    if not db_path.is_file():
        return set()
    conn = db.connect(str(db_path), readonly=True)
    try:
        return {row[0] for row in conn.execute("SELECT sha256 FROM deleted")}
    except sqlite3.OperationalError:
        return set()
    finally:
        conn.close()


def read_text(path: Path) -> list[ocr.Line]:
    """Read up to 1 MB of UTF-8 text and return up to 20 000 non-blank lines."""
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_TEXT_BYTES)
    except OSError:
        logging.exception(f"text read failed for {path}")
        return []
    content = raw.decode("utf-8", errors="replace").removeprefix("\ufeff")
    lines = [
        ocr.Line(line, 0.0, 0.0, 0.0, 0.0, 1.0)
        for line in content.splitlines()
        if line.strip()
    ]
    return lines[:MAX_LINES]


def read_pdf(path: Path) -> tuple[int, list[ocr.Line]]:
    """Extract text from up to 300 pages of a PDF; returns (page count, lines)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            logging.warning(f"encrypted PDF skipped: {path}")
            return 0, []
        pages = len(reader.pages)
        lines: list[ocr.Line] = []
        for i in range(min(pages, MAX_PDF_PAGES)):
            extracted = reader.pages[i].extract_text() or ""
            for line in extracted.splitlines():
                if line.strip():
                    lines.append(ocr.Line(line, 0.0, 0.0, 0.0, 0.0, 1.0))
                    if len(lines) >= MAX_LINES:
                        return pages, lines
        return pages, lines
    except Exception:
        logging.exception(f"PDF read failed for {path}")
        return 0, []


def thumbnail(image):
    """Generate a thumbnail copy scaled to at most 360 px wide and 800 px high."""
    h, w = image.shape[:2]
    if w > 360:
        new_w = 360
        new_h = max(1, round(h * 360 / w))
        image = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)
    else:
        image = image.copy()
    if image.shape[0] > 800:
        image = image[:800]
    return image


def index_shot(
    conn,
    root: Path,
    thumbs: Path,
    rel: str,
    stat,
    read=ocr.read,
    digest: str | None = None,
) -> int:
    """Read one file and store its row, lines and thumbnail; returns the line count."""
    file_path = root / rel
    if digest is None:
        digest = file_sha256(file_path)
    kind = KINDS[Path(rel).suffix.lower()]
    thumb = None
    width, height, pages = 0, 0, 0

    if kind == "image":
        image = cv2.imread(str(file_path))
        if image is None:
            logging.warning(f"undecodable image: {rel}")
            lines = []
        else:
            height, width = image.shape[:2]
            try:
                lines = read(image)
            except Exception:
                logging.exception(f"OCR failed for {rel}")
                lines = []
            thumb = thumbnail(image)
    elif kind == "text":
        lines = read_text(file_path)
    else:
        pages, lines = read_pdf(file_path)

    taken = taken_at(rel, stat.st_mtime)
    now = int(time.time())
    with db.write(conn):
        row = conn.execute("SELECT id FROM shots WHERE path = ?", (rel,)).fetchone()
        if row is not None:
            shot_id = row["id"]
            conn.execute(
                """
                UPDATE shots
                SET size = ?, mtime_ns = ?, taken_at = ?, width = ?, height = ?,
                    indexed_at = ?, kind = ?, pages = ?, sha256 = ?
                WHERE id = ?
                """,
                (stat.st_size, stat.st_mtime_ns, taken, width, height, now, kind, pages, digest, shot_id),
            )
            conn.execute("DELETE FROM lines WHERE shot_id = ?", (shot_id,))
            conn.execute("DELETE FROM shots_fts WHERE rowid = ?", (shot_id,))
        else:
            cur = conn.execute(
                """
                INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at, kind, pages, sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rel, stat.st_size, stat.st_mtime_ns, taken, width, height, now, kind, pages, digest),
            )
            shot_id = cur.lastrowid

        for seq, line in enumerate(lines):
            conn.execute(
                """
                INSERT INTO lines (shot_id, seq, text, x, y, w, h, score)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (shot_id, seq, line.text, line.x, line.y, line.w, line.h, line.score),
            )

        joined = "\n".join(line.text for line in lines)
        conn.execute(
            "INSERT INTO shots_fts (rowid, folded, loose) VALUES (?, ?, ?)",
            (shot_id, text.fold(joined), text.loose(joined)),
        )

        if thumb is not None:
            tmp_thumb = thumbs / f".{shot_id}.tmp.webp"
            dst_thumb = thumbs / f"{shot_id}.webp"
            if not cv2.imwrite(str(tmp_thumb), thumb):
                raise OSError(f"failed to write thumbnail for shot {shot_id}")
            os.replace(tmp_thumb, dst_thumb)
        else:
            # undecodable image or non-image has no thumbnail
            (thumbs / f"{shot_id}.webp").unlink(missing_ok=True)
    return len(lines)


def insert_stub(conn, rel: str, stat, sha256: str) -> None:
    """Record a tombstoned file without decoding, OCR, or thumbnail."""
    kind = KINDS[Path(rel).suffix.lower()]
    taken = taken_at(rel, stat.st_mtime)
    with db.write(conn):
        cur = conn.execute(
            """
            INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at, kind, pages, sha256)
            VALUES (?, ?, ?, ?, 0, 0, 0, ?, 0, ?)
            """,
            (rel, stat.st_size, stat.st_mtime_ns, taken, kind, sha256),
        )
        conn.execute("INSERT INTO shots_fts (rowid, folded, loose) VALUES (?, '', '')", (cur.lastrowid,))


def backfill_hashes(conn, root: Path) -> int:
    """Compute and store sha256 for existing rows that predate content hashing."""
    rows = conn.execute("SELECT id, path FROM shots WHERE sha256 = ''").fetchall()
    if not rows:
        return 0
    updates = []
    for row in rows:
        try:
            updates.append((file_sha256(root / row["path"]), row["id"]))
        except OSError:
            continue
    if updates:
        with db.write(conn):
            conn.executemany("UPDATE shots SET sha256 = ? WHERE id = ?", updates)
        logging.info(f"backfilled sha256 for {len(updates)} shots")
    return len(updates)


def forget(conn, thumbs: Path, shot_id: int) -> None:
    """Delete a shot row, its FTS entry, and its thumbnail."""
    with db.write(conn):
        conn.execute("DELETE FROM shots WHERE id = ?", (shot_id,))
        conn.execute("DELETE FROM shots_fts WHERE rowid = ?", (shot_id,))
        (thumbs / f"{shot_id}.webp").unlink(missing_ok=True)


def run_once(
    conn,
    root: Path,
    thumbs: Path,
    read=ocr.read,
    now: float | None = None,
    state: Path = STATE,
) -> tuple[int, int]:
    """Perform one scan pass to index new or changed shots and remove deleted ones."""
    if now is None:
        now = time.time()
    backfill_hashes(conn, root)
    deleted = load_deleted(state)
    found = scan(root)
    rows = conn.execute("SELECT id, path, size, mtime_ns, indexed_at, sha256 FROM shots").fetchall()
    existing = {row["path"]: row for row in rows}

    to_index = []
    for rel, stat in found.items():
        if now - stat.st_mtime < SETTLE_SECONDS:
            continue
        row = existing.get(rel)
        # revive a stub if its hash is no longer tombstoned
        revive = row is not None and row["indexed_at"] == 0 and row["sha256"] not in deleted
        if row is None or row["size"] != stat.st_size or row["mtime_ns"] != stat.st_mtime_ns or revive:
            to_index.append((rel, stat))

    # newest st_mtime first so recent screenshots become searchable first
    to_index.sort(key=lambda item: item[1].st_mtime, reverse=True)

    indexed = 0
    for rel, stat in to_index[:BATCH]:
        try:
            digest = file_sha256(root / rel)
        except OSError:
            continue
        if digest in deleted:
            if existing.get(rel) is not None:
                continue
            insert_stub(conn, rel, stat, digest)
            logging.info(f"stubbed tombstoned {rel}")
            indexed += 1
            continue
        t0 = time.monotonic()
        count = index_shot(conn, root, thumbs, rel, stat, read=read, digest=digest)
        logging.info(f"indexed {rel}: {count} lines in {time.monotonic() - t0:.2f}s")
        indexed += 1

    removed = 0
    if not found:
        if existing:
            logging.warning("originals directory is empty; skipping removal to preserve index")
    else:
        for rel, row in existing.items():
            if rel not in found:
                forget(conn, thumbs, row["id"])
                removed += 1

    return indexed, removed


def main() -> None:
    """Run the worker loop scanning and indexing screenshots continuously."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # as PID 1 Python ignores SIGTERM unless it is handled
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    thumbs = INDEX / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    conn = db.connect(str(INDEX / "shots.sqlite3"))
    db.migrate(conn)
    while True:
        indexed = 0
        try:
            indexed, _ = run_once(conn, ORIGINALS, thumbs)
        except Exception:
            logging.exception("unexpected error during scan pass")
        # a full batch means a backlog: go straight on
        if indexed < BATCH:
            time.sleep(SCAN_SECONDS)


if __name__ == "__main__":
    main()
