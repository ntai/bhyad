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
    'public_url: "https://bhyad.test"\n'
)
os.environ.setdefault("BHYAD_CONFIG", str(_config_path))

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import auth
from app.db import Base, get_engine
from app.models import GuestDisk, GuestNetwork, GuestRecord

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


def insert_guest(
    session,
    name: str,
    *,
    datastore_path,
    cpu: str = "2",
    memory: str = "1G",
    loader: str = "uefi",
    uuid: str | None = None,
    autostart: bool = False,
    uefi_vars: bool = True,
    graphics_enabled: bool = False,
    graphics_res: str | None = None,
    xhci_mouse: bool = False,
    extra_conf: dict[str, str] | None = None,
    disks=(),
    networks=(),
) -> GuestRecord:
    """Test-fixture replacement for writing raw .conf text — inserts a
    guest row plus its disk{N}/network{N} rows directly. `disks`/
    `networks` are lists of plain kwargs dicts for GuestDisk/GuestNetwork
    (e.g. {"type": "virtio-blk", "name": "disk0.img"}, optionally "dev"/
    "opts"/"switch"/"mac") — disk_index/network_index are assigned by
    position, guest_name is filled in here."""
    guest = GuestRecord(
        name=name,
        datastore_path=str(datastore_path),
        cpu=cpu,
        memory=memory,
        loader=loader,
        uuid=uuid,
        autostart=autostart,
        uefi_vars=uefi_vars,
        graphics_enabled=graphics_enabled,
        graphics_res=graphics_res,
        xhci_mouse=xhci_mouse,
        extra_conf=dict(extra_conf or {}),
    )
    session.add(guest)
    # Flush before adding the children: there's no relationship() between
    # GuestRecord and GuestDisk/GuestNetwork (deliberately, see
    # storage/guests.py), so nothing tells SQLAlchemy the child inserts
    # depend on the parent — against Postgres, a single flush can send
    # them in either order, and a child row referencing a guest_name FK
    # that doesn't exist yet in the same transaction fails immediately.
    # SQLite's default FK enforcement is lenient enough to never catch
    # this, which is exactly how this shipped unnoticed through every
    # test here before failing for real against Postgres.
    session.flush()
    for index, disk in enumerate(disks):
        session.add(GuestDisk(guest_name=name, disk_index=index, **disk))
    for index, network in enumerate(networks):
        session.add(GuestNetwork(guest_name=name, network_index=index, **network))
    session.commit()
    return guest


@pytest.fixture(autouse=True)
def reset_db():
    # The test database is a single shared in-memory sqlite instance (see
    # DATABASE_URL above) kept alive for the whole process via StaticPool,
    # so it needs resetting between tests rather than being naturally fresh.
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def db_session():
    from app.db import get_session_factory

    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
