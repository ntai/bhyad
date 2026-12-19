from __future__ import annotations

import hashlib
import shutil
import socket
import time
import uuid as uuid_mod
from dataclasses import dataclass, field
from pathlib import Path

_UEFI_FIRMWARE_DIR = Path("/usr/local/share/uefi-firmware")
_SUPPORTED_LOADERS = {"uefi", "uefi-devel", "uefi-csm", "uefi-custom"}


class LaunchPlanError(RuntimeError):
    """Guest configuration can't be turned into a bhyve command line."""


def _yesno(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"yes", "1", "on"}


def _disk_path(guest_dir: Path, disk_name: str, disk_dev: str) -> str:
    if disk_dev in ("", "file"):
        return str(guest_dir / disk_name)
    if disk_dev == "custom":
        return disk_name
    raise LaunchPlanError(f"disk dev type {disk_dev!r} is not supported yet (only file/custom)")


def _generate_mac(guest_name: str, index: int) -> str:
    # Mirrors vm-bhyve's vm::generate_static_mac: bhyve's OUI is 58:9c:fc:0x,
    # randomise the remaining 20 bits from a hash of name+index+time.
    base = f"{guest_name}:{index}:{int(time.time())}"
    part = "0:00:00"
    attempt = 0
    while part == "0:00:00":
        digest = hashlib.md5(f"{base}:{attempt}".encode()).hexdigest()
        part = f"{digest[0]}:{digest[1:3]}:{digest[3:5]}"
        attempt += 1
    return f"58:9c:fc:0{part}"


def find_available_vnc_port(start: int = 5900, limit: int = 200) -> int | None:
    for port in range(start, start + limit):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                continue
            return port
    return None


def _resolve_bootrom(loader: str, datastore_path: Path, guest_dir: Path, config: dict[str, str]) -> str:
    firmware = {
        "uefi-devel": _UEFI_FIRMWARE_DIR / "BHYVE_UEFI_CODE-devel.fd",
        "uefi-csm": _UEFI_FIRMWARE_DIR / "BHYVE_UEFI_CSM.fd",
        "uefi-custom": datastore_path / ".config" / "BHYVE_UEFI.fd",
    }.get(loader, _UEFI_FIRMWARE_DIR / "BHYVE_UEFI.fd")

    if not firmware.exists():
        raise LaunchPlanError(f"UEFI firmware not found: {firmware}")

    bootrom = str(firmware)
    if _yesno(config.get("uefi_vars")):
        vars_path = guest_dir / "uefi-vars.fd"
        if not vars_path.exists():
            template = _UEFI_FIRMWARE_DIR / "BHYVE_UEFI_VARS.fd"
            if not template.exists():
                raise LaunchPlanError(f"UEFI vars template not found: {template}")
            shutil.copyfile(template, vars_path)
        bootrom = f"{bootrom},{vars_path}"
    return bootrom


@dataclass(frozen=True)
class NetworkSpec:
    index: int
    slot: int
    emulation: str
    switch: str | None
    mac: str


@dataclass(frozen=True)
class LaunchPlan:
    opts: list[str]
    devices: list[str]
    networks: list[NetworkSpec]
    fbuf_device: str | None
    mouse_device: str | None
    com_args: list[str]
    console_lines: list[str]
    uuid: str
    mac_updates: dict[str, str] = field(default_factory=dict)
    uuid_generated: bool = False


def build_plan(
    name: str, guest_dir: Path, datastore_path: Path, config: dict[str, str], *, wait_for_vnc: bool = False
) -> LaunchPlan:
    """Work out the bhyve argv (minus tap device names, filled in by the
    caller once netconf.create_tap has actually made them) for a UEFI guest.

    Deliberately narrower than vm-bhyve's vm::run: UEFI loader only, no
    install ISO, no passthru/sound/virtio-console/rand, no zvol/iscsi disks,
    no ahci multi-device controllers. Guests using those need `vm` itself.

    wait_for_vnc is a one-shot, per-launch override (never persisted to the
    guest's .conf) — it maps to fbuf's own "wait" sub-option, which blocks
    the guest's vCPUs from running at all until a VNC client actually
    connects (confirmed in /usr/src/usr.sbin/bhyve/rfb.c: rfb_init blocks
    on a condition variable before bhyverun ever enters the vcpu loop).
    That's what lets a UI's "open VNC" action race-free catch the BIOS
    screen — the guest simply doesn't exist yet, computationally, until
    the viewer is attached. Deliberately not a saved .conf setting: an
    unattended autostart VM (no one around to connect a VNC client) would
    hang forever at boot if this were ever left on by default.
    """
    loader = config.get("loader", "")
    if loader not in _SUPPORTED_LOADERS:
        raise LaunchPlanError(
            f"loader {loader!r} is not supported yet (only {sorted(_SUPPORTED_LOADERS)})"
        )

    cpu = config.get("cpu")
    memory = config.get("memory")
    if not cpu or not memory:
        raise LaunchPlanError("guest config is missing cpu and/or memory")

    cpu_spec = cpu
    for key, flag in (("cpu_sockets", "sockets"), ("cpu_cores", "cores"), ("cpu_threads", "threads")):
        value = config.get(key)
        if value:
            cpu_spec += f",{flag}={value}"

    uuid = config.get("uuid") or str(uuid_mod.uuid4())
    uuid_generated = not config.get("uuid")

    opts = ["-c", cpu_spec, "-m", memory]
    base_flags = "-AHPw"
    if _yesno(config.get("ignore_msr")):
        base_flags += "w"
    opts.append(base_flags)

    opts.append("-l")
    opts.append(f"bootrom,{_resolve_bootrom(loader, datastore_path, guest_dir, config)}")

    if _yesno(config.get("wired_memory")):
        opts.append("-S")
    opts += ["-U", uuid]
    if _yesno(config.get("utctime"), default=True):
        opts.append("-u")

    slot = int(config.get("start_slot", "4"))

    hostbridge = config.get("hostbridge", "standard")
    devices: list[str] = []
    if not hostbridge.startswith("no"):
        devices.append("-s 0,amd_hostbridge" if hostbridge == "amd" else "-s 0,hostbridge")
    devices.append("-s 31,lpc")

    index = 0
    while True:
        disk_name = config.get(f"disk{index}_name")
        disk_type = config.get(f"disk{index}_type")
        if not disk_name or not disk_type:
            break
        disk_dev = config.get(f"disk{index}_dev", "file")
        path = _disk_path(guest_dir, disk_name, disk_dev)
        device = f"-s {slot}:0,{disk_type},{path}"
        disk_opts = config.get(f"disk{index}_opts")
        if disk_opts:
            device += f",{disk_opts}"
        devices.append(device)
        slot += 1
        index += 1

    networks: list[NetworkSpec] = []
    mac_updates: dict[str, str] = {}
    index = 0
    while True:
        emulation = config.get(f"network{index}_type")
        if not emulation:
            break
        switch = config.get(f"network{index}_switch")
        mac = config.get(f"network{index}_mac")
        if not mac:
            mac = _generate_mac(name, index)
            mac_updates[f"network{index}_mac"] = mac
        networks.append(NetworkSpec(index=index, slot=slot, emulation=emulation, switch=switch, mac=mac))
        slot += 1
        index += 1

    console_lines: list[str] = []

    fbuf_device = None
    if _yesno(config.get("graphics")):
        port = config.get("graphics_port")
        port_num = int(port) if port else find_available_vnc_port()
        if port_num is None:
            raise LaunchPlanError("no free port available for graphics/vnc")
        listen = config.get("graphics_listen", "0.0.0.0")
        fbuf_conf = f"tcp={listen}:{port_num}"
        res = config.get("graphics_res")
        if res:
            width, _, height = res.partition("x")
            fbuf_conf += f",w={width},h={height}"
        vga = config.get("graphics_vga")
        if vga:
            fbuf_conf += f",vga={vga}"
        password = config.get("vnc_password")
        if password:
            fbuf_conf += f",password={password}"
        if wait_for_vnc:
            fbuf_conf += ",wait"
        fbuf_device = f"-s {slot}:0,fbuf,{fbuf_conf}"
        console_lines.append(f"vnc={listen}:{port_num}")
        slot += 1

    mouse_device = None
    if _yesno(config.get("xhci_mouse")):
        mouse_device = f"-s {slot}:0,xhci,tablet"
        slot += 1

    com_args: list[str] = []
    for port_index, port_name in enumerate((config.get("comports") or "com1").split(), start=1):
        nmdm = f"/dev/nmdm-{name}.{port_index}"
        com_args += ["-l", f"{port_name},{nmdm}A"]
        console_lines.append(f"{port_name}={nmdm}B")

    return LaunchPlan(
        opts=opts,
        devices=devices,
        networks=networks,
        fbuf_device=fbuf_device,
        mouse_device=mouse_device,
        com_args=com_args,
        console_lines=console_lines,
        uuid=uuid,
        mac_updates=mac_updates,
        uuid_generated=uuid_generated,
    )
