from __future__ import annotations

import pytest

from app.vmbhyve import actions, bhyve, netconf


class FakeProcess:
    def __init__(self, pid: int, exited: bool = False):
        self.pid = pid
        self._exited = exited

    def poll(self):
        return 1 if self._exited else None


class FakeLaunch:
    def __init__(self, pid: int = 4242, exited: bool = False):
        self.calls: list[list[str]] = []
        self.pid = pid
        self.exited = exited

    def __call__(self, argv, log_path):
        self.calls.append(argv)
        return FakeProcess(self.pid, self.exited)


@pytest.fixture(autouse=True)
def firmware_dir(tmp_path_factory, monkeypatch):
    fw = tmp_path_factory.mktemp("firmware")
    (fw / "BHYVE_UEFI.fd").write_bytes(b"code")
    monkeypatch.setattr(bhyve, "_UEFI_FIRMWARE_DIR", fw)
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)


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

    assert (guest_dir / "bhyad.pid").read_text() == "4242"
    assert (guest_dir / "bhyad.taps").read_text().strip() == "tap7"
    assert (guest_dir / "run.lock").exists()


def test_start_guest_wait_for_vnc_appends_wait_to_fbuf(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'graphics="yes"\ngraphics_port="5900"\n'
    )
    launch = FakeLaunch()
    monkeypatch.setattr(actions, "_launch_bhyve", launch)
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")

    actions.start_guest(datastore_path, "web1", wait_for_vnc=True)

    argv = launch.calls[0]
    fbuf_arg = next(part for part in argv if ",fbuf," in part)
    assert fbuf_arg.endswith(",wait")


def test_start_guest_rejects_already_running(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("123")
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")

    with pytest.raises(actions.VmActionError, match="already running"):
        actions.start_guest(datastore_path, "web1")


def test_start_guest_cleans_up_stale_state_first(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("123")
    (guest_dir / "bhyad.taps").write_text("tap9\n")
    (guest_dir / "run.lock").write_text("oldhost")
    (guest_dir / "console").write_text("vnc=0.0.0.0:5900\n")

    destroyed = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "gone")
    monkeypatch.setattr(netconf, "destroy_tap", lambda tap: destroyed.append(tap))
    monkeypatch.setattr(actions, "_launch_bhyve", FakeLaunch())
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap10")

    actions.start_guest(datastore_path, "web1")

    assert destroyed == ["tap9"]
    assert (guest_dir / "run.lock").read_text() != "oldhost"
    assert (guest_dir / "bhyad.taps").read_text().strip() == "tap10"


def test_start_guest_reclaims_process_stuck_waiting_for_vnc(guest, monkeypatch):
    # Reproduces the real bug: a guest started with wait_for_vnc that no
    # client ever connected to sits forever still showing its original
    # launch argv (not yet renamed to "bhyve: <name>"), still holding its
    # tap device's fd open. Starting it again used to go straight to
    # destroy_tap while that fd was still open, hanging the whole request
    # inside the kernel's tun_destroy() (confirmed empirically). It should
    # instead recognize this as safe-to-reclaim (no guest OS has run a
    # single instruction yet) and kill it first.
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("123")
    (guest_dir / "bhyad.taps").write_text("tap9\n")

    killed = []
    process_killed = False

    def fake_state(pid, name):
        return "gone" if process_killed else "stuck"

    def fake_kill(pid, sig):
        nonlocal process_killed
        killed.append((pid, sig))
        process_killed = True

    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", fake_state)
    monkeypatch.setattr(actions.os, "kill", fake_kill)
    monkeypatch.setattr(netconf, "destroy_tap", lambda tap: None)
    monkeypatch.setattr(actions, "_launch_bhyve", FakeLaunch())
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap10")

    actions.start_guest(datastore_path, "web1")

    assert killed == [(123, actions.signal.SIGKILL)]


def test_start_guest_raises_if_stuck_process_wont_die(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("123")

    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "stuck")
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        actions, "_STUCK_KILL_TIMEOUT_SECONDS", -1
    )  # already past deadline on first check

    with pytest.raises(actions.VmActionError, match="did not terminate"):
        actions.start_guest(datastore_path, "web1")


def test_start_guest_retries_on_port_race(guest, monkeypatch, tmp_path):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")
    destroyed = []
    monkeypatch.setattr(netconf, "destroy_tap", lambda tap: destroyed.append(tap))
    bhyvectl_calls = []
    monkeypatch.setattr(
        actions.subprocess, "run", lambda argv, **kwargs: bhyvectl_calls.append(argv)
    )

    attempts = iter([FakeProcess(1111, exited=True), FakeProcess(2222, exited=False)])

    def launch(argv, log_path):
        log_path.write_bytes(b"fbuf: bind: Address already in use\n")
        return next(attempts)

    monkeypatch.setattr(actions, "_launch_bhyve", launch)

    actions.start_guest(datastore_path, "web1")

    assert (guest_dir / "bhyad.pid").read_text() == "2222"
    assert destroyed == ["tap7"]  # the failed attempt's tap was torn down
    assert any(argv[0] == "bhyvectl" for argv in bhyvectl_calls)


def test_start_guest_gives_up_after_max_attempts(guest, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")
    monkeypatch.setattr(netconf, "destroy_tap", lambda tap: None)
    monkeypatch.setattr(actions.subprocess, "run", lambda argv, **kwargs: None)

    def launch(argv, log_path):
        log_path.write_bytes(b"Address already in use\n")
        return FakeProcess(9999, exited=True)

    monkeypatch.setattr(actions, "_launch_bhyve", launch)

    with pytest.raises(actions.VmActionError, match="bhyve exited immediately"):
        actions.start_guest(datastore_path, "web1")


def test_start_guest_does_not_retry_unrelated_crash(guest, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")
    monkeypatch.setattr(netconf, "destroy_tap", lambda tap: None)
    monkeypatch.setattr(actions.subprocess, "run", lambda argv, **kwargs: None)

    calls = []

    def launch(argv, log_path):
        calls.append(argv)
        log_path.write_bytes(b"some unrelated fatal bhyve error\n")
        return FakeProcess(9999, exited=True)

    monkeypatch.setattr(actions, "_launch_bhyve", launch)

    with pytest.raises(actions.VmActionError, match="unrelated fatal bhyve error"):
        actions.start_guest(datastore_path, "web1")

    assert len(calls) == 1  # no retry for a non-port-race failure


def test_stop_guest_sends_sigterm_twice(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")

    signals = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)

    actions.stop_guest(datastore_path, "web1")

    assert signals == [(555, actions.signal.SIGTERM), (555, actions.signal.SIGTERM)]


def test_stop_guest_kills_directly_when_stuck_waiting_for_vnc(guest, monkeypatch):
    # No guest OS is running to ask nicely via ACPI in this case — SIGTERM
    # wouldn't accomplish anything useful, so stop_guest should just end
    # it directly instead, and clean up its vmm device right away.
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")

    signals = []
    destroyed = []
    # "stuck" everywhere a state check happens before the kill actually
    # lands (pidfile matching, deciding how to reclaim it), then "gone"
    # once _reclaim_stuck_process polls to confirm the kill worked.
    killed = False

    def fake_state(pid, name):
        return "gone" if killed else "stuck"

    def fake_kill(pid, sig):
        nonlocal killed
        signals.append((pid, sig))
        killed = True

    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", fake_state)
    monkeypatch.setattr(actions.os, "kill", fake_kill)

    def fake_run(argv, **kwargs):
        destroyed.append(argv)
        return actions.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(actions.subprocess, "run", fake_run)

    actions.stop_guest(datastore_path, "web1")

    assert signals == [(555, actions.signal.SIGKILL)]
    assert destroyed == [["bhyvectl", "--vm=web1", "--destroy"]]


def test_stop_guest_not_running_raises(guest, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    with pytest.raises(actions.VmActionError, match="not running"):
        actions.stop_guest(datastore_path, "web1")


def test_destroy_guest_removes_directory(guest, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    actions.destroy_guest(datastore_path, "web1")

    assert not guest_dir.exists()


def test_destroy_guest_rejects_running_guest(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")

    with pytest.raises(actions.VmActionError, match="stop it first"):
        actions.destroy_guest(datastore_path, "web1")

    assert guest_dir.exists()


def test_destroy_guest_leaves_external_passthrough_disk_alone(guest, monkeypatch, tmp_path_factory):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    external_dir = tmp_path_factory.mktemp("external")
    external_disk = external_dir / "DISK-REAL"
    external_disk.write_text("not actually a block device, just proving it's untouched")
    conf_file = guest_dir / "web1.conf"
    actions.write_conf_value(conf_file, "disk0_type", "virtio-blk")
    actions.write_conf_value(conf_file, "disk0_dev", "custom")
    actions.write_conf_value(conf_file, "disk0_name", str(external_disk))

    actions.destroy_guest(datastore_path, "web1")

    assert not guest_dir.exists()
    assert external_disk.exists()


def test_destroy_guest_preserves_unrequested_disk_by_moving_it_out(guest, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    (guest_dir / "disk0.img").write_bytes(b"x" * 10)
    conf_file = guest_dir / "web1.conf"
    actions.write_conf_value(conf_file, "disk0_type", "virtio-blk")
    actions.write_conf_value(conf_file, "disk0_name", "disk0.img")

    actions.destroy_guest(datastore_path, "web1")

    assert not guest_dir.exists()
    preserved = datastore_path / "web1-disk0.img"
    assert preserved.is_file()
    assert preserved.read_bytes() == b"x" * 10


def test_destroy_guest_deletes_only_requested_disk(guest, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    (guest_dir / "disk0.img").write_bytes(b"x")
    (guest_dir / "disk1.img").write_bytes(b"x")
    conf_file = guest_dir / "web1.conf"
    actions.write_conf_value(conf_file, "disk0_type", "virtio-blk")
    actions.write_conf_value(conf_file, "disk0_name", "disk0.img")
    actions.write_conf_value(conf_file, "disk1_type", "virtio-blk")
    actions.write_conf_value(conf_file, "disk1_name", "disk1.img")

    actions.destroy_guest(datastore_path, "web1", delete_disk_indexes=frozenset({1}))

    assert not guest_dir.exists()
    assert (datastore_path / "web1-disk0.img").is_file()  # preserved, not requested
    assert not (datastore_path / "web1-disk1.img").exists()  # requested — deleted, not moved


def test_destroy_guest_deletes_external_disk_when_requested(guest, monkeypatch, tmp_path_factory):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    external_dir = tmp_path_factory.mktemp("external")
    external_disk = external_dir / "reused.img"
    external_disk.write_bytes(b"x")
    conf_file = guest_dir / "web1.conf"
    actions.write_conf_value(conf_file, "disk0_type", "virtio-blk")
    actions.write_conf_value(conf_file, "disk0_dev", "custom")
    actions.write_conf_value(conf_file, "disk0_name", str(external_disk))

    actions.destroy_guest(datastore_path, "web1", delete_disk_indexes=frozenset({0}))

    assert not guest_dir.exists()
    assert not external_disk.exists()


def test_destroy_guest_never_deletes_attached_iso_even_if_requested(guest, monkeypatch, tmp_path):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    conf_file = guest_dir / "web1.conf"
    actions.write_conf_value(conf_file, "disk0_type", "ahci-cd")
    actions.write_conf_value(conf_file, "disk0_dev", "custom")
    actions.write_conf_value(conf_file, "disk0_name", str(iso))

    actions.destroy_guest(datastore_path, "web1", delete_disk_indexes=frozenset({0}))

    assert not guest_dir.exists()
    assert iso.exists()


def test_force_poweroff_runs_bhyvectl(guest, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_find_live_pid", lambda guest_dir, name: 4242)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return actions.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(actions.subprocess, "run", fake_run)

    actions.force_poweroff(datastore_path, "web1")

    assert calls == [["bhyvectl", "--vm=web1", "--force-poweroff"]]


def test_force_poweroff_not_running_raises(guest, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    with pytest.raises(actions.VmActionError, match="not running"):
        actions.force_poweroff(datastore_path, "web1")


def test_force_poweroff_raises_on_bhyvectl_failure(guest, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_find_live_pid", lambda guest_dir, name: 4242)
    monkeypatch.setattr(
        actions.subprocess,
        "run",
        lambda argv, **kwargs: actions.subprocess.CompletedProcess(argv, 1, stdout="", stderr="nope"),
    )

    with pytest.raises(actions.VmActionError, match="nope"):
        actions.force_poweroff(datastore_path, "web1")


def test_force_poweroff_destroys_stale_device_when_no_process(guest, monkeypatch):
    # The exact bug this reproduces: a vmm device left over with no real
    # bhyve process behind it (e.g. it crashed or exited mid-transition —
    # see testvm's recurring installer-environment flakiness). Real
    # bhyvectl --force-poweroff against a device in that state fails with
    # errno 37/EALREADY, since it's built to power off a *running* VM.
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_find_live_pid", lambda guest_dir, name: None)
    calls = []
    monkeypatch.setattr(
        actions.subprocess,
        "run",
        lambda argv, **kwargs: calls.append(argv)
        or actions.subprocess.CompletedProcess(argv, 0, stdout="", stderr=""),
    )

    actions.force_poweroff(datastore_path, "web1")  # must not raise

    assert calls == [["bhyvectl", "--vm=web1", "--destroy"]]


def test_force_poweroff_kills_directly_when_stuck_waiting_for_vnc(guest, monkeypatch):
    # --force-poweroff works through the vmm device's vcpu-run loop, which
    # a guest stuck waiting for a VNC client has never even reached yet —
    # it wouldn't do anything. Should kill it directly instead, same as
    # stop_guest does for this case.
    datastore_path, _ = guest
    killed = []
    process_killed = False

    def fake_state(pid, name):
        return "gone" if process_killed else "stuck"

    def fake_kill(pid, sig):
        nonlocal process_killed
        killed.append((pid, sig))
        process_killed = True

    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return actions.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_find_live_pid", lambda guest_dir, name: 4242)
    monkeypatch.setattr(actions, "guest_process_state", fake_state)
    monkeypatch.setattr(actions.os, "kill", fake_kill)
    monkeypatch.setattr(actions.subprocess, "run", fake_run)

    actions.force_poweroff(datastore_path, "web1")

    assert killed == [(4242, actions.signal.SIGKILL)]
    assert calls == [["bhyvectl", "--vm=web1", "--destroy"]]


def test_restart_guest_waits_then_starts(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")

    vmm_calls = {"n": 0}

    def fake_vmm_exists(name):
        vmm_calls["n"] += 1
        # "running" for the stop_guest pre-check and the first poll, then
        # "gone" — simulating the guest actually finishing its shutdown.
        return vmm_calls["n"] <= 2

    monkeypatch.setattr(actions, "_vmm_exists", fake_vmm_exists)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(actions, "_launch_bhyve", FakeLaunch(pid=4242))
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")

    actions.restart_guest(datastore_path, "web1")

    assert (guest_dir / "bhyad.pid").read_text() == "4242"


def test_restart_guest_raises_if_guest_never_powers_off(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")

    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)  # never actually stops
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(actions, "_RESTART_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(actions, "_RESTART_POLL_SECONDS", 0.01)

    with pytest.raises(actions.VmActionError, match="didn't power off"):
        actions.restart_guest(datastore_path, "web1")


def test_create_guest_writes_conf_and_allocates_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    actions.create_guest(
        tmp_path,
        "newvm",
        cpu="4",
        memory="2G",
        disks=[{"size": "10G", "directory": None}],
        switch="public",
        graphics=True,
    )

    guest_dir = tmp_path / "newvm"
    conf = (guest_dir / "newvm.conf").read_text()
    assert 'cpu="4"' in conf
    assert 'memory="2G"' in conf
    assert 'network0_switch="public"' in conf
    assert 'graphics="yes"' in conf
    assert (guest_dir / "disk0.img").exists()


def test_create_guest_multiple_disks_and_custom_directory(tmp_path, monkeypatch, tmp_path_factory):
    other_dir = tmp_path_factory.mktemp("otherpool")

    actions.create_guest(
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"size": "10G", "directory": None}, {"size": "20G", "directory": str(other_dir)}],
        switch=None,
        graphics=False,
    )

    guest_dir = tmp_path / "newvm"
    conf = (guest_dir / "newvm.conf").read_text()
    assert 'disk0_type="virtio-blk"' in conf
    assert 'disk0_name="disk0.img"' in conf
    assert "disk0_dev" not in conf
    assert 'disk1_dev="custom"' in conf
    assert f'disk1_name="{other_dir}/newvm-disk1.img"' in conf
    assert (guest_dir / "disk0.img").exists()
    assert (other_dir / "newvm-disk1.img").exists()


def test_create_guest_uses_custom_disk_filename(tmp_path):
    actions.create_guest(
        tmp_path, "newvm", cpu="2", memory="1G",
        disks=[{"size": "10G", "directory": None, "filename": "root.img"}],
        switch=None, graphics=False,
    )

    guest_dir = tmp_path / "newvm"
    conf = (guest_dir / "newvm.conf").read_text()
    assert 'disk0_name="root.img"' in conf
    assert (guest_dir / "root.img").exists()
    assert not (guest_dir / "disk0.img").exists()


def test_create_guest_rejects_disk_filename_with_path_separator(tmp_path):
    with pytest.raises(actions.VmActionError, match="not a valid disk filename"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G",
            disks=[{"size": "10G", "directory": None, "filename": "sub/root.img"}],
            switch=None, graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_disk_filename_collision(tmp_path):
    guest_dir = tmp_path / "newvm"
    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G",
            disks=[
                {"size": "10G", "directory": None, "filename": "root.img"},
                {"size": "5G", "directory": None, "filename": "root.img"},
            ],
            switch=None, graphics=False,
        )
    assert not guest_dir.exists()


def test_create_guest_attaches_existing_disk(tmp_path, tmp_path_factory):
    other_dir = tmp_path_factory.mktemp("otherpool")
    existing = other_dir / "reused.img"
    existing.write_bytes(b"x" * 10)

    actions.create_guest(
        tmp_path, "newvm", cpu="2", memory="1G",
        disks=[{"existing_path": str(existing)}], switch=None, graphics=False,
    )

    guest_dir = tmp_path / "newvm"
    conf = (guest_dir / "newvm.conf").read_text()
    assert 'disk0_type="virtio-blk"' in conf
    assert 'disk0_dev="custom"' in conf
    assert f'disk0_name="{existing}"' in conf
    # Attaching doesn't move or copy it — it's used right where it is.
    assert not (guest_dir / "reused.img").exists()


def test_create_guest_rejects_missing_existing_disk(tmp_path):
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G",
            disks=[{"existing_path": "/no/such/disk.img"}], switch=None, graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_with_iso_attaches_ahci_cd(tmp_path, tmp_path_factory):
    iso_dir = tmp_path_factory.mktemp("isos")
    iso = iso_dir / "install.iso"
    iso.write_bytes(b"x")

    actions.create_guest(
        tmp_path, "newvm", cpu="2", memory="1G",
        disks=[{"size": "10G", "directory": None}], switch=None, graphics=False,
        iso_path=str(iso),
    )

    conf = (tmp_path / "newvm" / "newvm.conf").read_text()
    assert 'disk1_type="ahci-cd"' in conf
    assert 'disk1_dev="custom"' in conf
    assert f'disk1_name="{iso}"' in conf


def test_create_guest_rejects_missing_iso(tmp_path):
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G",
            disks=[{"size": "10G", "directory": None}], switch=None, graphics=False,
            iso_path="/no/such.iso",
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_bad_disk_size(tmp_path):
    with pytest.raises(actions.VmActionError, match="disk size"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G", disks=[{"size": "lots", "directory": None}],
            switch=None, graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_bad_disk_directory(tmp_path):
    with pytest.raises(actions.VmActionError, match="not a directory"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G",
            disks=[{"size": "10G", "directory": "/no/such/dir"}],
            switch=None, graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_existing_name(tmp_path):
    (tmp_path / "newvm").mkdir()

    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G", disks=[{"size": "10G", "directory": None}],
            switch=None, graphics=False,
        )


def test_create_guest_rejects_unknown_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        netconf, "switch_interface", lambda name: (_ for _ in ()).throw(netconf.NetworkError("nope"))
    )

    with pytest.raises(actions.VmActionError, match="nope"):
        actions.create_guest(
            tmp_path, "newvm", cpu="2", memory="1G", disks=[{"size": "10G", "directory": None}],
            switch="missing", graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_update_guest_writes_cpu_and_memory(guest):
    datastore_path, guest_dir = guest

    actions.update_guest(datastore_path, "web1", cpu="4", memory="4G")

    conf = (guest_dir / "web1.conf").read_text()
    assert 'cpu="4"' in conf
    assert 'memory="4G"' in conf


def test_update_guest_partial_update_leaves_other_field(guest):
    datastore_path, guest_dir = guest

    actions.update_guest(datastore_path, "web1", cpu="8", memory=None)

    conf = (guest_dir / "web1.conf").read_text()
    assert 'cpu="8"' in conf
    assert 'memory="1G"' in conf


def test_update_guest_rejects_bad_memory(guest):
    datastore_path, _ = guest

    with pytest.raises(actions.VmActionError, match="memory"):
        actions.update_guest(datastore_path, "web1", cpu=None, memory="lots")


def test_update_guest_missing_guest_raises(tmp_path):
    with pytest.raises(actions.VmActionError, match="not found"):
        actions.update_guest(tmp_path, "ghost", cpu="2", memory=None)


def test_add_disk_allocates_next_index(guest):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )

    disk_name = actions.add_disk(datastore_path, "web1", size="5G")

    assert disk_name == "disk1.img"
    assert (guest_dir / "disk1.img").exists()
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk1_type="virtio-blk"' in conf
    assert 'disk1_name="disk1.img"' in conf


def test_add_disk_in_custom_directory(guest, tmp_path_factory):
    datastore_path, guest_dir = guest
    other_dir = tmp_path_factory.mktemp("otherpool")

    disk_path = actions.add_disk(datastore_path, "web1", size="5G", directory=str(other_dir))

    assert disk_path == str(other_dir / "web1-disk0.img")
    assert (other_dir / "web1-disk0.img").exists()
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_dev="custom"' in conf


def test_add_disk_with_custom_filename(guest):
    datastore_path, guest_dir = guest

    disk_name = actions.add_disk(datastore_path, "web1", size="5G", filename="data.img")

    assert disk_name == "data.img"
    assert (guest_dir / "data.img").exists()
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_name="data.img"' in conf


def test_add_disk_rejects_bad_filename(guest):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="not a valid disk filename"):
        actions.add_disk(datastore_path, "web1", size="5G", filename="../escape.img")


def test_add_disk_rejects_filename_collision(guest):
    datastore_path, guest_dir = guest
    (guest_dir / "data.img").write_bytes(b"x")

    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.add_disk(datastore_path, "web1", size="5G", filename="data.img")


def test_add_disk_rejects_bad_directory(guest):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="not a directory"):
        actions.add_disk(datastore_path, "web1", size="5G", directory="/no/such/dir")


def test_add_disk_rejects_bad_size(guest):
    datastore_path, _ = guest

    with pytest.raises(actions.VmActionError, match="size"):
        actions.add_disk(datastore_path, "web1", size="huge")


def test_add_network_appends_next_index(guest, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-dmz")

    name = actions.add_network(datastore_path, "web1", switch="dmz")

    assert name == "network1"
    conf = (guest_dir / "web1.conf").read_text()
    assert 'network1_type="virtio-net"' in conf
    assert 'network1_switch="dmz"' in conf
    assert "network1_mac" not in conf


def test_add_network_without_switch(guest):
    datastore_path, guest_dir = guest

    actions.add_network(datastore_path, "web1", switch=None)

    conf = (guest_dir / "web1.conf").read_text()
    assert 'network1_type="virtio-net"' in conf
    assert "network1_switch" not in conf


def test_add_network_rejects_unknown_switch(guest, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(
        netconf, "switch_interface", lambda name: (_ for _ in ()).throw(netconf.NetworkError("nope"))
    )

    with pytest.raises(actions.VmActionError, match="nope"):
        actions.add_network(datastore_path, "web1", switch="missing")


def test_remove_network_requires_highest_index(guest):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'network1_type="virtio-net"\n'
    )

    with pytest.raises(actions.VmActionError, match="isn't the last interface"):
        actions.remove_network(datastore_path, "web1", index=0)


def test_remove_network(guest):
    datastore_path, guest_dir = guest

    actions.remove_network(datastore_path, "web1", index=0)

    conf = (guest_dir / "web1.conf").read_text()
    assert "network0_type" not in conf
    assert "network0_switch" not in conf
    assert "network0_mac" not in conf


def test_remove_network_missing_index_raises(guest):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.remove_network(datastore_path, "web1", index=5)


def test_attach_iso_appends_ahci_cd_disk(guest, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    disk = actions.attach_iso(datastore_path, "web1", iso_path=str(iso))

    assert disk == "disk0"
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_type="ahci-cd"' in conf
    assert 'disk0_dev="custom"' in conf
    assert f'disk0_name="{iso}"' in conf


def test_attach_iso_rejects_missing_file(guest):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.attach_iso(datastore_path, "web1", iso_path="/no/such.iso")


def test_attach_iso_boot_first_sets_bootindex_on_iso_and_existing_disks(guest, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        + 'disk1_type="virtio-blk"\ndisk1_name="disk1.img"\n'
    )
    iso = tmp_path / "netboot.iso"
    iso.write_bytes(b"x")

    disk = actions.attach_iso(datastore_path, "web1", iso_path=str(iso), boot_first=True)

    assert disk == "disk2"
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk2_opts="bootindex=0"' in conf
    assert 'disk0_opts="bootindex=1"' in conf
    assert 'disk1_opts="bootindex=2"' in conf


def test_attach_iso_without_boot_first_sets_no_bootindex(guest, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(datastore_path, "web1", iso_path=str(iso))

    conf = (guest_dir / "web1.conf").read_text()
    assert "bootindex" not in conf


def test_attach_iso_boot_first_deletes_stale_uefi_vars(guest, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "uefi-vars.fd").write_bytes(b"stale nvram from a prior boot")
    iso = tmp_path / "netboot.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(datastore_path, "web1", iso_path=str(iso), boot_first=True)

    assert not (guest_dir / "uefi-vars.fd").exists()


def test_attach_iso_boot_first_fine_with_no_existing_uefi_vars(guest, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "netboot.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(datastore_path, "web1", iso_path=str(iso), boot_first=True)

    assert not (guest_dir / "uefi-vars.fd").exists()


def test_attach_iso_without_boot_first_leaves_uefi_vars_alone(guest, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "uefi-vars.fd").write_bytes(b"existing nvram")
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(datastore_path, "web1", iso_path=str(iso))

    assert (guest_dir / "uefi-vars.fd").read_bytes() == b"existing nvram"


def test_attach_iso_stacks_on_existing_disks(guest, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    disk = actions.attach_iso(datastore_path, "web1", iso_path=str(iso))

    assert disk == "disk1"


def test_detach_disk_keeps_file_by_default(guest):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x" * 10)
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0)

    conf = (guest_dir / "web1.conf").read_text()
    assert "disk0_type" not in conf
    assert "disk0_name" not in conf
    assert (guest_dir / "disk0.img").exists()


def test_detach_disk_delete_file_removes_bhyad_owned_file(guest):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x" * 10)
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0, delete_file=True)

    conf = (guest_dir / "web1.conf").read_text()
    assert "disk0_type" not in conf
    assert "disk0_name" not in conf
    assert not (guest_dir / "disk0.img").exists()


def test_detach_disk_leaves_custom_dev_file_alone(guest, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + f'disk0_type="ahci-cd"\ndisk0_dev="custom"\ndisk0_name="{iso}"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0)

    conf = (guest_dir / "web1.conf").read_text()
    assert "disk0_name" not in conf
    assert iso.exists()


def test_detach_disk_delete_file_still_leaves_attached_iso_alone(guest, tmp_path):
    # An ISO is a shared repo file, never bhyad's to delete, no matter
    # which button was clicked — the one case excluded regardless of
    # disk_dev or whether the path happens to be a regular file.
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + f'disk0_type="ahci-cd"\ndisk0_dev="custom"\ndisk0_name="{iso}"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0, delete_file=True)

    conf = (guest_dir / "web1.conf").read_text()
    assert "disk0_name" not in conf
    assert iso.exists()


def test_detach_disk_delete_file_removes_custom_dir_virtio_blk_disk(guest, tmp_path_factory):
    # A bhyad-allocated disk in a custom directory is disk_dev="custom"
    # too (indistinguishable from an attached-existing disk by that field
    # alone), but it's still a regular file bhyad can safely delete.
    datastore_path, guest_dir = guest
    other_dir = tmp_path_factory.mktemp("otherpool")
    disk_file = other_dir / "web1-disk0.img"
    disk_file.write_bytes(b"x" * 10)
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + f'disk0_type="virtio-blk"\ndisk0_dev="custom"\ndisk0_name="{disk_file}"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0, delete_file=True)

    assert not disk_file.exists()


def test_detach_disk_delete_file_removes_attached_existing_disk(guest, tmp_path):
    datastore_path, guest_dir = guest
    existing = tmp_path / "reused.img"
    existing.write_bytes(b"x" * 10)
    actions.attach_existing_disk(datastore_path, "web1", disk_path=str(existing))

    actions.detach_disk(datastore_path, "web1", index=0, delete_file=True)

    assert not existing.exists()


def test_detach_disk_delete_file_only_removes_regular_files(guest, tmp_path):
    # Stands in for a raw passthrough device: disk_dev="custom" pointing
    # at something that isn't a regular file. delete_file's is_file()
    # gate must leave it alone regardless.
    datastore_path, guest_dir = guest
    not_a_file = tmp_path / "devicelike"
    not_a_file.mkdir()
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + f'disk0_type="virtio-blk"\ndisk0_dev="custom"\ndisk0_name="{not_a_file}"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0, delete_file=True)

    conf = (guest_dir / "web1.conf").read_text()
    assert "disk0_name" not in conf
    assert not_a_file.exists()


def test_detach_disk_requires_highest_index_while_running(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x")
    (guest_dir / "disk1.img").write_bytes(b"x")
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        'disk1_type="virtio-blk"\ndisk1_name="disk1.img"\n'
    )
    monkeypatch.setattr(
        actions,
        "load_guest",
        lambda datastore_path, name: type("FakeGuest", (), {"status": actions.GuestStatus.RUNNING})(),
    )

    with pytest.raises(actions.VmActionError, match="isn't the last disk"):
        actions.detach_disk(datastore_path, "web1", index=0)


def test_detach_disk_renumbers_higher_disk_when_stopped(guest):
    # The guest fixture's guest is never actually running (no real
    # /dev/vmm device for it), so detaching a non-last disk here exercises
    # the stopped-guest renumbering path with no mocking needed.
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x")
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        'disk1_type="virtio-blk"\ndisk1_dev="custom"\ndisk1_name="/zfs2/extra/disk1.img"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0)

    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_type="virtio-blk"' in conf
    assert 'disk0_dev="custom"' in conf
    assert 'disk0_name="/zfs2/extra/disk1.img"' in conf
    assert "disk1_type" not in conf
    assert "disk1_dev" not in conf
    assert "disk1_name" not in conf
    # Only the detached disk's own (bhyad-owned) file was ever a candidate
    # for deletion, and delete_file wasn't even set — it's untouched.
    assert (guest_dir / "disk0.img").exists()


def test_detach_disk_renumbers_multiple_higher_disks(guest, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    (guest_dir / "disk0.img").write_bytes(b"x")
    (guest_dir / "disk1.img").write_bytes(b"x")
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        'disk1_type="virtio-blk"\ndisk1_name="disk1.img"\n'
        f'disk2_type="ahci-cd"\ndisk2_dev="custom"\ndisk2_name="{iso}"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0)

    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_name="disk1.img"' in conf
    assert 'disk1_type="ahci-cd"' in conf
    assert 'disk1_dev="custom"' in conf
    assert f'disk1_name="{iso}"' in conf
    assert "disk2_type" not in conf
    assert "disk2_dev" not in conf
    assert "disk2_name" not in conf


def test_detach_disk_delete_file_with_renumbering_only_deletes_detached_file(guest):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x" * 5)
    (guest_dir / "disk1.img").write_bytes(b"x" * 5)
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text()
        + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        'disk1_type="virtio-blk"\ndisk1_name="disk1.img"\n'
    )

    actions.detach_disk(datastore_path, "web1", index=0, delete_file=True)

    assert not (guest_dir / "disk0.img").exists()
    assert (guest_dir / "disk1.img").exists()
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_name="disk1.img"' in conf


def test_detach_disk_missing_index_raises(guest):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.detach_disk(datastore_path, "web1", index=0)


def test_attach_existing_disk_appends_next_index(guest, tmp_path):
    datastore_path, guest_dir = guest
    disk_image = tmp_path / "reused-disk0.img"
    disk_image.write_bytes(b"x" * 10)

    disk_name = actions.attach_existing_disk(datastore_path, "web1", disk_path=str(disk_image))

    assert disk_name == "disk0"
    conf = (guest_dir / "web1.conf").read_text()
    assert 'disk0_type="virtio-blk"' in conf
    assert 'disk0_dev="custom"' in conf
    assert f'disk0_name="{disk_image}"' in conf


def test_attach_existing_disk_rejects_missing_file(guest):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.attach_existing_disk(datastore_path, "web1", disk_path="/no/such/disk.img")


def test_attach_existing_disk_missing_guest_raises(tmp_path):
    disk_image = tmp_path / "disk.img"
    disk_image.write_bytes(b"x")
    with pytest.raises(actions.VmActionError, match="not found"):
        actions.attach_existing_disk(tmp_path, "ghost", disk_path=str(disk_image))


def test_attach_existing_disk_detach_leaves_file_alone(guest, tmp_path):
    datastore_path, guest_dir = guest
    disk_image = tmp_path / "reused-disk0.img"
    disk_image.write_bytes(b"x" * 10)
    actions.attach_existing_disk(datastore_path, "web1", disk_path=str(disk_image))

    actions.detach_disk(datastore_path, "web1", index=0)

    conf = (guest_dir / "web1.conf").read_text()
    assert "disk0_name" not in conf
    assert disk_image.exists()


def test_stop_guest_falls_back_to_pgrep_when_pidfile_stale(guest, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("999")

    signals = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    # 999 (the stale pidfile's pid) is gone; 777 (what pgrep falls back to
    # finding) is the real, genuinely-running process.
    monkeypatch.setattr(
        actions, "guest_process_state", lambda pid, name: "running" if pid == 777 else "gone"
    )
    monkeypatch.setattr(
        actions.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"stdout": "777\n"})(),
    )
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)

    actions.stop_guest(datastore_path, "web1")

    assert signals == [(777, actions.signal.SIGTERM), (777, actions.signal.SIGTERM)]
