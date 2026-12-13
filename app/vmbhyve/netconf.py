from __future__ import annotations

import hashlib
import subprocess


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


def switch_interface(switch_name: str) -> str:
    """Resolve a vm-bhyve switch name to its bridge interface name.

    vm-bhyve tags each switch's bridge with an ifconfig group
    'viid-<first 5 hex chars of md5(switch name)>@' instead of storing the
    bridge name anywhere; this looks it up the same way so we find bridges
    `vm switch create` already made (we don't create switches ourselves).
    """
    viid = f"viid-{hashlib.md5(switch_name.encode()).hexdigest()[:5]}@"
    bridges = _run(["ifconfig", "-g", viid]).splitlines()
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
