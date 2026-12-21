from __future__ import annotations

import subprocess

from sqlalchemy.orm import Session

from ..models import Setting
from . import guests as guests_storage

VM_DIR_KEY = "vm_dir"
# Not a Setting row anymore (see guests_storage.list_autostart_names/
# set_autostart — autostart is a per-guest column now, replacing this
# one shared space-separated string) — kept only as the /etc/rc.conf
# variable name import_from_rc_conf/export_to_rc_conf sync against.
VM_LIST_KEY = "vm_list"


class SettingsError(RuntimeError):
    pass


def get_setting(session: Session, key: str) -> str | None:
    row = session.get(Setting, key)
    return row.value if row else None


def set_setting(session: Session, key: str, value: str) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value
    session.commit()


def _token_list(value: str | None) -> list[str]:
    return value.split() if value else []


def get_vm_dirs(session: Session) -> list[str]:
    """Datastore specs a guest can live in — space-separated, same
    tokenization vm_list already uses. A guest's own directory pins it to
    whichever one it was created in; see app/vmbhyve/guest.py's
    find_guest_datastore for how a name resolves to one of these."""
    return _token_list(get_setting(session, VM_DIR_KEY))


def add_vm_dir(session: Session, spec: str) -> list[str]:
    specs = get_vm_dirs(session)
    if spec not in specs:
        specs.append(spec)
    set_setting(session, VM_DIR_KEY, " ".join(specs))
    return specs


def remove_vm_dir(session: Session, spec: str) -> list[str]:
    specs = get_vm_dirs(session)
    if spec in specs:
        specs.remove(spec)
    set_setting(session, VM_DIR_KEY, " ".join(specs))
    return specs


def _sysrc_get(name: str) -> str | None:
    try:
        result = subprocess.run(["sysrc", "-n", name], capture_output=True, text=True, timeout=5)
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def _sysrc_set(name: str, value: str) -> None:
    result = subprocess.run(
        ["sysrc", f"{name}={value}"], capture_output=True, text=True, timeout=5
    )
    if result.returncode != 0:
        raise SettingsError(f"sysrc {name} failed: {result.stderr.strip()}")


def import_from_rc_conf(session: Session) -> dict[str, str]:
    """Pulls vm_dir/vm_list as they currently stand in /etc/rc.conf (what
    vm-bhyve's own rc.d script reads) into the database — the one-time
    migration step moving an existing `vm`-managed host onto bhyad.

    vm_list's names become each guest's own autostart column instead of
    a second copy of the list — but only for a name that already has a
    guests row (i.e. already imported from its .conf — see
    app/vmbhyve/migration.py); a plain-vm-bhyve host's guests won't yet
    at this point, so any such name is just skipped here rather than
    failing the whole import over it (the app's own startup sweep
    imports them on its own schedule regardless)."""
    vm_dir = _sysrc_get(VM_DIR_KEY)
    vm_list = _sysrc_get(VM_LIST_KEY) or ""
    if vm_dir is None:
        raise SettingsError("vm_dir is not set in /etc/rc.conf — nothing to import")
    set_setting(session, VM_DIR_KEY, vm_dir)
    for name in vm_list.split():
        if guests_storage.get_guest(session, name) is not None:
            guests_storage.set_autostart(session, name, True)
    return {"vm_dir": vm_dir, "vm_list": vm_list}


def export_to_rc_conf(session: Session) -> dict[str, str]:
    """The inverse of import_from_rc_conf: writes the database's current
    vm_dir/autostart-flagged guest names back out to /etc/rc.conf via
    sysrc, so a host can fall back to the plain `vm` command if bhyad is
    ever removed."""
    vm_dir = get_setting(session, VM_DIR_KEY)
    if vm_dir is None:
        raise SettingsError("vm_dir is not set in the database — nothing to export")
    vm_list = " ".join(guests_storage.list_autostart_names(session))
    _sysrc_set(VM_DIR_KEY, vm_dir)
    _sysrc_set(VM_LIST_KEY, vm_list)
    return {"vm_dir": vm_dir, "vm_list": vm_list}
