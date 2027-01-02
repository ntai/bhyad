"""Native FreeBSD jail lifecycle -- bhyad's jail equivalent of actions.py/
guest.py for bhyve VMs, deliberately not reusing bhyve.py/most of
actions.py: a jail's status is a single race-free `jls` check (no
ps/pgrep three-state dance), and start/stop are each one synchronous
`jail(8)` call (no pidfile, no supervise thread, no retry-on-port-race
loop) -- see the project's own design notes for why this is
structurally simpler than the bhyve side, not a parallel copy of it.

Bastille-managed jails (see the project's infra notes) are completely
out of scope here: every jail this module creates lives under its own
datastore subdirectory (.jails/<name>, see jail_root below), never
touches Bastille's dataset/config layout, and this module never lists,
adopts, or otherwise looks at a jail it didn't create itself."""

from __future__ import annotations

import ipaddress
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import JailRecord
from ..storage import jails as storage_jails
from . import netconf, zfs
from .guest import GuestStatus, is_valid_name

_JAILS_SUBDIR = ".jails"
_JLS_TIMEOUT = 5
_JAIL_TIMEOUT = 120
_JEXEC_TIMEOUT = 10
# A module-level constant rather than a hardcoded literal inline so
# tests can monkeypatch it to a throwaway fixture file.
_HOST_RESOLV_CONF = Path("/etc/resolv.conf")
_IFCONFIG_IFACE_RE = re.compile(r"^(\S+): flags=")
_IFCONFIG_INET_RE = re.compile(r"^\s+inet (\d+\.\d+\.\d+\.\d+) ")


class JailActionError(RuntimeError):
    def __init__(self, action: str, name: str, detail: str):
        super().__init__(f"jail {action} {name} failed: {detail}")
        self.action = action
        self.name = name
        self.detail = detail


def jails_root(datastore_path: Path) -> Path:
    return datastore_path / _JAILS_SUBDIR


def jail_root(datastore_path: Path, name: str) -> Path:
    return jails_root(datastore_path) / name


def _valid_ip4_cidr(value: str) -> bool:
    try:
        return isinstance(ipaddress.ip_interface(value), ipaddress.IPv4Interface)
    except ValueError:
        return False


def _discard_new_jail_dir(jail_dir: Path) -> None:
    """Undo a create that failed partway -- same shape as actions.py's
    _discard_new_guest_dir, duplicated rather than imported from there
    to avoid a jail.py -> actions.py (bhyve-named module) dependency."""
    import shutil

    dataset = zfs.dataset_for(jail_dir)
    shutil.rmtree(jail_dir, ignore_errors=True)
    if dataset is not None:
        try:
            zfs.remove_guest_dir(jail_dir)
        except zfs.ZfsError:
            pass  # leave the empty dataset rather than hide the original error


def _validate_network_mode(action: str, name: str, *, ip4_addr: str | None, use_dhcp: bool) -> None:
    """Exactly one of (static: a valid ip4_addr, use_dhcp=False) or
    (DHCP: no ip4_addr, use_dhcp=True) -- anything else is ambiguous
    (an ip4_addr given alongside use_dhcp=True would silently be
    ignored otherwise) and rejected outright."""
    if use_dhcp:
        if ip4_addr is not None:
            raise JailActionError(action, name, "ip4_addr must not be set when use_dhcp is true")
    elif not ip4_addr or not _valid_ip4_cidr(ip4_addr):
        raise JailActionError(
            action, name, f"{ip4_addr!r} is not a valid IPv4 address/prefix (e.g. 192.168.10.50/24)"
        )


def create_jail(
    session: Session,
    datastore_path: Path,
    name: str,
    *,
    release: str,
    switch: str,
    base_tarball_path: Path,
    ip4_addr: str | None = None,
    use_dhcp: bool = False,
) -> None:
    """Create a jail's root filesystem from an already-downloaded release
    tarball (see app/storage/jail_releases.py; resolving/downloading it
    is the caller's job, same split as deploy_preset_guest's
    base_image_path) and its database row. Nothing is started yet --
    see start_jail, which is also where DHCP's actual epair/vnet setup
    happens (a DHCP jail has no networking to set up at create time,
    same as a static one only gets its bridge alias at start)."""
    if not is_valid_name(name):
        raise JailActionError("create", name, "invalid jail name")
    _validate_network_mode("create", name, ip4_addr=ip4_addr, use_dhcp=use_dhcp)
    if not base_tarball_path.is_file():
        raise JailActionError("create", name, f"release tarball not downloaded yet: {base_tarball_path}")
    if storage_jails.get_jail(session, name) is not None:
        raise JailActionError("create", name, "already exists")

    try:
        netconf.switch_interface(switch)
    except netconf.NetworkError as exc:
        raise JailActionError("create", name, str(exc)) from exc

    jail_dir = jail_root(datastore_path, name)
    try:
        zfs.create_guest_dir(jails_root(datastore_path), name)
    except zfs.ZfsError as exc:
        raise JailActionError("create", name, str(exc)) from exc

    try:
        result = subprocess.run(
            ["tar", "-xf", str(base_tarball_path), "-C", str(jail_dir)],
            capture_output=True,
            text=True,
            timeout=_JAIL_TIMEOUT,
        )
        if result.returncode != 0:
            raise JailActionError("create", name, f"failed to extract release: {result.stderr.strip()}")

        rc_conf = jail_dir / "etc" / "rc.conf"
        rc_conf.write_text(f'hostname="{name}"\nsendmail_enable="NONE"\nsyslogd_flags="-ss"\n')

        # A classic (non-VNET) jail shares the host's network stack, but
        # NOT its /etc/resolv.conf -- that file lives inside the jail's
        # own root, and base.txz ships none. Without this, DNS fails
        # inside the jail (confirmed the hard way: `pkg bootstrap` inside
        # a fresh jail failed with "Transient resolver failure" until
        # this was copied in). Best-effort: a host with no resolv.conf
        # of its own (unlikely, but not impossible) just leaves the
        # jail without one too, same as it would be on the host itself.
        if _HOST_RESOLV_CONF.is_file():
            (jail_dir / "etc" / "resolv.conf").write_bytes(_HOST_RESOLV_CONF.read_bytes())

        jail = JailRecord(
            name=name,
            datastore_path=str(datastore_path),
            release=release,
            ip4_addr=ip4_addr,
            use_dhcp=use_dhcp,
            switch=switch,
        )
        storage_jails.insert_jail(session, jail)
    except Exception:
        _discard_new_jail_dir(jail_dir)
        raise


def _is_jail_running(name: str) -> bool:
    """A single, race-free kernel-state check -- unlike guest.py's
    ps/pgrep-based _is_running (built around a long-lived child process
    with its own startup race), `jls` just asks the kernel whether this
    jail currently exists. No stuck/zombie states to handle."""
    result = subprocess.run(
        ["jls", "-j", name, "jid"], capture_output=True, text=True, timeout=_JLS_TIMEOUT
    )
    return result.returncode == 0


_BASE_JAIL_ARGV = [
    "persist",
    "mount.devfs",
    "exec.start=/bin/sh /etc/rc",
    "exec.stop=/bin/sh /etc/rc.shutdown",
    "exec.clean",
    "allow.raw_sockets=1",
]


def start_jail(session: Session, name: str) -> None:
    jail = storage_jails.get_jail(session, name)
    if jail is None:
        raise JailActionError("start", name, "no such jail")
    if _is_jail_running(name):
        raise JailActionError("start", name, "already running")

    jail_dir = jail_root(Path(jail.datastore_path), name)
    base_argv = ["jail", "-c", f"name={name}", f"host.hostname={name}", f"path={jail_dir}", *_BASE_JAIL_ARGV]

    if jail.use_dhcp:
        try:
            a_side, b_side = netconf.create_epair(name, 0, jail.switch)
        except netconf.NetworkError as exc:
            raise JailActionError("start", name, str(exc)) from exc
        # dhclient needs raw bpf(4) access to negotiate a lease, which
        # no devfs ruleset unhides by default (see ensure_bpf_devfs_
        # ruleset's own docstring) -- idempotent and safe on every
        # start, not just the first DHCP jail's.
        devfs_ruleset = netconf.ensure_bpf_devfs_ruleset()
        # Overwritten fresh on every start -- a new epair (and
        # therefore a new interface name) is allocated each time, so a
        # stale line would otherwise point at a now-nonexistent
        # interface. /etc/rc.conf.local, not /etc/rc.conf.d/<anything>:
        # the latter is only ever read by the rc.d script literally
        # named that (e.g. /etc/rc.conf.d/netif) -- confirmed the hard
        # way (an earlier "rc.conf.d/jail_network" file was silently
        # never read by anything, so /etc/rc never even attempted DHCP
        # automatically). rc.conf.local, unlike rc.conf.d/$name, is
        # unconditionally sourced by every rc.d script's own
        # load_rc_config call, same as the main /etc/rc.conf.
        (jail_dir / "etc").mkdir(parents=True, exist_ok=True)
        (jail_dir / "etc" / "rc.conf.local").write_text(f'ifconfig_{b_side}="SYNCDHCP"\n')
        argv = [*base_argv, "vnet", f"vnet.interface={b_side}", f"devfs_ruleset={devfs_ruleset}"]
        result = subprocess.run(argv, capture_output=True, text=True, timeout=_JAIL_TIMEOUT)
        if result.returncode != 0:
            netconf.destroy_epair(a_side)
            raise JailActionError("start", name, result.stderr.strip())
        return

    try:
        netconf.add_bridge_alias(jail.switch, jail.ip4_addr)
    except netconf.NetworkError as exc:
        raise JailActionError("start", name, str(exc)) from exc

    addr_only = jail.ip4_addr.split("/")[0]
    argv = [*base_argv, f"ip4.addr={addr_only}"]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=_JAIL_TIMEOUT)
    if result.returncode != 0:
        netconf.remove_bridge_alias(jail.switch, jail.ip4_addr)
        raise JailActionError("start", name, result.stderr.strip())


def _jail_vnet_interface(name: str) -> str | None:
    """The one non-lo0 interface inside this (running) jail's vnet, if
    any -- i.e. the DHCP mode's epair 'b' side, identified generically
    (by elimination) rather than by remembering the exact name, since a
    fresh one is allocated on every start."""
    result = subprocess.run(
        ["jexec", name, "ifconfig", "-l"], capture_output=True, text=True, timeout=_JEXEC_TIMEOUT
    )
    if result.returncode != 0:
        return None
    for iface in result.stdout.split():
        if iface != "lo0":
            return iface
    return None


def _live_ip4(name: str) -> str | None:
    """The first non-lo0 inet address inside this (running) jail right
    now, via jexec+ifconfig -- works the same way for either networking
    mode, and is the only way to know a DHCP jail's actual leased
    address (nothing stores it; a lease can change on renewal)."""
    result = subprocess.run(
        ["jexec", name, "ifconfig"], capture_output=True, text=True, timeout=_JEXEC_TIMEOUT
    )
    if result.returncode != 0:
        return None
    current_iface: str | None = None
    for line in result.stdout.splitlines():
        if (m := _IFCONFIG_IFACE_RE.match(line)) is not None:
            current_iface = m.group(1)
            continue
        if current_iface == "lo0":
            continue
        if (m := _IFCONFIG_INET_RE.match(line)) is not None:
            return m.group(1)
    return None


def stop_jail(session: Session, name: str) -> None:
    jail = storage_jails.get_jail(session, name)
    if jail is None:
        raise JailActionError("stop", name, "no such jail")
    if not _is_jail_running(name):
        raise JailActionError("stop", name, "not running")

    # Has to happen before `jail -r` -- jexec needs the jail to still
    # be alive to ask it which interface it has.
    b_side = _jail_vnet_interface(name) if jail.use_dhcp else None

    result = subprocess.run(["jail", "-r", name], capture_output=True, text=True, timeout=_JAIL_TIMEOUT)
    if result.returncode != 0:
        raise JailActionError("stop", name, result.stderr.strip())

    if jail.use_dhcp:
        if b_side is not None:
            netconf.destroy_epair(b_side[:-1] + "a")
    else:
        netconf.remove_bridge_alias(jail.switch, jail.ip4_addr)


def destroy_jail(session: Session, name: str) -> None:
    jail = storage_jails.get_jail(session, name)
    if jail is None:
        raise JailActionError("destroy", name, "no such jail")
    if _is_jail_running(name):
        raise JailActionError("destroy", name, "jail is running — stop it first")

    jail_dir = jail_root(Path(jail.datastore_path), name)
    try:
        zfs.require_removable(jail_dir)
    except zfs.ZfsError as exc:
        raise JailActionError("destroy", name, str(exc)) from exc
    storage_jails.delete_jail(session, name)
    zfs.remove_guest_dir(jail_dir)


def update_jail(
    session: Session,
    name: str,
    *,
    ip4_addr: str | None = None,
    use_dhcp: bool | None = None,
    switch: str | None = None,
) -> None:
    """Pure DB-row rewrite, no running-check -- same "takes effect on
    next start" contract actions.update_guest already uses for a VM's
    cpu/memory/graphics_res, applied here to a jail's network config
    instead. Each parameter left at its default (None) keeps that
    field's current value -- except ip4_addr, which is always cleared
    to None when the *resulting* mode is DHCP, regardless of what (if
    anything) was passed for it."""
    jail = storage_jails.get_jail(session, name)
    if jail is None:
        raise JailActionError("update", name, "no such jail")

    new_use_dhcp = jail.use_dhcp if use_dhcp is None else use_dhcp
    new_ip4_addr = jail.ip4_addr if ip4_addr is None else ip4_addr
    new_switch = jail.switch if switch is None else switch
    if new_use_dhcp:
        new_ip4_addr = None
    _validate_network_mode("update", name, ip4_addr=new_ip4_addr, use_dhcp=new_use_dhcp)

    try:
        netconf.switch_interface(new_switch)
    except netconf.NetworkError as exc:
        raise JailActionError("update", name, str(exc)) from exc

    jail.ip4_addr = new_ip4_addr
    jail.use_dhcp = new_use_dhcp
    jail.switch = new_switch
    session.commit()


@dataclass(frozen=True)
class JailInfo:
    name: str
    status: GuestStatus
    release: str
    ip4_addr: str | None
    use_dhcp: bool
    switch: str
    autostart: bool
    live_ip4_addr: str | None


def load_jail(session: Session, name: str) -> JailInfo | None:
    if not is_valid_name(name):
        return None
    row = storage_jails.get_jail(session, name)
    if row is None:
        return None
    running = _is_jail_running(name)
    return JailInfo(
        name=name,
        status=GuestStatus.RUNNING if running else GuestStatus.STOPPED,
        release=row.release,
        ip4_addr=row.ip4_addr,
        use_dhcp=row.use_dhcp,
        switch=row.switch,
        autostart=row.autostart,
        live_ip4_addr=_live_ip4(name) if running else None,
    )


def list_jails(session: Session) -> list[JailInfo]:
    jails = []
    for name in storage_jails.list_jail_names(session):
        jail = load_jail(session, name)
        if jail is not None:
            jails.append(jail)
    return jails


def find_jail_datastore(session: Session, name: str) -> Path | None:
    if not is_valid_name(name):
        return None
    row = storage_jails.get_jail(session, name)
    return Path(row.datastore_path) if row is not None else None
