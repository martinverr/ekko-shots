"""Tests for shots web interface and security."""

import importlib
from pathlib import Path
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt
import pytest

import db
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

    import access
    importlib.reload(access)
    import web
    importlib.reload(web)

    client = TestClient(web.app, raise_server_exceptions=False)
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

    for path in ("/static/js/lib.js", "/static/js/toast.js", "/static/js/rename.js", "/static/js/grid.js"):
        r = env.client.get(path)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "private, no-cache"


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

    import access
    importlib.reload(access)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(access, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))

    import web
    importlib.reload(web)
    client = TestClient(web.app, raise_server_exceptions=False)

    # /health is always open
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.text == "ok"

    routes = ["/", f"/s/{env.id1}", f"/file/{env.id1}", f"/thumb/{env.id1}", "/static/style.css", "/static/js/viewer.js"]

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

    import access
    importlib.reload(access)
    import web
    importlib.reload(web)

    client = TestClient(web.app, raise_server_exceptions=False)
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
    assert '<input class="visually-hidden" id="add" type="file" multiple' in resp.text
    assert '<label class="icon-btn" for="add" aria-label="Add files" data-tip="Add files">' in resp.text
    assert 'href="#i-image-plus"' in resp.text
    assert '<script src="/static/upload.js" defer></script>' in resp.text
    assert '<script type="module" src="/static/js/theme.js"></script>' in resp.text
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
    r_css = env.client.get("/static/style.css")
    assert r_css.status_code == 200
    assert r_css.headers["cache-control"] == "private, no-cache"

    r_theme = env.client.get("/static/js/theme.js")
    assert r_theme.status_code == 200
    assert r_theme.headers["cache-control"] == "private, no-cache"


def test_upload_stores_the_image_under_uploads(env):
    resp = env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": "Schermata%20del%20gioved%C3%AC.png"})
    assert resp.status_code == 201
    assert resp.text == "Schermata del giovedì.png"
    assert (env.originals_dir / "uploads" / resp.text).read_bytes() == PNG
    # nothing half-written is left behind
    assert [p.name for p in (env.originals_dir / "uploads").iterdir()] == [resp.text]


def test_upload_name_cannot_leave_the_folder_and_follows_the_content(env):
    jpeg = b"\xff\xd8\xff\xe0" + b"pixels"
    resp = env.client.post("/upload", content=jpeg, headers=SAME_ORIGIN | {"x-filename": "..%2F..%2Fevil%3Cb%3E.png"})
    assert resp.status_code == 201
    assert resp.text == "evil_b_.jpg"
    assert (env.originals_dir / "uploads" / "evil_b_.jpg").exists()
    assert not (env.originals_dir.parent / "evil_b_.jpg").exists()

    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
    assert env.client.post("/upload", content=webp, headers=SAME_ORIGIN | {"x-filename": "C%3A%5Cshots%5Cwin.webp"}).text == "win.webp"
    # no name at all, then the same name again
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN).text == "screenshot.png"
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN).text == "screenshot-2.png"
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN | {"x-filename": ".hidden.png"}).text == "hidden.png"


def test_upload_refuses_what_is_not_an_image_or_too_large(env, monkeypatch):
    resp = env.client.post("/upload", content=b"<svg onload=alert(1)>", headers=SAME_ORIGIN | {"x-filename": "a.png"})
    assert resp.status_code == 400
    assert env.client.post("/upload", content=b"", headers=SAME_ORIGIN).status_code == 400

    import web
    monkeypatch.setattr(web, "MAX_UPLOAD", 10)
    assert env.client.post("/upload", content=PNG, headers=SAME_ORIGIN).status_code == 413
    assert not (env.originals_dir / "uploads").exists() or not list((env.originals_dir / "uploads").iterdir())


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
    import access
    importlib.reload(access)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(access, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))
    import web
    importlib.reload(web)
    client = TestClient(web.app, raise_server_exceptions=False)

    assert client.post("/upload", content=PNG, headers=SAME_ORIGIN).status_code == 403
    assert client.get("/static/upload.js").status_code == 403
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
    import access
    importlib.reload(access)
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(access, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))
    import web
    importlib.reload(web)
    client = TestClient(web.app, raise_server_exceptions=False)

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

