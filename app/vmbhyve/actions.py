from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

from sqlalchemy.orm import Session

from ..db import get_session_factory
from ..models import GuestDisk, GuestNetwork, GuestRecord
from ..storage import guests as storage_guests
from . import bhyve, cloud_init, netconf, serial_log, zfs
from .guest import (
    GuestStatus,
    guest_process_state,
    is_valid_name,
    load_guest,
    serial_device_path,
    to_config_dict,
)

_PIDFILE = "bhyad.pid"
_TAPFILE = "bhyad.taps"
_LOGFILE = "bhyad.log"
_RUN_LOCK = "run.lock"
_CONSOLE = "console"
_SIZE_RE = re.compile(r"^[1-9]\d*[KMGTkmgt]$")
_NETWORK_MAC_KEY_RE = re.compile(r"^network(\d+)_mac$")
_DEFAULT_GRAPHICS_RES = "1920x1200"
# bhyve's fbuf VNC device accepts other sizes too, but this is the set
# vm-bhyve itself documents/offers — capping choices to these avoids
# anyone picking a resolution bhyve's framebuffer rejects.
GRAPHICS_RESOLUTIONS = frozenset(
    {"1920x1200", "1920x1080", "1600x1200", "1280x1024", "1024x768", "800x600"}
)
# The two disk-controller emulations a user would actually choose between
# for a regular disk (see bhyve.py's build_plan, which passes disk_type
# straight through to bhyve's -s flag untouched) — virtio-blk is the
# lower-overhead, higher-throughput default for any guest with a virtio
# driver (every modern Linux/BSD); ahci-hd fully emulates a SATA disk, no
# special guest driver needed at all, at the cost of more host CPU per
# I/O. ahci-cd (an attached ISO/cdrom) is a media type, not a disk-bus
# choice, so it's deliberately excluded here.
DISK_TYPES = frozenset({"virtio-blk", "ahci-hd"})
_SIZE_MULTIPLIERS = {"k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


def _parse_size_bytes(size: str) -> int:
    """size must already be _SIZE_RE-validated before calling this."""
    return int(size[:-1]) * _SIZE_MULTIPLIERS[size[-1].lower()]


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
) -> tuple[Path, str, str, str]:
    """Creates a sparse disk image and returns (path, type, dev, name)
    for the caller to build a GuestDisk row from. directory=None places
    it inside the guest's own directory (the normal case, dev="file");
    otherwise it's created in that directory instead — e.g. a separate
    pool/disk from the datastore — with dev="custom" and an absolute
    path. filename overrides the auto-generated name ("disk{index}.img",
    or "{name}-disk{index}.img" in the custom-directory case, since that
    directory may hold disks for several guests) — same single-path-
    segment restriction as a directory-picker's "New folder" name."""
    if filename is not None and (not filename or filename in (".", "..") or "/" in filename):
        raise VmActionError(action, name, f"{filename!r} is not a valid disk filename")

    if directory:
        disk_dir = Path(directory)
        if not disk_dir.is_dir():
            raise VmActionError(action, name, f"{directory!r} is not a directory on this host")
        disk_path = disk_dir / (filename or f"{name}-disk{index}.img")
        disk_dev = "custom"
        disk_name = str(disk_path)
    else:
        disk_name = filename or f"disk{index}.img"
        disk_path = guest_dir / disk_name
        disk_dev = "file"

    if filename is not None and disk_path.exists():
        raise VmActionError(action, name, f"{disk_path} already exists")

    result = subprocess.run(
        ["truncate", "-s", size, str(disk_path)], capture_output=True, text=True, timeout=10
    )
    if result.returncode != 0:
        raise VmActionError(action, name, f"failed to allocate disk: {result.stderr.strip()}")
    return disk_path, "virtio-blk", disk_dev, disk_name


def _discard_new_guest_dir(guest_dir: Path) -> None:
    """Undo a create/deploy that failed partway."""
    dataset = zfs.dataset_for(guest_dir)
    shutil.rmtree(guest_dir, ignore_errors=True)
    if dataset is not None:
        try:
            zfs.remove_guest_dir(guest_dir)
        except zfs.ZfsError:
            pass  # leave the empty dataset rather than hide the original error


def create_guest(
    session: Session,
    datastore_path: Path,
    name: str,
    *,
    cpu: str,
    memory: str,
    disks: list[dict[str, str | None]],
    switch: str | None,
    graphics: bool,
    graphics_res: str | None = None,
    iso_path: str | None = None,
) -> None:
    """Create a new UEFI guest: a datastore directory, one or more sparse
    disk images (each optionally in its own storage directory — see
    _allocate_disk_file), optionally an installer ISO attached as the next
    disk (ahci-cd/custom), and guests/guest_disks/guest_networks rows —
    the database is the source of truth for all of this now; nothing is
    written to a .conf file (see app/vmbhyve/migration.py for the only
    code that still touches one, on explicit export)."""
    if not is_valid_name(name):
        raise VmActionError("create", name, "invalid guest name")
    if graphics_res is not None and graphics_res not in GRAPHICS_RESOLUTIONS:
        raise VmActionError("create", name, f"unsupported graphics resolution: {graphics_res!r}")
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

    if storage_guests.get_guest(session, name) is not None:
        raise VmActionError("create", name, "already exists")
    # guest_dir deliberately isn't required to be absent — a disk import
    # (or any other prep step) may have already created it to hold a
    # file meant for this exact guest (see the "existing_path" disks
    # case below, and the Storage page's own "import disk, then create a
    # new VM here with it as an existing disk" guidance). The database
    # row above is the actual source of truth for "does this guest
    # exist"; a pre-existing directory just means its mkdir is a no-op.
    guest_dir = datastore_path / name
    guest_dir_preexisted = guest_dir.is_dir()

    if switch:
        try:
            netconf.switch_interface(switch)
        except netconf.NetworkError as exc:
            raise VmActionError("create", name, str(exc)) from exc

    try:
        zfs.create_guest_dir(datastore_path, name)
    except zfs.ZfsError as exc:
        raise VmActionError("create", name, str(exc)) from exc
    try:
        disk_rows: list[GuestDisk] = []
        index = 0
        for disk in disks:
            existing_path = disk.get("existing_path")
            if existing_path:
                disk_rows.append(
                    GuestDisk(
                        guest_name=name, disk_index=index, type="virtio-blk", dev="custom", name=existing_path
                    )
                )
            else:
                disk_path, disk_type, disk_dev, disk_name = _allocate_disk_file(
                    "create",
                    guest_dir,
                    name,
                    index,
                    disk["size"],
                    disk.get("directory"),
                    disk.get("filename"),
                )
                disk_rows.append(
                    GuestDisk(guest_name=name, disk_index=index, type=disk_type, dev=disk_dev, name=disk_name)
                )
            index += 1
        if iso_path is not None:
            disk_rows.append(
                GuestDisk(guest_name=name, disk_index=index, type="ahci-cd", dev="custom", name=iso_path)
            )
            index += 1

        network_rows: list[GuestNetwork] = []
        if switch:
            network_rows.append(
                GuestNetwork(guest_name=name, network_index=0, type="virtio-net", switch=switch)
            )

        guest = GuestRecord(
            name=name,
            datastore_path=str(datastore_path),
            cpu=cpu,
            memory=memory,
            loader="uefi",
            uefi_vars=True,
            graphics_enabled=graphics,
            graphics_res=(graphics_res or _DEFAULT_GRAPHICS_RES) if graphics else None,
            xhci_mouse=graphics,
        )
        storage_guests.insert_guest(session, guest, disk_rows, network_rows)
    except Exception:
        # Only remove the directory if this call created it fresh —
        # never blow away a pre-existing one, since that's exactly the
        # case where it's holding a file the user deliberately put there
        # before creating this guest.
        if not guest_dir_preexisted:
            _discard_new_guest_dir(guest_dir)
        raise


def deploy_preset_guest(
    session: Session,
    datastore_path: Path,
    name: str,
    *,
    base_image_path: Path,
    cpu: str,
    memory: str,
    disk_size: str,
    switch: str | None,
    graphics: bool,
    graphics_res: str | None,
    hostname: str,
    ssh_authorized_key: str,
    packages: list[str],
    runcmd: list[str],
    public_url: str | None = None,
    os_family: str = "",
) -> None:
    """Create a guest from an already-downloaded cloud image instead of a
    blank disk: copies base_image_path (a cached, pre-converted raw image
    — see app/storage/cloud_images.py; resolving and downloading it is
    the caller's job, same "actions.py has no settings-DB access" split
    attach_iso's docstring already describes) into the guest's own disk0,
    grows it to disk_size, and attaches a generated cloud-init seed ISO
    as disk1 so the image's own first-boot cloud-init run picks up
    hostname/SSH key/packages/commands with no interactive install step.
    Otherwise mirrors create_guest exactly (same validation, same
    guest_dir.mkdir()-then-rollback-on-exception shape).

    public_url (settings.public_url — the caller's job to resolve, same
    split as base_image_path) enables the seed's "call home" step: a
    random token is generated and stored on the guest row, and the seed
    ISO gets one extra runcmd entry that POSTs the guest's own MAC/IP to
    POST /api/vms/{name}/phone-home, checked against that same token
    (the guest has no bhyad user credentials for a normal bearer token).
    None (the default) skips this entirely — no token, no extra runcmd.

    os_family (preset.os_family, e.g. "ubuntu"/"debian"/"freebsd") only
    affects that phone-home runcmd's own discovery script — see
    cloud_init._phone_home_runcmd_entry — since FreeBSD guests have
    neither /sys/class/net nor GNU hostname -I."""
    if not is_valid_name(name):
        raise VmActionError("deploy", name, "invalid guest name")
    if not _SIZE_RE.match(disk_size):
        raise VmActionError("deploy", name, "disk size must look like 20G or 512M")
    if graphics_res is not None and graphics_res not in GRAPHICS_RESOLUTIONS:
        raise VmActionError("deploy", name, f"unsupported graphics resolution: {graphics_res!r}")
    if not base_image_path.is_file():
        raise VmActionError("deploy", name, f"base image not downloaded yet: {base_image_path}")

    if storage_guests.get_guest(session, name) is not None:
        raise VmActionError("deploy", name, "already exists")
    guest_dir = datastore_path / name
    if guest_dir.exists():
        raise VmActionError("deploy", name, "already exists")

    if switch:
        try:
            netconf.switch_interface(switch)
        except netconf.NetworkError as exc:
            raise VmActionError("deploy", name, str(exc)) from exc

    try:
        zfs.create_guest_dir(datastore_path, name)
    except zfs.ZfsError as exc:
        raise VmActionError("deploy", name, str(exc)) from exc
    try:
        disk_path = guest_dir / "disk0.img"
        shutil.copyfile(base_image_path, disk_path)
        disk_size_bytes = _parse_size_bytes(disk_size)
        if disk_size_bytes < disk_path.stat().st_size:
            raise VmActionError(
                "deploy", name, f"disk size {disk_size!r} is smaller than the base image"
            )
        result = subprocess.run(
            ["truncate", "-s", disk_size, str(disk_path)], capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            raise VmActionError("deploy", name, f"failed to resize disk image: {result.stderr.strip()}")

        phone_home_token = secrets.token_urlsafe(16) if public_url else None
        seed_path = guest_dir / "seed.iso"
        try:
            cloud_init.build_seed_iso(
                seed_path,
                hostname=hostname,
                ssh_authorized_key=ssh_authorized_key,
                packages=packages,
                runcmd=runcmd,
                phone_home=(f"{public_url}/api/vms/{name}/phone-home", phone_home_token)
                if public_url
                else None,
                os_family=os_family,
            )
        except cloud_init.CloudInitError as exc:
            raise VmActionError("deploy", name, str(exc)) from exc

        disk_rows = [
            GuestDisk(guest_name=name, disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(guest_name=name, disk_index=1, type="ahci-cd", dev="file", name="seed.iso"),
        ]
        network_rows: list[GuestNetwork] = []
        if switch:
            network_rows.append(
                GuestNetwork(guest_name=name, network_index=0, type="virtio-net", switch=switch)
            )

        guest = GuestRecord(
            name=name,
            datastore_path=str(datastore_path),
            cpu=cpu,
            memory=memory,
            loader="uefi",
            uefi_vars=True,
            graphics_enabled=graphics,
            graphics_res=(graphics_res or _DEFAULT_GRAPHICS_RES) if graphics else None,
            xhci_mouse=graphics,
            phone_home_token=phone_home_token,
        )
        storage_guests.insert_guest(session, guest, disk_rows, network_rows)
    except Exception:
        _discard_new_guest_dir(guest_dir)
        raise


_CPU_RE = re.compile(r"^[1-9]\d*$")


def update_guest(
    session: Session,
    name: str,
    *,
    cpu: str | None,
    memory: str | None,
    graphics_res: str | None = None,
) -> None:
    """Rewrite cpu/memory/graphics_res on a guest's row. Takes effect on
    the next start — we only touch the database, not any already-running
    bhyve instance (changing a live VM's RAM/vCPU count or VNC resolution
    isn't something bhyve supports short of a full restart anyway)."""
    if not is_valid_name(name):
        raise VmActionError("update", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("update", name, "guest not found")

    if cpu is not None:
        if not _CPU_RE.match(cpu):
            raise VmActionError("update", name, "cpu must be a positive integer")
        row.cpu = cpu
    if memory is not None:
        if not _SIZE_RE.match(memory):
            raise VmActionError("update", name, "memory must look like 2G or 512M")
        row.memory = memory
    if graphics_res is not None:
        if graphics_res not in GRAPHICS_RESOLUTIONS:
            raise VmActionError("update", name, f"unsupported graphics resolution: {graphics_res!r}")
        row.graphics_res = graphics_res
    session.commit()


def update_disk_type(session: Session, name: str, *, index: int, disk_type: str) -> None:
    """Rewrite disk{index}'s controller emulation (see DISK_TYPES) without
    touching its dev/name — the backing file/device is reused as-is under
    the new controller. Takes effect on the next start, same caveat as
    update_guest: a running guest's bhyve process already has its -s
    flags locked in regardless of what the database says afterward."""
    if not is_valid_name(name):
        raise VmActionError("update-disk", name, "invalid guest name")
    if disk_type not in DISK_TYPES:
        raise VmActionError("update-disk", name, f"unsupported disk type: {disk_type!r}")
    if storage_guests.get_guest(session, name) is None:
        raise VmActionError("update-disk", name, "guest not found")

    disks = storage_guests.list_disks(session, name)
    target = next((d for d in disks if d.disk_index == index), None)
    if target is None:
        raise VmActionError("update-disk", name, f"disk{index} does not exist")
    if target.type == "ahci-cd":
        raise VmActionError("update-disk", name, f"disk{index} is a CD-ROM, not a changeable disk type")

    target.type = disk_type
    session.commit()


def add_disk(
    session: Session, name: str, *, size: str, directory: str | None = None, filename: str | None = None
) -> str:
    """Allocate a new sparse disk image and append it to the guest as the
    next disk{N}, matching how create_guest lays out its disks. Takes
    effect on the next start, same caveat as update_guest."""
    if not is_valid_name(name):
        raise VmActionError("add-disk", name, "invalid guest name")
    if not _SIZE_RE.match(size):
        raise VmActionError("add-disk", name, "size must look like 20G or 512M")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("add-disk", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name

    disks = storage_guests.list_disks(session, name)
    index = max((d.disk_index for d in disks), default=-1) + 1

    disk_path, disk_type, disk_dev, disk_name = _allocate_disk_file(
        "add-disk", guest_dir, name, index, size, directory, filename
    )
    try:
        session.add(GuestDisk(guest_name=name, disk_index=index, type=disk_type, dev=disk_dev, name=disk_name))
        session.commit()
    except Exception:
        disk_path.unlink(missing_ok=True)
        raise
    return disk_name


def attach_iso(session: Session, name: str, *, iso_path: str, boot_first: bool = False) -> str:
    """Attach an existing ISO as the next disk{N}, as an ahci-cd device
    pointed straight at the file (dev="custom"). Takes effect on the next
    start. Whether iso_path is actually inside a configured ISO repo
    directory is the caller's job (actions.py has no settings-DB access
    by design); this only checks the file exists.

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

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("attach-iso", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name

    disks = storage_guests.list_disks(session, name)
    index = len(disks)

    if boot_first:
        for disk in disks:
            disk.opts = f"bootindex={disk.disk_index + 1}"

    session.add(
        GuestDisk(
            guest_name=name,
            disk_index=index,
            type="ahci-cd",
            dev="custom",
            name=iso_path,
            opts="bootindex=0" if boot_first else None,
        )
    )
    session.commit()
    if boot_first:
        (guest_dir / "uefi-vars.fd").unlink(missing_ok=True)
    return f"disk{index}"


def attach_physical_disk(session: Session, name: str, *, device_path: str) -> str:
    """Attach an existing block device as the next disk{N} — the same
    dev="custom" raw-passthrough shape immich's storage disk already
    uses. device_path is expected to already be the caller's resolved
    stable path (e.g. /dev/diskid/DISK-...., via host.resolve_stable_path)
    — this function just records it, the same division of labor as
    attach_iso. Takes effect on the next start."""
    if not is_valid_name(name):
        raise VmActionError("attach-disk", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("attach-disk", name, "guest not found")

    disks = storage_guests.list_disks(session, name)
    index = len(disks)
    session.add(GuestDisk(guest_name=name, disk_index=index, type="virtio-blk", dev="custom", name=device_path))
    session.commit()
    return f"disk{index}"


def attach_existing_disk(session: Session, name: str, *, disk_path: str, is_cdrom: bool = False) -> str:
    """Attach an existing disk image file as the next disk{N} — a regular
    virtio-blk disk by default (e.g. one left over from a prior
    detach_disk, or copy_disk's destination), or an ahci-cd CD-ROM if
    is_cdrom (e.g. re-attaching a cloud-init seed ISO or any other ISO
    by hand, without needing the dedicated reattach_seed_iso action).
    Takes effect on the next start.

    If disk_path resolves to somewhere *inside* this guest's own
    directory, it's stored as dev="file" with just the relative filename
    — the same relocatable convention disk0 itself uses (see
    _allocate_disk_file) — rather than baking in an absolute path that
    would silently break if the guest's datastore_path ever moved.
    Anything outside guest_dir is stored as dev="custom" with the
    absolute path, same as attach_physical_disk's raw-device case.

    A plain detach_disk leaves the file alone regardless of dev/type.
    delete_file=True *can* additionally delete a dev="file"/dev="custom"
    regular file (the caller explicitly chose to attach it, so deleting
    it later is just as deliberate a choice) but never an is_cdrom=True
    attachment — same "never delete an ahci-cd's file" rule an actual
    installer ISO attach already gets (see detach_disk)."""
    if not is_valid_name(name):
        raise VmActionError("attach-disk", name, "invalid guest name")
    path = Path(disk_path)
    if not path.is_file():
        raise VmActionError("attach-disk", name, f"{disk_path!r} does not exist")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("attach-disk", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name

    try:
        relative_path = path.resolve().relative_to(guest_dir.resolve())
    except ValueError:
        relative_path = None

    disk_type = "ahci-cd" if is_cdrom else "virtio-blk"
    disks = storage_guests.list_disks(session, name)
    index = len(disks)
    if relative_path is not None:
        session.add(
            GuestDisk(guest_name=name, disk_index=index, type=disk_type, dev="file", name=str(relative_path))
        )
    else:
        session.add(
            GuestDisk(guest_name=name, disk_index=index, type=disk_type, dev="custom", name=disk_path)
        )
    session.commit()
    return f"disk{index}"


def reattach_seed_iso(session: Session, name: str) -> str:
    """Re-attaches deploy_preset_guest's cloud-init seed ISO as the next
    disk{N} (ahci-cd/file, matching exactly how it was originally
    attached) — recovers a guest whose seed.iso got detached via the
    generic disk-detach flow (which has no way to know this one's
    special) before cloud-init ever got a chance to read it, leaving the
    guest's SSH key/hostname/etc. never applied. attach_existing_disk
    can't be reused for this: it always attaches as virtio-blk/custom,
    the wrong device shape for a CD-ROM.

    Only works if <guest_dir>/seed.iso still exists as a file — if it's
    been deleted outright (not just detached), there's nothing to
    re-attach; regenerating one from scratch isn't supported, since the
    hostname/SSH key/packages/runcmd that built it in the first place
    were never persisted anywhere past the original deploy."""
    if not is_valid_name(name):
        raise VmActionError("reattach-seed", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("reattach-seed", name, "guest not found")

    seed_path = Path(row.datastore_path) / name / "seed.iso"
    if not seed_path.is_file():
        raise VmActionError(
            "reattach-seed", name, "seed.iso not found — it was deleted, not just detached, so it can't be recovered"
        )

    disks = storage_guests.list_disks(session, name)
    if any(d.name == "seed.iso" for d in disks):
        raise VmActionError("reattach-seed", name, "seed.iso is already attached")

    index = len(disks)
    session.add(GuestDisk(guest_name=name, disk_index=index, type="ahci-cd", dev="file", name="seed.iso"))
    session.commit()
    return f"disk{index}"


def detach_disk(session: Session, name: str, *, index: int, delete_file: bool = False) -> None:
    """Remove disk{index}, renumbering any disks above it down to close
    the gap (disk{index+1} becomes disk{index}, and so on) — bhyve.py's
    disk loop assumes disk0, disk1, ... are contiguous, so a middle one
    can't just be dropped in place. Renumbering is done as: delete the
    target row and flush immediately (freeing its index), then shift each
    row above it down by one, flushing after each individual update — the
    (guest_name, disk_index) unique constraint is checked per-statement
    by Postgres, not deferred to commit, so each slot must actually be
    vacated before anything else claims it; batching these into one
    flush/commit risks a transient collision depending on the order
    SQLAlchemy happens to emit the UPDATEs in.

    Only allowed for any disk while the guest is stopped — a running
    guest's live bhyve process already has its own command line locked
    in regardless of what the database says (same "takes effect on the
    next start" as every other config change here), but renumbering
    while it's up would leave the database not match what's actually
    running until the next restart, which is confusing to reason about;
    simplest to keep that always true by only allowing detaching the
    single highest-numbered disk (no renumbering needed) while running.

    delete_file additionally deletes the underlying file — for any disk
    that's actually a regular file: add_disk's own dev="file" case, a
    dev="custom" one bhyad allocated in some other directory, or an
    existing disk attach_existing_disk was pointed at — all
    indistinguishable from the database alone, but a plain is_file()
    check on whatever path bhyve.py would actually open settles it either
    way. Never for an attached ISO (type="ahci-cd") — that's a shared
    repo file, never bhyad's to delete regardless of how confident the
    check is — and a raw passthrough device falls out of the same
    is_file() check for free (a character-special device node isn't one).
    Detach and Delete are deliberately two separate, explicit actions
    rather than one inferring the other: a plain detach (delete_file=
    False) never touches the file, keeping it around to reattach later."""
    if not is_valid_name(name):
        raise VmActionError("detach-disk", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("detach-disk", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name

    disks = storage_guests.list_disks(session, name)
    target = next((d for d in disks if d.disk_index == index), None)
    if target is None:
        raise VmActionError("detach-disk", name, f"disk{index} does not exist")

    highest = max(d.disk_index for d in disks)
    if highest != index:
        guest = load_guest(session, name)
        if guest is not None and guest.status == GuestStatus.RUNNING:
            raise VmActionError(
                "detach-disk", name, f"disk{index} isn't the last disk — detach disk{index + 1}+ first"
            )

    disk_type = target.type
    disk_dev = target.dev
    disk_name = target.name

    remaining = {d.disk_index: d for d in disks if d is not target}
    session.delete(target)
    session.flush()
    for shift_index in range(index, highest):
        disk = remaining[shift_index + 1]
        disk.disk_index = shift_index
        session.flush()
    session.commit()

    if delete_file and disk_type != "ahci-cd" and disk_name:
        disk_path = Path(bhyve._disk_path(guest_dir, disk_name, disk_dev))
        if disk_path.is_file():
            disk_path.unlink(missing_ok=True)


def destroy_guest(
    session: Session, name: str, *, delete_disk_indexes: frozenset[int] = frozenset()
) -> None:
    """Permanently deletes a guest: its database rows and the vm-bhyve
    runtime bookkeeping a stop leaves behind.

    Each disk is either deleted too (if its index is in
    delete_disk_indexes) or preserved — moved out of guest_dir first if
    it happens to live there (to <datastore_path>/<name>-disk<N>.img, the
    same naming convention a disk already gets when created in a custom
    directory) so it survives guest_dir being removed; a disk already
    living elsewhere (a custom directory, or one explicitly attached)
    just stays exactly where it is either way. An attached ISO
    (type="ahci-cd") is never touched regardless, even if listed — a
    shared repo file, never bhyad's to delete or move — and neither is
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

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("destroy", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
    datastore_path = Path(row.datastore_path)

    try:
        _ensure_stopped(name, guest_dir)
    except VmActionError as exc:
        raise VmActionError("destroy", name, "guest is running — stop it first") from exc

    try:
        zfs.require_removable(guest_dir)
    except zfs.ZfsError as exc:
        raise VmActionError("destroy", name, str(exc)) from exc
    own_dataset = zfs.dataset_for(guest_dir) is not None

    for disk in storage_guests.list_disks(session, name):
        if disk.type != "ahci-cd" and disk.name:
            disk_path = Path(bhyve._disk_path(guest_dir, disk.name, disk.dev))
            if disk_path.is_file():
                if disk.disk_index in delete_disk_indexes:
                    disk_path.unlink(missing_ok=True)
                elif disk_path.is_relative_to(guest_dir):
                    kept = datastore_path / f"{name}-disk{disk.disk_index}.img"
                    if own_dataset:
                        _copy_out(name, disk_path, kept)
                    else:
                        shutil.move(str(disk_path), str(kept))

    storage_guests.delete_guest(session, name)
    try:
        zfs.remove_guest_dir(guest_dir)
    except zfs.ZfsError as exc:
        raise VmActionError("destroy", name, f"guest removed, but its dataset was left: {exc}") from exc


def _copy_out(name: str, source: Path, destination: Path) -> None:
    """Move a disk image to another dataset. cp rather than shutil.move,
    which would write out every hole of a sparse image."""
    result = subprocess.run(["cp", "-p", str(source), str(destination)], capture_output=True, text=True)
    if result.returncode != 0:
        raise VmActionError("destroy", name, f"failed to keep {source.name}: {result.stderr.strip()}")
    source.unlink()


def add_network(session: Session, name: str, *, switch: str | None) -> str:
    """Append a new virtio-net interface as the next networkN. No MAC is
    written — bhyve.py's build_plan already generates and persists one
    the first time this guest starts, same as a freshly created guest's
    network0. Takes effect on the next start."""
    if not is_valid_name(name):
        raise VmActionError("add-network", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("add-network", name, "guest not found")

    if switch:
        try:
            netconf.switch_interface(switch)
        except netconf.NetworkError as exc:
            raise VmActionError("add-network", name, str(exc)) from exc

    networks = storage_guests.list_networks(session, name)
    index = max((n.network_index for n in networks), default=-1) + 1
    session.add(GuestNetwork(guest_name=name, network_index=index, type="virtio-net", switch=switch))
    session.commit()
    return f"network{index}"


def remove_network(session: Session, name: str, *, index: int) -> None:
    """Remove networkN. Only the highest-numbered interface can be
    removed — same contiguous-index reasoning as detach_disk, just never
    needed partial renumbering support since nothing's ever let you
    remove from the middle. Nothing to clean up on disk (no file backs a
    network interface); a tap device only exists while the guest is
    running, and that's torn down by the normal stop/next-start cleanup
    path already."""
    if not is_valid_name(name):
        raise VmActionError("remove-network", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("remove-network", name, "guest not found")

    networks = storage_guests.list_networks(session, name)
    target = next((n for n in networks if n.network_index == index), None)
    if target is None:
        raise VmActionError("remove-network", name, f"network{index} does not exist")
    highest = max(n.network_index for n in networks)
    if highest != index:
        raise VmActionError(
            "remove-network",
            name,
            f"network{index} isn't the last interface — remove network{index + 1}+ first",
        )
    session.delete(target)
    session.commit()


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
    finish its own ACPI shutdown first, and nothing watches for *that*
    (see stop_guest) — cleanup is deferred to the next start instead.
    (There is a supervisor for the one other case where bhyve exits on
    its own without being asked to — a guest-requested reboot, bhyve
    exit status 0 — see start_guest's _supervise_reboot; it just isn't
    involved here, since a deliberate stop/poweroff/crash exits with a
    different status and that supervisor does nothing for it either.)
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
# How many times in a row this will auto-relaunch a guest that keeps
# rebooting itself (see _supervise_reboot) before giving up and leaving
# it stopped — a circuit breaker against a guest genuinely stuck in a
# reset loop (e.g. corrupted UEFI NVRAM) spinning forever unsupervised.
# A real, explicit start (the normal API/autostart path) always starts
# this back at 0 — only a reboot-triggered relaunch increments it.
_MAX_REBOOT_RELAUNCHES = 3


def start_guest(
    session: Session, name: str, *, wait_for_vnc: bool = False, _reboot_relaunches: int = 0
) -> None:
    if not is_valid_name(name):
        raise VmActionError("start", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("start", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
    datastore_path = Path(row.datastore_path)

    networks = storage_guests.list_networks(session, name)
    config = to_config_dict(row, storage_guests.list_disks(session, name), networks)

    _ensure_stopped(name, guest_dir)
    log_path = guest_dir / _LOGFILE

    for attempt in range(1, _MAX_START_ATTEMPTS + 1):
        try:
            plan = bhyve.build_plan(name, guest_dir, datastore_path, config, wait_for_vnc=wait_for_vnc)
        except bhyve.LaunchPlanError as exc:
            raise VmActionError("start", name, str(exc)) from exc

        dirty = False
        if plan.uuid_generated:
            row.uuid = plan.uuid
            config["uuid"] = plan.uuid
            dirty = True
        if plan.mac_updates:
            by_index = {n.network_index: n for n in networks}
            for key, value in plan.mac_updates.items():
                config[key] = value
                match = _NETWORK_MAC_KEY_RE.match(key)
                if match and int(match.group(1)) in by_index:
                    by_index[int(match.group(1))].mac = value
                    dirty = True
        if dirty:
            session.commit()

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
            device_path = serial_device_path(guest_dir)
            if device_path is not None:
                serial_log.start(name, device_path)
            if _reboot_relaunches < _MAX_REBOOT_RELAUNCHES:
                threading.Thread(
                    target=_supervise_reboot, args=(name, process, _reboot_relaunches), daemon=True
                ).start()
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


def _supervise_reboot(name: str, process: subprocess.Popen, relaunch_count: int) -> None:
    """bhyve(8) exits — it never restarts itself — with a status
    documented in its own EXIT STATUS section: 0 means the guest
    requested a reboot (a guest `reboot` command, or e.g. firmware
    performing an internal reset after an interactive boot-menu
    selection — confirmed empirically), anything else (1 powered off, 2
    halted, 3 triple fault, 4 error, 5 suspended) means it's really
    done. vm-bhyve's own wrapper relaunches on exactly that status;
    nothing here did, so a guest-triggered reboot just looked like the
    VM silently stopping. Runs in its own thread (spawned once per
    successful start_guest, see there) since process.wait() blocks for
    as long as the guest runs — could be indefinitely.

    Relaunching is just calling start_guest again: a bhyve exit leaves
    its vmm device and taps in the same lazily-reconciled state a crash
    would (see _ensure_stopped's own docstring on why — there's no
    supervisor to tear them down the instant bhyve exits), so the normal
    start path's existing cleanup handles it with no special-casing.

    Also where the always-on serial capture (serial_log.py) gets torn
    down on a real (non-reboot) exit — a relaunch instead gets a fresh
    one from start_guest's own call, same fd-per-launch reasoning."""
    if process.wait() != 0:
        serial_log.stop(name)
        return
    session = get_session_factory()()
    try:
        start_guest(session, name, _reboot_relaunches=relaunch_count + 1)
    except VmActionError:
        pass
    finally:
        session.close()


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


def stop_guest(session: Session, name: str) -> None:
    if not is_valid_name(name):
        raise VmActionError("stop", name, "invalid guest name")

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("stop", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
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


def force_poweroff(session: Session, name: str) -> None:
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

    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("poweroff", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
    if not _vmm_exists(name):
        raise VmActionError("poweroff", name, "not running")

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


def restart_guest(session: Session, name: str, *, wait_for_vnc: bool = False) -> None:
    """Soft restart: the same graceful ACPI power button event stop_guest
    already sends, then waits for the guest to actually finish powering
    off before starting it again. Deliberately doesn't escalate to a hard
    power off if the guest ignores ACPI within the timeout — that's a
    separate, more destructive action (force_poweroff) the caller chooses
    explicitly, not something a "restart" should silently reach for."""
    stop_guest(session, name)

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

    start_guest(session, name, wait_for_vnc=wait_for_vnc)


def _snapshot_target(session: Session, action: str, name: str) -> tuple[Path, str]:
    """(guest_dir, dataset) for a guest that can be snapshotted."""
    if not is_valid_name(name):
        raise VmActionError(action, name, "invalid guest name")
    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError(action, name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
    dataset = zfs.dataset_for(guest_dir)
    if dataset is None:
        raise VmActionError(action, name, f"{guest_dir} is not its own ZFS dataset")
    return guest_dir, dataset


def convert_guest_to_dataset(session: Session, name: str) -> None:
    """Retroactively makes an already-existing guest's directory its own
    ZFS dataset (see zfs.convert_to_dataset), enabling snapshots for a
    guest that didn't get one automatically at creation time -- e.g. one
    from before this existed, or whose datastore wasn't ZFS-backed at
    the time. Requires the guest stopped: it moves the guest's own files
    aside and back while converting, which isn't safe while bhyve has
    any of them open."""
    if not is_valid_name(name):
        raise VmActionError("convert-to-dataset", name, "invalid guest name")
    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("convert-to-dataset", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
    guest = load_guest(session, name)
    if guest is not None and guest.status == GuestStatus.RUNNING:
        raise VmActionError("convert-to-dataset", name, "guest is running — stop it first")
    try:
        zfs.convert_to_dataset(guest_dir)
    except zfs.ZfsError as exc:
        raise VmActionError("convert-to-dataset", name, str(exc)) from exc


def snapshot_info(session: Session, name: str) -> tuple[bool, list[zfs.Snapshot], list[str]]:
    """(supported, snapshots, disks a snapshot does not cover)."""
    row = storage_guests.get_guest(session, name)
    if row is None:
        raise VmActionError("snapshot", name, "guest not found")
    guest_dir = Path(row.datastore_path) / name
    dataset = zfs.dataset_for(guest_dir)
    if dataset is None:
        return False, [], []
    uncovered = []
    for disk in storage_guests.list_disks(session, name):
        if disk.type == "ahci-cd" or disk.dev in ("", "file"):
            continue
        inside = Path(disk.name).is_relative_to(guest_dir)
        if not inside and not disk.name.startswith(f"/dev/zvol/{dataset}/"):
            uncovered.append(disk.name)
    try:
        return True, zfs.list_snapshots(dataset), uncovered
    except zfs.ZfsError as exc:
        raise VmActionError("snapshot", name, str(exc)) from exc


def create_snapshot(session: Session, name: str, snapshot: str) -> None:
    """Allowed while running; the result is then only crash-consistent."""
    _, dataset = _snapshot_target(session, "snapshot", name)
    try:
        zfs.create_snapshot(dataset, snapshot)
    except zfs.ZfsError as exc:
        raise VmActionError("snapshot", name, str(exc)) from exc


def delete_snapshot(session: Session, name: str, snapshot: str) -> None:
    _, dataset = _snapshot_target(session, "delete-snapshot", name)
    try:
        zfs.destroy_snapshot(dataset, snapshot)
    except zfs.ZfsError as exc:
        raise VmActionError("delete-snapshot", name, str(exc)) from exc


def rollback_snapshot(session: Session, name: str, snapshot: str, *, destroy_newer: bool = False) -> None:
    """Restores the guest's files only. Its config in the database (cpu,
    memory, disk list, ...) is not part of the snapshot and stays as is."""
    guest_dir, dataset = _snapshot_target(session, "rollback", name)
    guest = load_guest(session, name)
    if guest is not None and guest.status == GuestStatus.RUNNING:
        raise VmActionError("rollback", name, "guest is running — stop it first")
    # Tear down the last run's taps now, while the tap list is still current.
    _ensure_stopped(name, guest_dir)
    try:
        zfs.rollback(dataset, snapshot, destroy_newer=destroy_newer)
    except zfs.ZfsError as exc:
        raise VmActionError("rollback", name, str(exc)) from exc
    finally:
        # A snapshot of a running guest brings back its pid/tap files. Those
        # tap names may belong to another guest by now, so never act on them.
        for filename in (_PIDFILE, _TAPFILE, _RUN_LOCK, _CONSOLE):
            _unlink(guest_dir / filename)
