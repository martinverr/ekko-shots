"""Tests for shots web interface and security."""

import hashlib
import importlib
from pathlib import Path
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt
import pytest

from ekko import config, db
from ekko.web import trash
from ekko.web.routes import upload
from tests.conftest import insert_shot

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER = "https://team.cloudflareaccess.com"

EXPECTED_CSP = (
    "default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self'; style-src 'self'; font-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def make_token(**changes):
    claims = {"aud": "aud-1", "iss": ISSUER, "exp": int(time.time()) + 60, "email": "me@example.com"} | changes
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, KEY, algorithm="RS256")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Set up a test environment with SQLite index, originals, and test web client."""
    index_dir = tmp_path / "index"
    index_dir.mkdir()
    thumbs_dir = index_dir / "thumbs"
    thumbs_dir.mkdir()
    originals_dir = tmp_path / "originals"
    originals_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    state_conn = db.connect(str(state_dir / "state.sqlite3"))
    db.migrate(state_conn, db.STATE_MIGRATIONS)
    state_conn.close()

    conn = db.connect(str(index_dir / "shots.sqlite3"))
    db.migrate(conn)

    # shot 1: older
    id1 = insert_shot(
        conn,
        path="shot1.png",
        taken_at=1000,
        lines=["first line hello", "invoice total 100 euro"],
        width=1080,
        height=2400,
    )
    (originals_dir / "shot1.png").write_bytes(b"image1-bytes")
    (thumbs_dir / f"{id1}.webp").write_bytes(b"thumb1-bytes")

    # shot 2: newer
    (originals_dir / "sub").mkdir()
    id2 = insert_shot(
        conn,
        path="sub/shot2.png",
        taken_at=2000,
        lines=["coffee receipt 5 euro", "payment done"],
        width=720,
        height=1280,
    )
    (originals_dir / "sub" / "shot2.png").write_bytes(b"image2-bytes")
    (thumbs_dir / f"{id2}.webp").write_bytes(b"thumb2-bytes")

    # shot 3: undecodable, newest
    id3 = insert_shot(
        conn,
        path="broken.png",
        taken_at=3000,
        lines=[],
        width=0,
        height=0,
    )
    (originals_dir / "broken.png").write_bytes(b"broken-bytes")

    # shot 4: path points outside originals
    id_outside = insert_shot(
        conn,
        path="../outside.png",
        taken_at=4000,
        lines=["outside file"],
    )

    monkeypatch.setenv("SHOTS_INDEX", str(index_dir))
    monkeypatch.setenv("SHOTS_ORIGINALS", str(originals_dir))
    monkeypatch.setenv("SHOTS_STATE", str(state_dir))
    monkeypatch.setenv("SHOTS_AUTH", "off")

    monkeypatch.setattr(config, "INDEX", index_dir)
    monkeypatch.setattr(config, "ORIGINALS", originals_dir)
    monkeypatch.setattr(config, "STATE", state_dir)
    from ekko import auth
    importlib.reload(auth)
    from ekko.web import app as web_app
    importlib.reload(web_app)

    client = TestClient(web_app.app, raise_server_exceptions=False)
    yield SimpleNamespace(
        client=client,
        conn=conn,
        index_dir=index_dir,
        originals_dir=originals_dir,
        thumbs_dir=thumbs_dir,
        state_dir=state_dir,
        id1=id1,
        id2=id2,
        id3=id3,
        id_outside=id_outside,
    )
    conn.close()


def assert_security_headers(resp):
    assert resp.headers["content-security-policy"] == EXPECTED_CSP
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["x-robots-tag"] == "noindex"


def test_grid_lists_newest_first(env):
    resp = env.client.get("/")
    assert resp.status_code == 200
    assert_security_headers(resp)
    assert resp.headers["cache-control"] == "no-store"
    assert '<div id="results">' in resp.text

    # id3 (taken_at 3000) before id2 (taken_at 2000) before id1 (taken_at 1000)
    pos3 = resp.text.find(f"/s/{env.id3}")
    pos2 = resp.text.find(f"/s/{env.id2}")
    pos1 = resp.text.find(f"/s/{env.id1}")
    assert -1 < pos3 < pos2 < pos1

    # cell links point to captions and images carry empty alt
    assert f'aria-labelledby="cap-{env.id2}"' in resp.text
    assert f'id="cap-{env.id2}"' in resp.text
    assert f'<img src="/thumb/{env.id2}" alt=""' in resp.text

    # undecodable shot shows filename inside tile-note instead of img
    assert '<span class="tile-note">broken.png</span>' in resp.text
    assert f"/thumb/{env.id3}" not in resp.text


def test_search_by_piece_of_word_and_caption(env):
    # piece of word "invo" matching "invoice"
    resp = env.client.get("/?q=invo")
    assert resp.status_code == 200
    assert f"/s/{env.id1}?q=invo" in resp.text
    assert "invoice total 100 euro" in resp.text
    assert f"/s/{env.id2}" not in resp.text

    # short term "pay" matching "payment"
    resp2 = env.client.get("/?q=pay")
    assert resp2.status_code == 200
    assert f"/s/{env.id2}?q=pay" in resp2.text
    assert "payment done" in resp2.text


def test_older_newer_links_keep_q(env):
    # insert 65 extra shots matching search term "pageitem"
    for i in range(65):
        insert_shot(
            env.conn,
            path=f"page_{i}.png",
            taken_at=5000 + i,
            lines=[f"pageitem line {i}"],
        )

    # page 1 has more results: Older appears, Newer does not
    r1 = env.client.get("/?q=pageitem")
    assert r1.status_code == 200
    assert "Older" in r1.text
    assert "Newer" not in r1.text
    assert "/?page=2&amp;q=pageitem" in r1.text or "/?page=2&q=pageitem" in r1.text

    # page 2: Newer appears and keeps q, Older does not since only 65 total
    r2 = env.client.get("/?page=2&q=pageitem")
    assert r2.status_code == 200
    assert "Newer" in r2.text
    assert "Older" not in r2.text
    assert "page=1" in r2.text
    assert "q=pageitem" in r2.text


def test_viewer_rects_and_details(env):
    # with query: one rect with 5 decimal numbers
    resp = env.client.get(f"/s/{env.id1}?q=invoice")
    assert resp.status_code == 200
    assert f'<image href="/file/{env.id1}"' in resp.text
    assert "<img" not in resp.text
    assert "style=" not in resp.text
    assert "<rect" in resp.text
    assert 'x="0.10000"' in resp.text
    assert 'y="0.10000"' in resp.text
    assert 'width="0.80000"' in resp.text
    assert 'height="0.05000"' in resp.text
    assert '<details open><summary>Text</summary><pre>' in resp.text
    assert "first line hello\ninvoice total 100 euro" in resp.text
    assert '<script type="module" src="/static/js/viewer.js"></script>' in resp.text
    assert '<a class="icon-btn close" href="/?q=invoice" aria-label="Close" data-tip="Close"' in resp.text
    assert "← Back" not in resp.text
    # Tab reaches the close icon first; autofocus would pin its tooltip on every open
    assert "autofocus" not in resp.text
    assert 'aria-label="Copy text"' in resp.text
    assert 'data-tip="Copy text"' in resp.text
    assert "Copy</button>" not in resp.text
    assert '<h1 class="shot-title" id="title"' in resp.text
    assert 'data-delete' in resp.text
    assert "Delete</button>" in resp.text
    assert "Original</a>" in resp.text
    assert 'class="stage"' in resp.text
    assert 'class="stage tall"' not in resp.text
    assert '<aside class="side">' in resp.text
    assert '<aside class="text">' in resp.text

    # without query: no rects inside svg
    resp_no_q = env.client.get(f"/s/{env.id1}")
    assert resp_no_q.status_code == 200
    shot_svg = resp_no_q.text.split('<svg class="shot"', 1)[1].split("</svg>\n", 1)[0]
    assert "<rect" not in shot_svg

    # shot with no lines omits details and copy button; viewer.js still loads for Esc/close; width 0 shows filename and no svg
    resp_empty = env.client.get(f"/s/{env.id3}")
    assert resp_empty.status_code == 200
    assert "<details" not in resp_empty.text
    assert "data-copy" not in resp_empty.text
    assert '<script type="module" src="/static/js/viewer.js"></script>' in resp_empty.text
    assert '<p class="empty">broken.png</p>' in resp_empty.text
    assert '<svg class="shot"' not in resp_empty.text
    assert '<aside class="text">' in resp_empty.text
    assert "style=" not in resp_empty.text

    # scrolling capture (height > 3 * width) gets tall stage class
    id_tall = insert_shot(
        env.conn,
        path="tall.png",
        taken_at=5000,
        lines=["tall screenshot"],
        width=720,
        height=2400,
    )
    resp_tall = env.client.get(f"/s/{id_tall}")
    assert resp_tall.status_code == 200
    assert 'class="stage tall"' in resp_tall.text


def test_xss_query_escaped(env):
    payload = "<script>alert(1)</script>"
    resp = env.client.get(f"/?q={payload}")
    assert resp.status_code == 200
    assert payload not in resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text
    assert "No screenshot contains “&lt;script&gt;alert(1)&lt;/script&gt;”." in resp.text


def test_file_endpoint_bytes_and_cache(env):
    resp = env.client.get(f"/file/{env.id1}")
    assert resp.status_code == 200
    assert resp.content == b"image1-bytes"
    assert resp.headers["cache-control"] == "private, max-age=86400"
    assert_security_headers(resp)


def test_file_outside_originals_gives_404(env):
    resp = env.client.get(f"/file/{env.id_outside}")
    assert resp.status_code == 404
    assert resp.text == "Not Found"
    assert_security_headers(resp)


def test_thumb_200_and_404(env):
    resp = env.client.get(f"/thumb/{env.id1}")
    assert resp.status_code == 200
    assert resp.content == b"thumb1-bytes"
    assert resp.headers["cache-control"] == "private, max-age=86400"

    resp_missing = env.client.get(f"/thumb/{env.id3}")
    assert resp_missing.status_code == 404


def test_unknown_ids_give_404(env):
    assert env.client.get("/s/999999").status_code == 404
    assert env.client.get("/file/999999").status_code == 404
    assert env.client.get("/thumb/999999").status_code == 404


def test_viewer_script_served(env):
    # static viewer script served with 200 and no-cache
    resp = env.client.get("/static/js/viewer.js")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, no-cache"
    assert "navigator.clipboard.writeText" in resp.text
    assert 'announce("Copied")' in resp.text
    assert 'announce("Copy failed")' in resp.text

    for path in (
        "/static/css/style.css",
        "/static/js/lib.js",
        "/static/js/toast.js",
        "/static/js/rename.js",
        "/static/js/grid.js",
        "/static/js/preview.js",
        "/static/js/filters.js",
        "/static/js/scrubber.js",
        "/static/js/add.js",
        "/static/js/tray.js",
    ):
        r = env.client.get(path)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "private, no-cache"

    assert env.client.get("/static/upload.js").status_code == 404


def test_security_headers_and_no_store(env):
    # on normal page
    r_page = env.client.get("/")
    assert_security_headers(r_page)
    assert r_page.headers["cache-control"] == "no-store"

    # on 404
    r_404 = env.client.get("/s/999999")
    assert_security_headers(r_404)
    assert r_404.headers["cache-control"] == "no-store"


def test_auth_on_enforces_tokens(env, monkeypatch):
    monkeypatch.delenv("SHOTS_AUTH", raising=False)
    monkeypatch.setenv("ACCESS_TEAM", "team")
    monkeypatch.setenv("ACCESS_AUD", "aud-1")
    monkeypatch.setenv("ACCESS_EMAILS", "me@example.com")

    from ekko import auth
    importlib.reload(auth)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(auth, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))

    from ekko.web import app as web_app
    importlib.reload(web_app)
    client = TestClient(web_app.app, raise_server_exceptions=False)

    # /health is always open
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.text == "ok"

    routes = ["/", f"/s/{env.id1}", f"/file/{env.id1}", f"/thumb/{env.id1}", "/static/css/style.css", "/static/js/viewer.js"]

    # 403 Forbidden without token
    for route in routes:
        resp = client.get(route)
        assert resp.status_code == 403, f"{route} did not return 403"
        assert resp.text == "Forbidden"
        assert_security_headers(resp)
        assert resp.headers["cache-control"] == "no-store"

    # 200 with valid token
    headers = {"cf-access-jwt-assertion": make_token()}
    for route in routes:
        resp = client.get(route, headers=headers)
        assert resp.status_code == 200, f"{route} did not return 200"


def test_missing_database_gives_503(tmp_path, monkeypatch):
    empty_index = tmp_path / "empty_index"
    empty_index.mkdir()
    empty_state = tmp_path / "empty_state"
    empty_state.mkdir()
    monkeypatch.setenv("SHOTS_INDEX", str(empty_index))
    monkeypatch.setenv("SHOTS_STATE", str(empty_state))
    monkeypatch.setenv("SHOTS_AUTH", "off")

    monkeypatch.setattr(config, "INDEX", empty_index)
    monkeypatch.setattr(config, "STATE", empty_state)
    from ekko import auth
    importlib.reload(auth)
    from ekko.web import app as web_app
    importlib.reload(web_app)

    client = TestClient(web_app.app, raise_server_exceptions=False)
    resp = client.get("/")
    assert resp.status_code == 503
    assert resp.text == "The index is not ready yet"
    assert resp.headers["cache-control"] == "no-store"
    assert_security_headers(resp)

    # index exists, state file missing still gives 503
    idx_conn = db.connect(str(empty_index / "shots.sqlite3"))
    db.migrate(idx_conn)
    idx_conn.close()
    resp2 = client.get("/")
    assert resp2.status_code == 503
    assert resp2.text == "The index is not ready yet"


PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
SAME_ORIGIN = {"origin": "http://testserver"}


def test_home_has_add_and_month_headings(env):
    resp = env.client.get("/")
    assert '<button class="icon-btn" type="button" popovertarget="add-box" aria-label="Add files" data-tip="Add files">' in resp.text
    assert '<div class="add-box float" id="add-box" popover>' in resp.text
    assert '<input class="visually-hidden" id="add-input" type="file" multiple autofocus' in resp.text
    assert "application/pdf" in resp.text
    assert 'href="#i-image-plus"' in resp.text
    assert '<script type="module" src="/static/js/add.js"></script>' in resp.text
    assert '<script type="module" src="/static/js/theme.js"></script>' in resp.text
    assert "upload.js" not in resp.text
    # every shot of the fixture is from January 1970: one heading for all of them
    assert resp.text.count('<h2 class="month" id="m-1970-01">January 1970</h2>') == 1
    assert f'data-id="{env.id1}" data-kind="image"' in resp.text
    assert 'data-fallback="' in resp.text
    assert "style=" not in resp.text


def test_theme_cookie_and_icons(env):
    r_none = env.client.get("/")
    assert r_none.status_code == 200
    assert '<html lang="en">' in r_none.text
    assert 'aria-pressed="false"' in r_none.text
    assert 'id="i-trash"' in r_none.text
    assert "style=" not in r_none.text

    r_dark = env.client.get("/", headers={"cookie": "theme=dark"})
    assert r_dark.status_code == 200
    assert '<html lang="en" data-theme="dark">' in r_dark.text
    assert 'aria-pressed="true"' in r_dark.text
    assert "style=" not in r_dark.text

    r_dark_shot = env.client.get(f"/s/{env.id1}", headers={"cookie": "theme=dark"})
    assert r_dark_shot.status_code == 200
    assert '<html lang="en" data-theme="dark">' in r_dark_shot.text
    assert 'id="i-trash"' in r_dark_shot.text
    assert "style=" not in r_dark_shot.text

    r_bad = env.client.get("/", headers={"cookie": "theme=<script>"})
    assert r_bad.status_code == 200
    assert "data-theme=" not in r_bad.text
    assert 'aria-pressed="false"' in r_bad.text


def test_static_cache_control(env):
    r_css = env.client.get("/static/css/style.css")
    assert r_css.status_code == 200
    assert r_css.headers["cache-control"] == "private, no-cache"

    r_theme = env.client.get("/static/js/theme.js")
    assert r_theme.status_code == 200
    assert r_theme.headers["cache-control"] == "private, no-cache"


def test_upload_stores_the_image_under_uploads(env):
    resp = env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": "Schermata%20del%20gioved%C3%AC.png"})
    assert resp.status_code == 201
    assert resp.json() == {
        "name": "Schermata del giovedì.png",
        "path": "uploads/Schermata del giovedì.png",
        "kind": "image",
        "restored": False,
    }
    assert (env.originals_dir / "uploads" / "Schermata del giovedì.png").read_bytes() == PNG
    # nothing half-written is left behind
    assert [p.name for p in (env.originals_dir / "uploads").iterdir()] == ["Schermata del giovedì.png"]


def test_upload_name_cannot_leave_the_folder_and_follows_the_content(env):
    jpeg = b"\xff\xd8\xff\xe0" + b"pixels"
    resp = env.client.post("/upload", content=jpeg, headers=SAME_ORIGIN | {"x-filename": "..%2F..%2Fevil%3Cb%3E.png"})
    assert resp.status_code == 201
    assert resp.json() == {
        "name": "evil_b_.jpg",
        "path": "uploads/evil_b_.jpg",
        "kind": "image",
        "restored": False,
    }
    assert (env.originals_dir / "uploads" / "evil_b_.jpg").exists()
    assert not (env.originals_dir.parent / "evil_b_.jpg").exists()

    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
    assert env.client.post("/upload", content=webp, headers=SAME_ORIGIN | {"x-filename": "C%3A%5Cshots%5Cwin.webp"}).json()["name"] == "win.webp"
    # no name at all, then the same name again
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN).json()["name"] == "screenshot.png"
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN).json()["name"] == "screenshot-2.png"
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": ".hidden.png"}).json()["name"] == "hidden.png"


def test_upload_kinds_limits_and_index_collision(env, monkeypatch):
    # PDF and text extensions follow content, .md is kept
    r_pdf = env.client.post("/upload", content=b"%PDF-1.4\nbody", headers=SAME_ORIGIN | {"x-filename": "report.png"})
    assert r_pdf.status_code == 201
    assert r_pdf.json() == {"name": "report.pdf", "path": "uploads/report.pdf", "kind": "pdf", "restored": False}
    assert (env.originals_dir / "uploads" / "report.pdf").read_bytes() == b"%PDF-1.4\nbody"

    r_txt = env.client.post("/upload", content=b"<svg onload=alert(1)>", headers=SAME_ORIGIN | {"x-filename": "a.png"})
    assert r_txt.status_code == 201
    assert r_txt.json() == {"name": "a.txt", "path": "uploads/a.txt", "kind": "text", "restored": False}
    assert (env.originals_dir / "uploads" / "a.txt").read_bytes() == b"<svg onload=alert(1)>"

    r_md = env.client.post("/upload", content=b"# Heading\nbody", headers=SAME_ORIGIN | {"x-filename": "notes.md"})
    assert r_md.status_code == 201
    assert r_md.json() == {"name": "notes.md", "path": "uploads/notes.md", "kind": "text", "restored": False}
    assert (env.originals_dir / "uploads" / "notes.md").read_bytes() == b"# Heading\nbody"

    # binary non-image/non-PDF and empty body are refused with 400
    assert env.client.post("/upload", content=b"\x00\x01\x02\x03", headers=SAME_ORIGIN | {"x-filename": "bin.png"}).status_code == 400
    assert env.client.post("/upload", content=b"\xff\xfe\xfd", headers=SAME_ORIGIN | {"x-filename": "bad.txt"}).status_code == 400
    assert env.client.post("/upload", content=b"", headers=SAME_ORIGIN).status_code == 400

    # name skips a path that exists only in the index
    insert_shot(env.conn, path="uploads/indexed.png", taken_at=9800, lines=[])
    r_idx = env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": "indexed.png"})
    assert r_idx.status_code == 201
    assert r_idx.json() == {"name": "indexed-2.png", "path": "uploads/indexed-2.png", "kind": "image", "restored": False}

    # per-kind size limits return 413
    monkeypatch.setattr(upload, "MAX_UPLOAD", {"image": 10, "pdf": 15, "text": 5})
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN).status_code == 413
    assert env.client.post("/upload", content=b"%PDF-1.4\n1234567", headers=SAME_ORIGIN).status_code == 413
    assert env.client.post("/upload", content=b"%PDF-1.4\n123456", headers=SAME_ORIGIN).status_code == 201
    assert env.client.post("/upload", content=b"123456", headers=SAME_ORIGIN).status_code == 413
    assert env.client.post("/upload", content=b"12345", headers=SAME_ORIGIN).status_code == 201


def test_upload_needs_the_same_origin(env):
    for headers in ({}, {"origin": "https://evil.example"}, {"origin": "null"}):
        resp = env.client.post("/upload", content=PNG, headers=headers)
        assert resp.status_code == 403
        assert_security_headers(resp)
    assert not (env.originals_dir / "uploads").exists()


def test_upload_needs_access(env, monkeypatch):
    monkeypatch.delenv("SHOTS_AUTH", raising=False)
    monkeypatch.setenv("ACCESS_TEAM", "team")
    monkeypatch.setenv("ACCESS_AUD", "aud-1")
    monkeypatch.setenv("ACCESS_EMAILS", "me@example.com")
    from ekko import auth
    importlib.reload(auth)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(auth, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))
    from ekko.web import app as web_app
    importlib.reload(web_app)
    client = TestClient(web_app.app, raise_server_exceptions=False)

    assert client.post("/upload", content=PNG, headers=SAME_ORIGIN).status_code == 403
    assert client.get("/static/js/add.js").status_code == 403
    good = SAME_ORIGIN | {"cf-access-jwt-assertion": make_token()}
    assert client.post("/upload", content=PNG, headers=good).status_code == 201


def test_text_and_pdf_tiles(env):
    id_txt = insert_shot(
        env.conn,
        path="notes.txt",
        taken_at=6000,
        lines=["First line of note", "Second line of note"],
        width=0,
        height=0,
        kind="text",
    )
    id_pdf1 = insert_shot(
        env.conn,
        path="one.pdf",
        taken_at=7000,
        lines=["One page PDF"],
        width=0,
        height=0,
        kind="pdf",
        pages=1,
    )
    id_pdf3 = insert_shot(
        env.conn,
        path="three.pdf",
        taken_at=8000,
        lines=["Three page PDF"],
        width=0,
        height=0,
        kind="pdf",
        pages=3,
    )

    resp = env.client.get("/")
    assert resp.status_code == 200
    assert f'data-id="{id_txt}" data-kind="text"' in resp.text
    assert '<span class="tile-text">First line of note\nSecond line of note</span>' in resp.text
    assert f'id="cap-{id_txt}" data-fallback="First line of note">First line of note</p>' in resp.text
    assert f'data-id="{id_pdf1}" data-kind="pdf"' in resp.text
    assert '<b>PDF</b><span>1 page</span>' in resp.text
    assert f'id="cap-{id_pdf1}" data-fallback="one.pdf">one.pdf</p>' in resp.text
    assert f'data-id="{id_pdf3}" data-kind="pdf"' in resp.text
    assert '<b>PDF</b><span>3 pages</span>' in resp.text
    assert f'id="cap-{id_pdf3}" data-fallback="three.pdf">three.pdf</p>' in resp.text

    q_resp = env.client.get("/?q=Second")
    assert q_resp.status_code == 200
    assert f'id="cap-{id_txt}" data-fallback="Second line of note">Second line of note</p>' in q_resp.text


def test_unreadable_pdf_tile(env):
    # pages = 0 is how the worker marks a PDF it could not open
    insert_shot(env.conn, path="broken.pdf", taken_at=9000, lines=[], kind="pdf", pages=0, width=0, height=0)
    insert_shot(env.conn, path="scan.pdf", taken_at=9001, lines=[], kind="pdf", pages=3, width=0, height=0)
    text = env.client.get("/").text
    assert "Can&#39;t be read" in text or "Can't be read" in text
    assert "3 pages" in text


def test_title_set_change_clear_and_viewer(env):
    # set title
    r1 = env.client.post(f"/title/{env.id1}", json={"title": "  My   Receipt  "}, headers=SAME_ORIGIN)
    assert r1.status_code == 200
    assert r1.json() == {"title": "My Receipt", "caption": "My Receipt"}

    home = env.client.get("/")
    assert home.status_code == 200
    assert f'data-title="My Receipt" id="cap-{env.id1}"' in home.text
    assert ">My Receipt</p>" in home.text
    assert 'data-rename aria-label="Rename"' in home.text
    assert '<div class="dock" id="dock" popover="manual">' in home.text
    assert 'id="toast"' in home.text
    assert 'id="announce"' in home.text
    assert '<script type="module" src="/static/js/grid.js"></script>' in home.text
    assert "style=" not in home.text

    viewer = env.client.get(f"/s/{env.id1}")
    assert viewer.status_code == 200
    assert 'id="title" data-title="My Receipt"' in viewer.text
    assert ">My Receipt</h1>" in viewer.text
    assert '<p class="when">' in viewer.text
    assert '<p class="when" hidden>' not in viewer.text
    assert 'data-rename>' in viewer.text
    assert "style=" not in viewer.text

    # change title
    r2 = env.client.post(f"/title/{env.id1}", json={"title": "Updated"}, headers=SAME_ORIGIN)
    assert r2.status_code == 200
    assert r2.json() == {"title": "Updated", "caption": "Updated"}

    # clear title
    r3 = env.client.post(f"/title/{env.id1}", json={"title": "   "}, headers=SAME_ORIGIN)
    assert r3.status_code == 200
    data3 = r3.json()
    assert data3["title"] == ""
    assert data3["caption"] != ""

    viewer_cleared = env.client.get(f"/s/{env.id1}")
    assert '<p class="when" hidden>' in viewer_cleared.text
    home_cleared = env.client.get("/")
    assert f'data-title="" id="cap-{env.id1}"' in home_cleared.text


def test_title_validation_and_errors(env):
    # over 120 chars -> 400
    r_long = env.client.post(f"/title/{env.id1}", json={"title": "a" * 121}, headers=SAME_ORIGIN)
    assert r_long.status_code == 400
    assert r_long.text == "Title too long"

    # exactly 120 chars after trimming -> 200
    r_ok = env.client.post(f"/title/{env.id1}", json={"title": f" {'a' * 120} "}, headers=SAME_ORIGIN)
    assert r_ok.status_code == 200

    # control characters dropped
    r_ctrl = env.client.post(f"/title/{env.id1}", json={"title": "hi\x00\x07\nthere"}, headers=SAME_ORIGIN)
    assert r_ctrl.status_code == 200
    assert r_ctrl.json() == {"title": "hi there", "caption": "hi there"}

    # unknown id -> 404
    assert env.client.post("/title/999999", json={"title": "x"}, headers=SAME_ORIGIN).status_code == 404

    # unhashed row -> 503
    id_unhashed = insert_shot(env.conn, path="unhashed.png", taken_at=9500, lines=[], sha256="")
    r_unhashed = env.client.post(f"/title/{id_unhashed}", json={"title": "x"}, headers=SAME_ORIGIN)
    assert r_unhashed.status_code == 503


def test_title_security_origin_content_type_and_access(env, monkeypatch):
    # cross-origin or missing origin -> 403
    for headers in ({}, {"origin": "https://evil.example"}):
        resp = env.client.post(f"/title/{env.id1}", json={"title": "x"}, headers=headers)
        assert resp.status_code == 403

    # form content type -> 415
    r_form = env.client.post(
        f"/title/{env.id1}",
        data={"title": "x"},
        headers=SAME_ORIGIN,
    )
    assert r_form.status_code == 415

    # Access enforced
    monkeypatch.delenv("SHOTS_AUTH", raising=False)
    monkeypatch.setenv("ACCESS_TEAM", "team")
    monkeypatch.setenv("ACCESS_AUD", "aud-1")
    monkeypatch.setenv("ACCESS_EMAILS", "me@example.com")
    from ekko import auth
    importlib.reload(auth)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(auth, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))
    from ekko.web import app as web_app
    importlib.reload(web_app)
    client = TestClient(web_app.app, raise_server_exceptions=False)

    assert client.post(f"/title/{env.id1}", json={"title": "x"}, headers=SAME_ORIGIN).status_code == 403
    good = SAME_ORIGIN | {"cf-access-jwt-assertion": make_token()}
    assert client.post(f"/title/{env.id1}", json={"title": "x"}, headers=good).status_code == 200


def test_title_search_and_follows_content(env):
    sha1 = env.conn.execute("SELECT sha256 FROM shots WHERE id = ?", (env.id1,)).fetchone()["sha256"]
    id_dup = insert_shot(env.conn, path="dup.png", taken_at=9900, lines=[], sha256=sha1)

    resp = env.client.post(f"/title/{env.id1}", json={"title": "March rent"}, headers=SAME_ORIGIN)
    assert resp.status_code == 200

    # ?q= finds by title on both shots sharing the sha256, and caption shows the title
    q_resp = env.client.get("/?q=march")
    assert q_resp.status_code == 200
    assert f'data-title="March rent" id="cap-{env.id1}"' in q_resp.text
    assert f'data-title="March rent" id="cap-{id_dup}"' in q_resp.text
    assert f"/s/{env.id2}" not in q_resp.text

    # mixed query: one term in title, one in text
    mix_resp = env.client.get("/?q=march+invoice")
    assert mix_resp.status_code == 200
    assert f"/s/{env.id1}" in mix_resp.text
    assert f"/s/{id_dup}" not in mix_resp.text

    # viewer on duplicate id also shows the title
    dup_viewer = env.client.get(f"/s/{id_dup}")
    assert ">March rent</h1>" in dup_viewer.text


def test_title_cleaning_keeps_words_apart_and_emoji_whole(env):
    headers = SAME_ORIGIN | {"content-type": "application/json"}
    for given, stored in (("a\nb", "a b"), ("a\x00b", "ab"), ("dev \U0001F469\u200d\U0001F4BB", "dev \U0001F469\u200d\U0001F4BB")):
        resp = env.client.post(f"/title/{env.id1}", json={"title": given}, headers=headers)
        assert resp.status_code == 200
        assert resp.json()["title"] == stored


def test_delete_restore_and_trash_visibility(env):
    r_del = env.client.post("/delete", json={"ids": [env.id1]}, headers=SAME_ORIGIN)
    assert r_del.status_code == 200
    data = r_del.json()
    assert len(data["batch"]) == 32
    assert data["deleted"] == [env.id1]

    # file and thumbnail remain on disk
    assert (env.originals_dir / "shot1.png").is_file()
    assert (env.thumbs_dir / f"{env.id1}.webp").is_file()

    # hidden from main grid, search, and normal viewer
    assert f"/s/{env.id1}" not in env.client.get("/").text
    assert f"/s/{env.id1}" not in env.client.get("/?q=invoice").text
    assert env.client.get(f"/s/{env.id1}").status_code == 404

    # still served in trash view, /file, and /thumb
    r_trash = env.client.get("/?in=trash")
    assert r_trash.status_code == 200
    assert f"/s/{env.id1}?in=trash" in r_trash.text
    assert f"/s/{env.id2}" not in r_trash.text

    r_viewer = env.client.get(f"/s/{env.id1}?in=trash")
    assert r_viewer.status_code == 200
    assert 'href="/?in=trash"' in r_viewer.text

    r_file = env.client.get(f"/file/{env.id1}")
    assert r_file.status_code == 200
    assert r_file.content == b"image1-bytes"

    r_thumb = env.client.get(f"/thumb/{env.id1}")
    assert r_thumb.status_code == 200
    assert r_thumb.content == b"thumb1-bytes"

    # restore by ids brings it back with the same id
    r_rest_ids = env.client.post("/restore", json={"ids": [env.id1]}, headers=SAME_ORIGIN)
    assert r_rest_ids.status_code == 200
    assert r_rest_ids.json() == {"restored": 1}
    assert f"/s/{env.id1}" in env.client.get("/").text
    assert env.client.get(f"/s/{env.id1}").status_code == 200

    # delete again and restore by batch
    batch2 = env.client.post("/delete", json={"ids": [env.id1]}, headers=SAME_ORIGIN).json()["batch"]
    assert env.client.get(f"/s/{env.id1}").status_code == 404
    r_rest_batch = env.client.post("/restore", json={"batch": batch2}, headers=SAME_ORIGIN)
    assert r_rest_batch.status_code == 200
    assert r_rest_batch.json() == {"restored": 1}
    assert f"/s/{env.id1}" in env.client.get("/").text


def test_purge_and_restore_purged_404(env):
    payload = b"purge-me-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    (env.originals_dir / "purge.png").write_bytes(payload)
    id_p = insert_shot(env.conn, path="purge.png", taken_at=9100, lines=[], sha256=sha)
    (env.thumbs_dir / f"{id_p}.webp").write_bytes(b"purge-thumb")

    batch = env.client.post("/delete", json={"ids": [id_p]}, headers=SAME_ORIGIN).json()["batch"]

    # purging a visible (non-trashed) item returns 404
    assert env.client.post("/purge", json={"ids": [env.id2]}, headers=SAME_ORIGIN).status_code == 404

    r_purge = env.client.post("/purge", json={"ids": [id_p]}, headers=SAME_ORIGIN)
    assert r_purge.status_code == 200
    assert r_purge.json() == {"purged": 1}
    assert not (env.originals_dir / "purge.png").exists()

    # tombstone remains with purged_at set, and routes answer 404
    sconn = db.connect(str(env.state_dir / "state.sqlite3"), readonly=True)
    try:
        row = sconn.execute("SELECT purged_at FROM deleted WHERE sha256 = ?", (sha,)).fetchone()
    finally:
        sconn.close()
    assert row is not None and row["purged_at"] is not None
    assert env.client.get(f"/s/{id_p}?in=trash").status_code == 404
    assert env.client.get(f"/file/{id_p}").status_code == 404
    assert env.client.get(f"/thumb/{id_p}").status_code == 404

    # restoring a purged item by ids or batch returns 404
    r_ids = env.client.post("/restore", json={"ids": [id_p]}, headers=SAME_ORIGIN)
    assert r_ids.status_code == 404
    assert r_ids.text == "Nothing to restore"
    r_batch = env.client.post("/restore", json={"batch": batch}, headers=SAME_ORIGIN)
    assert r_batch.status_code == 404
    assert r_batch.text == "Nothing to restore"
    assert env.client.post("/purge", json={"ids": [id_p]}, headers=SAME_ORIGIN).status_code == 404


def test_sweep_retention_copies_bytes_and_outside_originals(env):
    payload = b"sweep-item-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    (env.originals_dir / "keep.png").write_bytes(payload)
    id_keep = insert_shot(env.conn, path="keep.png", taken_at=9200, lines=[], sha256=sha)
    env.client.post("/delete", json={"ids": [id_keep]}, headers=SAME_ORIGIN)

    sconn = db.connect(str(env.state_dir / "state.sqlite3"), readonly=True)
    try:
        deleted_at = sconn.execute("SELECT deleted_at FROM deleted WHERE sha256 = ?", (sha,)).fetchone()["deleted_at"]
    finally:
        sconn.close()

    # before 30 days keeps the file and purged_at stays NULL
    trash.sweep(now=deleted_at + trash.TRASH_SECONDS - 1)
    assert (env.originals_dir / "keep.png").is_file()

    # synced-back copy at another path is removed at once, original stays
    (env.originals_dir / "dup.png").write_bytes(payload)
    insert_shot(env.conn, path="dup.png", taken_at=9201, lines=[], sha256=sha)
    trash.sweep(now=deleted_at + 10)
    assert not (env.originals_dir / "dup.png").exists()
    assert (env.originals_dir / "keep.png").is_file()

    # after 30 days removes the trashed file and sets purged_at
    trash.sweep(now=deleted_at + trash.TRASH_SECONDS)
    assert not (env.originals_dir / "keep.png").exists()
    sconn = db.connect(str(env.state_dir / "state.sqlite3"), readonly=True)
    try:
        purged_at = sconn.execute("SELECT purged_at FROM deleted WHERE sha256 = ?", (sha,)).fetchone()["purged_at"]
    finally:
        sconn.close()
    assert purged_at is not None

    # any copy after the purge is removed at once
    (env.originals_dir / "dup2.png").write_bytes(payload)
    insert_shot(env.conn, path="dup2.png", taken_at=9202, lines=[], sha256=sha)
    trash.sweep(now=deleted_at + trash.TRASH_SECONDS + 5)
    assert not (env.originals_dir / "dup2.png").exists()

    # changed bytes on disk are kept
    changed_orig = b"original-bytes"
    sha_changed = hashlib.sha256(changed_orig).hexdigest()
    (env.originals_dir / "changed.png").write_bytes(changed_orig)
    id_changed = insert_shot(env.conn, path="changed.png", taken_at=9203, lines=[], sha256=sha_changed)
    env.client.post("/delete", json={"ids": [id_changed]}, headers=SAME_ORIGIN)
    (env.originals_dir / "changed.png").write_bytes(b"replaced-bytes")
    trash.sweep(now=int(time.time()) + trash.TRASH_SECONDS + 10)
    assert (env.originals_dir / "changed.png").is_file()

    # path outside originals is never unlinked
    outside_bytes = b"outside-secret"
    outside_sha = hashlib.sha256(outside_bytes).hexdigest()
    outside_file = env.originals_dir.parent / "outside.png"
    outside_file.write_bytes(outside_bytes)
    with db.write(env.conn):
        env.conn.execute("UPDATE shots SET sha256 = ? WHERE id = ?", (outside_sha, env.id_outside))
    env.client.post("/delete", json={"ids": [env.id_outside]}, headers=SAME_ORIGIN)
    trash.sweep(now=int(time.time()) + trash.TRASH_SECONDS + 10)
    assert outside_file.is_file()
    assert trash.remove_file("../outside.png", outside_sha) is False


def test_sweep_keeps_a_duplicate_while_the_trashed_copy_is_gone(env):
    payload = b"duplicated-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    for name in ("first.png", "second.png"):
        (env.originals_dir / name).write_bytes(payload)
    id_first = insert_shot(env.conn, path="first.png", taken_at=9300, lines=[], sha256=sha)
    insert_shot(env.conn, path="second.png", taken_at=9301, lines=[], sha256=sha)
    env.client.post("/delete", json={"ids": [id_first]}, headers=SAME_ORIGIN)

    # a mirroring sync removed the trashed file: the other copy is all that is left
    (env.originals_dir / "first.png").unlink()
    trash.sweep(now=time.time())
    assert (env.originals_dir / "second.png").is_file()

    # with the trashed file back, the duplicate goes as usual
    (env.originals_dir / "first.png").write_bytes(payload)
    trash.sweep(now=time.time())
    assert not (env.originals_dir / "second.png").exists()
    assert (env.originals_dir / "first.png").is_file()


def test_sweep_loop_logs_and_continues(monkeypatch, caplog):
    import threading

    stop = threading.Event()
    calls = 0

    def fake_sweep():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        stop.set()

    monkeypatch.setattr(trash, "sweep", fake_sweep)
    monkeypatch.setattr(stop, "wait", lambda timeout: False)

    with caplog.at_level("ERROR"):
        trash._sweep_loop(stop)

    assert calls == 2
    assert "boom" in caplog.text


def test_upload_restores_trashed_and_clears_purged(env):
    sha = hashlib.sha256(PNG).hexdigest()
    (env.originals_dir / "kept.png").write_bytes(PNG)
    id_png = insert_shot(env.conn, path="kept.png", taken_at=9300, lines=[], sha256=sha)

    env.client.post("/delete", json={"ids": [id_png]}, headers=SAME_ORIGIN)
    assert env.client.get(f"/s/{id_png}").status_code == 404

    # uploading trashed bytes restores the original and stores nothing
    r_restore = env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": "new.png"})
    assert r_restore.status_code == 200
    assert r_restore.json() == {"name": "kept.png", "path": "kept.png", "kind": "image", "restored": True}
    assert not (env.originals_dir / "uploads").exists()
    assert env.client.get(f"/s/{id_png}").status_code == 200

    # purge, then upload the same bytes again: stores a new file and clears the tombstone
    env.client.post("/delete", json={"ids": [id_png]}, headers=SAME_ORIGIN)
    assert env.client.post("/purge", json={"ids": [id_png]}, headers=SAME_ORIGIN).status_code == 200
    r_new = env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": "revived.png"})
    assert r_new.status_code == 201
    assert (env.originals_dir / "uploads" / "revived.png").read_bytes() == PNG

    sconn = db.connect(str(env.state_dir / "state.sqlite3"), readonly=True)
    try:
        row = sconn.execute("SELECT 1 FROM deleted WHERE sha256 = ?", (sha,)).fetchone()
    finally:
        sconn.close()
    assert row is None


def test_kind_filter_and_file_responses_by_kind(env):
    (env.originals_dir / "notes.md").write_bytes(b"# Title\nbody")
    id_md = insert_shot(env.conn, path="notes.md", taken_at=9400, lines=["# Title", "body"], width=0, height=0, kind="text")
    (env.originals_dir / "doc.pdf").write_bytes(b"%PDF-1.4\n")
    id_pdf = insert_shot(env.conn, path="doc.pdf", taken_at=9401, lines=["pdf text"], width=0, height=0, kind="pdf", pages=2)
    # bogus thumbnail on disk for non-image must still 404
    (env.thumbs_dir / f"{id_pdf}.webp").write_bytes(b"fake")

    r_pdf_grid = env.client.get("/?kind=pdf")
    assert r_pdf_grid.status_code == 200
    assert f"/s/{id_pdf}?kind=pdf" in r_pdf_grid.text
    assert f"/s/{id_md}" not in r_pdf_grid.text
    assert f"/s/{env.id1}" not in r_pdf_grid.text

    # unknown kind is ignored
    r_bogus = env.client.get("/?kind=exe")
    assert r_bogus.status_code == 200
    assert f"/s/{env.id1}" in r_bogus.text
    assert f"/s/{id_pdf}" in r_bogus.text

    # PDF /file is application/pdf + attachment; .md is text/plain
    r_pdf_file = env.client.get(f"/file/{id_pdf}")
    assert r_pdf_file.status_code == 200
    assert r_pdf_file.headers["content-type"] == "application/pdf"
    assert r_pdf_file.headers["content-disposition"] == "attachment; filename*=UTF-8''doc.pdf"
    assert_security_headers(r_pdf_file)

    r_md_file = env.client.get(f"/file/{id_md}")
    assert r_md_file.status_code == 200
    assert r_md_file.headers["content-type"] == "text/plain; charset=utf-8"
    assert "content-disposition" not in r_md_file.headers
    assert_security_headers(r_md_file)

    assert env.client.get(f"/thumb/{id_pdf}").status_code == 404
    assert env.client.get(f"/thumb/{id_md}").status_code == 404


def test_trash_endpoints_security_and_validation(env, monkeypatch):
    for endpoint, body in (
        ("/delete", {"ids": [env.id1]}),
        ("/restore", {"ids": [env.id1]}),
        ("/purge", {"ids": [env.id1]}),
    ):
        for headers in ({}, {"origin": "https://evil.example"}):
            assert env.client.post(endpoint, json=body, headers=headers).status_code == 403
        assert env.client.post(endpoint, data={"ids": "1"}, headers=SAME_ORIGIN).status_code == 415
        assert env.client.post(endpoint, json={"ids": list(range(1, 202))}, headers=SAME_ORIGIN).status_code == 422
        assert env.client.post(endpoint, json={"ids": []}, headers=SAME_ORIGIN).status_code == 422

    # restore requires exactly one of ids or batch
    assert env.client.post("/restore", json={}, headers=SAME_ORIGIN).status_code == 422
    assert env.client.post("/restore", json={"ids": [1], "batch": "a" * 32}, headers=SAME_ORIGIN).status_code == 422
    assert env.client.post("/restore", json={"batch": "invalid"}, headers=SAME_ORIGIN).status_code == 422

    # unhashed row -> 503
    id_unhashed = insert_shot(env.conn, path="unhashed2.png", taken_at=9501, lines=[], sha256="")
    r_unhashed = env.client.post("/delete", json={"ids": [id_unhashed]}, headers=SAME_ORIGIN)
    assert r_unhashed.status_code == 503

    # Access enforced
    monkeypatch.delenv("SHOTS_AUTH", raising=False)
    monkeypatch.setenv("ACCESS_TEAM", "team")
    monkeypatch.setenv("ACCESS_AUD", "aud-1")
    monkeypatch.setenv("ACCESS_EMAILS", "me@example.com")
    from ekko import auth
    importlib.reload(auth)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(auth, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))
    from ekko.web import app as web_app
    importlib.reload(web_app)
    client = TestClient(web_app.app, raise_server_exceptions=False)

    assert client.post("/delete", json={"ids": [env.id1]}, headers=SAME_ORIGIN).status_code == 403
    good = SAME_ORIGIN | {"cf-access-jwt-assertion": make_token()}
    batch = client.post("/delete", json={"ids": [env.id1]}, headers=good).json()["batch"]
    assert client.post("/restore", json={"batch": batch}, headers=SAME_ORIGIN).status_code == 403
    assert client.post("/purge", json={"ids": [env.id1]}, headers=SAME_ORIGIN).status_code == 403
    assert client.post("/restore", json={"batch": batch}, headers=good).status_code == 200


def test_viewer_by_kind(env):
    id_txt = insert_shot(
        env.conn,
        path="note.txt",
        taken_at=9600,
        lines=["first line", "invoice match line", "last line"],
        width=0,
        height=0,
        kind="text",
    )
    r_txt = env.client.get(f"/s/{id_txt}?q=invoice")
    assert r_txt.status_code == 200
    assert 'class="stage-text"' in r_txt.text
    assert "<mark>invoice match line</mark>" in r_txt.text
    assert "<mark>first line</mark>" not in r_txt.text
    side_actions = r_txt.text.split('<div class="side-actions">', 1)[1].split("</div>", 1)[0]
    stage_text = r_txt.text.split('<div class="stage-text">', 1)[1].split("</div>", 1)[0]
    assert "data-copy" in side_actions
    assert "Copy text</button>" in side_actions
    assert side_actions.index("data-copy") < side_actions.index("data-rename")
    assert "data-copy" not in stage_text
    assert '<aside class="text"' not in r_txt.text
    assert "Plain text</a>" in r_txt.text
    assert "style=" not in r_txt.text

    id_empty_txt = insert_shot(env.conn, path="empty.txt", taken_at=9604, lines=[], width=0, height=0, kind="text")
    r_empty_txt = env.client.get(f"/s/{id_empty_txt}")
    assert r_empty_txt.status_code == 200
    assert "No text found" in r_empty_txt.text
    assert "data-copy" not in r_empty_txt.text

    id_pdf = insert_shot(
        env.conn,
        path="report.pdf",
        taken_at=9601,
        lines=["page one text"],
        width=0,
        height=0,
        kind="pdf",
        pages=3,
    )
    r_pdf = env.client.get(f"/s/{id_pdf}")
    assert r_pdf.status_code == 200
    assert "Download PDF</a>" in r_pdf.text
    assert '<div class="tile-pdf">' in r_pdf.text
    assert "<span>3 pages</span>" in r_pdf.text
    assert '<aside class="text">' in r_pdf.text
    assert "<details open><summary>Text</summary><pre>page one text</pre></details>" in r_pdf.text
    assert "style=" not in r_pdf.text

    id_bad_pdf = insert_shot(env.conn, path="bad.pdf", taken_at=9602, lines=[], width=0, height=0, kind="pdf", pages=0)
    r_home = env.client.get("/")
    assert "Can&#39;t be read" in r_home.text or "Can't be read" in r_home.text
    r_bad = env.client.get(f"/s/{id_bad_pdf}")
    assert r_bad.status_code == 200
    assert "Can&#39;t be read" in r_bad.text or "Can't be read" in r_bad.text
    assert "<details" not in r_bad.text

    id_scan = insert_shot(env.conn, path="scan.pdf", taken_at=9603, lines=[], width=0, height=0, kind="pdf", pages=2)
    r_scan = env.client.get(f"/s/{id_scan}")
    assert r_scan.status_code == 200
    assert "<span>2 pages</span>" in r_scan.text
    assert "No text found" in r_scan.text


def test_preview_dialog_and_viewer_attributes(env):
    home = env.client.get("/")
    assert home.status_code == 200
    assert '<body data-page="home">' in home.text
    assert '<dialog id="preview" class="preview" aria-label="Preview"></dialog>' in home.text
    assert "style=" not in home.text

    viewer = env.client.get(f"/s/{env.id1}?q=invoice")
    assert viewer.status_code == 200
    assert '<body data-page="viewer">' in viewer.text
    assert f'<main class="viewer" data-id="{env.id1}" data-back="/?q=invoice">' in viewer.text
    assert "autofocus" not in viewer.text
    assert "style=" not in viewer.text


def test_selection_mode_markup(env):
    resp = env.client.get("/")
    assert resp.status_code == 200
    assert (
        f'data-select aria-label="Select to delete" aria-describedby="cap-{env.id1}" data-tip="Select to delete"'
        in resp.text
    )
    assert 'href="#i-trash"' in resp.text
    assert (
        f'<button class="pick" type="button" role="checkbox" aria-checked="false" aria-labelledby="cap-{env.id1}" hidden>'
        in resp.text
    )
    assert 'href="#i-check"' in resp.text
    assert '<div class="bulk float" id="bulk" hidden>' in resp.text
    assert 'data-cancel aria-label="Cancel selection" data-tip="Cancel" data-tip-pos="above"' in resp.text
    assert 'data-all aria-label="Select all" data-tip="Select all" data-tip-pos="above"' in resp.text
    assert "data-delete" in resp.text
    assert "Delete</button>" in resp.text
    assert "style=" not in resp.text


def test_trash_view_and_viewer_actions(env):
    # empty trash renders "Trash is empty." and trash bulk bar without month headings
    empty_resp = env.client.get("/?in=trash")
    assert empty_resp.status_code == 200
    assert "Trash is empty." in empty_resp.text
    assert 'class="month"' not in empty_resp.text
    assert "data-purge" in empty_resp.text
    assert "style=" not in empty_resp.text

    # delete two shots and backdate one to the final day so both "days left" and "Last day" are checked
    env.client.post("/delete", json={"ids": [env.id1, env.id2]}, headers=SAME_ORIGIN)
    sha2 = env.conn.execute("SELECT sha256 FROM shots WHERE id = ?", (env.id2,)).fetchone()["sha256"]
    sconn = db.connect(str(env.state_dir / "state.sqlite3"))
    try:
        with db.write(sconn):
            sconn.execute(
                "UPDATE deleted SET deleted_at = ? WHERE sha256 = ?",
                (int(time.time()) - trash.TRASH_SECONDS + 3600, sha2),
            )
    finally:
        sconn.close()

    trash_resp = env.client.get("/?in=trash")
    assert trash_resp.status_code == 200
    assert 'class="month"' not in trash_resp.text
    assert "30 days left" in trash_resp.text
    assert f'id="cap-{env.id2}" data-fallback="Last day">Last day</p>' in trash_resp.text
    assert f'data-restore aria-label="Restore" aria-describedby="cap-{env.id1}" data-tip="Restore"' in trash_resp.text
    assert 'data-select aria-label="Select to delete forever"' in trash_resp.text
    assert "data-rename" not in trash_resp.text
    assert "data-delete" not in trash_resp.text
    assert "data-purge" in trash_resp.text
    assert "Delete forever?" in trash_resp.text
    assert "Restore</button>" in trash_resp.text
    assert "style=" not in trash_resp.text

    # title still takes precedence over days-left caption while data-fallback keeps days left
    sha1 = env.conn.execute("SELECT sha256 FROM shots WHERE id = ?", (env.id1,)).fetchone()["sha256"]
    sconn = db.connect(str(env.state_dir / "state.sqlite3"))
    try:
        with db.write(sconn):
            sconn.execute("INSERT INTO titles (sha256, title, folded) VALUES (?, ?, ?)", (sha1, "Kept note", "kept note"))
    finally:
        sconn.close()
    titled_trash = env.client.get("/?in=trash")
    assert f'id="cap-{env.id1}" data-fallback="30 days left">Kept note</p>' in titled_trash.text

    # viewer in trash shows Restore and Delete forever, no Rename or Delete
    viewer_resp = env.client.get(f"/s/{env.id1}?in=trash")
    assert viewer_resp.status_code == 200
    assert 'data-back="/?in=trash"' in viewer_resp.text
    assert "data-restore>" in viewer_resp.text
    assert "Restore</button>" in viewer_resp.text
    assert "data-purge>" in viewer_resp.text
    assert "Delete forever" in viewer_resp.text
    assert "data-rename" not in viewer_resp.text
    assert "data-delete" not in viewer_resp.text
    assert "Original</a>" in viewer_resp.text
    assert "style=" not in viewer_resp.text


def test_filter_panel_entries_counts_and_active(env):
    insert_shot(env.conn, path="note.txt", taken_at=9700, lines=["invoice line"], width=0, height=0, kind="text")
    insert_shot(env.conn, path="doc.pdf", taken_at=9701, lines=["invoice pdf"], width=0, height=0, kind="pdf", pages=2)
    env.client.post("/delete", json={"ids": [env.id3]}, headers=SAME_ORIGIN)

    r_home = env.client.get("/?page=2")
    assert r_home.status_code == 200
    assert '<script type="module" src="/static/js/filters.js"></script>' in r_home.text
    assert '<nav class="filters float" id="filters" aria-label="Filter">' in r_home.text
    assert '<div class="filters-scrim" hidden></div>' in r_home.text
    assert 'class="icon-btn filter-btn"' in r_home.text
    assert 'aria-label="Filter"' in r_home.text
    assert 'aria-controls="filters"' in r_home.text
    assert 'aria-expanded="false"' in r_home.text

    nav = r_home.text.split('<nav class="filters float"', 1)[1].split("</nav>", 1)[0]
    p_all = nav.index(">All<")
    p_img = nav.index(">Images<")
    p_txt = nav.index(">Text<")
    p_pdf = nav.index(">PDF<")
    p_trash = nav.index(">Trash<")
    assert p_all < p_img < p_txt < p_pdf < p_trash

    # counts present without q: 5 visible total (3 images including outside, 1 text, 1 pdf), 1 in trash
    assert '<a class="filter" href="/" aria-current="page">' in nav
    assert '<span class="filter-label">All</span><span class="filter-count">5</span>' in nav
    assert '<span class="filter-label">Images</span><span class="filter-count">3</span>' in nav
    assert '<span class="filter-label">Text</span><span class="filter-count">1</span>' in nav
    assert '<span class="filter-label">PDF</span><span class="filter-count">1</span>' in nav
    assert '<span class="filter-label">Trash</span><span class="filter-count">1</span>' in nav
    assert "style=" not in r_home.text

    # with q: counts absent, hrefs keep q and drop page
    r_q = env.client.get("/?q=invoice&page=2")
    assert r_q.status_code == 200
    nav_q = r_q.text.split('<nav class="filters float"', 1)[1].split("</nav>", 1)[0]
    assert 'class="filter-count"' not in nav_q
    assert 'href="/?q=invoice"' in nav_q
    assert 'href="/?kind=image&amp;q=invoice"' in nav_q
    assert 'href="/?kind=text&amp;q=invoice"' in nav_q
    assert 'href="/?kind=pdf&amp;q=invoice"' in nav_q
    assert 'href="/?in=trash&amp;q=invoice"' in nav_q

    # ?kind=pdf&q=invoice: PDF active, button reads "Filter: PDF", search keeps kind
    r_pdf = env.client.get("/?kind=pdf&q=invoice")
    assert r_pdf.status_code == 200
    assert 'class="icon-btn filter-btn is-active"' in r_pdf.text
    assert 'aria-label="Filter: PDF"' in r_pdf.text
    assert '<span>PDF</span>' in r_pdf.text
    form_pdf = r_pdf.text.split('<form class="search"', 1)[1].split("</form>", 1)[0]
    assert '<input type="hidden" name="kind" value="pdf">' in form_pdf
    assert 'name="in"' not in form_pdf
    nav_pdf = r_pdf.text.split('<nav class="filters float"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/?kind=pdf&amp;q=invoice" aria-current="page"' in nav_pdf
    assert 'href="/?q=invoice" aria-current="page"' not in nav_pdf

    # ?in=trash&kind=pdf&q=invoice: Trash toggle drops in, kind keeps in, form carries both
    r_trash_pdf = env.client.get("/?in=trash&kind=pdf&q=invoice")
    assert r_trash_pdf.status_code == 200
    assert 'aria-label="Filter: Trash"' in r_trash_pdf.text
    assert '<span>Trash</span>' in r_trash_pdf.text
    form_tp = r_trash_pdf.text.split('<form class="search"', 1)[1].split("</form>", 1)[0]
    assert '<input type="hidden" name="in" value="trash">' in form_tp
    assert '<input type="hidden" name="kind" value="pdf">' in form_tp
    nav_tp = r_trash_pdf.text.split('<nav class="filters float"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/?in=trash&amp;kind=pdf&amp;q=invoice" aria-current="page"' in nav_tp
    assert 'href="/?kind=pdf&amp;q=invoice" aria-current="page"' in nav_tp
    assert 'href="/?q=invoice" aria-current="page"' not in nav_tp


def test_filter_pagination_keeps_kind_and_in(env):
    ids = []
    for i in range(65):
        ids.append(insert_shot(env.conn, path=f"doc_{i}.pdf", taken_at=5000 + i, lines=[], kind="pdf", pages=1))

    r1 = env.client.get("/?kind=pdf")
    assert r1.status_code == 200
    pag1 = r1.text.split('<nav class="pagination">', 1)[1].split("</nav>", 1)[0]
    assert 'href="/?page=2&amp;kind=pdf"' in pag1

    r2 = env.client.get("/?page=2&kind=pdf")
    assert r2.status_code == 200
    pag2 = r2.text.split('<nav class="pagination">', 1)[1].split("</nav>", 1)[0]
    assert 'href="/?page=1&amp;kind=pdf"' in pag2

    # trash pagination preserves both in=trash and kind=pdf
    env.client.post("/delete", json={"ids": ids}, headers=SAME_ORIGIN)
    rt = env.client.get("/?in=trash&kind=pdf&page=2")
    assert rt.status_code == 200
    pag_t = rt.text.split('<nav class="pagination">', 1)[1].split("</nav>", 1)[0]
    assert 'href="/?page=1&amp;in=trash&amp;kind=pdf"' in pag_t


def test_status_endpoint_states_order_and_validation(env):
    id_txt = insert_shot(env.conn, path="uploads/note.txt", taken_at=9801, lines=["a", "b"], width=0, height=0, kind="text")
    id_pdf = insert_shot(env.conn, path="uploads/doc.pdf", taken_at=9802, lines=["one"], width=0, height=0, kind="pdf", pages=3)
    id_bad_pdf = insert_shot(env.conn, path="uploads/bad.pdf", taken_at=9803, lines=[], width=0, height=0, kind="pdf", pages=0)
    # trashed item must answer waiting
    env.client.post("/delete", json={"ids": [env.id2]}, headers=SAME_ORIGIN)

    paths = [
        "uploads/missing.png",
        "uploads/note.txt",
        "broken.png",
        "sub/shot2.png",
        "uploads/bad.pdf",
        "uploads/doc.pdf",
        "shot1.png",
    ]
    resp = env.client.get("/status", params=[("path", p) for p in paths])
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == {
        "items": [
            {"path": "uploads/missing.png", "state": "waiting"},
            {"path": "uploads/note.txt", "state": "read", "id": id_txt, "kind": "text", "lines": 2},
            {"path": "broken.png", "state": "unreadable", "id": env.id3},
            {"path": "sub/shot2.png", "state": "waiting"},
            {"path": "uploads/bad.pdf", "state": "unreadable", "id": id_bad_pdf},
            {"path": "uploads/doc.pdf", "state": "read", "id": id_pdf, "kind": "pdf", "lines": 1},
            {"path": "shot1.png", "state": "read", "id": env.id1, "kind": "image", "lines": 2},
        ]
    }

    assert env.client.get("/status").status_code == 400
    assert env.client.get("/status", params=[("path", f"p{i}") for i in range(61)]).status_code == 400
    assert env.client.get("/status", params={"path": "a" * 301}).status_code == 400
    assert env.client.get("/status", params={"path": "a" * 300}).status_code == 200


def test_home_has_tray_markup(env):
    resp = env.client.get("/")
    assert resp.status_code == 200
    assert '<section class="tray float" id="tray" aria-label="Uploads" hidden>' in resp.text
    assert '<ul class="tray-rows" id="tray-rows"></ul>' in resp.text
    assert '<template id="t-tray-row">' in resp.text
    assert "data-collapse" in resp.text
    assert "data-close" in resp.text
    assert "style=" not in resp.text


def test_scrubber_months_on_grid_and_absent_in_trash(env):
    # Nov 2026 (two items share one month link) and Oct 2026 in UTC+1/UTC
    insert_shot(env.conn, path="nov_a.png", taken_at=1794700000, lines=[])
    insert_shot(env.conn, path="nov_b.png", taken_at=1794600000, lines=[])
    insert_shot(env.conn, path="oct.png", taken_at=1792000000, lines=[])

    r_home = env.client.get("/")
    assert r_home.status_code == 200
    assert '<script type="module" src="/static/js/scrubber.js"></script>' in r_home.text
    assert '<nav class="scrubber" aria-label="Months" hidden>' in r_home.text
    scrubber = r_home.text.split('<nav class="scrubber" aria-label="Months" hidden>', 1)[1].split("</nav>", 1)[0]
    assert scrubber.count('href="#m-2026-11"') == 1
    assert '<li><a href="#m-2026-11">Nov 2026</a></li>' in scrubber
    assert '<li><a href="#m-2026-10">Oct 2026</a></li>' in scrubber
    assert '<li><a href="#m-1970-01">Jan 1970</a></li>' in scrubber
    assert scrubber.index("#m-2026-11") < scrubber.index("#m-2026-10") < scrubber.index("#m-1970-01")
    assert "style=" not in r_home.text

    env.client.post("/delete", json={"ids": [env.id1]}, headers=SAME_ORIGIN)
    r_trash = env.client.get("/?in=trash")
    assert r_trash.status_code == 200
    assert '<nav class="scrubber"' not in r_trash.text




