"""Tests for OCR tiling and engine reading."""

import cv2
import numpy as np
import pytest

from ekko.worker import ocr


@pytest.mark.parametrize("height", [2402, 2705, 2706, 5000, 23625])
def test_tiles_properties(height):
    tile_h = 2705
    t = ocr.tiles(height, tile_h)
    if height <= tile_h:
        assert len(t) == 1
        assert t[0] == (0, height, 0, height)
    # first own band starts at 0, last ends at height
    assert t[0][2] == 0
    assert t[-1][3] == height
    for i in range(len(t) - 1):
        # consecutive bands touch
        assert t[i][3] == t[i + 1][2]
        # consecutive tiles overlap by at least ocr.OVERLAP
        overlap = t[i][1] - t[i + 1][0]
        assert overlap >= ocr.OVERLAP
    for top, bottom, own_top, own_bottom in t:
        # every tile is tile_h high except when the image is shorter
        if height > tile_h:
            assert bottom - top == tile_h
        else:
            assert bottom - top == height


def test_ocr_read_smoke():
    img = np.full((600, 1082, 3), 255, dtype=np.uint8)
    cv2.putText(img, "Hello world 2026", (30, 300), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 3)
    lines = ocr.read(img)
    full_text = " ".join(line.text.lower() for line in lines)
    assert "hello" in full_text
    assert "2026" in full_text
    for line in lines:
        assert 0.0 <= line.x <= 1.0
        assert 0.0 <= line.y <= 1.0
        assert 0.0 <= line.w <= 1.0
        assert 0.0 <= line.h <= 1.0
