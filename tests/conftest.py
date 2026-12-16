from __future__ import annotations

import os
import tempfile
from pathlib import Path

# A throwaway config file stands in for the real, root-owned
# /usr/local/etc/bhyad/bhyad.yaml — see app/config.py's BHYAD_CONFIG
# override, which exists mainly for this.
_config_path = Path(tempfile.mkdtemp(prefix="bhyad-test-config-")) / "bhyad.yaml"
_config_path.write_text(
    "keycloak:\n"
    "  issuer: https://kc.test/realms/bhyad\n"
    "  audience: bhyad-api\n"
    "database:\n"
    '  url: "sqlite:///:memory:"\n'
)
os.environ.setdefault("BHYAD_CONFIG", str(_config_path))

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import auth
from app.db import Base, get_engine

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


@pytest.fixture(autouse=True)
def reset_db():
    # The test database is a single shared in-memory sqlite instance (see
    # DATABASE_URL above) kept alive for the whole process via StaticPool,
    # so it needs resetting between tests rather than being naturally fresh.
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
