from __future__ import annotations

import os
import re
import subprocess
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
class NetworkInterface:
    index: int
    type: str
    switch: str | None
    mac: str | None


@dataclass(frozen=True)
class DiskInfo:
    index: int
    type: str
    dev: str
    name: str
    size_bytes: int | None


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

    @property
    def disks(self) -> list[DiskInfo]:
        """This guest's disks/cdroms (diskN_*) in order. size_bytes is a
        best-effort stat() of the backing file/device — None if it can't
        be read (e.g. a passthrough device node that reports no size)."""
        disks: list[DiskInfo] = []
        index = 0
        while f"disk{index}_type" in self.config:
            dev = self.config.get(f"disk{index}_dev", "file")
            raw_name = self.config.get(f"disk{index}_name", "")
            disk_path = Path(raw_name) if dev == "custom" else self.path / raw_name
            try:
                size_bytes = disk_path.stat().st_size or None
            except OSError:
                size_bytes = None
            disks.append(
                DiskInfo(
                    index=index,
                    type=self.config[f"disk{index}_type"],
                    dev=dev,
                    name=raw_name,
                    size_bytes=size_bytes,
                )
            )
            index += 1
        return disks

    @property
    def networks(self) -> list[NetworkInterface]:
        """This guest's network interfaces (networkN_*) in order."""
        interfaces: list[NetworkInterface] = []
        index = 0
        while f"network{index}_type" in self.config:
            interfaces.append(
                NetworkInterface(
                    index=index,
                    type=self.config[f"network{index}_type"],
                    switch=self.config.get(f"network{index}_switch"),
                    mac=self.config.get(f"network{index}_mac"),
                )
            )
            index += 1
        return interfaces

    @property
    def switches(self) -> list[str]:
        """Switches this guest's network interfaces are attached to,
        deduplicated (a guest can have two interfaces on the same
        switch)."""
        names: list[str] = []
        for interface in self.networks:
            if interface.switch and interface.switch not in names:
                names.append(interface.switch)
        return names


def guest_process_state(pid: int, name: str) -> str:
    """"running" if `pid` is this guest's bhyve process and has already
    renamed itself to "bhyve: <name>" (past its own device-init phase,
    genuinely running vcpus); "stuck" if it's still showing its original
    launch argv, "bhyve <opts...> <name>" (mid device-init — e.g. blocked
    in fbuf's "wait" option for a VNC client that never connected —
    confirmed empirically this can sit indefinitely, still holding its
    tap device's fd open the whole time just like a normally-running
    guest); "gone" otherwise (no such process, or it belongs to a
    different guest).

    Both "running" and "stuck" count as "this guest is alive" for
    display/safety purposes (see _is_running) — code that only matched
    the renamed form reported a guest stuck waiting for VNC as already
    stopped, and then tried to tear down its still-in-use tap device on
    the next start, hanging the whole request inside the kernel's own
    tun_destroy(). They're handled differently by callers that need to
    *reclaim* a stuck one (see actions._ensure_stopped): a "stuck" guest
    has never actually run a single guest instruction yet, so there's
    nothing to lose by force-killing it, unlike a "running" one."""
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5
    )
    if result.returncode != 0:
        return "gone"
    command = result.stdout.strip()
    # FreeBSD's ps appends " (realname)" whenever a process's displayed
    # title (set via setproctitle — here "bhyve: <name>") differs from
    # its actual executable's basename, e.g. "bhyve: immich (bhyve)" —
    # cosmetic, not part of the real stored title pgrep itself matches
    # against. Confirmed empirically this broke exact-equality matching
    # here for every genuinely-running (renamed) guest. Stripping it is
    # always safe: guest names can never contain " (" (is_valid_name only
    # allows [A-Za-z0-9_.-]), so this can't misfire on a legitimate name.
    if command.endswith(")") and " (" in command:
        command = command[: command.rindex(" (")]
    if command == f"bhyve: {name}":
        return "running"
    parts = command.split()
    if len(parts) >= 2 and parts[0] == "bhyve" and parts[-1] == name:
        return "stuck"
    return "gone"


def _reap_if_zombie(pid: int) -> bool:
    """pgrep matches a zombie by its old command-line title same as a
    live process — bhyve exiting (a graceful stop, a force-poweroff, or
    the guest just shutting itself down) leaves one behind, since nothing
    in this process ever calls wait()/poll() on the Popen that launched
    it (actions._launch_bhyve returns it and the caller drops the
    reference). Confirmed empirically: a poweroff'd guest's bhyve process
    sits as "<defunct>" indefinitely, so pgrep keeps finding it and
    _is_running kept reporting the guest as still running.

    Reaping by this exact pid is safe regardless of what else in the app
    is doing — unlike a blanket SIGCHLD handler doing waitpid(-1, ...),
    which races with subprocess.run()'s own internal reaping of whatever
    child *it's* waiting on, os.waitpid(pid, ...) for one specific pid
    only ever affects that exact child's accounting."""
    result = subprocess.run(
        ["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, timeout=5
    )
    if not result.stdout.strip().startswith("Z"):
        return False
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    return True


def _is_running(name: str) -> bool:
    # bhyve creates this device node when it starts, but it can outlive
    # the actual process — e.g. a crash, or a force-poweroff racing a
    # process that already exited — so its mere existence isn't enough on
    # its own; confirmed empirically (testvm). A real bhyve process for
    # this guest actually being alive is the definitive check — matched
    # via guest_process_state, which also catches one still mid device
    # -init (not yet renamed to "bhyve: <name>"), e.g. blocked waiting
    # for a VNC client to connect. "^bhyve" catches both that pre-rename
    # form and the post-rename "bhyve: <name>" one as pgrep candidates;
    # guest_process_state narrows to this specific guest.
    if not Path(f"/dev/vmm/{name}").exists():
        return False
    result = subprocess.run(["pgrep", "-f", "^bhyve"], capture_output=True, text=True, timeout=5)
    if result.returncode != 0:
        return False
    candidates = [int(pid) for pid in result.stdout.split()]
    return any(
        guest_process_state(pid, name) != "gone" and not _reap_if_zombie(pid)
        for pid in candidates
    )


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


def list_guests_in(datastore_path: Path) -> list[Guest]:
    """Guests directly under one datastore root — the single-datastore
    primitive list_guests()/find_guest_datastore() below are built on."""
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


def list_guests(datastore_paths: list[Path]) -> list[Guest]:
    """Guests across every configured datastore, aggregated and sorted by
    name. Guest names are expected to be unique across all datastores
    (same assumption vm-bhyve itself makes with multiple datastores) — if
    two datastores somehow have a same-named guest, the one in the
    earlier-listed datastore wins and the duplicate is silently dropped."""
    seen: dict[str, Guest] = {}
    for datastore_path in datastore_paths:
        for guest in list_guests_in(datastore_path):
            seen.setdefault(guest.name, guest)
    return sorted(seen.values(), key=lambda g: g.name)


def find_guest_datastore(datastore_paths: list[Path], name: str) -> Path | None:
    """Which configured datastore a guest named `name` actually lives in,
    or None if it isn't in any of them. Every API route that operates on
    an existing guest by name resolves this first, then hands the single
    matching datastore_path to guest.py/actions.py — those stay written
    for exactly one datastore at a time."""
    if not is_valid_name(name):
        return None
    for datastore_path in datastore_paths:
        if (datastore_path / name / f"{name}.conf").is_file():
            return datastore_path
    return None
