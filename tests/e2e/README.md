# e2e

Real-browser checks against a throwaway dev stack (`scripts/dev.sh`: the repo's compose with its own volumes,
web on 127.0.0.1:8098, no sign-in). They run Playwright's Chromium in a container that shares the web container's network, so the page is
`http://localhost:8097`: a secure context, which the clipboard checks need.

```
scripts/seed.sh               # reset dev (down -v) and load 31 known items; --no-build keeps the current ekko-shots:dev image
scripts/e2e.sh                # 52 checks; log and captures in tests/e2e/out/
scripts/e2e.sh "<check name>"  # only the checks with exactly these names (see @check in tests/e2e/check.py)
```

Refactor without visual changes: seed with the old image, `scripts/screens.sh before`, build the new one as
`ekko-shots:dev` (`docker build -t ekko-shots:dev .`), `scripts/dev.sh up -d --no-build --force-recreate worker web`,
`scripts/screens.sh after`, then `scripts/screens.sh diff` (32 states, light/dark, desktop/phone: all must say SAME).

Not covered: real long-press on a phone, the "leave site?" prompt, paste from a phone.
