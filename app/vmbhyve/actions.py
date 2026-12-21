from __future__ import annotations

import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

from . import bhyve, netconf
from .guest import GuestStatus, guest_process_state, is_valid_name, load_guest
from .parser import parse_conf, remove_conf_value, write_conf_value

_PIDFILE = "bhyad.pid"
_TAPFILE = "bhyad.taps"
_LOGFILE = "bhyad.log"
_RUN_LOCK = "run.lock"
_CONSOLE = "console"
_SIZE_RE = re.compile(r"^[1-9]\d*[KMGTkmgt]$")


class VmActionError(RuntimeError):
    def __init__(self, action: str, name: str, detail: str):
        super().__init__(f"vm {action} {name} failed: {detail}")
        self.action = action
        self.name = name
        self.detail = detail


def _allocate_disk_file(
    action: str,
    guest_dir: Path,
    name: str,
    index: int,
    size: str,
    directory: str | None,
    filename: str | None = None,
) -> tuple[Path, dict[str, str]]:
    """Creates a sparse disk image and returns its .conf entries.
    directory=None places it inside the guest's own directory (the normal
    case, disk_dev left as the "file" default); otherwise it's created in
    that directory instead — e.g. a separate pool/disk from the datastore
    — with disk_dev="custom" and an absolute path. filename overrides the
    auto-generated name ("disk{index}.img", or "{name}-disk{index}.img" in
    the custom-directory case, since that directory may hold disks for
    several guests) — same single-path-segment restriction as a directory-
    picker's "New folder" name."""
    if filename is not None and (not filename or filename in (".", "..") or "/" in filename):
        raise VmActionError(action, name, f"{filename!r} is not a valid disk filename")

    if directory:
        disk_dir = Path(directory)
        if not disk_dir.is_dir():
            raise VmActionError(action, name, f"{directory!r} is not a directory on this host")
        disk_path = disk_dir / (filename or f"{name}-disk{index}.img")
        conf = {
            f"disk{index}_type": "virtio-blk",
            f"disk{index}_dev": "custom",
            f"disk{index}_name": str(disk_path),
        }
    else:
        disk_name = filename or f"disk{index}.img"
        disk_path = guest_dir / disk_name
        conf = {f"disk{index}_type": "virtio-blk", f"disk{index}_name": disk_name}

    if filename is not None and disk_path.exists():
        raise VmActionError(action, name, f"{disk_path} already exists")

    result = subprocess.run(
        ["truncate", "-s", size, str(disk_path)], capture_output=True, text=True, timeout=10
    )
    if result.returncode != 0:
        raise VmActionError(action, name, f"failed to allocate disk: {result.stderr.strip()}")
    return disk_path, conf


def create_guest(
    datastore_path: Path,
    name: str,
    *,
    cpu: str,
    memory: str,
    disks: list[dict[str, str | None]],
    switch: str | None,
    graphics: bool,
    iso_path: str | None = None,
) -> None:
    """Create a new UEFI guest: a datastore directory, one or more sparse
    disk images (each optionally in its own storage directory — see
    _allocate_disk_file), optionally an installer ISO attached as the next
    disk (ahci-cd/custom), and a .conf written the same way `vm create`
    would leave one (minus template support)."""
    if not is_valid_name(name):
        raise VmActionError("create", name, "invalid guest name")
    for disk in disks:
        existing_path = disk.get("existing_path")
        if existing_path:
            if not Path(existing_path).is_file():
                raise VmActionError("create", name, f"{existing_path!r} does not exist")
            continue
        size = disk.get("size") or ""
        if not _SIZE_RE.match(size):
            raise VmActionError("create", name, "disk size must look like 20G or 512M")
    if iso_path is not None and not Path(iso_path).is_file():
        raise VmActionError("create", name, f"{iso_path!r} does not exist")

    guest_dir = datastore_path / name
    if guest_dir.exists():
        raise VmActionError("create", name, "already exists")

    if switch:
        try:
            netconf.switch_interface(switch)
        except netconf.NetworkError as exc:
            raise VmActionError("create", name, str(exc)) from exc

    guest_dir.mkdir(parents=True)
    try:
        conf: dict[str, str] = {
            "loader": "uefi",
            "cpu": cpu,
            "memory": memory,
            "uefi_vars": "yes",
        }

        index = 0
        for disk in disks:
            existing_path = disk.get("existing_path")
            if existing_path:
                conf[f"disk{index}_type"] = "virtio-blk"
                conf[f"disk{index}_dev"] = "custom"
                conf[f"disk{index}_name"] = existing_path
            else:
                _disk_path, disk_conf = _allocate_disk_file(
                    "create", guest_dir, name, index, disk["size"], disk.get("directory"), disk.get("filename")
                )
                conf.update(disk_conf)
            index += 1
        if iso_path is not None:
            conf[f"disk{index}_type"] = "ahci-cd"
            conf[f"disk{index}_dev"] = "custom"
            conf[f"disk{index}_name"] = iso_path
            index += 1

        if switch:
            conf["network0_type"] = "virtio-net"
            conf["network0_switch"] = switch
        if graphics:
            conf["graphics"] = "yes"
            conf["graphics_res"] = "1920x1200"
            conf["xhci_mouse"] = "yes"

        conf_file = guest_dir / f"{name}.conf"
        for key, value in conf.items():
            write_conf_value(conf_file, key, value)
    except Exception:
        shutil.rmtree(guest_dir, ignore_errors=True)
        raise


_CPU_RE = re.compile(r"^[1-9]\d*$")


def update_guest(datastore_path: Path, name: str, *, cpu: str | None, memory: str | None) -> None:
    """Rewrite cpu/memory in a guest's .conf. Takes effect on the next
    start — we only touch the config file, not any already-running bhyve
    instance (changing a live VM's RAM/vCPU count isn't something bhyve
    supports short of a full restart anyway)."""
    if not is_valid_name(name):
        raise VmActionError("update", name, "invalid guest name")

    conf_file = datastore_path / name / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("update", name, "guest not found")

    if cpu is not None:
        if not _CPU_RE.match(cpu):
            raise VmActionError("update", name, "cpu must be a positive integer")
        write_conf_value(conf_file, "cpu", cpu)
    if memory is not None:
        if not _SIZE_RE.match(memory):
            raise VmActionError("update", name, "memory must look like 2G or 512M")
        write_conf_value(conf_file, "memory", memory)


def add_disk(
    datastore_path: Path, name: str, *, size: str, directory: str | None = None, filename: str | None = None
) -> str:
    """Allocate a new sparse disk image and append it to the guest's .conf
    as the next disk{N}, matching how create_guest lays out its disks.
    Takes effect on the next start, same caveat as update_guest."""
    if not is_valid_name(name):
        raise VmActionError("add-disk", name, "invalid guest name")
    if not _SIZE_RE.match(size):
        raise VmActionError("add-disk", name, "size must look like 20G or 512M")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("add-disk", name, "guest not found")

    config = parse_conf(conf_file)
    index = 0
    while f"disk{index}_name" in config:
        index += 1

    disk_path, disk_conf = _allocate_disk_file("add-disk", guest_dir, name, index, size, directory, filename)
    try:
        for key, value in disk_conf.items():
            write_conf_value(conf_file, key, value)
    except Exception:
        disk_path.unlink(missing_ok=True)
        raise
    return disk_conf[f"disk{index}_name"]


def attach_iso(datastore_path: Path, name: str, *, iso_path: str, boot_first: bool = False) -> str:
    """Attach an existing ISO as the next disk{N}, as an ahci-cd device
    pointed straight at the file (disk{N}_dev="custom") — bhyve.py's disk
    loop already handles this generically, it's the API layer that's new.
    Takes effect on the next start. Whether iso_path is actually inside a
    configured ISO repo directory is the caller's job (actions.py has no
    DB access by design); this only checks the file exists.

    boot_first forces this ISO to actually be tried before the guest's
    existing disks — plain PCI slot order isn't enough for that, since a
    disk that's already bootable (e.g. a "master" image meant to be
    re-imaged via a netboot/PXE ISO rather than booted normally) would
    just boot straight through it. bhyve's bootindex mechanism is the
    real lever (confirmed empirically: a CD-ROM with bootindex=0 is tried
    before a disk with bootindex=1, even though a NIC's own PXE boot
    can't be prioritized the same way — this is why PXE-via-netboot-ISO
    works here but a plain "prefer the NIC" option never could). Every
    existing disk needs an explicit bootindex too, not just the ISO —
    bhyve only emits its fw_cfg boot-order file once *any* device has
    one, and a disk left out of that list isn't guaranteed to be
    reachable as a fallback if the ISO doesn't take over for some
    reason.

    boot_first also deletes any persisted UEFI NVRAM (uefi-vars.fd) —
    confirmed empirically that once a guest has booted even once, its
    cached BootOrder/Boot#### variables take precedence over bhyve's
    fw_cfg boot-order hint entirely, so a guest that already has NVRAM
    from a prior boot (before this ISO existed) would silently never try
    it no matter what bootindex says. Deleting it forces a clean
    re-scan on the next start (bhyve.py regenerates it from the
    template, see _resolve_bootrom) — this does throw away any other
    UEFI variable state (e.g. a manually customized boot order), which
    is an acceptable tradeoff here since boot_first's whole point is
    forcing a specific boot order anyway."""
    if not is_valid_name(name):
        raise VmActionError("attach-iso", name, "invalid guest name")
    if not Path(iso_path).is_file():
        raise VmActionError("attach-iso", name, f"{iso_path!r} does not exist")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("attach-iso", name, "guest not found")

    config = parse_conf(conf_file)
    index = 0
    while f"disk{index}_name" in config:
        index += 1

    if boot_first:
        for other_index in range(index):
            write_conf_value(conf_file, f"disk{other_index}_opts", f"bootindex={other_index + 1}")

    write_conf_value(conf_file, f"disk{index}_type", "ahci-cd")
    write_conf_value(conf_file, f"disk{index}_dev", "custom")
    write_conf_value(conf_file, f"disk{index}_name", iso_path)
    if boot_first:
        write_conf_value(conf_file, f"disk{index}_opts", "bootindex=0")
        (guest_dir / "uefi-vars.fd").unlink(missing_ok=True)
    return f"disk{index}"


def attach_physical_disk(datastore_path: Path, name: str, *, device_path: str) -> str:
    """Attach an existing block device as the next disk{N} — the same
    disk_dev="custom" raw-passthrough shape immich's storage disk already
    uses (disk1_type="virtio-blk", disk1_dev="custom", disk1_name=the
    device path). device_path is expected to already be the caller's
    resolved stable path (e.g. /dev/diskid/DISK-...., via
    host.resolve_stable_path) — this function just writes it, the same
    division of labor as attach_iso. Takes effect on the next start."""
    if not is_valid_name(name):
        raise VmActionError("attach-disk", name, "invalid guest name")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("attach-disk", name, "guest not found")

    config = parse_conf(conf_file)
    index = 0
    while f"disk{index}_name" in config:
        index += 1

    write_conf_value(conf_file, f"disk{index}_type", "virtio-blk")
    write_conf_value(conf_file, f"disk{index}_dev", "custom")
    write_conf_value(conf_file, f"disk{index}_name", device_path)
    return f"disk{index}"


def attach_existing_disk(datastore_path: Path, name: str, *, disk_path: str) -> str:
    """Attach an existing virtio-blk disk image file as the next disk{N}
    — the same disk_dev="custom" shape attach_physical_disk uses for a raw
    device, just for a regular file instead (e.g. one left over from a
    prior detach_disk, or copy_disk's destination). Takes effect on the
    next start. A plain detach_disk leaves the file alone regardless, same
    as any other disk — detach_disk's delete_file=True *can* delete it
    too, though, since it really is a regular file bhyad can tell is safe
    to remove (unlike an ISO or a raw passthrough device) — the caller
    explicitly chose to attach it, so deleting it later is just as
    deliberate a choice."""
    if not is_valid_name(name):
        raise VmActionError("attach-disk", name, "invalid guest name")
    if not Path(disk_path).is_file():
        raise VmActionError("attach-disk", name, f"{disk_path!r} does not exist")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("attach-disk", name, "guest not found")

    config = parse_conf(conf_file)
    index = 0
    while f"disk{index}_name" in config:
        index += 1

    write_conf_value(conf_file, f"disk{index}_type", "virtio-blk")
    write_conf_value(conf_file, f"disk{index}_dev", "custom")
    write_conf_value(conf_file, f"disk{index}_name", disk_path)
    return f"disk{index}"


_DISK_CONF_SUFFIXES = ("type", "dev", "name", "opts")


def detach_disk(datastore_path: Path, name: str, *, index: int, delete_file: bool = False) -> None:
    """Remove disk{index} from a guest's .conf, renumbering any disks above
    it down to close the gap (disk{index+1} becomes disk{index}, and so
    on) — bhyve.py's disk loop assumes disk0, disk1, ... are contiguous,
    so a middle one can't just be dropped in place.

    Only allowed for any disk while the guest is stopped — a running
    guest's live bhyve process already has its own command line locked
    in regardless of what the .conf says (same "takes effect on the next
    start" as every other config change here), but renumbering while
    it's up would leave the .conf not match what's actually running
    until the next restart, which is confusing to reason about; simplest
    to keep that always true by only allowing detaching the single
    highest-numbered disk (no renumbering needed) while running.

    delete_file additionally deletes the underlying file — for any disk
    that's actually a regular file: add_disk's own disk_dev="file"/unset
    case, a disk_dev="custom" one bhyad allocated in some other
    directory, or an existing disk attach_existing_disk was pointed at —
    all indistinguishable from the .conf alone, but a plain is_file()
    check on whatever path bhyve.py would actually open settles it either
    way. Never for an attached ISO (disk_type="ahci-cd") — that's a
    shared repo file, never bhyad's to delete regardless of how confident
    the check is — and a raw passthrough device falls out of the same
    is_file() check for free (a character-special device node isn't one).
    Detach and Delete are deliberately two separate, explicit actions
    rather than one inferring the other: a plain detach (delete_file=
    False) never touches the file, keeping it around to reattach later."""
    if not is_valid_name(name):
        raise VmActionError("detach-disk", name, "invalid guest name")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("detach-disk", name, "guest not found")

    config = parse_conf(conf_file)
    if f"disk{index}_name" not in config:
        raise VmActionError("detach-disk", name, f"disk{index} does not exist")

    highest = index
    while f"disk{highest + 1}_name" in config:
        highest += 1

    if highest != index:
        guest = load_guest(datastore_path, name)
        if guest is not None and guest.status == GuestStatus.RUNNING:
            raise VmActionError(
                "detach-disk", name, f"disk{index} isn't the last disk — detach disk{index + 1}+ first"
            )

    disk_type = config.get(f"disk{index}_type", "virtio-blk")
    disk_dev = config.get(f"disk{index}_dev", "file")
    disk_name = config.get(f"disk{index}_name", "")

    for shift_index in range(index, highest):
        for suffix in _DISK_CONF_SUFFIXES:
            source_key = f"disk{shift_index + 1}_{suffix}"
            target_key = f"disk{shift_index}_{suffix}"
            if source_key in config:
                write_conf_value(conf_file, target_key, config[source_key])
            elif target_key in config:
                remove_conf_value(conf_file, target_key)

    for suffix in _DISK_CONF_SUFFIXES:
        key = f"disk{highest}_{suffix}"
        if key in config:
            remove_conf_value(conf_file, key)

    if delete_file and disk_type != "ahci-cd" and disk_name:
        disk_path = Path(bhyve._disk_path(guest_dir, disk_name, disk_dev))
        if disk_path.is_file():
            disk_path.unlink(missing_ok=True)


def destroy_guest(
    datastore_path: Path, name: str, *, delete_disk_indexes: frozenset[int] = frozenset()
) -> None:
    """Permanently deletes a guest: its .conf and the vm-bhyve runtime
    bookkeeping a stop leaves behind.

    Each disk is either deleted too (if its index is in
    delete_disk_indexes) or preserved — moved out of guest_dir first if
    it happens to live there (to <datastore_path>/<name>-disk<N>.img, the
    same naming convention a disk already gets when created in a custom
    directory) so it survives guest_dir being removed; a disk already
    living elsewhere (a custom directory, or one explicitly attached)
    just stays exactly where it is either way. An attached ISO
    (disk_type="ahci-cd") is never touched regardless, even if listed —
    a shared repo file, never bhyad's to delete or move — and neither is
    anything that isn't actually a regular file (a raw passthrough
    device), same is_file() gate detach_disk's delete_file uses; being
    "moved" is moot for one of those anyway, since it was never inside
    guest_dir to begin with.

    Refuses if the guest is actually running rather than force-stopping
    it first — that's a separate, more destructive action the caller
    should take explicitly (force_poweroff), not something a delete
    should silently reach for."""
    if not is_valid_name(name):
        raise VmActionError("destroy", name, "invalid guest name")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("destroy", name, "guest not found")

    try:
        _ensure_stopped(name, guest_dir)
    except VmActionError as exc:
        raise VmActionError("destroy", name, "guest is running — stop it first") from exc

    config = parse_conf(conf_file)
    index = 0
    while f"disk{index}_name" in config:
        disk_type = config.get(f"disk{index}_type", "virtio-blk")
        disk_dev = config.get(f"disk{index}_dev", "file")
        disk_name = config.get(f"disk{index}_name", "")
        if disk_type != "ahci-cd" and disk_name:
            disk_path = Path(bhyve._disk_path(guest_dir, disk_name, disk_dev))
            if disk_path.is_file():
                if index in delete_disk_indexes:
                    disk_path.unlink(missing_ok=True)
                elif disk_path.is_relative_to(guest_dir):
                    shutil.move(str(disk_path), str(datastore_path / f"{name}-disk{index}.img"))
        index += 1

    shutil.rmtree(guest_dir)


def add_network(datastore_path: Path, name: str, *, switch: str | None) -> str:
    """Append a new virtio-net interface as the next networkN. No MAC is
    written — bhyve.py's build_plan already generates and persists one
    the first time this guest starts, same as a freshly created guest's
    network0. Takes effect on the next start."""
    if not is_valid_name(name):
        raise VmActionError("add-network", name, "invalid guest name")

    conf_file = datastore_path / name / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("add-network", name, "guest not found")

    if switch:
        try:
            netconf.switch_interface(switch)
        except netconf.NetworkError as exc:
            raise VmActionError("add-network", name, str(exc)) from exc

    config = parse_conf(conf_file)
    index = 0
    while f"network{index}_type" in config:
        index += 1

    write_conf_value(conf_file, f"network{index}_type", "virtio-net")
    if switch:
        write_conf_value(conf_file, f"network{index}_switch", switch)
    return f"network{index}"


def remove_network(datastore_path: Path, name: str, *, index: int) -> None:
    """Remove networkN from a guest's .conf. Only the highest-numbered
    interface can be removed — same contiguous-index reasoning as
    detach_disk. Nothing to clean up on disk (no file backs a network
    interface); a tap device only exists while the guest is running, and
    that's torn down by the normal stop/next-start cleanup path already."""
    if not is_valid_name(name):
        raise VmActionError("remove-network", name, "invalid guest name")

    conf_file = datastore_path / name / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("remove-network", name, "guest not found")

    config = parse_conf(conf_file)
    if f"network{index}_type" not in config:
        raise VmActionError("remove-network", name, f"network{index} does not exist")
    if f"network{index + 1}_type" in config:
        raise VmActionError(
            "remove-network", name,
            f"network{index} isn't the last interface — remove network{index + 1}+ first",
        )

    for key in (f"network{index}_type", f"network{index}_switch", f"network{index}_mac"):
        if key in config:
            remove_conf_value(conf_file, key)


def _vmm_exists(name: str) -> bool:
    return Path(f"/dev/vmm/{name}").exists()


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


_STUCK_KILL_TIMEOUT_SECONDS = 5
_STUCK_KILL_POLL_SECONDS = 0.1


def _reclaim_stuck_process(pid: int, name: str) -> None:
    """Force-kill a guest's bhyve process that's still stuck mid device-
    init (see guest.guest_process_state) and wait for it to actually be
    gone. Safe to do unconditionally: "stuck" means not a single guest
    instruction has run yet, so there's nothing to lose. Necessary too —
    leaving it alive and proceeding straight to destroy_tap below would
    hang the whole request inside the kernel's tun_destroy(), confirmed
    empirically to block there until every fd on the tap closes, which
    never happens while this process still holds it open."""
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + _STUCK_KILL_TIMEOUT_SECONDS
    while guest_process_state(pid, name) != "gone":
        if time.monotonic() >= deadline:
            raise VmActionError(
                "start", name, f"stale process {pid} did not terminate — try again, or reboot the host"
            )
        time.sleep(_STUCK_KILL_POLL_SECONDS)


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
    state = guest_process_state(pid, name) if pid is not None else "gone"
    vmm_exists = _vmm_exists(name)

    if state == "running" and vmm_exists:
        raise VmActionError("start", name, "already running")

    if state == "stuck":
        assert pid is not None
        _reclaim_stuck_process(pid, name)

    if vmm_exists:
        subprocess.run(["bhyvectl", "--destroy", f"--vm={name}"], capture_output=True, timeout=10)

    for tap in _read_taps(guest_dir):
        netconf.destroy_tap(tap)

    for filename in (_PIDFILE, _TAPFILE, _RUN_LOCK, _CONSOLE):
        _unlink(guest_dir / filename)


_MAX_START_ATTEMPTS = 3
_START_SETTLE_SECONDS = 0.4


def start_guest(datastore_path: Path, name: str, *, wait_for_vnc: bool = False) -> None:
    if not is_valid_name(name):
        raise VmActionError("start", name, "invalid guest name")

    guest_dir = datastore_path / name
    conf_file = guest_dir / f"{name}.conf"
    if not conf_file.is_file():
        raise VmActionError("start", name, "guest not found")

    config = parse_conf(conf_file)
    _ensure_stopped(name, guest_dir)
    log_path = guest_dir / _LOGFILE

    for attempt in range(1, _MAX_START_ATTEMPTS + 1):
        try:
            plan = bhyve.build_plan(name, guest_dir, datastore_path, config, wait_for_vnc=wait_for_vnc)
        except bhyve.LaunchPlanError as exc:
            raise VmActionError("start", name, str(exc)) from exc

        if plan.uuid_generated:
            write_conf_value(conf_file, "uuid", plan.uuid)
            config["uuid"] = plan.uuid
        for key, value in plan.mac_updates.items():
            write_conf_value(conf_file, key, value)
            config[key] = value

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

        process = _launch_bhyve(argv, log_path)
        time.sleep(_START_SETTLE_SECONDS)

        if process.poll() is None:
            (guest_dir / _PIDFILE).write_text(str(process.pid))
            (guest_dir / _RUN_LOCK).write_text(socket.gethostname())
            if plan.console_lines:
                (guest_dir / _CONSOLE).write_text("\n".join(plan.console_lines) + "\n")
            return

        # bhyve exited within the settle window — most commonly a VNC
        # port race: find_available_vnc_port()'s own probe and another
        # guest's real bind can interleave when several guests start
        # back-to-back (e.g. at boot, via `vm startall`/autostart), so the
        # port that looked free a moment ago is already taken for real by
        # the time bhyve tries it. Tear down what this attempt set up and
        # retry — the next build_plan() call re-probes and will correctly
        # see that port as occupied now.
        for tap in taps:
            netconf.destroy_tap(tap)
        subprocess.run(["bhyvectl", "--destroy", f"--vm={name}"], capture_output=True, timeout=10)
        tail = _tail_log(log_path)
        if "Address already in use" in tail and attempt < _MAX_START_ATTEMPTS:
            continue
        raise VmActionError("start", name, f"bhyve exited immediately: {tail.strip() or 'see bhyad.log'}")


def _launch_bhyve(argv: list[str], log_path: Path) -> subprocess.Popen:
    with log_path.open("ab") as log:
        return subprocess.Popen(argv, cwd="/", stdout=log, stderr=log, start_new_session=True)


def _tail_log(log_path: Path, max_bytes: int = 2000) -> str:
    try:
        data = log_path.read_bytes()
    except OSError:
        return ""
    return data[-max_bytes:].decode(errors="replace")


def _find_live_pid(guest_dir: Path, name: str) -> int | None:
    """The pidfile's pid if it's still actually this guest's bhyve
    process (running or stuck mid device-init — see
    guest.guest_process_state), falling back to a pgrep-by-name scan
    (same as vm-bhyve itself does) when the pidfile is stale — e.g. after
    a crash that left the old pid reused by something else, or no
    pidfile at all."""
    pid = _read_pid(guest_dir)
    if pid is not None and guest_process_state(pid, name) != "gone":
        return pid
    result = subprocess.run(["pgrep", "-f", "^bhyve"], capture_output=True, text=True, timeout=5)
    for candidate in result.stdout.split():
        if guest_process_state(int(candidate), name) != "gone":
            return int(candidate)
    return None


def stop_guest(datastore_path: Path, name: str) -> None:
    if not is_valid_name(name):
        raise VmActionError("stop", name, "invalid guest name")

    guest_dir = datastore_path / name
    if not _vmm_exists(name):
        raise VmActionError("stop", name, "not running")

    pid = _find_live_pid(guest_dir, name)
    if pid is None:
        raise VmActionError("stop", name, "unable to locate bhyve process")

    if guest_process_state(pid, name) == "stuck":
        # Never got past its own device-init (e.g. blocked waiting on a
        # VNC client that never connected) — no guest OS is actually
        # running to ask nicely via ACPI, so just end it directly, and
        # clean up its vmm device right away rather than leaving that
        # for the next start to lazily discover.
        _reclaim_stuck_process(pid, name)
        subprocess.run(["bhyvectl", f"--vm={name}", "--destroy"], capture_output=True, timeout=10)
        return

    # SIGTERM to bhyve maps to an ACPI power button press, letting the guest
    # OS shut down cleanly; vm-bhyve itself sends it twice a second apart.
    try:
        os.kill(pid, signal.SIGTERM)
        time.sleep(1)
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


def force_poweroff(datastore_path: Path, name: str) -> None:
    """Hard power off: `bhyvectl --force-poweroff`, bypassing guest
    cooperation entirely — for a guest that ignores stop_guest's graceful
    ACPI power button event (e.g. a live installer environment with no
    acpid running, which never shuts down no matter how long you wait).
    Confirmed empirically: this makes the bhyve process itself exit; the
    vmm device is left stale same as any other stop, cleaned up lazily on
    the next start via _ensure_stopped.

    If the vmm device is already stale — no live bhyve process actually
    behind it, e.g. it crashed or exited mid-transition — --force-poweroff
    itself fails (confirmed empirically: errno 37/EALREADY, since it's
    built to power off a running VM, not clean up an abandoned one).
    There's nothing left to power off in that case; just destroy the
    stale device directly, the same thing _ensure_stopped would do for it
    on the next start anyway."""
    if not is_valid_name(name):
        raise VmActionError("poweroff", name, "invalid guest name")
    if not _vmm_exists(name):
        raise VmActionError("poweroff", name, "not running")

    guest_dir = datastore_path / name
    pid = _find_live_pid(guest_dir, name)
    if pid is None:
        subprocess.run(["bhyvectl", f"--vm={name}", "--destroy"], capture_output=True, timeout=10)
        return

    if guest_process_state(pid, name) == "stuck":
        # --force-poweroff works through the vmm device's vcpu-run loop,
        # which this process has never even reached yet (see
        # guest.guest_process_state) — it wouldn't do anything. End it
        # directly instead, same as stop_guest does for this case.
        _reclaim_stuck_process(pid, name)
        subprocess.run(["bhyvectl", f"--vm={name}", "--destroy"], capture_output=True, timeout=10)
        return

    result = subprocess.run(
        ["bhyvectl", f"--vm={name}", "--force-poweroff"], capture_output=True, text=True, timeout=10
    )
    if result.returncode != 0:
        raise VmActionError("poweroff", name, result.stderr.strip() or "bhyvectl --force-poweroff failed")


_RESTART_POLL_SECONDS = 1.0
_RESTART_TIMEOUT_SECONDS = 30.0


def restart_guest(datastore_path: Path, name: str, *, wait_for_vnc: bool = False) -> None:
    """Soft restart: the same graceful ACPI power button event stop_guest
    already sends, then waits for the guest to actually finish powering
    off before starting it again. Deliberately doesn't escalate to a hard
    power off if the guest ignores ACPI within the timeout — that's a
    separate, more destructive action (force_poweroff) the caller chooses
    explicitly, not something a "restart" should silently reach for."""
    stop_guest(datastore_path, name)

    deadline = time.monotonic() + _RESTART_TIMEOUT_SECONDS
    while _vmm_exists(name):
        if time.monotonic() >= deadline:
            raise VmActionError(
                "restart",
                name,
                f"guest didn't power off within {_RESTART_TIMEOUT_SECONDS:.0f}s of the ACPI "
                "event — try a hard power off instead",
            )
        time.sleep(_RESTART_POLL_SECONDS)

    start_guest(datastore_path, name, wait_for_vnc=wait_for_vnc)
