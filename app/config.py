from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ruamel.yaml import YAML

# FreeBSD ports/packages conventionally keep a service's config at
# /usr/local/etc/<name>/<name>.conf; bhyad uses YAML instead (a mapping
# can hold the database connection, Keycloak settings, roles, and CORS
# origins all in one place, more legibly than a flat key=value .conf).
# BHYAD_CONFIG overrides the path — mainly so tests can point at a
# throwaway file instead of the real, root-owned production one.
_CONFIG_PATH_ENV = "BHYAD_CONFIG"
_DEFAULT_CONFIG_PATH = "/usr/local/etc/bhyad/bhyad.yaml"

_yaml = YAML(typ="safe")


def _config_path() -> Path:
    return Path(os.environ.get(_CONFIG_PATH_ENV, _DEFAULT_CONFIG_PATH))


def _load_config() -> dict:
    path = _config_path()
    if not path.is_file():
        raise RuntimeError(
            f"bhyad config file not found: {path} "
            f"(set {_CONFIG_PATH_ENV} to point elsewhere, e.g. for local dev)"
        )
    with path.open() as f:
        data = _yaml.load(f)
    return data or {}


def _sysrc(name: str) -> str | None:
    try:
        result = subprocess.run(
            ["sysrc", "-n", name], capture_output=True, text=True, timeout=5
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def _zfs_mountpoint(dataset: str) -> Path | None:
    try:
        result = subprocess.run(
            ["zfs", "list", "-H", "-o", "mountpoint", dataset],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    mountpoint = result.stdout.strip()
    return Path(mountpoint) if mountpoint and mountpoint != "-" else None


def resolve_datastore_path(spec: str) -> Path | None:
    """Resolve a vm-bhyve datastore spec ("zfs:pool/vm" or a plain directory) to its mounted filesystem path."""
    if spec.startswith("zfs:"):
        return _zfs_mountpoint(spec.removeprefix("zfs:"))
    return Path(spec)


@dataclass(frozen=True)
class Settings:
    datastore_paths: list[Path]
    keycloak_issuer: str
    keycloak_audience: str
    keycloak_jwks_url: str
    role_viewer: str
    role_operator: str
    cors_origins: list[str]
    database_url: str


def _vm_dirs_from_db(database_url: str) -> list[str] | None:
    """Best-effort read of the vm_dir Setting row (space-separated specs,
    same tokenization vm_list already uses — see app/storage/settings.py),
    using a throwaway engine rather than db.get_engine() — that would call
    back into get_settings() (not yet done computing, since we're inside
    it right now) and recurse forever. Any failure (fresh DB with no
    `settings` table yet, Postgres unreachable, ...) just means "not
    migrated yet, fall back to sysrc" rather than a hard error — this is a
    one-time bootstrap read, not something that should block the app over
    a transient DB hiccup."""
    try:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from .models import Setting

        engine = create_engine(database_url)
        try:
            with Session(engine) as session:
                row = session.get(Setting, "vm_dir")
                return row.value.split() if row and row.value else None
        finally:
            engine.dispose()
    except Exception:
        return None


@lru_cache
def get_settings() -> Settings:
    config = _load_config()
    path_str = str(_config_path())

    keycloak = config.get("keycloak") or {}
    issuer = keycloak.get("issuer")
    audience = keycloak.get("audience")
    if not issuer or not audience:
        raise RuntimeError(
            f"keycloak.issuer and keycloak.audience are required in {path_str} "
            "(e.g. issuer: https://keycloak.example.com/realms/bhyad, audience: bhyad-api)"
        )
    jwks_url = keycloak.get("jwks_url") or f"{issuer}/protocol/openid-connect/certs"

    database_url = (config.get("database") or {}).get("url")
    if not database_url:
        raise RuntimeError(
            f"database.url is required in {path_str} "
            "(e.g. url: postgresql+psycopg://bhyad:<password>@localhost/bhyad)"
        )

    # vm_dir now lives in the database (see app/storage/settings.py) so
    # bhyad can run as its own daemon without editing /etc/rc.conf on
    # every change — sysrc is only a fallback for a host not yet migrated
    # via POST /api/settings/import. It can hold more than one datastore
    # (space-separated specs) — a guest can live in any of them, scanned
    # in this order (see guest.find_guest_datastore).
    specs = _vm_dirs_from_db(database_url) or ([_sysrc("vm_dir")] if _sysrc("vm_dir") else None) or ["/vm"]
    datastore_paths = [p for p in (resolve_datastore_path(spec) for spec in specs) if p is not None]
    if not datastore_paths:
        raise RuntimeError(f"none of the configured vm_dir datastore specs resolved: {specs!r}")

    roles = config.get("roles") or {}

    return Settings(
        datastore_paths=datastore_paths,
        keycloak_issuer=issuer,
        keycloak_audience=audience,
        keycloak_jwks_url=jwks_url,
        role_viewer=roles.get("viewer", "vm-viewer"),
        role_operator=roles.get("operator", "vm-operator"),
        cors_origins=list(
            config.get("cors_origins") or ["http://localhost:5173", "http://127.0.0.1:5173"]
        ),
        database_url=database_url,
    )
