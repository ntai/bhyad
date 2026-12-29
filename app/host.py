from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from .config import resolve_datastore_path
from .vmbhyve import netconf, switches


def _sysctl_int(name: str) -> int | None:
    result = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5)
    if result.returncode != 0:
        return None
    try:
        return int(result.stdout.strip())
    except ValueError:
        return None


def _boot_time() -> float | None:
    # kern.boottime prints "{ sec = 1700000000, usec = 0 } Mon ..." — no
    # plain-integer sysctl variant exists for this one.
    result = subprocess.run(
        ["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5
    )
    if result.returncode != 0:
        return None
    match = re.search(r"sec\s*=\s*(\d+)", result.stdout)
    return float(match.group(1)) if match else None


@dataclass(frozen=True)
class PhysicalDisk:
    device: str
    model: str
    bus: str  # "nvme", "sata", "scsi", or "other"
    size_bytes: int
    rotational: bool | None
    used_by: list[str]


def _disk_bus(device: str, descr: str) -> str:
    if device.startswith("nda"):
        return "nvme"
    if device.startswith("ada"):
        return "sata"
    if device.startswith("da"):
        # A SATA drive behind a SAS/RAID HBA still shows up as "da*", but
        # the SCSI-ATA translation layer prefixes its descr with "ATA" —
        # that's the only signal distinguishing it from a real SAS disk.
        return "sata" if descr.upper().startswith("ATA") else "scsi"
    return "other"


_PHYSICAL_DEVICE_RE = re.compile(r"^(nda|ada|da)\d+")


def _geom_label_aliases() -> dict[str, str]:
    """Maps a GEOM label alias (what `glabel status` calls it — e.g.
    "diskid/DISK-WD-WXB1HB4UKRLP" or "gpt/efi") to its underlying
    device/partition ("ada1", "nda0p1", ...). vm-bhyve/bhyve raw disk
    passthrough is commonly pointed at a diskid alias rather than a bare
    /dev/daN path specifically because it stays stable across reboots —
    so resolving usage by physical disk needs this, not just the bare
    device name."""
    result = subprocess.run(["glabel", "status"], capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        return {}
    aliases: dict[str, str] = {}
    for line in result.stdout.splitlines()[1:]:  # skip the "Name  Status  Components" header
        parts = line.split()
        if len(parts) >= 3:
            aliases[parts[0]] = parts[2]
    return aliases


def _physical_device_usage(session: Session) -> dict[str, list[str]]:
    """Maps a bare device name ("da2") to the guest(s) whose disk{N}_name
    points straight at that raw device — a physical disk passed through to
    a guest rather than a file-backed virtual disk. Matches "da2", "da2p1",
    "da2s1a" (a partition/slice of the same disk) alike, since that's still
    "this physical disk is in use" from a hardware standpoint."""
    from .vmbhyve.guest import list_guests  # local import: host.py otherwise has no app-level dependencies

    aliases = _geom_label_aliases()
    usage: dict[str, list[str]] = {}
    for guest in list_guests(session):
        for disk in guest.disks:
            if disk.dev != "custom":
                continue
            bare = disk.name.removeprefix("/dev/")
            resolved = aliases.get(bare, bare)
            match = _PHYSICAL_DEVICE_RE.match(resolved)
            if match is None:
                continue
            usage.setdefault(match.group(0), []).append(guest.name)
    return usage


_ZPOOL_VDEV_GROUP_RE = re.compile(r"^(mirror|raidz[123]|spare|replacing)-\d+$")


def _zpool_member_devices() -> dict[str, str]:
    """Bare device name -> pool name, for every leaf vdev on the host.
    Guards passthrough from ever being offered a disk that's actually
    part of one of the host's own ZFS pools — attaching a live pool
    member straight to a bhyve guest would corrupt it. `zpool status`'s
    device column is whatever the pool was created with (a bare device,
    one of its partitions, or a GEOM label like "diskid/DISK-...", with
    or without a trailing partition suffix e.g. "diskid/DISK-...p4") —
    resolved back to a bare device the same way guest disk usage already
    is in _physical_device_usage."""
    result = subprocess.run(["zpool", "status"], capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        return {}

    aliases = _geom_label_aliases()

    def resolve(token: str) -> str:
        stripped = re.sub(r"p\d+$", "", token)
        return aliases.get(token) or aliases.get(stripped) or token

    members: dict[str, str] = {}
    pool_name: str | None = None
    for raw_line in result.stdout.splitlines():
        pool_match = re.match(r"\s*pool:\s*(\S+)", raw_line)
        if pool_match:
            pool_name = pool_match.group(1)
            continue
        if pool_name is None:
            continue
        line = raw_line.strip()
        if not line or line.startswith(("NAME", "state:", "status:", "action:", "see:", "scan:", "errors:", "config:")):
            continue
        token = line.split()[0]
        if token == pool_name or _ZPOOL_VDEV_GROUP_RE.match(token):
            continue
        match = _PHYSICAL_DEVICE_RE.match(resolve(token))
        if match:
            members[match.group(0)] = pool_name
    return members


def resolve_stable_path(device: str) -> str:
    """Prefers a device's diskid GEOM label alias (e.g. "ada1" ->
    "/dev/diskid/DISK-...") over the bare /dev/<device> path — stable
    across reboots, the same convention immich's existing passthrough
    disk already uses. Falls back to the bare path if no diskid alias
    exists for this device (e.g. it was never GPT/diskid-labeled)."""
    aliases = _geom_label_aliases()
    for alias, target in aliases.items():
        if alias.startswith("diskid/") and target == device:
            return f"/dev/{alias}"
    return f"/dev/{device}"


def list_disks(session: Session) -> list[PhysicalDisk]:
    """Physical disk inventory via `geom disk list`, which already reports
    media size, model string, and spin rate in one pass — no need for a
    separate diskinfo/camcontrol call per device. session is only used to
    cross-reference which guest (if any) has this disk passed through as
    a raw device.

    `used_by` also carries "zpool:<name>" markers for any disk that's a
    member of one of the host's own ZFS pools (see _zpool_member_devices)
    — reusing the existing field rather than adding a new one, since the
    one thing callers actually care about either way is "is this already
    spoken for". NOT exhaustive: a disk holding some other filesystem
    manually mounted outside ZFS (not a pool member, not a guest's disk)
    won't show up as used by anything here."""
    result = subprocess.run(["geom", "disk", "list"], capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        return []

    usage = _physical_device_usage(session)
    zpool_members = _zpool_member_devices()
    disks: list[PhysicalDisk] = []
    current: dict[str, str] = {}

    def flush() -> None:
        name = current.get("name")
        mediasize = current.get("mediasize")
        if not name or not name.startswith(("nda", "ada", "da")):
            return
        if not mediasize or int(mediasize) <= 0:
            return
        descr = current.get("descr", "")
        rotationrate = current.get("rotationrate", "")
        rotational = None if rotationrate in ("", "unknown") else rotationrate != "0"
        used_by = list(usage.get(name, []))
        if name in zpool_members:
            used_by.append(f"zpool:{zpool_members[name]}")
        disks.append(
            PhysicalDisk(
                device=name,
                model=descr,
                bus=_disk_bus(name, descr),
                size_bytes=int(mediasize),
                rotational=rotational,
                used_by=used_by,
            )
        )

    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if line.startswith("Geom name:"):
            flush()
            current = {"name": line.split(":", 1)[1].strip()}
        elif line.startswith("Mediasize:"):
            match = re.match(r"Mediasize:\s*(\d+)", line)
            if match:
                current["mediasize"] = match.group(1)
        elif line.startswith("descr:"):
            current["descr"] = line.split(":", 1)[1].strip()
        elif line.startswith("rotationrate:"):
            current["rotationrate"] = line.split(":", 1)[1].strip()
    flush()

    return sorted(disks, key=lambda d: d.device)


@dataclass(frozen=True)
class DatastoreUsage:
    path: str
    total_bytes: int
    used_bytes: int
    free_bytes: int


def _datastore_usage(datastore_path: Path) -> DatastoreUsage:
    usage = shutil.disk_usage(datastore_path) if datastore_path.exists() else None
    return DatastoreUsage(
        path=str(datastore_path),
        total_bytes=usage.total if usage else 0,
        used_bytes=usage.used if usage else 0,
        free_bytes=usage.free if usage else 0,
    )


@dataclass(frozen=True)
class NetworkInterface:
    name: str
    mac: str | None
    used_by: list[str]


_LOOPBACK_RE = re.compile(r"^lo\d+$")


def list_network_interfaces(session: Session, datastore_paths: list[Path]) -> list[NetworkInterface]:
    """Candidate physical/uplink interfaces for a switch's "Add port" —
    backs the dropdown there instead of a blind free-text field (its
    original "em0" placeholder didn't even match real hardware like
    igb0-3). Excludes loopback, bhyad's own switch bridges themselves,
    and per-guest taps (netconf.TAP_RE) — those come and go with a
    guest's own lifecycle, never a thing to manually bridge in.
    used_by names the switch an interface is already a bridge member
    of, if any — FreeBSD only lets an interface belong to one bridge at
    a time, so that's the one thing actually worth flagging here."""
    all_switches = switches.list_switches(session, datastore_paths)
    own_bridges = {sw.bridge for sw in all_switches if sw.bridge}
    member_of: dict[str, str] = {}
    for sw in all_switches:
        if not sw.bridge:
            continue
        for member in netconf.bridge_members(sw.bridge):
            if not netconf.TAP_RE.match(member):
                member_of[member] = sw.name

    result = subprocess.run(["ifconfig", "-l"], capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        return []

    interfaces: list[NetworkInterface] = []
    for name in result.stdout.split():
        if _LOOPBACK_RE.match(name) or name in own_bridges or netconf.TAP_RE.match(name):
            continue
        detail = subprocess.run(
            ["ifconfig", name], capture_output=True, text=True, timeout=10
        ).stdout
        mac_match = re.search(r"ether ([0-9a-f:]+)", detail)
        used_by = [f"switch:{member_of[name]}"] if name in member_of else []
        interfaces.append(
            NetworkInterface(name=name, mac=mac_match.group(1) if mac_match else None, used_by=used_by)
        )
    return sorted(interfaces, key=lambda i: i.name)


@dataclass(frozen=True)
class HostInfo:
    hostname: str
    os: str
    uptime_seconds: int | None
    load_average: tuple[float, float, float]
    cpu_count: int | None
    memory_total_bytes: int | None
    memory_free_bytes: int | None
    datastores: list[DatastoreUsage]
    disks: list[PhysicalDisk]
    network_interfaces: list[NetworkInterface]


_SYSTEM_MOUNTPOINT_PREFIXES = (
    "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/libexec",
    "/proc", "/rescue", "/root", "/sbin", "/sys", "/tmp", "/usr", "/var",
)
# The FreeBSD installer's conventional name for the root/boot-environment
# pool. Every dataset *under* it already gets filtered out by the mount-
# point prefixes above (its boot environments mount at "/", the rest
# under /usr, /var, /home, /tmp, ...) — only the pool's own top-level
# mountpoint (e.g. "/zroot") needs this explicit name-based exclusion.
_SYSTEM_POOL_NAMES = {"zroot"}


@dataclass(frozen=True)
class ZfsDataset:
    name: str
    mountpoint: str


class BrowseError(RuntimeError):
    pass


@dataclass(frozen=True)
class DirectoryEntry:
    name: str
    path: str
    is_dir: bool = True


@dataclass(frozen=True)
class DirectoryListing:
    path: str
    entries: list[DirectoryEntry]


def _resolve_browsable_path(path: str) -> Path:
    """A directory-picker's starting point can be a plain absolute path or
    a vm-bhyve datastore spec ("zfs:pool/vm", same format settings.vm_dirs
    stores) — e.g. a new VM's default disk location, which starts out as
    whichever datastore was picked. Resolves the latter to its real
    mountpoint; passes the former through unchanged."""
    if path.startswith("zfs:"):
        resolved = resolve_datastore_path(path)
        if resolved is None:
            raise BrowseError(f"{path!r} does not resolve to a mounted dataset")
        return resolved
    base = Path(path)
    if not base.is_absolute():
        raise BrowseError(f"{path!r} is not an absolute path")
    return base


def list_directory_entries(path: str | None, *, include_files: bool = False) -> DirectoryListing:
    """Subdirectories of `path` (default "/") for a server-side directory
    picker — e.g. choosing where to put a new VM disk image, replacing the
    old "register a directory first" model with an actual file-chooser UI.
    Only ever lists directories, never regular files, unless include_files
    is set (e.g. picking an existing disk image to attach as-is, rather
    than a directory to put a new one in) — entries report is_dir so the
    picker can tell the two apart (navigate into a directory, select a
    file). Silently skips any entry os.scandir/stat can't read (permission
    -denied, a broken symlink, ...) rather than failing the whole listing
    over one bad entry."""
    base = _resolve_browsable_path(path) if path else Path("/")
    try:
        resolved = base.resolve(strict=True)
    except OSError as exc:
        raise BrowseError(str(exc)) from exc
    if not resolved.is_dir():
        raise BrowseError(f"{resolved} is not a directory")

    entries: list[DirectoryEntry] = []
    try:
        with os.scandir(resolved) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=True):
                        entries.append(
                            DirectoryEntry(name=entry.name, path=str(resolved / entry.name), is_dir=True)
                        )
                    elif include_files and entry.is_file(follow_symlinks=True):
                        entries.append(
                            DirectoryEntry(name=entry.name, path=str(resolved / entry.name), is_dir=False)
                        )
                except OSError:
                    continue
    except OSError as exc:
        raise BrowseError(str(exc)) from exc

    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return DirectoryListing(path=str(resolved), entries=entries)


def create_directory(parent: str, name: str) -> DirectoryEntry:
    """Makes a new subdirectory inside `parent` for the directory-picker's
    "New folder" action — e.g. carving out a dedicated place for a VM's
    disks before the VM itself exists. `name` must be a single path
    segment (no "/", no ".."), same restriction a native file-chooser's
    New Folder dialog would enforce."""
    if not name or name in (".", "..") or "/" in name:
        raise BrowseError(f"{name!r} is not a valid directory name")
    base = _resolve_browsable_path(parent)
    try:
        resolved = base.resolve(strict=True)
    except OSError as exc:
        raise BrowseError(str(exc)) from exc
    if not resolved.is_dir():
        raise BrowseError(f"{resolved} is not a directory")

    target = resolved / name
    try:
        target.mkdir()
    except FileExistsError:
        raise BrowseError(f"{target} already exists") from None
    except OSError as exc:
        raise BrowseError(str(exc)) from exc
    return DirectoryEntry(name=name, path=str(target))


def list_zfs_datasets() -> list[ZfsDataset]:
    """Candidate ZFS datasets for a new VM datastore, disk directory, or
    ISO directory — filters out the system/boot pool and anything
    mounted under a standard FreeBSD system directory, so e.g. a
    database's own dataset or a boot environment never shows up as
    something to pick."""
    result = subprocess.run(
        ["zfs", "list", "-H", "-o", "name,mountpoint"], capture_output=True, text=True, timeout=10
    )
    if result.returncode != 0:
        return []

    datasets: list[ZfsDataset] = []
    for line in result.stdout.splitlines():
        name, _, mountpoint = line.partition("\t")
        if not name or name in _SYSTEM_POOL_NAMES or mountpoint in ("none", "-", "/"):
            continue
        if any(mountpoint == p or mountpoint.startswith(f"{p}/") for p in _SYSTEM_MOUNTPOINT_PREFIXES):
            continue
        datasets.append(ZfsDataset(name=name, mountpoint=mountpoint))
    return datasets


def get_host_info(session: Session, datastore_paths: list[Path]) -> HostInfo:
    uname = os.uname()
    boot_time = _boot_time()
    uptime = int(time.time() - boot_time) if boot_time is not None else None

    physmem = _sysctl_int("hw.physmem")
    free_count = _sysctl_int("vm.stats.vm.v_free_count")
    page_size = _sysctl_int("hw.pagesize")
    memory_free = (
        free_count * page_size if free_count is not None and page_size is not None else None
    )

    return HostInfo(
        hostname=socket.gethostname(),
        os=f"{uname.sysname} {uname.release}",
        uptime_seconds=uptime,
        load_average=os.getloadavg(),
        cpu_count=os.cpu_count(),
        memory_total_bytes=physmem,
        memory_free_bytes=memory_free,
        datastores=[_datastore_usage(p) for p in datastore_paths],
        disks=list_disks(session),
        network_interfaces=list_network_interfaces(session, datastore_paths),
    )
