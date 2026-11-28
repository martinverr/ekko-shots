"""Time and score the OCR on the rendered pages: python bench.py [name-filter]."""

import os
import re
import resource
import sys
import time
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))
from ekko.worker import ocr  # noqa: E402

HERE = Path(__file__).parent


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("style", "script", "title")

    def handle_endtag(self, tag):
        self.skip -= tag in ("style", "script", "title")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def fold(text):
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def words(text):
    return {w for w in re.findall(r"[^\W_]+", text.lower()) if len(w) >= 3}


def degrade(image):
    """What a forwarded screenshot looks like: 720 px wide, JPEG quality 60."""
    small = cv2.resize(image, (720, image.shape[0] * 720 // image.shape[1]), interpolation=cv2.INTER_AREA)
    return cv2.imdecode(cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 60])[1], cv2.IMREAD_COLOR)


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else ""
    ocr.engine()
    print(f"det={ocr.DET_MODEL} rec={ocr.REC_MODEL} side={ocr.DET_SIDE} ratio={ocr.TILE_RATIO} threads={ocr.THREADS}")
    total_found = total_words = 0
    total_time = 0.0
    for png in sorted((HERE / "png").glob(f"*{only}*.png")):
        parser = Text()
        parser.feed((HERE / "pages" / f"{png.stem}.html").read_text(encoding="utf-8"))
        truth = words(" ".join(parser.parts))
        image = cv2.imread(str(png))
        if os.environ.get("BENCH_DEGRADE"):
            image = degrade(image)
        start = time.perf_counter()
        lines = ocr.read(image)
        took = time.perf_counter() - start
        got = " ".join(line.text for line in lines).lower()
        missed = sorted(w for w in truth if fold(w) not in fold(got))
        accents = sorted(w for w in truth if w not in got and fold(w) in fold(got))
        total_found += len(truth) - len(missed)
        total_words += len(truth)
        total_time += took
        print(f"{png.stem:20} {image.shape[1]}x{image.shape[0]:<6} {took:6.1f}s  lines={len(lines):3}  "
              f"recall={1 - len(missed) / len(truth):.3f}  missed={missed[:6]}  wrong accents={accents[:6]}")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    print(f"TOTAL {total_time:.1f}s  recall={total_found / max(total_words, 1):.4f}  peak={peak} MB")


if __name__ == "__main__":
    main()
