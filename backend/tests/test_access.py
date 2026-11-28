import importlib
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER = "https://team.cloudflareaccess.com"


def load(monkeypatch, **env):
    for name in ("ACCESS_TEAM", "ACCESS_AUD", "ACCESS_EMAILS", "SHOTS_AUTH"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    import ekko.auth

    return importlib.reload(ekko.auth)


@pytest.fixture
def access(monkeypatch):
    module = load(monkeypatch, ACCESS_TEAM="team", ACCESS_AUD="aud-1", ACCESS_EMAILS="Me@Example.com, other@example.com")
    signing = SimpleNamespace(key=KEY.public_key())
    monkeypatch.setattr(module, "keys", SimpleNamespace(get_signing_key_from_jwt=lambda token: signing))
    return module


def token(key=KEY, **changes):
    claims = {"aud": "aud-1", "iss": ISSUER, "exp": int(time.time()) + 60, "email": "me@example.com"} | changes
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


def test_a_good_token_gives_the_address(access):
    assert access.email(token()) == "me@example.com"
    assert access.email(token(email="OTHER@example.com")) == "other@example.com"


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "someone-else"},
        {"iss": "https://evil.cloudflareaccess.com"},
        {"exp": int(time.time()) - 5},
        {"exp": None},
        {"email": "stranger@example.com"},
        {"email": None},
    ],
)
def test_a_wrong_claim_is_refused(access, changes):
    assert access.email(token(**changes)) is None


def test_another_key_is_refused(access):
    assert access.email(token(key=OTHER)) is None


def test_unsigned_and_missing_tokens_are_refused(access):
    claims = {"aud": "aud-1", "iss": ISSUER, "exp": int(time.time()) + 60, "email": "me@example.com"}
    assert access.email(jwt.encode(claims, None, algorithm="none")) is None
    assert access.email("not a token") is None
    assert access.email("") is None
    assert access.email(None) is None


def test_unreachable_keys_refuse(access, monkeypatch):
    def fail(token):
        raise jwt.PyJWKClientConnectionError("no network")

    monkeypatch.setattr(access, "keys", SimpleNamespace(get_signing_key_from_jwt=fail))
    assert access.email(token()) is None


def test_missing_settings_stop_the_app(monkeypatch):
    with pytest.raises(SystemExit):
        load(monkeypatch, ACCESS_TEAM="team", ACCESS_AUD="aud-1")
    with pytest.raises(SystemExit):
        load(monkeypatch)


def test_dev_switch(monkeypatch):
    assert load(monkeypatch, SHOTS_AUTH="off").email(None) == "dev"
    with pytest.raises(SystemExit):
        load(monkeypatch, SHOTS_AUTH="no")
