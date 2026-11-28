"""Cloudflare Access: who is behind a request that came through the tunnel."""

import os

import jwt

TEAM = os.environ.get("ACCESS_TEAM", "")
AUD = os.environ.get("ACCESS_AUD", "")
EMAILS = {e.strip().lower() for e in os.environ.get("ACCESS_EMAILS", "").split(",") if e.strip()}
OFF = os.environ.get("SHOTS_AUTH") == "off"

# at import so a container without its settings never starts serving
if not OFF and not (TEAM and AUD and EMAILS):
    raise SystemExit("ACCESS_TEAM, ACCESS_AUD and ACCESS_EMAILS are required (SHOTS_AUTH=off only in dev)")

ISSUER = f"https://{TEAM}.cloudflareaccess.com"
keys = jwt.PyJWKClient(f"{ISSUER}/cdn-cgi/access/certs", lifespan=3600)


def email(token: str | None) -> str | None:
    """The signed-in address, or None when the token does not open the door."""
    if OFF:
        return "dev"
    if not token:
        return None
    try:
        claims = jwt.decode(
            token,
            keys.get_signing_key_from_jwt(token).key,
            algorithms=["RS256"],
            audience=AUD,
            issuer=ISSUER,
            options={"require": ["exp", "aud", "iss"]},
        )
    # also raised when Cloudflare's keys cannot be fetched: closed, not open
    except jwt.PyJWTError:
        return None
    address = str(claims.get("email", "")).lower()
    return address if address in EMAILS else None
