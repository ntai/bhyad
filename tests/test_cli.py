from __future__ import annotations

import dataclasses

import pytest

from app import cli, config
from app.db import get_session_factory
from app.storage import settings as settings_storage
from app.vmbhyve import actions


@pytest.fixture
def datastore(tmp_path, monkeypatch):
    for n in ("web1", "web2"):
        guest_dir = tmp_path / n
        guest_dir.mkdir()
        (guest_dir / f"{n}.conf").write_text('cpu="2"\nmemory="1G"\nloader="uefi"\n')
    fake_settings = dataclasses.replace(config.get_settings(), datastore_paths=[tmp_path])
    monkeypatch.setattr(cli, "get_settings", lambda: fake_settings)
    return tmp_path


def test_autostart_starts_configured_guests_not_already_running(datastore, monkeypatch):
    session = get_session_factory()()
    try:
        settings_storage.set_autostart(session, "web1", True)
    finally:
        session.close()

    started = []
    monkeypatch.setattr(actions, "start_guest", lambda path, name: started.append(name))

    cli.autostart()

    assert started == ["web1"]


def test_autostart_skips_already_running(datastore, monkeypatch, capsys):
    # start_guest (not a cheaper guest.status pre-check) is the source of
    # truth here — a guest.status check alone would be fooled by a stale
    # /dev/vmm device lingering right after a stop (see cli.py's
    # docstring), so this simulates start_guest itself detecting it.
    session = get_session_factory()()
    try:
        settings_storage.set_autostart(session, "web1", True)
    finally:
        session.close()

    def fake_start(path, name):
        raise actions.VmActionError("start", name, "already running")

    monkeypatch.setattr(actions, "start_guest", fake_start)

    cli.autostart()

    assert capsys.readouterr().err == ""


def test_autostart_skips_missing_guest(datastore, monkeypatch, capsys):
    session = get_session_factory()()
    try:
        settings_storage.set_autostart(session, "ghost", True)
    finally:
        session.close()

    started = []
    monkeypatch.setattr(actions, "start_guest", lambda path, name: started.append(name))

    cli.autostart()

    assert started == []
    assert "ghost" in capsys.readouterr().err


def test_autostart_continues_after_one_failure(datastore, monkeypatch):
    session = get_session_factory()()
    try:
        settings_storage.set_autostart(session, "web1", True)
        settings_storage.set_autostart(session, "web2", True)
    finally:
        session.close()

    def fake_start(path, name):
        if name == "web1":
            raise actions.VmActionError("start", name, "boom")

    started = []
    monkeypatch.setattr(
        actions, "start_guest", lambda path, name: (fake_start(path, name), started.append(name))[1]
    )

    cli.autostart()

    assert started == ["web2"]


def test_stopall_stops_running_guests_only(datastore, monkeypatch):
    from app.vmbhyve import guest as guest_module

    monkeypatch.setattr(guest_module, "_is_running", lambda name: name == "web1")

    stopped = []
    monkeypatch.setattr(actions, "stop_guest", lambda path, name: stopped.append(name))

    cli.stopall()

    assert stopped == ["web1"]
