from __future__ import annotations

import os

os.environ.setdefault("KEYCLOAK_ISSUER", "https://kc.test/realms/freedash")
os.environ.setdefault("KEYCLOAK_AUDIENCE", "freedash-api")

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import auth

_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_public_key = _private_key.public_key()


def make_token(
    roles: list[str] = (),
    *,
    username: str = "alice",
    subject: str = "alice-id",
    issuer: str | None = None,
    audience: str | None = None,
) -> str:
    now = int(time.time())
    claims = {
        "iss": issuer or auth._settings.keycloak_issuer,
        "aud": audience or auth._settings.keycloak_audience,
        "sub": subject,
        "preferred_username": username,
        "iat": now,
        "exp": now + 300,
        "realm_access": {"roles": list(roles)},
    }
    return jwt.encode(claims, _private_key, algorithm="RS256")


@pytest.fixture(autouse=True)
def stub_jwks(monkeypatch: pytest.MonkeyPatch):
    # Bypasses the real network call to Keycloak's JWKS endpoint: tests sign
    # with an in-memory key pair and hand back its public half directly.
    monkeypatch.setattr(
        auth._jwks_client,
        "get_signing_key_from_jwt",
        lambda token: SimpleNamespace(key=_public_key),
    )
