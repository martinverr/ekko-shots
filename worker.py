"""Background worker to scan, OCR, and index screenshots."""

from datetime import datetime
import logging
import os
from pathlib import Path
import re
import signal
import sys
import time

import cv2

import db
import ocr
import text

ORIGINALS = Path(os.environ.get("SHOTS_ORIGINALS", "/originals"))
INDEX = Path(os.environ.get("SHOTS_INDEX", "/index"))  # shots.sqlite3 and thumbs/ live here
SCAN_SECONDS = int(os.environ.get("SCAN_SECONDS", "30"))
SETTLE_SECONDS = 10  # a file touched more recently may still be uploading
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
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
    """Scan root recursively for image files, skipping hidden files and folders."""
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


def index_shot(conn, root: Path, thumbs: Path, rel: str, stat, read=ocr.read) -> int:
    """Read one screenshot and store its row, lines and thumbnail; returns the line count."""
    image = cv2.imread(str(root / rel))
    thumb = None
    if image is None:
        logging.warning(f"undecodable image: {rel}")
        width, height = 0, 0
        lines = []
    else:
        height, width = image.shape[:2]
        try:
            lines = read(image)
        except Exception:
            logging.exception(f"OCR failed for {rel}")
            lines = []
        thumb = thumbnail(image)

    taken = taken_at(rel, stat.st_mtime)
    now = int(time.time())
    with db.write(conn):
        row = conn.execute("SELECT id FROM shots WHERE path = ?", (rel,)).fetchone()
        if row is not None:
            shot_id = row["id"]
            conn.execute(
                """
                UPDATE shots
                SET size = ?, mtime_ns = ?, taken_at = ?, width = ?, height = ?, indexed_at = ?
                WHERE id = ?
                """,
                (stat.st_size, stat.st_mtime_ns, taken, width, height, now, shot_id),
            )
            conn.execute("DELETE FROM lines WHERE shot_id = ?", (shot_id,))
            conn.execute("DELETE FROM shots_fts WHERE rowid = ?", (shot_id,))
        else:
            cur = conn.execute(
                """
                INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (rel, stat.st_size, stat.st_mtime_ns, taken, width, height, now),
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
            # undecodable image has no thumbnail
            (thumbs / f"{shot_id}.webp").unlink(missing_ok=True)
    return len(lines)


def forget(conn, thumbs: Path, shot_id: int) -> None:
    """Delete a shot row, its FTS entry, and its thumbnail."""
    with db.write(conn):
        conn.execute("DELETE FROM shots WHERE id = ?", (shot_id,))
        conn.execute("DELETE FROM shots_fts WHERE rowid = ?", (shot_id,))
        (thumbs / f"{shot_id}.webp").unlink(missing_ok=True)


def run_once(conn, root: Path, thumbs: Path, read=ocr.read, now: float | None = None) -> tuple[int, int]:
    """Perform one scan pass to index new or changed shots and remove deleted ones."""
    if now is None:
        now = time.time()
    found = scan(root)
    rows = conn.execute("SELECT id, path, size, mtime_ns FROM shots").fetchall()
    existing = {row["path"]: row for row in rows}

    to_index = []
    for rel, stat in found.items():
        if now - stat.st_mtime < SETTLE_SECONDS:
            continue
        row = existing.get(rel)
        if row is None or row["size"] != stat.st_size or row["mtime_ns"] != stat.st_mtime_ns:
            to_index.append((rel, stat))

    # newest st_mtime first so recent screenshots become searchable first
    to_index.sort(key=lambda item: item[1].st_mtime, reverse=True)

    indexed = 0
    for rel, stat in to_index[:BATCH]:
        t0 = time.monotonic()
        count = index_shot(conn, root, thumbs, rel, stat, read=read)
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
