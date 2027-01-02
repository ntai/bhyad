from __future__ import annotations

import hashlib
import ipaddress
import re
import subprocess
from pathlib import Path

_MEMBER_RE = re.compile(r"^\s*member:\s+(\S+)")
# Public (no leading underscore) — app/host.py also uses this to tell a
# per-guest tap apart from a real physical/uplink bridge member when
# listing network-interface candidates for a switch's "Add port".
TAP_RE = re.compile(r"^tap\d+$")
_INET_RE = re.compile(r"inet (\d+\.\d+\.\d+\.\d+) netmask (0x[0-9a-fA-F]+)")
_ARP_LINE_RE = re.compile(r"\(([\d.]+)\) at ([0-9a-fA-F:]+)")
# A sweep fires one ping per candidate host, concurrently — cap how big a
# subnet we're willing to do that to (a /22 is already 1022 addresses).
_MAX_SWEEP_ADDRESSES = 1024


class NetworkError(RuntimeError):
    pass


def _run(args: list[str]) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    except FileNotFoundError as exc:
        raise NetworkError(f"{args[0]} not found") from exc
    if result.returncode != 0:
        raise NetworkError(f"{' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def viid_group(name: str) -> str:
    """The ifconfig group tag vm-bhyve uses to identify a switch's bridge
    (or a vlan sub-interface) instead of storing the interface name
    anywhere: 'viid-<first 5 hex chars of md5(name)>@'. Shared by the
    lookup below and by switches.py, which applies this same tag when
    creating a switch's bridge."""
    return f"viid-{hashlib.md5(name.encode()).hexdigest()[:5]}@"


def switch_interface(switch_name: str) -> str:
    """Resolve a vm-bhyve switch name to its bridge interface name via its
    viid group tag — this is how `vm switch create` itself finds a switch's
    bridge too, rather than storing the interface name anywhere."""
    bridges = _run(["ifconfig", "-g", viid_group(switch_name)]).splitlines()
    if not bridges:
        raise NetworkError(
            f"no bridge found for switch {switch_name!r} "
            f"(expected one created via `vm switch create {switch_name}`)"
        )
    return bridges[0]


def create_tap(guest_name: str, index: int, switch_name: str | None) -> str:
    """Create a tap(4) device, attaching it to the named switch's bridge
    (a bare, unattached tap is created if the guest config has no switch
    for this interface, matching vm-bhyve's own behaviour)."""
    tap = _run(["ifconfig", "tap", "create"])
    _run(["ifconfig", tap, "descr", f"vmnet/{guest_name}/{index}/{switch_name or 'custom'}", "group", "vm-port"])
    if switch_name:
        bridge = switch_interface(switch_name)
        _run(["ifconfig", bridge, "addm", tap])
        _run(["ifconfig", tap, "up"])
    return tap


def destroy_tap(tap: str) -> None:
    subprocess.run(["ifconfig", tap, "destroy"], capture_output=True, timeout=10)


def create_epair(guest_name: str, index: int, switch_name: str) -> tuple[str, str]:
    """Create an epair(4) pair for a VNET jail (see jail.py's DHCP mode)
    -- same role as create_tap for a VM's virtio-net, but a jail needs
    both ends: the 'a' side stays on the host, attached to the switch's
    bridge exactly like a tap would be; the 'b' side is handed into the
    jail's own vnet (jail -c ... vnet.interface=<b_side>), where it gets
    DHCP'd from inside. Returns (a_side, b_side)."""
    a_side = _run(["ifconfig", "epair", "create"])  # e.g. "epair7a"
    b_side = a_side[:-1] + "b"  # "epair7b" -- ifconfig epair create always names the pair a/b
    _run(["ifconfig", a_side, "descr", f"vmnet/{guest_name}/{index}/{switch_name}", "group", "vm-port"])
    bridge = switch_interface(switch_name)
    _run(["ifconfig", bridge, "addm", a_side])
    _run(["ifconfig", a_side, "up"])
    return a_side, b_side


_DEVFS_RULES_PATH = Path("/etc/devfs.rules")
# A DHCP jail's dhclient needs raw bpf(4) access to negotiate a lease
# (see the "can't find free bpf" failure this fixes) -- FreeBSD hides
# bpf* from jails by default (it's raw packet capture, a real privilege
# to grant), and confirmed against /etc/defaults/devfs.rules that no
# *built-in* ruleset unhides it even for vnet jails (devfsrules_jail_vnet
# doesn't either) -- this has to be a custom one bhyad provisions itself.
_BPF_RULESET_NAME = "bhyad_jail_vnet_dhcp"
_BPF_RULESET_MIN_NUMBER = 100
_RULESET_HEADER_RE = re.compile(r"^\[(\w+)=(\d+)\]")


def ensure_bpf_devfs_ruleset() -> int:
    """Idempotently ensures a devfs ruleset unhiding bpf* exists in
    /etc/devfs.rules, appending one (never touching anything else
    already in the file) if it's missing -- reusing its existing
    number if bhyad's own named ruleset is already there, otherwise
    picking the next number free starting at 100 (well above the
    handful of low, system-reserved ruleset numbers FreeBSD's own
    defaults file uses). Returns the ruleset number to pass as
    jail(8)'s own devfs_ruleset=<N> parameter. Only ever called for a
    DHCP-mode jail (see jail.py's start_jail) -- a static jail has no
    interface of its own and never needs this."""
    text = _DEVFS_RULES_PATH.read_text() if _DEVFS_RULES_PATH.is_file() else ""
    existing_numbers: set[int] = set()
    for line in text.splitlines():
        m = _RULESET_HEADER_RE.match(line.strip())
        if m is None:
            continue
        existing_numbers.add(int(m.group(2)))
        if m.group(1) == _BPF_RULESET_NAME:
            return int(m.group(2))

    number = _BPF_RULESET_MIN_NUMBER
    while number in existing_numbers:
        number += 1

    block = f"\n[{_BPF_RULESET_NAME}={number}]\nadd include $devfsrules_jail_vnet\nadd path 'bpf*' unhide\n"
    with _DEVFS_RULES_PATH.open("a") as f:
        f.write(block)
    # Reprocesses /etc/devfs.rules into the kernel's ruleset table --
    # additive and safe to rerun; doesn't touch any devfs mount already
    # in use by an existing jail, only makes the new ruleset number
    # available for the next one this start_jail call is about to create.
    subprocess.run(["service", "devfs", "restart"], capture_output=True, timeout=10)
    return number


def destroy_epair(a_side: str) -> None:
    """Destroying either half destroys the whole pair -- including the
    b_side even if it's currently inside a jail's vnet (FreeBSD reclaims
    a jail's vnet interfaces back to the host's default vnet once the
    jail itself is removed via `jail -r`, so by the time this runs --
    always after that -- a_side is back in the host's own vnet too)."""
    subprocess.run(["ifconfig", a_side, "destroy"], capture_output=True, timeout=10)


def add_bridge_alias(switch_name: str, ip4_cidr: str) -> None:
    """Gives a (non-VNET) jail network access by adding its static IP as
    an alias directly on the switch's own bridge interface, rather than
    creating a dedicated device per jail the way create_tap does for a
    VM -- a classic jail shares the host's network stack outright, so it
    doesn't need one. ip4_cidr is "address/prefix", e.g.
    "192.168.10.50/24" (ifconfig alias needs the prefix to compute the
    broadcast address correctly)."""
    bridge = switch_interface(switch_name)
    _run(["ifconfig", bridge, "alias", ip4_cidr])


def remove_bridge_alias(switch_name: str, ip4_cidr: str) -> None:
    bridge = switch_interface(switch_name)
    subprocess.run(["ifconfig", bridge, "-alias", ip4_cidr.split("/")[0]], capture_output=True, timeout=10)


def bridge_members(bridge: str) -> list[str]:
    output = subprocess.run(
        ["ifconfig", bridge], capture_output=True, text=True, timeout=10
    ).stdout
    return [m.group(1) for line in output.splitlines() if (m := _MEMBER_RE.match(line))]


def _uplink_interface(bridge: str) -> str | None:
    """The bridge member that isn't one of bhyad's own guest taps — i.e.
    whatever actually connects this switch to the real LAN (a physical
    NIC, a lagg, a vlan interface, ...). None for a switch with no such
    member (a purely internal/isolated switch, or one that just has no
    guests on it yet) — there's nothing to derive a subnet from."""
    for member in bridge_members(bridge):
        if not TAP_RE.match(member):
            return member
    return None


def _interface_ipv4_network(iface: str) -> ipaddress.IPv4Network | None:
    output = subprocess.run(["ifconfig", iface], capture_output=True, text=True, timeout=10).stdout
    m = _INET_RE.search(output)
    if not m:
        return None
    addr, netmask_hex = m.groups()
    netmask = str(ipaddress.IPv4Address(int(netmask_hex, 16)))
    return ipaddress.ip_network(f"{addr}/{netmask}", strict=False)


def _ping_sweep(subnet: ipaddress.IPv4Network, timeout_s: int = 1) -> None:
    """Fires one ping per candidate host, all concurrently (not awaited
    one at a time) — total wall time is ~timeout_s, not
    num_addresses * timeout_s. The replies themselves are discarded; the
    only thing this is actually for is the side effect of populating the
    kernel's own ARP cache, which _read_arp_table() then reads."""
    procs = [
        subprocess.Popen(
            ["ping", "-c", "1", "-t", str(timeout_s), str(host)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for host in subnet.hosts()
    ]
    for proc in procs:
        proc.wait()


def _read_arp_table() -> dict[str, str]:
    output = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=10).stdout
    table: dict[str, str] = {}
    for line in output.splitlines():
        m = _ARP_LINE_RE.search(line)
        if m:
            table[m.group(2).lower()] = m.group(1)
    return table


def locate_ip_by_mac(switch_name: str, mac: str) -> str | None:
    """Best-effort MAC->IP lookup for a guest's network interface. Checks
    the host's *existing* ARP table first — cheap, instant, no traffic —
    since the entry is often already there (the host already talked to
    this guest recently, or another ARP-populating lookup already ran);
    only falls back to the ping-sweep-then-recheck (see _ping_sweep) if
    that first check misses. This is the only MAC->IP lookup bhyad can
    do without knowing anything about whatever's actually handing out
    DHCP leases on the LAN (a separate router in the common case,
    invisible to this host).

    Returns None if the MAC isn't already in the ARP table AND the
    switch has no physical uplink (an isolated switch — nothing to
    sweep), the uplink's subnet is too large to safely sweep, or the MAC
    just doesn't turn up after sweeping (guest not up, firewalled
    against ping, IPv6-only, ...)."""
    mac = mac.lower()
    existing = _read_arp_table().get(mac)
    if existing is not None:
        return existing

    bridge = switch_interface(switch_name)
    uplink = _uplink_interface(bridge)
    if uplink is None:
        return None
    subnet = _interface_ipv4_network(uplink)
    if subnet is None or subnet.num_addresses > _MAX_SWEEP_ADDRESSES:
        return None
    _ping_sweep(subnet)
    return _read_arp_table().get(mac)
