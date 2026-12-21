from __future__ import annotations

from dataclasses import dataclass, field
from io import StringIO

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap
from sqlalchemy.orm import Session

from ..config import resolve_datastore_path
from . import guests as guests_storage
from . import isos as isos_storage
from . import settings as settings_storage

BACKUP_VERSION = 1

# Round-trip loader (not safe_load/safe_dump) so a backup can carry
# comments and a restore that re-exports it preserves them, rather than
# collapsing to a plain dict dump each time.
_yaml = YAML()
_yaml.default_flow_style = False
_yaml.preserve_quotes = True


class BackupError(RuntimeError):
    pass


def build_backup(session: Session) -> CommentedMap:
    """The database-resident half of bhyad's config — vm_dirs plus the
    ISO directory list, and autostart (now read straight off each
    guest's own row, not a separate list — see app/storage/guests.py).

    Per-VM settings (cpu, memory, disks, networking) deliberately aren't
    included *yet* — TODO: now that those live in the database too
    (guests/guest_disks/guest_networks), not a .conf file a filesystem
    snapshot would capture, losing Postgres without a backup covering
    them loses that config entirely even though the disk files
    themselves are safe on ZFS. This needs its own "guests" section in
    both build_backup and restore_yaml, with the same skip-and-warn
    tolerance _replace_vm_dirs already uses — tracked as follow-up work,
    not done in this pass.

    There's no disk-directory list here — VM disks can be created at any
    host path now, picked via a file-chooser dialog rather than a
    pre-registered list (see app/host.py's list_directory_entries)."""
    data = CommentedMap(
        {
            "bhyad_backup_version": BACKUP_VERSION,
            "vm_dirs": settings_storage.get_vm_dirs(session),
            "autostart": guests_storage.list_autostart_names(session),
            "iso_directories": isos_storage.list_iso_directories(session),
        }
    )
    data.yaml_set_start_comment(
        "bhyad config backup. Restore with POST /api/settings/restore.\n"
        "Per-VM settings (cpu, memory, disks, networking) aren't here yet — see\n"
        "build_backup's docstring."
    )
    return data


def export_yaml(session: Session) -> str:
    stream = StringIO()
    _yaml.dump(build_backup(session), stream)
    return stream.getvalue()


@dataclass
class RestoreResult:
    vm_dirs: list[str]
    autostart: list[str]
    iso_directories: list[str]
    warnings: list[str] = field(default_factory=list)


def _replace_vm_dirs(session: Session, specs: list[str], warnings: list[str]) -> None:
    for existing in settings_storage.get_vm_dirs(session):
        settings_storage.remove_vm_dir(session, existing)
    for spec in specs:
        if resolve_datastore_path(spec) is None:
            warnings.append(f"vm_dir {spec!r} does not resolve to a path on this host — skipped")
        else:
            settings_storage.add_vm_dir(session, spec)


def _replace_directories(
    session: Session,
    paths: list[str],
    *,
    list_fn,
    add_fn,
    remove_fn,
    error_cls: type[Exception],
    label: str,
    warnings: list[str],
) -> None:
    for existing in list_fn(session):
        remove_fn(session, existing)
    for path in paths:
        try:
            add_fn(session, path)
        except error_cls:
            warnings.append(f"{label} {path!r} does not exist on this host — skipped")


def restore_yaml(session: Session, text: str) -> RestoreResult:
    """The inverse of export_yaml — overwrites the database's config with
    what's in the backup. Directories that don't exist on this host (e.g.
    restoring onto a different machine) are skipped, not fatal — reported
    back as warnings instead."""
    try:
        data = _yaml.load(text)
    except YAMLError as exc:
        raise BackupError(f"invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise BackupError("backup must be a YAML mapping")

    warnings: list[str] = []

    # vm_dirs is the current key; vm_dir (singular, one spec) is accepted
    # for backward compat with backups taken before multi-datastore support.
    vm_dirs = data.get("vm_dirs")
    if vm_dirs is None:
        vm_dirs = [data["vm_dir"]] if data.get("vm_dir") else []
    if not isinstance(vm_dirs, list) or not all(isinstance(spec, str) for spec in vm_dirs):
        raise BackupError("vm_dirs must be a list of datastore specs")
    _replace_vm_dirs(session, list(vm_dirs), warnings)

    autostart = data.get("autostart") or []
    if not isinstance(autostart, list) or not all(isinstance(name, str) for name in autostart):
        raise BackupError("autostart must be a list of VM names")
    for existing in guests_storage.list_autostart_names(session):
        guests_storage.set_autostart(session, existing, False)
    for name in autostart:
        if guests_storage.get_guest(session, name) is not None:
            guests_storage.set_autostart(session, name, True)
        else:
            warnings.append(f"autostart {name!r} has no matching VM — skipped")

    iso_directories = data.get("iso_directories") or []
    if not isinstance(iso_directories, list) or not all(isinstance(p, str) for p in iso_directories):
        raise BackupError("iso_directories must be a list of paths")
    _replace_directories(
        session,
        list(iso_directories),
        list_fn=isos_storage.list_iso_directories,
        add_fn=isos_storage.add_iso_directory,
        remove_fn=isos_storage.remove_iso_directory,
        error_cls=isos_storage.IsoError,
        label="ISO directory",
        warnings=warnings,
    )

    return RestoreResult(
        vm_dirs=settings_storage.get_vm_dirs(session),
        autostart=guests_storage.list_autostart_names(session),
        iso_directories=isos_storage.list_iso_directories(session),
        warnings=warnings,
    )
