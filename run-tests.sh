#!/usr/bin/env bash
# Build test image and run pytest inside the container
set -e
cd "$(dirname "$0")"

docker build -q -f docker/Dockerfile -t shots:test .
docker run --rm shots:test python -m pytest -q -p no:cacheprovider "$@"
