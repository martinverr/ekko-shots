# OCR benchmark

Measured on an Intel N97 mini PC (4 cores) on 2026-11-14, in a `python:3.14-slim`
container limited to 2 GB, with rapidocr 3.10.0 and onnxruntime 1.32.0, 3 threads.

Pages in `pages/` imitate phone screenshots at 1082x2402 px (chats, articles, code, a
banking list, a settings list; light and dark; Italian and English) plus one scrolling
capture of 1082x23625 px. `render.sh` renders them with headless Edge on Windows,
`bench.py` reads them and counts the words of the page it finds.

| Detector | Recogniser | Seconds per screenshot | Peak RAM | Words missed |
|---|---|---|---|---|
| small | small | 7.7 - 9.1 | 528 MB | none of the visible ones |
| **tiny** | **small** | **2.9 - 4.5** | **438 MB** | none of the visible ones |
| tiny | tiny | 1.3 - 2.0 | 322 MB | one (`greenhouse`) |

- Chosen: detector `tiny`, recogniser `small`. About 4 s per screenshot, so roughly 900
  per hour for a backlog.
- Every word `bench.py` reports as missed with the chosen pair is text the capture does
  not show (rows below the fold, code lines running off the right edge). Checked by hand.
- Accents: no accented word came back with the wrong accent, in any configuration.
- Shrinking to 720 px wide and JPEG quality 60 (`BENCH_DEGRADE=1`) changed nothing.
- Detector input size (`OCR_DET_SIDE` 960, 1280, 1600) changed speed by about 20% and
  found the same lines; 1600 is kept, the cautious end.
- The scrolling capture: 10 tiles, 47 s, 535 MB. The 36 headings it shows were each read
  exactly once, so no line is lost or doubled where tiles overlap.

Limits of this benchmark: the pages are synthetic and clean. Real screenshots have
photos, icons, tiny grey text and odd fonts; run `bench.py` logic again on a handful of
real ones before trusting these numbers. The larger models are one environment variable
away (`OCR_DET_MODEL`, `OCR_REC_MODEL`).
