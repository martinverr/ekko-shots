"""Tests for the screenshot worker scanner, indexer, and thumbnailer."""

from datetime import datetime
import os
from pathlib import Path
import shutil
import time

import cv2
import numpy as np
from pypdf import PdfWriter
import pytest

from ekko.db import STATE_MIGRATIONS, connect, migrate, write
from ekko.search import text
from ekko.worker import ocr
from ekko.worker.extract import thumbnail
from ekko.worker.scan import (
    EXTENSIONS,
    SETTLE_SECONDS,
    file_sha256,
    forget,
    index_shot,
    load_deleted,
    run_once,
    scan,
    taken_at,
)


def make_image(path, width=400, height=300, mtime=None):
    """Write a small test image to path with an optional modification timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.full((height, width, 3), 180, dtype=np.uint8)
    cv2.imwrite(str(path), img)
    ts = mtime if mtime is not None else time.time() - 30
    os.utime(path, (ts, ts))


def test_new_file_indexing(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    img_file = root / "screenshot.png"
    make_image(img_file, width=400, height=300)

    calls = []

    def fake_read(image):
        calls.append(image)
        return [ocr.Line("Found text", 0.1, 0.2, 0.5, 0.1, 0.95)]

    indexed, removed = run_once(conn, root, thumbs, read=fake_read)
    assert indexed == 1
    assert removed == 0
    assert len(calls) == 1

    row = conn.execute("SELECT * FROM shots WHERE path = 'screenshot.png'").fetchone()
    assert row is not None
    assert row["width"] == 400
    assert row["height"] == 300
    assert row["kind"] == "image"
    assert row["pages"] == 0
    assert row["sha256"] == file_sha256(img_file)
    assert row["size"] == img_file.stat().st_size

    lines = conn.execute("SELECT * FROM lines WHERE shot_id = ?", (row["id"],)).fetchall()
    assert len(lines) == 1
    assert lines[0]["text"] == "Found text"

    fts = conn.execute("SELECT * FROM shots_fts WHERE rowid = ?", (row["id"],)).fetchone()
    assert fts is not None
    assert fts["folded"] == text.fold("Found text")
    assert fts["loose"] == text.loose("Found text")

    thumb_path = thumbs / f"{row['id']}.webp"
    assert thumb_path.exists()
    decoded = cv2.imread(str(thumb_path))
    assert decoded is not None
    assert decoded.shape[1] <= 360


def test_second_pass_unmodified_skips_read(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    make_image(root / "unmodified.png")

    calls = 0

    def fake_read(image):
        nonlocal calls
        calls += 1
        return [ocr.Line("First", 0.1, 0.1, 0.5, 0.1, 0.9)]

    run_once(conn, root, thumbs, read=fake_read)
    assert calls == 1

    indexed, removed = run_once(conn, root, thumbs, read=fake_read)
    assert calls == 1
    assert indexed == 0
    assert removed == 0


def test_changed_file_reindexed_under_same_id(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    target = root / "changing.png"
    make_image(target, width=400, height=300)

    def read_v1(image):
        return [ocr.Line("Old line 1", 0.1, 0.1, 0.4, 0.1, 0.9), ocr.Line("Old line 2", 0.1, 0.3, 0.4, 0.1, 0.9)]

    run_once(conn, root, thumbs, read=read_v1)
    original_row = conn.execute("SELECT * FROM shots WHERE path = 'changing.png'").fetchone()

    # rewrite file with new size and new mtime
    make_image(target, width=500, height=450, mtime=time.time() - 15)

    def read_v2(image):
        return [ocr.Line("New single line", 0.2, 0.2, 0.6, 0.2, 0.99)]

    indexed, removed = run_once(conn, root, thumbs, read=read_v2)
    assert indexed == 1
    assert removed == 0

    updated_row = conn.execute("SELECT * FROM shots WHERE path = 'changing.png'").fetchone()
    assert updated_row["id"] == original_row["id"]
    assert updated_row["width"] == 500
    assert updated_row["height"] == 450

    lines = conn.execute("SELECT * FROM lines WHERE shot_id = ?", (original_row["id"],)).fetchall()
    assert len(lines) == 1
    assert lines[0]["text"] == "New single line"

    fts = conn.execute("SELECT * FROM shots_fts WHERE rowid = ?", (original_row["id"],)).fetchone()
    assert fts["folded"] == text.fold("New single line")


def test_removed_file_cleaned_up(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    make_image(root / "to_delete.png")
    make_image(root / "to_keep.png")

    def fake_read(image):
        return [ocr.Line("Content", 0.1, 0.1, 0.5, 0.1, 0.9)]

    run_once(conn, root, thumbs, read=fake_read)
    del_row = conn.execute("SELECT id FROM shots WHERE path = 'to_delete.png'").fetchone()
    del_id = del_row["id"]
    thumb_path = thumbs / f"{del_id}.webp"
    assert thumb_path.exists()

    (root / "to_delete.png").unlink()
    indexed, removed = run_once(conn, root, thumbs, read=fake_read)
    assert indexed == 0
    assert removed == 1

    assert conn.execute("SELECT * FROM shots WHERE id = ?", (del_id,)).fetchone() is None
    assert conn.execute("SELECT * FROM lines WHERE shot_id = ?", (del_id,)).fetchall() == []
    assert conn.execute("SELECT * FROM shots_fts WHERE rowid = ?", (del_id,)).fetchone() is None
    assert not thumb_path.exists()


def test_scan_finds_nothing_removes_nothing(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    make_image(root / "existing.png")

    def fake_read(image):
        return [ocr.Line("Text", 0.1, 0.1, 0.5, 0.1, 0.9)]

    run_once(conn, root, thumbs, read=fake_read)
    assert conn.execute("SELECT count(*) FROM shots").fetchone()[0] == 1

    # delete all files from root so scan yields nothing
    (root / "existing.png").unlink()
    indexed, removed = run_once(conn, root, thumbs, read=fake_read)
    assert indexed == 0
    assert removed == 0
    # row is preserved because an empty mount must not wipe the index
    assert conn.execute("SELECT count(*) FROM shots").fetchone()[0] == 1


def test_undecodable_file_gets_row_with_no_lines(conn, tmp_path):
    root = tmp_path / "originals"
    root.mkdir(parents=True, exist_ok=True)
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    bad = root / "corrupt.png"
    bad.write_bytes(b"not a real image payload")
    past = time.time() - 30
    os.utime(bad, (past, past))

    calls = 0

    def fake_read(image):
        nonlocal calls
        calls += 1
        return []

    indexed, removed = run_once(conn, root, thumbs, read=fake_read)
    assert indexed == 1
    assert calls == 0

    row = conn.execute("SELECT * FROM shots WHERE path = 'corrupt.png'").fetchone()
    assert row is not None
    assert row["width"] == 0
    assert row["height"] == 0
    lines = conn.execute("SELECT * FROM lines WHERE shot_id = ?", (row["id"],)).fetchall()
    assert lines == []
    assert not (thumbs / f"{row['id']}.webp").exists()

    # second pass must not read or reindex
    indexed2, removed2 = run_once(conn, root, thumbs, read=fake_read)
    assert indexed2 == 0
    assert calls == 0


def test_read_raising_leaves_row_and_continues(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    make_image(root / "crash.png")
    make_image(root / "ok.png")

    def flaky_read(image):
        raise RuntimeError("simulated OCR failure")

    indexed, removed = run_once(conn, root, thumbs, read=flaky_read)
    assert indexed == 2
    assert removed == 0

    for path in ("crash.png", "ok.png"):
        row = conn.execute("SELECT * FROM shots WHERE path = ?", (path,)).fetchone()
        assert row is not None
        assert (thumbs / f"{row['id']}.webp").exists()
        lines = conn.execute("SELECT * FROM lines WHERE shot_id = ?", (row["id"],)).fetchall()
        assert lines == []


def test_scan_filters_hidden_and_unsupported(tmp_path):
    root = tmp_path / "originals"
    (root / "sub").mkdir(parents=True, exist_ok=True)
    (root / ".hidden_dir").mkdir(parents=True, exist_ok=True)

    make_image(root / "normal.png")
    make_image(root / "sub" / "nested.jpg")
    make_image(root / ".dotfile.png")
    make_image(root / ".hidden_dir" / "ignored.png")
    (root / "document.txt").write_text("a note")
    (root / "readme.md").write_text("# heading")
    (root / "report.pdf").write_bytes(b"%PDF-1.4")
    (root / "archive.zip").write_bytes(b"PK")

    found = scan(root)
    assert "normal.png" in found
    assert "sub/nested.jpg" in found
    assert "document.txt" in found
    assert "readme.md" in found
    assert "report.pdf" in found
    assert ".dotfile.png" not in found
    assert ".hidden_dir/ignored.png" not in found
    assert "archive.zip" not in found


def test_unsettled_file_not_indexed_or_removed(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    make_image(root / "old.png")

    def fake_read(image):
        return [ocr.Line("Old", 0.1, 0.1, 0.5, 0.1, 0.9)]

    run_once(conn, root, thumbs, read=fake_read)

    now = time.time()
    # write new file with mtime within SETTLE_SECONDS
    make_image(root / "uploading.png", mtime=now)
    # touch old file to now
    os.utime(root / "old.png", (now, now))

    indexed, removed = run_once(conn, root, thumbs, read=fake_read, now=now)
    assert indexed == 0
    assert removed == 0
    assert conn.execute("SELECT * FROM shots WHERE path = 'uploading.png'").fetchone() is None
    assert conn.execute("SELECT * FROM shots WHERE path = 'old.png'").fetchone() is not None


def test_newest_files_indexed_first(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)

    now = time.time()
    make_image(root / "first_old.png", mtime=now - 90)
    make_image(root / "second_mid.png", mtime=now - 50)
    make_image(root / "third_newest.png", mtime=now - 20)

    def fake_read(image):
        return []

    indexed, removed = run_once(conn, root, thumbs, read=fake_read, now=now)
    assert indexed == 3

    # check insertion order in shots table
    rows = conn.execute("SELECT path FROM shots ORDER BY id ASC").fetchall()
    paths = [r["path"] for r in rows]
    assert paths == ["third_newest.png", "second_mid.png", "first_old.png"]


def test_taken_at():
    # Screenshot_20261127-010203.png
    expected1 = int(datetime(2026, 11, 27, 1, 2, 3).timestamp())
    assert taken_at("Screenshot_20261127-010203.png", 100.0) == expected1

    # IMG_20250102_030405_app.jpg
    expected2 = int(datetime(2025, 1, 2, 3, 4, 5).timestamp())
    assert taken_at("IMG_20250102_030405_app.jpg", 100.0) == expected2

    # an impossible date
    assert taken_at("Screenshot_20260230-010203.png", 500.0) == 500

    # a name without date
    assert taken_at("photo.png", 700.0) == 700


def test_thumbnail_dimensions():
    # 1082x23625 image gives 360x800
    tall = np.zeros((23625, 1082, 3), dtype=np.uint8)
    thumb_tall = thumbnail(tall)
    assert thumb_tall.shape == (800, 360, 3)

    # 200x100 image stays 200x100
    small = np.zeros((100, 200, 3), dtype=np.uint8)
    thumb_small = thumbnail(small)
    assert thumb_small.shape == (100, 200, 3)


def test_a_pass_stops_at_one_batch(conn, tmp_path, monkeypatch):
    root, thumbs = tmp_path / "originals", tmp_path / "thumbs"
    thumbs.mkdir()
    monkeypatch.setattr("ekko.worker.scan.BATCH", 2)
    for name in ("a.png", "b.png", "c.png"):
        make_image(root / name)
    assert run_once(conn, root, thumbs, read=lambda image: []) == (2, 0)
    assert run_once(conn, root, thumbs, read=lambda image: []) == (1, 0)


def make_state(tmp_path, hashes: tuple[str, ...] = ()) -> Path:
    """Create a migrated state directory populated with tombstoned hashes."""
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)
    sconn = connect(str(state_dir / "state.sqlite3"))
    migrate(sconn, STATE_MIGRATIONS)
    if hashes:
        with write(sconn):
            for h in hashes:
                sconn.execute(
                    "INSERT INTO deleted (sha256, path, batch, deleted_at) VALUES (?, ?, 'b1', 1000)",
                    (h, f"deleted/{h}.png"),
                )
    sconn.close()
    return state_dir


def test_text_file_indexed_without_ocr(conn, tmp_path):
    root = tmp_path / "originals"
    root.mkdir(parents=True)
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    note = root / "notes.txt"
    note.write_bytes("\ufeffFirst line\n\n   \nSecond line\n".encode("utf-8"))
    past = time.time() - 30
    os.utime(note, (past, past))

    def fail_ocr(image):
        raise AssertionError("OCR must not run on text files")

    indexed, removed = run_once(conn, root, thumbs, read=fail_ocr, state=tmp_path / "no_state")
    assert (indexed, removed) == (1, 0)

    row = conn.execute("SELECT * FROM shots WHERE path = 'notes.txt'").fetchone()
    assert row["kind"] == "text"
    assert row["width"] == 0
    assert row["height"] == 0
    assert row["pages"] == 0
    assert row["sha256"] == file_sha256(note)
    assert not (thumbs / f"{row['id']}.webp").exists()

    lines = conn.execute("SELECT text, x, y, w, h, score FROM lines WHERE shot_id = ? ORDER BY seq", (row["id"],)).fetchall()
    assert [r["text"] for r in lines] == ["First line", "Second line"]
    assert all((r["x"], r["y"], r["w"], r["h"], r["score"]) == (0.0, 0.0, 0.0, 0.0, 1.0) for r in lines)
    assert conn.execute("SELECT folded FROM shots_fts WHERE rowid = ?", (row["id"],)).fetchone()["folded"] == text.fold("First line\nSecond line")


def test_pdf_fixture_and_empty_pdf(conn, tmp_path):
    root = tmp_path / "originals"
    root.mkdir(parents=True)
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    past = time.time() - 30

    sample = root / "sample.pdf"
    shutil.copyfile(Path(__file__).parent / "data" / "sample.pdf", sample)
    os.utime(sample, (past, past))

    empty = root / "empty.pdf"
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    with empty.open("wb") as f:
        writer.write(f)
    os.utime(empty, (past - 10, past - 10))

    def fail_ocr(image):
        raise AssertionError("OCR must not run on PDFs")

    indexed, removed = run_once(conn, root, thumbs, read=fail_ocr, state=tmp_path / "no_state")
    assert (indexed, removed) == (2, 0)

    sample_row = conn.execute("SELECT * FROM shots WHERE path = 'sample.pdf'").fetchone()
    assert sample_row["kind"] == "pdf"
    assert sample_row["pages"] == 2
    assert sample_row["width"] == 0
    assert sample_row["height"] == 0
    assert sample_row["sha256"] == file_sha256(sample)
    assert not (thumbs / f"{sample_row['id']}.webp").exists()
    sample_lines = [r["text"] for r in conn.execute("SELECT text FROM lines WHERE shot_id = ? ORDER BY seq", (sample_row["id"],)).fetchall()]
    joined = "\n".join(sample_lines)
    assert "Hello PDF world" in joined
    assert "Invoice 42" in joined

    empty_row = conn.execute("SELECT * FROM shots WHERE path = 'empty.pdf'").fetchone()
    assert empty_row["kind"] == "pdf"
    assert empty_row["pages"] == 1
    assert conn.execute("SELECT count(*) FROM lines WHERE shot_id = ?", (empty_row["id"],)).fetchone()[0] == 0
    assert not (thumbs / f"{empty_row['id']}.webp").exists()


def test_tombstoned_new_file_creates_stub_without_ocr(conn, tmp_path, monkeypatch):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    reup = root / "reup.png"
    make_image(reup)
    digest = file_sha256(reup)
    state_dir = make_state(tmp_path, [digest])

    def fail_decode(*args, **kwargs):
        raise AssertionError("decode must not run on tombstoned content")

    def fail_ocr(image):
        raise AssertionError("OCR must not run on tombstoned content")

    monkeypatch.setattr(cv2, "imread", fail_decode)
    indexed, removed = run_once(conn, root, thumbs, read=fail_ocr, state=state_dir)
    assert (indexed, removed) == (1, 0)

    row = conn.execute("SELECT * FROM shots WHERE path = 'reup.png'").fetchone()
    assert row["width"] == 0
    assert row["height"] == 0
    assert row["indexed_at"] == 0
    assert row["sha256"] == digest
    assert conn.execute("SELECT count(*) FROM lines WHERE shot_id = ?", (row["id"],)).fetchone()[0] == 0
    fts = conn.execute("SELECT folded, loose FROM shots_fts WHERE rowid = ?", (row["id"],)).fetchone()
    assert (fts["folded"], fts["loose"]) == ("", "")
    assert not (thumbs / f"{row['id']}.webp").exists()


def test_tombstoned_changed_file_keeps_old_row(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    target = root / "photo.png"
    make_image(target, width=400, height=300)
    state_dir = make_state(tmp_path)

    run_once(conn, root, thumbs, read=lambda image: [ocr.Line("Keep me", 0.1, 0.1, 0.5, 0.1, 0.9)], state=state_dir)
    old_row = conn.execute("SELECT * FROM shots WHERE path = 'photo.png'").fetchone()

    # replace file with bytes whose hash is tombstoned
    make_image(target, width=500, height=400, mtime=time.time() - 15)
    bad_digest = file_sha256(target)
    sconn = connect(str(state_dir / "state.sqlite3"))
    with write(sconn):
        sconn.execute("INSERT INTO deleted (sha256, path, batch, deleted_at) VALUES (?, 'other.png', 'b2', 1000)", (bad_digest,))
    sconn.close()

    def fail_ocr(image):
        raise AssertionError("OCR must not run on tombstoned changed file")

    indexed, removed = run_once(conn, root, thumbs, read=fail_ocr, state=state_dir)
    assert (indexed, removed) == (0, 0)
    cur_row = conn.execute("SELECT * FROM shots WHERE path = 'photo.png'").fetchone()
    assert cur_row["sha256"] == old_row["sha256"]
    assert cur_row["width"] == 400
    assert [r["text"] for r in conn.execute("SELECT text FROM lines WHERE shot_id = ?", (old_row["id"],))] == ["Keep me"]


def test_stub_revived_after_tombstone_removed(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    target = root / "revive.png"
    make_image(target, width=320, height=240)
    digest = file_sha256(target)
    state_dir = make_state(tmp_path, [digest])

    run_once(conn, root, thumbs, read=lambda image: [], state=state_dir)
    stub = conn.execute("SELECT * FROM shots WHERE path = 'revive.png'").fetchone()
    assert stub["indexed_at"] == 0

    sconn = connect(str(state_dir / "state.sqlite3"))
    with write(sconn):
        sconn.execute("DELETE FROM deleted WHERE sha256 = ?", (digest,))
    sconn.close()

    indexed, _ = run_once(
        conn,
        root,
        thumbs,
        read=lambda image: [ocr.Line("Back again", 0.1, 0.1, 0.5, 0.1, 0.9)],
        state=state_dir,
    )
    assert indexed == 1
    revived = conn.execute("SELECT * FROM shots WHERE path = 'revive.png'").fetchone()
    assert revived["id"] == stub["id"]
    assert revived["indexed_at"] > 0
    assert revived["width"] == 320
    assert [r["text"] for r in conn.execute("SELECT text FROM lines WHERE shot_id = ?", (stub["id"],))] == ["Back again"]
    assert (thumbs / f"{stub['id']}.webp").exists()


def test_missing_state_db_indexes_normally(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    make_image(root / "normal.png")
    missing_state = tmp_path / "absent"
    assert load_deleted(missing_state) == set()
    indexed, removed = run_once(conn, root, thumbs, read=lambda image: [], state=missing_state)
    assert (indexed, removed) == (1, 0)


def test_backfill_hashes_fills_empty_sha256(conn, tmp_path):
    root = tmp_path / "originals"
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    img = root / "legacy.png"
    make_image(img)
    st = img.stat()
    with write(conn):
        conn.execute(
            """
            INSERT INTO shots (path, size, mtime_ns, taken_at, width, height, indexed_at, kind, pages, sha256)
            VALUES ('legacy.png', ?, ?, 1000, 400, 300, 1000, 'image', 0, '')
            """,
            (st.st_size, st.st_mtime_ns),
        )

    def fail_ocr(image):
        raise AssertionError("OCR must not re-run during backfill")

    indexed, removed = run_once(conn, root, thumbs, read=fail_ocr, state=tmp_path / "no_state")
    assert (indexed, removed) == (0, 0)
    row = conn.execute("SELECT sha256 FROM shots WHERE path = 'legacy.png'").fetchone()
    assert row["sha256"] == file_sha256(img)
