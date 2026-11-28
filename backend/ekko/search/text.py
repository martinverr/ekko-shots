"""Text normalisation for indexing and search."""

import unicodedata

_QUOTES = str.maketrans({
    "’": "'",
    "‘": "'",
    "ʼ": "'",
    "‛": "'",
    "“": '"',
    "”": '"',
    "„": '"',
    "‟": '"',
})

_LOOSE_CHARS = str.maketrans({
    "0": "o",
    "1": "l",
    "i": "l",
    "|": "l",
    "!": "l",
    "5": "s",
    "$": "s",
    "8": "b",
})


def fold(s: str) -> str:
    """Normalize text by lowercasing, dropping accents, and standardising quotes."""
    s = s.translate(_QUOTES).lower()
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def loose(s: str) -> str:
    """Fold text and map commonly confused OCR character pairs to canonical forms."""
    s = fold(s)
    # multi-character replacements happen before single characters
    s = s.replace("rn", "m").replace("vv", "w").replace("cl", "d")
    return s.translate(_LOOSE_CHARS)
