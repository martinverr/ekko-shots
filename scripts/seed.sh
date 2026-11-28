#!/bin/bash
# Reset ekko-shots-dev and seed it: 8 bench shots, 21 shots dated Jul-Oct, a note and a PDF.
# scripts/seed.sh            builds ekko-shots:dev from this checkout
# scripts/seed.sh --no-build keeps the ekko-shots:dev image already there (e.g. one built from another branch)
set -e
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
"$REPO/scripts/dev.sh" down -v >/dev/null 2>&1
"$REPO/scripts/dev.sh" up -d "${1:---build}" >/dev/null 2>&1
until curl -s -o /dev/null http://127.0.0.1:8098/health && curl -s -o /dev/null -u dev:dev http://127.0.0.1:5246/; do sleep 1; done
put() { curl -s -o /dev/null -T "$1" -u dev:dev "http://127.0.0.1:5246/$2"; }
i=0
for f in "$REPO"/bench/png/*.png; do
  i=$((i+1)); put "$f" "Screenshot_202611$(printf %02d $((i+10)))-0930${i}0_$(basename "$f")"
done
docker exec ekko-shots-dev-worker-1 python -c "
import cv2, numpy as np
for day in ('20260714', '20260803', '20260819', '20260911', '20260925', '20261008', '20261021'):
    for hour in (10, 11, 12):
        img = np.full((1600, 720, 3), 245, np.uint8)
        cv2.putText(img, f'Month sample {day} {hour}', (30, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
        cv2.imwrite(f'/tmp/Screenshot_{day}-{hour}0000.png', img)
"
for day in 20260714 20260803 20260819 20260911 20260925 20261008 20261021; do
  for hour in 10 11 12; do
    name="Screenshot_$day-${hour}0000.png"
    docker cp -q "ekko-shots-dev-worker-1:/tmp/$name" "$TMP/$name"
    put "$TMP/$name" "$name"
  done
done
printf 'Lista della spesa\nlatte, pane, caffè\nRicordarsi la bolletta della luce entro venerdì\n' > "$TMP/nota.txt"
put "$TMP/nota.txt" nota.txt
put "$REPO/backend/tests/data/sample.pdf" fattura.pdf
until [ "$(docker logs ekko-shots-dev-worker-1 2>&1 | grep -c 'indexed ')" -ge 31 ]; do sleep 5; done
echo "seeded: $(docker logs ekko-shots-dev-worker-1 2>&1 | grep -c 'indexed ') items"
