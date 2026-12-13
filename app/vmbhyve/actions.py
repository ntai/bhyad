from __future__ import annotations

import os
import signal
import socket
import subprocess
import time
from pathlib import Path

from . import bhyve, netconf
from .guest import is_valid_name
from .parser import parse_conf, write_conf_value

_PIDFILE = "freedash.pid"
_TAPFILE = "freedash.taps"
_LOGFILE = "freedash.log"
_RUN_LOCK = "run.lock"
_CONSOLE = "console"


class VmActionError(RuntimeError):
    def __init__(self, action: str, name: str, detail: str):
        super().__init__(f"vm {action} {name} failed: {detail}")
        self.action = action
        self.name = name
        self.detail = detail


def _vmm_exists(name: str) -> bool:
    return Path(f"/dev/vmm/{name}").exists()


def _process_matches(pid: int, name: str) -> bool:
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5
        )
    except FileNotFoundError:
        return False
    return result.returncode == 0 and result.stdout.strip() == f"bhyve: {name}"


def _read_pid(guest_dir: Path) -> int | None:
    try:
        return int((guest_dir / _PIDFILE).read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def _read_taps(guest_dir: Path) -> list[str]:
    try:
        return [line for line in (guest_dir / _TAPFILE).read_text().splitlines() if line]
    except FileNotFoundError:
        return []


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def _ensure_stopped(name: str, guest_dir: Path) -> None:
    """Raise if the guest is genuinely running; otherwise tidy up anything
    left behind by a previous stop (taps, lock/console files, a lingering
    vmm instance from a crash) before we launch a fresh bhyve.

    We don't tear this down the moment `stop` is called: bhyve needs to
    finish its own ACPI shutdown first, and we have no supervisor process
    watching for that (see stop_guest). So cleanup is deferred to the next
    start instead.
    """
    pid = _read_pid(guest_dir)
    pid_alive = pid is not None and _process_matches(pid, name)
    vmm_exists = _vmm_exists(name)

    if pid_alive and vmm_exists:
        raise VmActionError("start", name, "already running")

    if vmm_exists:
        subprocess.run(["bhyvectl", "--destroy", f"--vm={name}"], capture_output=True, timeout=10)

    for tap in _read_taps(guest_dir):
        netconf.destroy_tap(tap)

    for filename in (_PIDFILE, _TAPFILE, _RUN_LOCK, _CONSOLE):
        _unlink(guest_dir / filename)


def start_guest(datastore_path: Path, name: str) -> None:
    if not is_valid_name(name):
        raise VmActionError("start", name, "invalid guest name")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("start", name, "guest not found")

    config = parse_conf(conf_file)
    _ensure_stopped(name, guest_dir)

    try:
        plan = bhyve.build_plan(name, guest_dir, datastore_path, config)
    except bhyve.LaunchPlanError as exc:
        raise VmActionError("start", name, str(exc)) from exc

    if plan.uuid_generated:
        write_conf_value(conf_file, "uuid", plan.uuid)
    for key, value in plan.mac_updates.items():
        write_conf_value(conf_file, key, value)

    taps: list[str] = []
    network_devices: list[str] = []
    try:
        for spec in plan.networks:
            tap = netconf.create_tap(name, spec.index, spec.switch)
            taps.append(tap)
            network_devices.append(f"-s {spec.slot}:0,{spec.emulation},{tap},mac={spec.mac}")
    except netconf.NetworkError as exc:
        for tap in taps:
            netconf.destroy_tap(tap)
        raise VmActionError("start", name, str(exc)) from exc

    devices = [*plan.devices, *network_devices]
    if plan.fbuf_device:
        devices.append(plan.fbuf_device)
    if plan.mouse_device:
        devices.append(plan.mouse_device)

    argv = ["bhyve", *plan.opts, *devices, *plan.com_args, name]

    (guest_dir / _TAPFILE).write_text("\n".join(taps) + ("\n" if taps else ""))

    pid = _launch_bhyve(argv, guest_dir / _LOGFILE)

    (guest_dir / _PIDFILE).write_text(str(pid))
    (guest_dir / _RUN_LOCK).write_text(socket.gethostname())
    if plan.console_lines:
        (guest_dir / _CONSOLE).write_text("\n".join(plan.console_lines) + "\n")


def _launch_bhyve(argv: list[str], log_path: Path) -> int:
    with log_path.open("ab") as log:
        process = subprocess.Popen(argv, cwd="/", stdout=log, stderr=log, start_new_session=True)
    return process.pid


def stop_guest(datastore_path: Path, name: str) -> None:
    if not is_valid_name(name):
        raise VmActionError("stop", name, "invalid guest name")

    guest_dir = datastore_path / name
    if not _vmm_exists(name):
        raise VmActionError("stop", name, "not running")

    pid = _read_pid(guest_dir)
    if pid is None or not _process_matches(pid, name):
        result = subprocess.run(
            ["pgrep", "-fx", f"bhyve: {name}"], capture_output=True, text=True, timeout=5
        )
        lines = result.stdout.strip().splitlines()
        pid = int(lines[0]) if lines else None

    if pid is None:
        raise VmActionError("stop", name, "unable to locate bhyve process")

    # SIGTERM to bhyve maps to an ACPI power button press, letting the guest
    # OS shut down cleanly; vm-bhyve itself sends it twice a second apart.
    try:
        os.kill(pid, signal.SIGTERM)
        time.sleep(1)
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
