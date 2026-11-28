"""Search queries and line matching for screenshots."""

import sqlite3

from ekko.search.text import fold, loose

PAGE = 60

# not deleted at all: the main grid, search, titles, status
VISIBLE = "s.sha256 NOT IN (SELECT sha256 FROM st.deleted)"
# the trashed original itself, not a synced-back copy at another path
IN_TRASH = (
    "EXISTS (SELECT 1 FROM st.deleted d WHERE d.sha256 = s.sha256 "
    "AND d.path = s.path AND d.purged_at IS NULL)"
)
# what /file and /thumb may serve
SERVABLE = f"({VISIBLE} OR {IN_TRASH})"


def terms(query: str) -> list[str]:
    """Split query on whitespace into non-empty search terms."""
    return query.split()


def _escape_like(s: str) -> str:
    """Escape special characters for SQL LIKE."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_pass(
    conn: sqlite3.Connection,
    column: str,
    pairs: list[tuple[str, str]],
    scope: str,
    order: str,
    scope_params: tuple = (),
) -> list[int]:
    """Return ordered matching shot IDs for the given column and (text, title) term pairs."""
    if not pairs:
        return []

    conditions = []
    params = []

    for text_term, title_term in pairs:
        if len(text_term) >= 3:
            # trigram index handles terms of 3 or more characters; FTS5 refuses MATCH inside OR
            text_cond = "s.id IN (SELECT rowid FROM shots_fts WHERE shots_fts MATCH ?)"
            text_param = f'{column} : "{text_term.replace(chr(34), chr(34) * 2)}"'
        else:
            # terms shorter than 3 characters fall back to substring LIKE on the column
            text_cond = f"s.id IN (SELECT rowid FROM shots_fts WHERE {column} LIKE ? ESCAPE '\\')"
            text_param = f"%{_escape_like(text_term)}%"
        conditions.append(
            f"({text_cond} OR s.sha256 IN (SELECT sha256 FROM st.titles WHERE folded LIKE ? ESCAPE '\\'))"
        )
        params.extend([text_param, f"%{_escape_like(title_term)}%"])

    sql = f"""
    SELECT s.id
    FROM shots s
    WHERE {scope} AND {' AND '.join(conditions)}
    ORDER BY {order}
    """
    return [row[0] for row in conn.execute(sql, list(scope_params) + params).fetchall()]


# pages by loading every matching id, fine for tens of thousands of shots
def find(
    conn: sqlite3.Connection,
    query: str,
    page: int = 1,
    kind: str | None = None,
    trash: bool = False,
) -> tuple[list[sqlite3.Row], bool]:
    """Find shots matching query for the given page, kind filter, and trash flag."""
    if page < 1:
        page = 1
    scope = IN_TRASH if trash else VISIBLE
    scope_params: tuple = ()
    if kind:
        scope = f"{scope} AND s.kind = ?"
        scope_params = (kind,)
    order = (
        "(SELECT deleted_at FROM st.deleted d WHERE d.sha256 = s.sha256) DESC, s.id DESC"
        if trash
        else "s.taken_at DESC, s.id DESC"
    )

    raw_terms = terms(query)
    if not raw_terms:
        ids = [
            row[0]
            for row in conn.execute(f"SELECT s.id FROM shots s WHERE {scope} ORDER BY {order}", scope_params)
        ]
    else:
        exact_pairs = [(fold(t), fold(t)) for t in raw_terms if fold(t)]
        if not exact_pairs:
            return [], False
        exact_ids = _search_pass(conn, "folded", exact_pairs, scope, order, scope_params)
        # <= so a page the exact pass fills to the brim still learns whether a next one exists
        if len(exact_ids) <= page * PAGE:
            loose_pairs = [(loose(t), fold(t)) for t in raw_terms if fold(t) and loose(t)]
            loose_ids = _search_pass(conn, "loose", loose_pairs, scope, order, scope_params)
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
    extra_cols = ", d.deleted_at" if trash else ""
    trash_join = "JOIN st.deleted d ON d.sha256 = s.sha256 AND d.path = s.path AND d.purged_at IS NULL" if trash else ""
    rows = conn.execute(
        f"""
        SELECT s.id, s.path, s.taken_at, s.width, s.height, s.kind, s.pages, t.title{extra_cols}
        FROM shots s
        LEFT JOIN st.titles t ON t.sha256 = s.sha256
        {trash_join}
        WHERE s.id IN ({placeholders})
        """,
        page_ids,
    ).fetchall()
    by_id = {row["id"]: row for row in rows}
    return [by_id[i] for i in page_ids if i in by_id], has_more


def kind_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return visible item counts per kind and the number of items in the trash."""
    counts = {"all": 0, "image": 0, "text": 0, "pdf": 0, "trash": 0}
    for row in conn.execute(f"SELECT s.kind, COUNT(*) AS n FROM shots s WHERE {VISIBLE} GROUP BY s.kind"):
        if row["kind"] in counts:
            counts[row["kind"]] = row["n"]
        counts["all"] += row["n"]
    counts["trash"] = conn.execute(f"SELECT COUNT(*) FROM shots s WHERE {IN_TRASH}").fetchone()[0]
    return counts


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
