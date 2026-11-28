"""Filesystem roots and path resolution for originals, index, and state."""

import os
from pathlib import Path

ORIGINALS = Path(os.environ.get("SHOTS_ORIGINALS", "/originals"))
INDEX = Path(os.environ.get("SHOTS_INDEX", "/index"))  # shots.sqlite3 and thumbs/ live here
STATE = Path(os.environ.get("SHOTS_STATE", "/state"))  # state.sqlite3 lives here


def resolve_original(rel: str) -> Path | None:
    """Resolve rel under originals and return it only if it is an existing file inside."""
    orig_root = ORIGINALS.resolve()
    file_path = (ORIGINALS / rel).resolve()
    if not file_path.is_relative_to(orig_root) or not file_path.is_file():
        return None
    return file_path
