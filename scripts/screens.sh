#!/bin/bash
# Same data, two builds, identical pixels? scripts/screens.sh before ; (swap the image) ; scripts/screens.sh after ; scripts/screens.sh diff
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
OUT="$REPO/tests/e2e/out/screens"
mkdir -p "$OUT"
if [ "$1" = diff ]; then
  docker run --rm -v "$OUT:/o" ekko-shots:dev python -c "
import cv2, os, numpy as np
for f in sorted(os.listdir('/o/before')):
    a, b = cv2.imread('/o/before/' + f), cv2.imread('/o/after/' + f)
    if b is None or a.shape != b.shape: print('SHAPE', f); continue
    n = int((np.abs(a.astype(int) - b.astype(int)).sum(2) > 30).sum())
    print('SAME' if n == 0 else 'DIFF', f, n)
"
  exit
fi
docker run --rm --network container:ekko-shots-dev-web-1 -v "$REPO:/repo:ro" -v "$OUT:/out" \
  mcr.microsoft.com/playwright/python:v1.49.0-noble bash -c "pip install -q playwright==1.49.0 2>/dev/null; python /repo/tests/e2e/screens.py ${1:?before or after}" 2>&1 | tail -3
