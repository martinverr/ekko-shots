#!/usr/bin/env bash
# Build the image and run the tests in it, offline: the OCR models must already be inside
set -e
cd "$(dirname "$0")"

docker build -q -f docker/Dockerfile -t ekko-shots:test .
docker run --rm --network none ekko-shots:test python -m pytest -q -p no:cacheprovider "$@"
