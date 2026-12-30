from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from . import netconf
from .guest import is_valid_name, list_guests
from .parser import parse_conf, remove_conf_value, write_conf_value

_SYSTEM_CONF = (".config", "system.conf")


class SwitchActionError(RuntimeError):
    def __init__(self, action: str, name: str, detail: str):
        super().__init__(f"switch {action} {name} failed: {detail}")
        self.action = action
        self.name = name
        self.detail = detail


def _system_conf_path(datastore_path: Path) -> Path:
    return datastore_path.joinpath(*_SYSTEM_CONF)


def _load_system_conf(datastore_path: Path) -> dict[str, str]:
    path = _system_conf_path(datastore_path)
    return parse_conf(path) if path.is_file() else {}


def _token_list(value: str) -> list[str]:
    return value.split()


def _add_token(value: str, token: str) -> str:
    tokens = _token_list(value)
    if token not in tokens:
        tokens.append(token)
    return " ".join(tokens)


def _remove_token(value: str, token: str) -> str:
    return " ".join(t for t in _token_list(value) if t != token)


def _run(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _run_best_effort(args: list[str]) -> None:
    """For cleanup/non-critical calls (link randomize, tearing down an
    interface we're already discarding) where failure isn't actionable —
    kept as its own function (rather than inline subprocess.run calls) so
    tests can mock ifconfig calls without reaching into the subprocess
    module itself, which parser.py's real sysrc calls also go through."""
    subprocess.run(args, capture_output=True, timeout=10)


def _exists(iface: str) -> bool:
    return subprocess.run(["ifconfig", iface], capture_output=True, timeout=10).returncode == 0


@dataclass(frozen=True)
class Switch:
    name: str
    type: str
    bridge: str | None
    ports: list[str]
    vlan: int | None
    addr: str | None
    mtu: int | None
    in_use_by: list[str]


def list_switches(session: Session, datastore_paths: list[Path]) -> list[Switch]:
    """Switches are host-wide, but (like vm-bhyve itself) persisted into
    just one datastore's .config/system.conf — the first configured one.
    Guests referencing a switch can live in any configured datastore
    though, so in_use_by searches every guest in the database."""
    config = _load_system_conf(datastore_paths[0])
    switches = []
    for name in _token_list(config.get("switch_list", "")):
        try:
            bridge = netconf.switch_interface(name)
        except netconf.NetworkError:
            bridge = None
        vlan = config.get(f"vlan_{name}")
        mtu = config.get(f"mtu_{name}")
        switches.append(
            Switch(
                name=name,
                type=config.get(f"type_{name}", "standard"),
                bridge=bridge,
                ports=_token_list(config.get(f"ports_{name}", "")),
                vlan=int(vlan) if vlan else None,
                addr=config.get(f"addr_{name}"),
                mtu=int(mtu) if mtu else None,
                in_use_by=_guests_using_switch(session, name),
            )
        )
    return switches


def ensure_switches(datastore_paths: list[Path]) -> None:
    """Recreates any configured switch's bridge that doesn't currently
    exist — bridge(4) interfaces are in-memory kernel state that doesn't
    survive a reboot, unlike system.conf itself, and nothing else
    recreates them automatically (vm-bhyve's own rc.d script has an
    equivalent `vm switch init` step at boot; bhyad didn't, until a real
    reboot surfaced it — see app/cli.py's ensure_switches, called from
    bhyad_prestart before autostart). Safe to call unconditionally on
    every boot: a switch whose bridge already exists is left alone, and
    one switch's failure doesn't block the rest."""
    datastore_path = datastore_paths[0]
    config = _load_system_conf(datastore_path)
    for name in _token_list(config.get("switch_list", "")):
        try:
            netconf.switch_interface(name)
            continue
        except netconf.NetworkError:
            pass

        try:
            bridge = _create_bridge(name)
            _run(["ifconfig", bridge, "group", netconf.viid_group(name)])
            _run_best_effort(["ifconfig", bridge, "link", "random"])
            addr = config.get(f"addr_{name}")
            if addr:
                _run(["ifconfig", bridge, "inet", addr])
            mtu = config.get(f"mtu_{name}")
            if mtu:
                _run(["ifconfig", bridge, "mtu", mtu])
            for port in _token_list(config.get(f"ports_{name}", "")):
                _add_member(bridge, port, vlan=config.get(f"vlan_{name}"), mtu=mtu)
            print(f"bhyad: ensure-switches: recreated bridge for switch {name!r}")
        except RuntimeError as exc:
            print(f"bhyad: ensure-switches: failed to recreate switch {name!r}: {exc}", file=sys.stderr)


def _create_bridge(name: str) -> str:
    # Mirrors vm-bhyve's own switch::standard::init: a short switch name
    # gets a predictable "vm-<name>" interface name (bounded so the result
    # stays under IFNAMSIZ); otherwise let the kernel auto-assign bridgeN.
    if len(name) <= 12:
        args = ["ifconfig", "bridge", "create", "name", f"vm-{name}", "group", "vm-switch", "up"]
    else:
        args = ["ifconfig", "bridge", "create", "group", "vm-switch", "up"]
    return _run(args)


def create_switch(
    datastore_paths: list[Path],
    name: str,
    *,
    vlan: int | None = None,
    addr: str | None = None,
    mtu: int | None = None,
) -> Switch:
    """Create a new standard switch: a bridge(4) interface tagged with its
    viid group (how vm-bhyve itself finds a switch's bridge — see
    netconf.viid_group), then persisted into the first configured
    datastore's .config/system.conf the same way `vm switch create` would
    leave it."""
    if not is_valid_name(name):
        raise SwitchActionError("create", name, "invalid switch name")
    if vlan is not None and not (1 <= vlan <= 4094):
        raise SwitchActionError("create", name, "vlan must be between 1 and 4094")
    if mtu is not None and not (1 <= mtu <= 9000):
        raise SwitchActionError("create", name, "mtu must be between 1 and 9000")

    datastore_path = datastore_paths[0]
    config = _load_system_conf(datastore_path)
    if name in _token_list(config.get("switch_list", "")):
        raise SwitchActionError("create", name, "already exists")

    try:
        bridge = _create_bridge(name)
    except RuntimeError as exc:
        raise SwitchActionError("create", name, str(exc)) from exc

    try:
        _run(["ifconfig", bridge, "group", netconf.viid_group(name)])
        _run_best_effort(["ifconfig", bridge, "link", "random"])
        if addr:
            _run(["ifconfig", bridge, "inet", addr])
        if mtu:
            _run(["ifconfig", bridge, "mtu", str(mtu)])
    except RuntimeError as exc:
        _run_best_effort(["ifconfig", bridge, "destroy"])
        raise SwitchActionError("create", name, str(exc)) from exc

    conf_file = _system_conf_path(datastore_path)
    conf_file.parent.mkdir(parents=True, exist_ok=True)
    write_conf_value(conf_file, "switch_list", _add_token(config.get("switch_list", ""), name))
    write_conf_value(conf_file, f"type_{name}", "standard")
    if vlan is not None:
        write_conf_value(conf_file, f"vlan_{name}", str(vlan))
    if addr:
        write_conf_value(conf_file, f"addr_{name}", addr)
    if mtu is not None:
        write_conf_value(conf_file, f"mtu_{name}", str(mtu))

    return Switch(
        name=name, type="standard", bridge=bridge, ports=[], vlan=vlan, addr=addr, mtu=mtu, in_use_by=[]
    )


def destroy_switch(session: Session, datastore_paths: list[Path], name: str) -> None:
    """Destroy a switch: refuses if any guest still references it
    (vm-bhyve's own vm-switch/vm-switch-standard don't check this —
    bhyad does, to avoid silently orphaning a guest's network device),
    then tears down member ports and the bridge, and drops all
    `*_<name>` keys plus the switch_list entry from the first configured
    datastore's system.conf."""
    if not is_valid_name(name):
        raise SwitchActionError("destroy", name, "invalid switch name")

    datastore_path = datastore_paths[0]
    config = _load_system_conf(datastore_path)
    if name not in _token_list(config.get("switch_list", "")):
        raise SwitchActionError("destroy", name, "does not exist")

    users = _guests_using_switch(session, name)
    if users:
        raise SwitchActionError("destroy", name, f"in use by guest(s): {', '.join(users)}")

    try:
        bridge = netconf.switch_interface(name)
    except netconf.NetworkError:
        bridge = None

    if bridge:
        for port in _token_list(config.get(f"ports_{name}", "")):
            _remove_member(bridge, port, vlan=config.get(f"vlan_{name}"))
        _run_best_effort(["ifconfig", bridge, "destroy"])

    conf_file = _system_conf_path(datastore_path)
    write_conf_value(conf_file, "switch_list", _remove_token(config.get("switch_list", ""), name))
    for suffix in ("type", "ports", "vlan", "addr", "mtu"):
        if f"{suffix}_{name}" in config:
            remove_conf_value(conf_file, f"{suffix}_{name}")


def _guests_using_switch(session: Session, name: str) -> list[str]:
    return [guest.name for guest in list_guests(session) if name in guest.switches]


def _vlan_port_name(port: str, vlan: str) -> str:
    return f"{port}.{vlan}"


def _add_member(bridge: str, port: str, *, vlan: str | None, mtu: str | None) -> None:
    if mtu:
        _run(["ifconfig", port, "mtu", mtu])
    if vlan:
        vlan_if = _vlan_port_name(port, vlan)
        if not _exists(vlan_if):
            _run(
                [
                    "ifconfig", "vlan", "create", "vlandev", port, "vlan", vlan,
                    "descr", f"vm-vlan/{port}.{vlan}", "name", vlan_if, "group", "vm-vlan", "up",
                ]
            )
            _run(["ifconfig", vlan_if, "group", netconf.viid_group(vlan_if)])
        _run(["ifconfig", bridge, "addm", vlan_if])
    else:
        _run(["ifconfig", bridge, "addm", port])


def _remove_member(bridge: str, port: str, *, vlan: str | None) -> None:
    if vlan:
        _run_best_effort(["ifconfig", _vlan_port_name(port, vlan), "destroy"])
    else:
        _run_best_effort(["ifconfig", bridge, "deletem", port])


def add_port(session: Session, datastore_paths: list[Path], name: str, *, port: str) -> Switch:
    if not is_valid_name(name):
        raise SwitchActionError("add-port", name, "invalid switch name")

    datastore_path = datastore_paths[0]
    config = _load_system_conf(datastore_path)
    if name not in _token_list(config.get("switch_list", "")):
        raise SwitchActionError("add-port", name, "does not exist")
    if port in _token_list(config.get(f"ports_{name}", "")):
        raise SwitchActionError("add-port", name, f"{port!r} is already a member")

    try:
        bridge = netconf.switch_interface(name)
    except netconf.NetworkError as exc:
        raise SwitchActionError("add-port", name, str(exc)) from exc

    try:
        _add_member(bridge, port, vlan=config.get(f"vlan_{name}"), mtu=config.get(f"mtu_{name}"))
    except RuntimeError as exc:
        raise SwitchActionError("add-port", name, str(exc)) from exc

    conf_file = _system_conf_path(datastore_path)
    write_conf_value(conf_file, f"ports_{name}", _add_token(config.get(f"ports_{name}", ""), port))

    return next(s for s in list_switches(session, datastore_paths) if s.name == name)


def remove_port(session: Session, datastore_paths: list[Path], name: str, *, port: str) -> Switch:
    if not is_valid_name(name):
        raise SwitchActionError("remove-port", name, "invalid switch name")

    datastore_path = datastore_paths[0]
    config = _load_system_conf(datastore_path)
    if name not in _token_list(config.get("switch_list", "")):
        raise SwitchActionError("remove-port", name, "does not exist")
    if port not in _token_list(config.get(f"ports_{name}", "")):
        raise SwitchActionError("remove-port", name, f"{port!r} is not a member")

    try:
        bridge = netconf.switch_interface(name)
    except netconf.NetworkError as exc:
        raise SwitchActionError("remove-port", name, str(exc)) from exc

    _remove_member(bridge, port, vlan=config.get(f"vlan_{name}"))

    conf_file = _system_conf_path(datastore_path)
    write_conf_value(conf_file, f"ports_{name}", _remove_token(config.get(f"ports_{name}", ""), port))

    return next(s for s in list_switches(session, datastore_paths) if s.name == name)
