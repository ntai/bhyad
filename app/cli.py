"""Daemon-level housekeeping invoked by the /usr/local/etc/rc.d/bhyad
rc script — not part of the HTTP API. Runs with the same root trust as
the rc.d script itself, so it talks to actions.py directly rather than
going over HTTP (which would need a service-account bearer token for an
otherwise-unattended boot/shutdown step)."""

from __future__ import annotations

import sys

from .config import get_settings
from .db import get_session_factory
from .storage import settings as settings_storage
from .vmbhyve import actions
from .vmbhyve.guest import GuestStatus, find_guest_datastore, list_guests


def autostart() -> None:
    """Starts every guest named in the vm_list setting that isn't already
    running — the same job vm-bhyve's own `vm startall` does for
    rc.conf:$vm_list, just reading the list from the database instead.

    Doesn't pre-check guest.status itself: right after a stop, a guest's
    /dev/vmm device can linger (cleanup is lazy, see actions.stop_guest)
    and make a guest *look* running when it isn't, which would make a
    naive status check skip restarting it here. start_guest()'s own
    _ensure_stopped already does the real pid+vmm check correctly, so we
    just let it decide and treat its "already running" error as a no-op."""
    settings = get_settings()
    session = get_session_factory()()
    try:
        names = settings_storage.get_autostart_names(session)
    finally:
        session.close()

    for name in names:
        datastore_path = find_guest_datastore(settings.datastore_paths, name)
        if datastore_path is None:
            print(f"bhyad: autostart: {name!r} not found, skipping", file=sys.stderr)
            continue
        try:
            actions.start_guest(datastore_path, name)
            print(f"bhyad: autostart: started {name}")
        except actions.VmActionError as exc:
            if exc.detail == "already running":
                continue
            print(f"bhyad: autostart: failed to start {name}: {exc}", file=sys.stderr)


def stopall() -> None:
    """Gracefully powers off every currently-running guest — the
    bhyad equivalent of `vm stopall`, run at shutdown."""
    settings = get_settings()
    for guest in list_guests(settings.datastore_paths):
        if guest.status != GuestStatus.RUNNING:
            continue
        try:
            actions.stop_guest(guest.path.parent, guest.name)
            print(f"bhyad: stopall: stopping {guest.name}")
        except actions.VmActionError as exc:
            print(f"bhyad: stopall: failed to stop {guest.name}: {exc}", file=sys.stderr)


def main() -> None:
    commands = {"autostart": autostart, "stopall": stopall}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print(f"usage: python -m app.cli {{{'|'.join(commands)}}}", file=sys.stderr)
        raise SystemExit(2)
    commands[sys.argv[1]]()


if __name__ == "__main__":
    main()
