#!/bin/bash
# Whole browser suite against ekko-shots-dev (seed it first): scripts/e2e.sh [check names]
set -e
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
OUT="$REPO/tests/e2e/out"
mkdir -p "$OUT/trash"
# fresh, unique images for the trash checks
TOKEN="zebra$(date +%s)"
docker exec ekko-shots-dev-worker-1 python -c "
import cv2, numpy as np
for i in range(4):
    img = np.full((1600, 720, 3), 235, np.uint8)
    cv2.putText(img, f'Trash item {i} $TOKEN', (30, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)
    cv2.imwrite(f'/tmp/t{i}.png', img)
"
for i in 0 1 2 3; do
  docker cp -q "ekko-shots-dev-worker-1:/tmp/t$i.png" "$OUT/trash/$TOKEN-$i.png"
  curl -s -o /dev/null -T "$OUT/trash/$TOKEN-$i.png" -u dev:dev "http://127.0.0.1:5246/$TOKEN-$i.png"
done
until [ "$(curl -s "http://127.0.0.1:8098/?q=$TOKEN" | grep -c 'class="cell"')" -ge 4 ]; do sleep 3; done
# the page must be a secure context for the clipboard: share web's network and use localhost
docker run --rm --network container:ekko-shots-dev-web-1 -e TOKEN="$TOKEN" -v "$REPO:/repo:ro" -v "$OUT:/out" \
  mcr.microsoft.com/playwright/python:v1.49.0-noble bash -c "pip install -q playwright==1.49.0 2>/dev/null; python /repo/tests/e2e/check.py $*" > "$OUT/run.log" 2>&1 || true
grep -cE '^PASS' "$OUT/run.log" | sed 's/^/PASS count: /'
grep -E '^FAIL' "$OUT/run.log" || true
sed -n '/^console/,$p' "$OUT/run.log" | head -6
