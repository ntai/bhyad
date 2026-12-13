from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .parser import parse_conf

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def is_valid_name(name: str) -> bool:
    """Guards against path traversal / argument injection via the VM name."""
    return name not in {".", ".."} and bool(_NAME_RE.fullmatch(name))


class GuestStatus(str, Enum):
    RUNNING = "running"
    STOPPED = "stopped"


@dataclass(frozen=True)
class VncInfo:
    listen: str
    port: int
    resolution: str | None


@dataclass(frozen=True)
class Guest:
    name: str
    path: Path
    config: dict[str, str]
    status: GuestStatus
    vnc: VncInfo | None

    @property
    def cpu(self) -> str | None:
        return self.config.get("cpu")

    @property
    def memory(self) -> str | None:
        return self.config.get("memory")

    @property
    def loader(self) -> str | None:
        return self.config.get("loader")

    @property
    def uuid(self) -> str | None:
        return self.config.get("uuid")


def _is_running(name: str) -> bool:
    # bhyve creates this device node for the lifetime of the running guest.
    return Path(f"/dev/vmm/{name}").exists()


def _read_vnc_info(guest_dir: Path, config: dict[str, str]) -> VncInfo | None:
    console_file = guest_dir / "console"
    if not console_file.exists():
        return None
    vnc_line = next(
        (
            line
            for line in reversed(console_file.read_text().splitlines())
            if line.startswith("vnc=")
        ),
        None,
    )
    if vnc_line is None:
        return None
    _, _, endpoint = vnc_line.partition("=")
    listen, _, port = endpoint.rpartition(":")
    if not port.isdigit():
        return None
    return VncInfo(listen=listen, port=int(port), resolution=config.get("graphics_res"))


def load_guest(datastore_path: Path, name: str) -> Guest | None:
    if not is_valid_name(name):
        return None
    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        return None
    config = parse_conf(conf_file)
    running = _is_running(name)
    status = GuestStatus.RUNNING if running else GuestStatus.STOPPED
    vnc = _read_vnc_info(guest_dir, config) if running else None
    return Guest(name=name, path=guest_dir, config=config, status=status, vnc=vnc)


def list_guests(datastore_path: Path) -> list[Guest]:
    if not datastore_path.is_dir():
        return []
    guests = []
    for entry in sorted(datastore_path.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        guest = load_guest(datastore_path, entry.name)
        if guest is not None:
            guests.append(guest)
    return guests
