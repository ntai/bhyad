from __future__ import annotations

import subprocess

from sqlalchemy.orm import Session

from ..models import Setting

VM_DIR_KEY = "vm_dir"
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


def get_autostart_names(session: Session) -> list[str]:
    return _token_list(get_setting(session, VM_LIST_KEY))


def set_autostart(session: Session, name: str, enabled: bool) -> list[str]:
    names = get_autostart_names(session)
    if enabled and name not in names:
        names.append(name)
    elif not enabled and name in names:
        names.remove(name)
    set_setting(session, VM_LIST_KEY, " ".join(names))
    return names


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
    migration step moving an existing `vm`-managed host onto bhyad."""
    vm_dir = _sysrc_get(VM_DIR_KEY)
    vm_list = _sysrc_get(VM_LIST_KEY) or ""
    if vm_dir is None:
        raise SettingsError("vm_dir is not set in /etc/rc.conf — nothing to import")
    set_setting(session, VM_DIR_KEY, vm_dir)
    set_setting(session, VM_LIST_KEY, vm_list)
    return {"vm_dir": vm_dir, "vm_list": vm_list}


def export_to_rc_conf(session: Session) -> dict[str, str]:
    """The inverse of import_from_rc_conf: writes the database's current
    vm_dir/vm_list back out to /etc/rc.conf via sysrc, so a host can fall
    back to the plain `vm` command if bhyad is ever removed."""
    vm_dir = get_setting(session, VM_DIR_KEY)
    if vm_dir is None:
        raise SettingsError("vm_dir is not set in the database — nothing to export")
    vm_list = get_setting(session, VM_LIST_KEY) or ""
    _sysrc_set(VM_DIR_KEY, vm_dir)
    _sysrc_set(VM_LIST_KEY, vm_list)
    return {"vm_dir": vm_dir, "vm_list": vm_list}
