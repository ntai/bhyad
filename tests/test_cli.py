from __future__ import annotations

import pytest

from app import cli
from app.config import get_settings
from app.db import get_session_factory
from app.storage import guests as storage_guests
from app.vmbhyve import actions, switches
from tests.conftest import insert_guest


def test_ensure_switches_delegates_to_vmbhyve_switches(monkeypatch):
    calls = []
    monkeypatch.setattr(switches, "ensure_switches", lambda paths: calls.append(paths))

    cli.ensure_switches()

    assert calls == [get_settings().datastore_paths]


@pytest.fixture
def datastore(tmp_path, db_session):
    for n in ("web1", "web2"):
        guest_dir = tmp_path / n
        guest_dir.mkdir()
        insert_guest(db_session, n, datastore_path=tmp_path)
    return tmp_path


def test_autostart_starts_configured_guests_not_already_running(datastore, db_session, monkeypatch):
    storage_guests.set_autostart(db_session, "web1", True)

    started = []
    monkeypatch.setattr(actions, "start_guest", lambda session, name: started.append(name))

    cli.autostart()

    assert started == ["web1"]


def test_autostart_skips_already_running(datastore, db_session, monkeypatch, capsys):
    # start_guest (not a cheaper guest.status pre-check) is the source of
    # truth here — a guest.status check alone would be fooled by a stale
    # /dev/vmm device lingering right after a stop (see cli.py's
    # docstring), so this simulates start_guest itself detecting it.
    storage_guests.set_autostart(db_session, "web1", True)

    def fake_start(session, name):
        raise actions.VmActionError("start", name, "already running")

    monkeypatch.setattr(actions, "start_guest", fake_start)

    cli.autostart()

    assert capsys.readouterr().err == ""


def test_autostart_continues_after_one_failure(datastore, db_session, monkeypatch):
    storage_guests.set_autostart(db_session, "web1", True)
    storage_guests.set_autostart(db_session, "web2", True)

    def fake_start(session, name):
        if name == "web1":
            raise actions.VmActionError("start", name, "boom")

    started = []
    monkeypatch.setattr(
        actions, "start_guest", lambda session, name: (fake_start(session, name), started.append(name))[1]
    )

    cli.autostart()

    assert started == ["web2"]


def test_stopall_stops_running_guests_only(datastore, monkeypatch):
    from app.vmbhyve import guest as guest_module

    monkeypatch.setattr(guest_module, "_is_running", lambda name: name == "web1")

    stopped = []
    monkeypatch.setattr(actions, "stop_guest", lambda session, name: stopped.append(name))

    cli.stopall()

    assert stopped == ["web1"]
