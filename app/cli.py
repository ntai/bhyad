"""Daemon-level housekeeping invoked by the /usr/local/etc/rc.d/bhyad
rc script — not part of the HTTP API. Runs with the same root trust as
the rc.d script itself, so it talks to actions.py directly rather than
going over HTTP (which would need a service-account bearer token for an
otherwise-unattended boot/shutdown step)."""

from __future__ import annotations

import sys

from .config import get_settings
from .db import get_session_factory
from .storage import guests as storage_guests
from .vmbhyve import actions, switches
from .vmbhyve.guest import GuestStatus, list_guests


def ensure_switches() -> None:
    """Recreates any configured switch's bridge that doesn't currently
    exist — run before autostart below, since an autostart (or later,
    manually-started) guest needs its switch's bridge to already be
    there. Bridges are in-memory kernel state that doesn't survive a
    reboot; nothing else recreates them. See
    vmbhyve.switches.ensure_switches's own docstring — confirmed the
    hard way when a host reboot left every switch bridge-less and a
    manual VM start failed with "no bridge found"."""
    switches.ensure_switches(get_settings().datastore_paths)


def autostart() -> None:
    """Starts every guest flagged autostart that isn't already running —
    the same job vm-bhyve's own `vm startall` does for rc.conf:$vm_list,
    just reading the flag from each guest's own database row (guests.
    autostart) instead of one shared space-separated setting string.

    Doesn't pre-check guest.status itself: right after a stop, a guest's
    /dev/vmm device can linger (cleanup is lazy, see actions.stop_guest)
    and make a guest *look* running when it isn't, which would make a
    naive status check skip restarting it here. start_guest()'s own
    _ensure_stopped already does the real pid+vmm check correctly, so we
    just let it decide and treat its "already running" error as a no-op."""
    session = get_session_factory()()
    try:
        for name in storage_guests.list_autostart_names(session):
            try:
                actions.start_guest(session, name)
                print(f"bhyad: autostart: started {name}")
            except actions.VmActionError as exc:
                if exc.detail == "already running":
                    continue
                print(f"bhyad: autostart: failed to start {name}: {exc}", file=sys.stderr)
    finally:
        session.close()


def stopall() -> None:
    """Gracefully powers off every currently-running guest — the
    bhyad equivalent of `vm stopall`, run at shutdown."""
    session = get_session_factory()()
    try:
        for guest in list_guests(session):
            if guest.status != GuestStatus.RUNNING:
                continue
            try:
                actions.stop_guest(session, guest.name)
                print(f"bhyad: stopall: stopping {guest.name}")
            except actions.VmActionError as exc:
                print(f"bhyad: stopall: failed to stop {guest.name}: {exc}", file=sys.stderr)
    finally:
        session.close()


def main() -> None:
    commands = {"ensure-switches": ensure_switches, "autostart": autostart, "stopall": stopall}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print(f"usage: python -m app.cli {{{'|'.join(commands)}}}", file=sys.stderr)
        raise SystemExit(2)
    commands[sys.argv[1]]()


if __name__ == "__main__":
    main()
