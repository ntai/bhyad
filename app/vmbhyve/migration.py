from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import GuestDisk, GuestNetwork, GuestRecord
from ..storage import guests as storage_guests
from ..storage import settings as settings_storage
from .bhyve import _yesno
from .guest import is_valid_name, to_config_dict
from .parser import parse_conf, write_conf_value

logger = logging.getLogger(__name__)


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImportResult:
    name: str
    disks_imported: int
    networks_imported: int
    unknown_keys: list[str]


def _pop_disks(raw: dict[str, str], name: str) -> list[GuestDisk]:
    disks: list[GuestDisk] = []
    index = 0
    while f"disk{index}_type" in raw:
        disks.append(
            GuestDisk(
                guest_name=name,
                disk_index=index,
                type=raw.pop(f"disk{index}_type"),
                dev=raw.pop(f"disk{index}_dev", "file"),
                name=raw.pop(f"disk{index}_name", ""),
                opts=raw.pop(f"disk{index}_opts", None),
            )
        )
        index += 1
    return disks


def _pop_networks(raw: dict[str, str], name: str) -> list[GuestNetwork]:
    networks: list[GuestNetwork] = []
    index = 0
    while f"network{index}_type" in raw:
        networks.append(
            GuestNetwork(
                guest_name=name,
                network_index=index,
                type=raw.pop(f"network{index}_type"),
                switch=raw.pop(f"network{index}_switch", None),
                mac=raw.pop(f"network{index}_mac", None),
            )
        )
        index += 1
    return networks


def _legacy_autostart_names(session: Session) -> set[str]:
    """Names from the OLD vm_list Setting (one shared, space-separated
    string — see app/storage/settings.py's VM_LIST_KEY, superseded by
    guests.autostart) — read on every import so a guest migrating out of
    that world keeps its autostart flag instead of silently losing it.
    Harmless to keep reading this forever: once every guest it ever
    named has been imported, it's just an inert leftover no code writes
    to anymore."""
    value = settings_storage.get_setting(session, settings_storage.VM_LIST_KEY)
    return set(value.split()) if value else set()


def import_guest_conf(session: Session, datastore_path: Path, name: str) -> ImportResult:
    """Parses <datastore_path>/<name>/<name>.conf (vm-bhyve's own format,
    never touched by this app once a guest's database row exists) into
    guests/guest_disks/guest_networks rows — a one-way migration step.
    Raises if a guest named `name` already has a row; callers that want
    "skip if already imported" behavior (sweep_import_untracked_guests)
    check first, but this also guards against a race between that check
    and the actual insert.

    Any .conf key this app doesn't model as its own column (cpu_sockets,
    vnc_password, comports, or any future surprise) is kept — not
    dropped, not refused — in the guest's extra_conf, logged for
    visibility. export_guest_conf re-emits it verbatim."""
    if not is_valid_name(name):
        raise MigrationError(f"invalid guest name: {name!r}")
    conf_file = datastore_path / name / f"{name}.conf"
    if not conf_file.is_file():
        raise MigrationError(f"{conf_file} does not exist")
    if storage_guests.get_guest(session, name) is not None:
        raise MigrationError(f"guest {name!r} already has a database row")

    raw = parse_conf(conf_file)
    disks = _pop_disks(raw, name)
    networks = _pop_networks(raw, name)

    loader = raw.pop("loader", "uefi")
    cpu = raw.pop("cpu", None)
    memory = raw.pop("memory", None)
    if cpu is None or memory is None:
        raise MigrationError(f"{conf_file} is missing cpu and/or memory")
    uuid = raw.pop("uuid", None) or None
    uefi_vars = _yesno(raw.pop("uefi_vars", None))
    graphics_enabled = _yesno(raw.pop("graphics", None))
    graphics_res = raw.pop("graphics_res", None) or None
    xhci_mouse = _yesno(raw.pop("xhci_mouse", None))

    unknown_keys = sorted(raw.keys())
    if unknown_keys:
        logger.warning(
            "import %s: unrecognized .conf keys kept as extra_conf: %s", name, unknown_keys
        )

    guest = GuestRecord(
        name=name,
        datastore_path=str(datastore_path),
        cpu=cpu,
        memory=memory,
        loader=loader,
        uuid=uuid,
        # autostart was never part of a .conf file — it's always been a
        # separate bhyad-only setting (the OLD vm_list Setting row, one
        # shared space-separated string — see app/storage/settings.py).
        # Carrying it over here is the only place that flag survives a
        # guest's move into the database; the .conf itself never had it
        # to begin with, so skipping this would silently autostart-
        # disable every guest that had it on.
        autostart=name in _legacy_autostart_names(session),
        uefi_vars=uefi_vars,
        graphics_enabled=graphics_enabled,
        graphics_res=graphics_res,
        xhci_mouse=xhci_mouse,
        extra_conf=dict(raw),
    )
    storage_guests.insert_guest(session, guest, disks, networks)
    return ImportResult(
        name=name,
        disks_imported=len(disks),
        networks_imported=len(networks),
        unknown_keys=unknown_keys,
    )


def export_guest_conf(session: Session, name: str) -> Path:
    """Inverse of import_guest_conf: writes a fresh <name>.conf from this
    guest's current database rows — e.g. for a user who wants to stop
    using bhyad and go back to plain vm-bhyve tooling. Doesn't require a
    .conf to already exist (a guest created entirely through bhyad may
    never have had one) — write_conf_value already creates the file if
    it's missing, the same way create_guest's first write always has."""
    guest = storage_guests.get_guest(session, name)
    if guest is None:
        raise MigrationError(f"guest {name!r} not found")
    disks = storage_guests.list_disks(session, name)
    networks = storage_guests.list_networks(session, name)
    config = to_config_dict(guest, disks, networks)

    conf_file = Path(guest.datastore_path) / name / f"{name}.conf"
    for key, value in config.items():
        write_conf_value(conf_file, key, value)
    return conf_file


def sweep_import_untracked_guests(session: Session, datastore_paths: list[Path]) -> list[ImportResult]:
    """For each configured datastore, scan for <name>/<name>.conf and
    import any guest with no database row yet. Run unconditionally at
    every startup (see app/main.py) — already-imported guests are just
    skipped (checked before each import), so this is always safe to
    re-run, not a one-time step that has to be remembered.

    One guest's import failure (an unmappable .conf, a race against
    another worker importing the same name concurrently) is logged and
    skipped rather than aborting the whole sweep or blocking the app
    from starting — the other guests, and the app itself, come up
    regardless. Reads a .conf and writes database rows only — never
    touches /dev/vmm, any running bhyve process, taps, pidfiles, or any
    of a guest's other runtime files, which is exactly why this is safe
    to run against already-running guests."""
    results: list[ImportResult] = []
    for datastore_path in datastore_paths:
        if not datastore_path.is_dir():
            continue
        for entry in sorted(datastore_path.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            name = entry.name
            if not is_valid_name(name) or not (entry / f"{name}.conf").is_file():
                continue
            if storage_guests.get_guest(session, name) is not None:
                continue
            try:
                results.append(import_guest_conf(session, datastore_path, name))
            except Exception:
                session.rollback()
                logger.exception("failed to import guest %r from %s", name, datastore_path)
    return results
