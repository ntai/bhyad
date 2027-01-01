from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import GuestDisk, GuestNetwork, GuestRecord
from ..storage import guests as storage_guests
from .bhyve import _yesno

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
    reported_ip: str | None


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
    # network_index -> last self-reported IP (see POST /api/vms/{name}/
    # phone-home) — kept separate from `config` rather than folded into
    # it like disk{N}_*/network{N}_* are, since it isn't a vm-bhyve .conf
    # concept at all (to_config_dict/export_guest_conf never see it).
    reported_ips: dict[int, str]
    # Live %CPU of this guest's bhyve process (FreeBSD's ps -o %cpu sums
    # across all of its vCPU threads, confirmed against a real running
    # guest — one bhyve process has one thread per vCPU), or None while
    # stopped. A smoothed, kernel-computed decaying average, not an
    # instantaneous sample — fine for a dashboard column, laggy for
    # catching a sudden short spike.
    cpu_percent: float | None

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
    def graphics(self) -> bool:
        return _yesno(self.config.get("graphics"))

    @property
    def graphics_res(self) -> str | None:
        # The *configured* resolution, independent of whether the guest is
        # currently running — unlike `.vnc` (VncInfo), which is only
        # populated for an already-running guest and so is useless for
        # showing/editing this value while the VM is stopped.
        return self.config.get("graphics_res")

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
                    reported_ip=self.reported_ips.get(index),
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


def _find_pid(name: str) -> int | None:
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
        return None
    result = subprocess.run(["pgrep", "-f", "^bhyve"], capture_output=True, text=True, timeout=5)
    if result.returncode != 0:
        return None
    for pid in (int(p) for p in result.stdout.split()):
        if guest_process_state(pid, name) == "gone":
            continue
        if _reap_if_zombie(pid):
            continue
        return pid
    return None


def _is_running(name: str) -> bool:
    return _find_pid(name) is not None


def _cpu_percent(pid: int) -> float | None:
    """Whole-process %CPU for an already-confirmed-live pid (see
    _find_pid) — FreeBSD's ps -o %cpu sums across every thread of a
    multithreaded process, so this already reflects all of bhyve's vCPU
    threads combined, not just one. None on any ps hiccup (e.g. the
    process exited between _find_pid and here) rather than raising —
    this is a best-effort display value, not something callers should
    have to guard with a try/except of their own."""
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "%cpu="], capture_output=True, text=True, timeout=5
    )
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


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


def serial_device_path(guest_dir: Path) -> str | None:
    """The host-side nmdm endpoint for this guest's primary (com1)
    serial port -- the "B" side bhyve.py wires up when it launches
    (see bhyve.build_plan's console_lines), meant for something
    external to open and read/write; bhyve itself holds the "A" side.
    Used both by actions.start_guest (to start/restart the always-on
    capture in serial_log.py) and the browser console (which is now
    just one more reader of that same capture, not of the device
    directly)."""
    try:
        lines = (guest_dir / "console").read_text().splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.startswith("com"):
            return value
    return None


def to_config_dict(row: GuestRecord, disks: list[GuestDisk], networks: list[GuestNetwork]) -> dict[str, str]:
    """Reconstructs the same flat disk{N}_*/network{N}_*/cpu/memory/...
    dict shape parse_conf() used to produce from a guest's .conf file —
    the bridge that lets bhyve.build_plan() and every Guest property
    above stay unaware the source moved from a text file to database
    rows (they only ever look at self.config, never at a GuestRecord).

    uefi_vars is always written explicitly, unlike graphics/xhci_mouse
    below which are only written when true: bhyve.py's own default for
    uefi_vars is "off", but graphics/xhci_mouse's defaults are already
    "off" too, so omitting those two when false matches the default
    either way — omitting uefi_vars when true would not, silently
    disabling UEFI NVRAM persistence on this guest's next start."""
    config: dict[str, str] = dict(row.extra_conf)
    config["loader"] = row.loader
    config["cpu"] = row.cpu
    config["memory"] = row.memory
    if row.uuid:
        config["uuid"] = row.uuid
    config["uefi_vars"] = "yes" if row.uefi_vars else "no"
    if row.graphics_enabled:
        config["graphics"] = "yes"
        if row.graphics_res:
            config["graphics_res"] = row.graphics_res
    if row.xhci_mouse:
        config["xhci_mouse"] = "yes"
    for disk in disks:
        config[f"disk{disk.disk_index}_type"] = disk.type
        config[f"disk{disk.disk_index}_dev"] = disk.dev
        config[f"disk{disk.disk_index}_name"] = disk.name
        if disk.opts:
            config[f"disk{disk.disk_index}_opts"] = disk.opts
    for network in networks:
        config[f"network{network.network_index}_type"] = network.type
        if network.switch:
            config[f"network{network.network_index}_switch"] = network.switch
        if network.mac:
            config[f"network{network.network_index}_mac"] = network.mac
    return config


def load_guest(session: Session, name: str) -> Guest | None:
    if not is_valid_name(name):
        return None
    row = storage_guests.get_guest(session, name)
    if row is None:
        return None
    disks = storage_guests.list_disks(session, name)
    networks = storage_guests.list_networks(session, name)
    config = to_config_dict(row, disks, networks)
    guest_dir = Path(row.datastore_path) / name
    running = _is_running(name)
    status = GuestStatus.RUNNING if running else GuestStatus.STOPPED
    vnc = _read_vnc_info(guest_dir, config) if running else None
    reported_ips = {n.network_index: n.reported_ip for n in networks if n.reported_ip}
    # A second pid lookup rather than reusing _is_running's own internal
    # one — slightly redundant (an extra pgrep for a running guest) but
    # keeps _is_running itself the one seam callers/tests outside this
    # module already patch as "is this guest running", independent of
    # whatever load_guest additionally needs the pid for.
    pid = _find_pid(name) if running else None
    cpu_percent = _cpu_percent(pid) if pid is not None else None
    return Guest(
        name=name,
        path=guest_dir,
        config=config,
        status=status,
        vnc=vnc,
        reported_ips=reported_ips,
        cpu_percent=cpu_percent,
    )


def list_guests(session: Session) -> list[Guest]:
    """Every guest, sorted by name — one DB query for the name list, then
    load_guest() per name. Name is the guests table's primary key, so
    unlike the old directory-scan version, a same-named duplicate across
    datastores simply can't exist here."""
    guests = []
    for name in storage_guests.list_guest_names(session):
        guest = load_guest(session, name)
        if guest is not None:
            guests.append(guest)
    return guests


def find_guest_datastore(session: Session, name: str) -> Path | None:
    """Which datastore a guest named `name` lives in, or None if no such
    guest exists."""
    if not is_valid_name(name):
        return None
    row = storage_guests.get_guest(session, name)
    return Path(row.datastore_path) if row else None
