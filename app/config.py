from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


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
    default_datastore: Path
    keycloak_issuer: str
    keycloak_audience: str
    keycloak_jwks_url: str
    role_viewer: str
    role_operator: str


@lru_cache
def get_settings() -> Settings:
    spec = _sysrc("vm_dir") or "/vm"
    path = resolve_datastore_path(spec)
    if path is None:
        raise RuntimeError(f"could not resolve vm_dir datastore spec {spec!r}")

    issuer = os.environ.get("KEYCLOAK_ISSUER")
    audience = os.environ.get("KEYCLOAK_AUDIENCE")
    if not issuer or not audience:
        raise RuntimeError(
            "KEYCLOAK_ISSUER and KEYCLOAK_AUDIENCE environment variables are required "
            "(e.g. https://keycloak.example.com/realms/freedash and the freedash client id)"
        )
    jwks_url = os.environ.get("KEYCLOAK_JWKS_URL") or f"{issuer}/protocol/openid-connect/certs"

    return Settings(
        default_datastore=path,
        keycloak_issuer=issuer,
        keycloak_audience=audience,
        keycloak_jwks_url=jwks_url,
        role_viewer=os.environ.get("VM_ROLE_VIEWER", "vm-viewer"),
        role_operator=os.environ.get("VM_ROLE_OPERATOR", "vm-operator"),
    )
