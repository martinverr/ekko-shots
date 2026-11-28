#!/bin/bash
# The repo's compose as a throwaway dev stack: own volumes, web on 127.0.0.1:8098, WebDAV dev:dev on 127.0.0.1:5246, no sign-in.
#   scripts/dev.sh up -d --build | logs -f worker | down -v
cd "$(dirname "$0")/.."
export TAG=dev WEB_PORT=8098 WEBDAV_PORT=5246 WEBDAV_BIND=127.0.0.1 WEBDAV_USER=dev WEBDAV_PASS=dev SHOTS_AUTH=off SCAN_SECONDS=5
exec docker compose -p ekko-shots-dev --env-file /dev/null -f compose.yaml "$@"
