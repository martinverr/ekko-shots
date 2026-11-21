"""Tests for search querying and matching lines."""

from db import connect, write
from search import find, matching_lines, terms
from tests.conftest import insert_shot
from text import fold


def test_terms_blank_and_whitespace():
    assert terms("") == []
    assert terms("   ") == []
    assert terms("  hello   world  ") == ["hello", "world"]


def test_search_substring_inside_word(conn):
    insert_shot(conn, "s1.png", 100, ["gatto nella scatola"])
    results, has_more = find(conn, "cat")
    assert len(results) == 1
    assert results[0]["path"] == "s1.png"
    assert not has_more


def test_search_accent_insensitive_both_ways(conn):
    insert_shot(conn, "accented.png", 100, ["Perché fai così?"])
    insert_shot(conn, "unaccented.png", 200, ["perche fai cosi?"])

    # accented query matches unaccented doc
    res1, _ = find(conn, "Perché")
    assert {r["path"] for r in res1} == {"accented.png", "unaccented.png"}

    # unaccented query matches accented doc
    res2, _ = find(conn, "perche")
    assert {r["path"] for r in res2} == {"accented.png", "unaccented.png"}


def test_search_all_terms_required(conn):
    insert_shot(conn, "both.png", 100, ["mela", "banana"])
    insert_shot(conn, "only_one.png", 200, ["mela", "arancia"])

    res, _ = find(conn, "mela banana")
    assert len(res) == 1
    assert res[0]["path"] == "both.png"


def test_search_two_character_term(conn):
    insert_shot(conn, "short.png", 100, ["to be or not to be"])
    insert_shot(conn, "other.png", 200, ["nothing here"])

    res, _ = find(conn, "to")
    assert len(res) == 1
    assert res[0]["path"] == "short.png"


def test_search_percent_and_quote_literal(conn):
    insert_shot(conn, "special.png", 100, ['sconto 50% "speciale"'])

    res_pct, _ = find(conn, "50%")
    assert len(res_pct) == 1
    assert res_pct[0]["path"] == "special.png"

    res_quote, _ = find(conn, '"speciale"')
    assert len(res_quote) == 1
    assert res_quote[0]["path"] == "special.png"


def test_search_loose_listed_after_exact(conn):
    # exact hit has older taken_at
    insert_shot(conn, "exact.png", 100, ["hello world"])
    # loose hit has newer taken_at
    insert_shot(conn, "loose.png", 200, ["hello vvorld"])

    res, _ = find(conn, "world")
    assert len(res) == 2
    assert res[0]["path"] == "exact.png"
    assert res[1]["path"] == "loose.png"


def test_search_order_newest_first(conn):
    insert_shot(conn, "older.png", 100, ["test screenshot"])
    insert_shot(conn, "newer.png", 200, ["test screenshot"])

    res, _ = find(conn, "test")
    assert len(res) == 2
    assert res[0]["path"] == "newer.png"
    assert res[1]["path"] == "older.png"


def test_search_paging_and_has_more(conn):
    for i in range(65):
        insert_shot(conn, f"shot_{i:02d}.png", 1000 + i, [f"item {i}"])

    page1, has_more1 = find(conn, "item", page=1)
    assert len(page1) == 60
    assert has_more1 is True
    assert page1[0]["path"] == "shot_64.png"

    page2, has_more2 = find(conn, "item", page=2)
    assert len(page2) == 5
    assert has_more2 is False
    assert page2[0]["path"] == "shot_04.png"


def test_search_blank_lists_all(conn):
    insert_shot(conn, "s1.png", 100, ["first"])
    insert_shot(conn, "s2.png", 200, ["second"])

    res, has_more = find(conn, "")
    assert len(res) == 2
    assert res[0]["path"] == "s2.png"
    assert res[1]["path"] == "s1.png"
    assert not has_more


def test_matching_lines_exact_and_loose(conn):
    shot_id = insert_shot(
        conn,
        "viewer.png",
        100,
        ["line exact match", "line vvorld loose", "line irrelevant"],
    )

    # exact match
    exact_matches = matching_lines(conn, shot_id, "exact")
    assert len(exact_matches) == 1
    assert exact_matches[0]["text"] == "line exact match"

    # loose match
    loose_matches = matching_lines(conn, shot_id, "world")
    assert len(loose_matches) == 1
    assert loose_matches[0]["text"] == "line vvorld loose"

    # blank query
    assert matching_lines(conn, shot_id, "") == []


def _set_title(tmp_path, sha256: str, title: str) -> None:
    sconn = connect(str(tmp_path / "state.sqlite3"))
    try:
        with write(sconn):
            sconn.execute(
                "INSERT OR REPLACE INTO titles (sha256, title, folded) VALUES (?, ?, ?)",
                (sha256, title, fold(title)),
            )
    finally:
        sconn.close()


def test_search_by_title_and_mixed_terms(conn, tmp_path):
    id1 = insert_shot(conn, "s1.png", 100, ["invoice total 100"], sha256="sha-1")
    insert_shot(conn, "s2.png", 200, ["other receipt"], sha256="sha-2")
    _set_title(tmp_path, "sha-1", "March rent")
    _set_title(tmp_path, "sha-2", "April bills")

    # finds by title alone (long and short terms)
    res_long, _ = find(conn, "march")
    assert [r["id"] for r in res_long] == [id1]
    assert res_long[0]["title"] == "March rent"

    res_short, _ = find(conn, "ma")
    assert [r["id"] for r in res_short] == [id1]

    # one term in title and one term in text finds
    res_mix, _ = find(conn, "invoice march")
    assert [r["id"] for r in res_mix] == [id1]

    # term only in another shot's title does not match
    res_cross, _ = find(conn, "invoice april")
    assert res_cross == []


def test_search_title_follows_sha256_and_visible_hides_deleted(conn, tmp_path):
    id1 = insert_shot(conn, "orig.png", 100, ["alpha"], sha256="sha-shared")
    id2 = insert_shot(conn, "copy.png", 200, ["beta"], sha256="sha-shared")
    _set_title(tmp_path, "sha-shared", "Shared Title")

    res, _ = find(conn, "shared")
    assert [r["id"] for r in res] == [id2, id1]
    assert all(r["title"] == "Shared Title" for r in res)

    # deleting hides from search and browse
    sconn = connect(str(tmp_path / "state.sqlite3"))
    try:
        with write(sconn):
            sconn.execute(
                "INSERT INTO deleted (sha256, path, batch, deleted_at) VALUES (?, ?, ?, ?)",
                ("sha-shared", "orig.png", "b1", 500),
            )
    finally:
        sconn.close()

    assert find(conn, "")[0] == []
    assert find(conn, "shared")[0] == []
