"""Tests for text folding and loose OCR mapping."""

from ekko.search.text import fold, loose


def test_fold_accent():
    assert fold("Perché") == "perche"


def test_fold_typographic_apostrophe_and_quotes():
    assert fold("l’albero") == "l'albero"
    assert fold("‘parola’") == "'parola'"
    assert fold("“virgolette”") == '"virgolette"'


def test_loose_pairs():
    # multi-character replacements
    assert loose("corn") == "com"
    assert loose("vvorld") == "world"
    assert loose("clean") == "dean"

    # single-character replacements
    assert loose("0") == "o"
    assert loose("1") == "l"
    assert loose("i") == "l"
    assert loose("|") == "l"
    assert loose("!") == "l"
    assert loose("5") == "s"
    assert loose("$") == "s"
    assert loose("8") == "b"


def test_loose_precedence():
    # multi-character pairs must replace before singles so c1 produces cl not d
    assert loose("c1") == "cl"
    assert loose("cl") == "d"
