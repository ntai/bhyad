from __future__ import annotations

import pytest

from app.vmbhyve import actions, bhyve, netconf


class FakeLaunch:
    calls: list[list[str]] = []

    def __call__(self, argv, log_path):
        self.calls.append(argv)
        return 4242


@pytest.fixture(autouse=True)
def firmware_dir(tmp_path_factory, monkeypatch):
    fw = tmp_path_factory.mktemp("firmware")
    (fw / "BHYVE_UEFI.fd").write_bytes(b"code")
    monkeypatch.setattr(bhyve, "_UEFI_FIRMWARE_DIR", fw)


@pytest.fixture
def guest(tmp_path):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    (guest_dir / "web1.conf").write_text(
        'loader="uefi"\ncpu="2"\nmemory="1G"\n'
        'network0_type="virtio-net"\nnetwork0_switch="public"\nnetwork0_mac="58:9c:fc:00:00:01"\n'
    )
    return tmp_path, guest_dir


def test_start_guest_launches_bhyve_and_writes_state(guest, monkeypatch):
    datastore_path, guest_dir = guest
    launch = FakeLaunch()
    monkeypatch.setattr(actions, "_launch_bhyve", launch)
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")

    actions.start_guest(datastore_path, "web1")

    assert len(launch.calls) == 1
    argv = launch.calls[0]
    assert argv[0] == "bhyve"
    assert argv[-1] == "web1"
    assert any("tap7" in part for part in argv)

    assert (guest_dir / "freedash.pid").read_text() == "4242"
    assert (guest_dir / "freedash.taps").read_text().strip() == "tap7"
    assert (guest_dir / "run.lock").exists()


def test_start_guest_rejects_already_running(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "freedash.pid").write_text("123")
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_process_matches", lambda pid, name: True)

    with pytest.raises(actions.VmActionError, match="already running"):
        actions.start_guest(datastore_path, "web1")


def test_start_guest_cleans_up_stale_state_first(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "freedash.pid").write_text("123")
    (guest_dir / "freedash.taps").write_text("tap9\n")
    (guest_dir / "run.lock").write_text("oldhost")
    (guest_dir / "console").write_text("vnc=0.0.0.0:5900\n")

    destroyed = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(actions, "_process_matches", lambda pid, name: False)
    monkeypatch.setattr(netconf, "destroy_tap", lambda tap: destroyed.append(tap))
    monkeypatch.setattr(actions, "_launch_bhyve", FakeLaunch())
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap10")

    actions.start_guest(datastore_path, "web1")

    assert destroyed == ["tap9"]
    assert (guest_dir / "run.lock").read_text() != "oldhost"
    assert (guest_dir / "freedash.taps").read_text().strip() == "tap10"


def test_stop_guest_sends_sigterm_twice(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "freedash.pid").write_text("555")

    signals = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_process_matches", lambda pid, name: True)
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)

    actions.stop_guest(datastore_path, "web1")

    assert signals == [(555, actions.signal.SIGTERM), (555, actions.signal.SIGTERM)]


def test_stop_guest_not_running_raises(guest, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    with pytest.raises(actions.VmActionError, match="not running"):
        actions.stop_guest(datastore_path, "web1")


def test_stop_guest_falls_back_to_pgrep_when_pidfile_stale(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "freedash.pid").write_text("999")

    signals = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_process_matches", lambda pid, name: False)
    monkeypatch.setattr(
        actions.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"stdout": "777\n"})(),
    )
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)

    actions.stop_guest(datastore_path, "web1")

    assert signals == [(777, actions.signal.SIGTERM), (777, actions.signal.SIGTERM)]
