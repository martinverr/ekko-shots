"""Screenshot -> lines of text with their boxes."""

import math
import os
from typing import NamedTuple

# A tile is this many times as tall as the image is wide: one phone screen, with room.
TILE_RATIO = float(os.environ.get("OCR_TILE_RATIO", "2.5"))
# Shared by neighbouring tiles, in pixels: taller than any line of text.
OVERLAP = int(os.environ.get("OCR_OVERLAP", "200"))
# Longest side the detector sees. Recognition always reads the full-size crop.
DET_SIDE = int(os.environ.get("OCR_DET_SIDE", "1600"))
DET_MODEL = os.environ.get("OCR_DET_MODEL", "tiny")
REC_MODEL = os.environ.get("OCR_REC_MODEL", "small")
THREADS = int(os.environ.get("OCR_THREADS", "3"))
MIN_SCORE = 0.5

_engine = None


class Line(NamedTuple):
    text: str
    x: float
    y: float
    w: float
    h: float
    score: float


def tiles(height: int, tile_h: int, overlap: int = OVERLAP) -> list[tuple[int, int, float, float]]:
    """(top, bottom, own_top, own_bottom) per tile; the own bands partition the image."""
    if height <= tile_h:
        return [(0, height, 0, height)]
    count = math.ceil((height - overlap) / (tile_h - overlap))
    # the last tile is pulled up so it is full height too
    tops = [min(i * (tile_h - overlap), height - tile_h) for i in range(count)]
    cuts = [0] + [(tops[i + 1] + tops[i] + tile_h) / 2 for i in range(count - 1)] + [height]
    return [(top, top + tile_h, cuts[i], cuts[i + 1]) for i, top in enumerate(tops)]


def engine():
    global _engine
    if _engine is None:
        from rapidocr import ModelType, RapidOCR

        _engine = RapidOCR(
            params={
                "Global.log_level": "warning",
                "Global.use_cls": False,  # screenshots are upright
                "Global.text_score": MIN_SCORE,
                "Global.max_side_len": 100000,  # tiling keeps images small, never let it shrink them
                "Det.model_type": ModelType(DET_MODEL),
                "Det.limit_type": "max",
                "Det.limit_side_len": DET_SIDE,
                "Rec.model_type": ModelType(REC_MODEL),
                "EngineConfig.onnxruntime.intra_op_num_threads": THREADS,
            }
        )
    return _engine


def read(image) -> list[Line]:
    """Lines of a decoded BGR image, top to bottom, boxes as fractions of its size."""
    height, width = image.shape[:2]
    lines = []
    for top, bottom, own_top, own_bottom in tiles(height, max(int(width * TILE_RATIO), 2 * OVERLAP)):
        result = engine()(image[top:bottom])
        if result.boxes is None:
            continue
        for box, text, score in zip(result.boxes, result.txts, result.scores):
            xs, ys = box[:, 0], box[:, 1] + top
            centre = (ys.min() + ys.max()) / 2
            if not own_top <= centre < own_bottom or len(text.strip()) < 2:
                continue
            lines.append(
                Line(
                    text.strip(),
                    float(xs.min() / width),
                    float(ys.min() / height),
                    float((xs.max() - xs.min()) / width),
                    float((ys.max() - ys.min()) / height),
                    float(score),
                )
            )
    return sorted(lines, key=lambda line: (line.y, line.x))
