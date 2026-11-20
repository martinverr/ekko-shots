"""Search queries and line matching for screenshots."""

import sqlite3

from text import fold, loose

PAGE = 60


def terms(query: str) -> list[str]:
    """Split query on whitespace into non-empty search terms."""
    return query.split()


def _escape_like(s: str) -> str:
    """Escape special characters for SQL LIKE."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_pass(conn: sqlite3.Connection, column: str, pass_terms: list[str]) -> list[int]:
    """Return ordered matching shot IDs for the given column and terms."""
    if not pass_terms:
        return []
    long_terms = [t for t in pass_terms if len(t) >= 3]
    short_terms = [t for t in pass_terms if len(t) < 3]

    conditions = []
    params = []

    if long_terms:
        # trigram index handles terms of 3 or more characters
        match_query = " AND ".join(f'{column} : "{t.replace(chr(34), chr(34) * 2)}"' for t in long_terms)
        conditions.append("f.shots_fts MATCH ?")
        params.append(match_query)

    for st in short_terms:
        # terms shorter than 3 characters fall back to substring LIKE on the column
        conditions.append(f"f.{column} LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(st)}%")

    sql = f"""
    SELECT s.id
    FROM shots s
    JOIN shots_fts f ON f.rowid = s.id
    WHERE {' AND '.join(conditions)}
    ORDER BY s.taken_at DESC, s.id DESC
    """
    return [row[0] for row in conn.execute(sql, params).fetchall()]


# pages by loading every matching id, fine for tens of thousands of shots
def find(conn: sqlite3.Connection, query: str, page: int = 1) -> tuple[list[sqlite3.Row], bool]:
    """Find shots matching query for the given page, and whether more pages exist."""
    if page < 1:
        page = 1
    raw_terms = terms(query)
    if not raw_terms:
        ids = [row[0] for row in conn.execute("SELECT id FROM shots ORDER BY taken_at DESC, id DESC")]
    else:
        folded_terms = [fold(t) for t in raw_terms if fold(t)]
        if not folded_terms:
            return [], False
        exact_ids = _search_pass(conn, "folded", folded_terms)
        # <= so a page the exact pass fills to the brim still learns whether a next one exists
        if len(exact_ids) <= page * PAGE:
            loose_terms = [loose(t) for t in raw_terms if loose(t)]
            loose_ids = _search_pass(conn, "loose", loose_terms)
            seen = set(exact_ids)
            ids = exact_ids + [i for i in loose_ids if i not in seen]
        else:
            ids = exact_ids

    start = (page - 1) * PAGE
    page_ids = ids[start : start + PAGE]
    has_more = len(ids) > start + PAGE
    if not page_ids:
        return [], has_more

    placeholders = ",".join("?" * len(page_ids))
    rows = conn.execute(
        f"SELECT id, path, taken_at, width, height, kind, pages FROM shots WHERE id IN ({placeholders})",
        page_ids,
    ).fetchall()
    by_id = {row["id"]: row for row in rows}
    return [by_id[i] for i in page_ids if i in by_id], has_more


def matching_lines(conn: sqlite3.Connection, shot_id: int, query: str) -> list[sqlite3.Row]:
    """Return lines of the given shot matching any query term."""
    raw_terms = terms(query)
    if not raw_terms:
        return []
    folded_terms = [fold(t) for t in raw_terms if fold(t)]
    loose_terms = [loose(t) for t in raw_terms if loose(t)]

    rows = conn.execute(
        "SELECT shot_id, seq, text, x, y, w, h, score FROM lines WHERE shot_id = ? ORDER BY seq",
        (shot_id,),
    ).fetchall()

    result = []
    for row in rows:
        f_text = fold(row["text"])
        l_text = loose(row["text"])
        if any(ft in f_text for ft in folded_terms) or any(lt in l_text for lt in loose_terms):
            result.append(row)
    return result
