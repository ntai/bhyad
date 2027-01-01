from __future__ import annotations

import pytest

from app.models import GuestDisk, GuestNetwork, GuestRecord
from app.storage import guests as storage_guests
from app.vmbhyve import actions, bhyve, netconf
from tests.conftest import insert_guest


class FakeProcess:
    def __init__(self, pid: int, exited: bool = False, exit_code: int = 1):
        self.pid = pid
        self._exited = exited
        # 1 ("powered off") by default -- _supervise_reboot's own thread
        # calls .wait() on every successful start_guest() now, and most
        # tests don't care about that path at all, so the default must
        # never look like a reboot (0) or it'd trigger an unexpected
        # extra launch call racing with the test's own assertions.
        self.exit_code = exit_code

    def poll(self):
        return 1 if self._exited else None

    def wait(self):
        return self.exit_code


class FakeLaunch:
    def __init__(self, pid: int = 4242, exited: bool = False, exit_code: int = 1):
        self.calls: list[list[str]] = []
        self.pid = pid
        self.exited = exited
        self.exit_code = exit_code

    def __call__(self, argv, log_path):
        self.calls.append(argv)
        return FakeProcess(self.pid, self.exited, self.exit_code)


@pytest.fixture(autouse=True)
def firmware_dir(tmp_path_factory, monkeypatch):
    fw = tmp_path_factory.mktemp("firmware")
    (fw / "BHYVE_UEFI.fd").write_bytes(b"code")
    # Guests always have uefi_vars=True by default now (GuestRecord's own
    # column default, matching what create_guest has always written) — so
    # unlike before this migration, build_plan needs this template
    # available for every real start, not just ones that explicitly opt
    # in.
    (fw / "BHYVE_UEFI_VARS.fd").write_bytes(b"vars")
    monkeypatch.setattr(bhyve, "_UEFI_FIRMWARE_DIR", fw)
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)


@pytest.fixture
def guest(tmp_path, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session,
        "web1",
        datastore_path=tmp_path,
        networks=[{"type": "virtio-net", "switch": "public", "mac": "58:9c:fc:00:00:01"}],
    )
    return tmp_path, guest_dir


class SyncThread:
    """Replaces threading.Thread for tests that need the
    _supervise_reboot chain to actually run deterministically, inline,
    rather than racing a real background thread -- .start() just calls
    the target synchronously instead of spawning anything."""

    def __init__(self, target, args=(), daemon=None):
        self._target = target
        self._args = args

    def start(self):
        self._target(*self._args)


def test_supervise_reboot_does_nothing_on_normal_exit(db_session, monkeypatch):
    calls = []
    monkeypatch.setattr(actions, "start_guest", lambda *a, **kw: calls.append((a, kw)))

    actions._supervise_reboot("web1", FakeProcess(pid=1, exit_code=1), relaunch_count=0)

    assert calls == []


def test_supervise_reboot_relaunches_on_exit_code_zero(db_session, monkeypatch):
    calls = []
    monkeypatch.setattr(actions, "start_guest", lambda session, name, **kw: calls.append((name, kw)))

    actions._supervise_reboot("web1", FakeProcess(pid=1, exit_code=0), relaunch_count=0)

    assert calls == [("web1", {"_reboot_relaunches": 1})]


def test_supervise_reboot_swallows_a_failed_relaunch(db_session, monkeypatch):
    def fake_start_guest(session, name, **kw):
        raise actions.VmActionError("start", name, "boom")

    monkeypatch.setattr(actions, "start_guest", fake_start_guest)

    # Must not raise -- this runs unsupervised in a background thread in
    # the real app, with nothing to catch an exception that escaped it.
    actions._supervise_reboot("web1", FakeProcess(pid=1, exit_code=0), relaunch_count=0)


def test_start_guest_relaunches_on_guest_reboot(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    # First launch "reboots" (exit 0, e.g. a one-time firmware reset
    # after an interactive boot-menu selection); the relaunch's own
    # process exits 1 ("powered off") once *its* supervisor checks it,
    # i.e. a normal, healthy run with no further reboot to chase.
    exit_codes = iter([0, 1])

    class OneTimeRebootLaunch(FakeLaunch):
        def __call__(self, argv, log_path):
            self.calls.append(argv)
            return FakeProcess(self.pid, exit_code=next(exit_codes))

    launch = OneTimeRebootLaunch()
    monkeypatch.setattr(actions, "_launch_bhyve", launch)
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")
    monkeypatch.setattr(actions.threading, "Thread", SyncThread)

    actions.start_guest(db_session, "web1")

    assert len(launch.calls) == 2


def test_start_guest_stops_relaunching_after_max_reboot_attempts(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    # Every single launch "reboots" immediately -- a guest genuinely
    # stuck in a reset loop -- so this must stop on its own rather than
    # recursing forever.
    launch = FakeLaunch(exit_code=0)
    monkeypatch.setattr(actions, "_launch_bhyve", launch)
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")
    monkeypatch.setattr(actions.threading, "Thread", SyncThread)

    actions.start_guest(db_session, "web1")

    assert len(launch.calls) == actions._MAX_REBOOT_RELAUNCHES + 1


def test_start_guest_launches_bhyve_and_writes_state(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    launch = FakeLaunch()
    monkeypatch.setattr(actions, "_launch_bhyve", launch)
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")

    actions.start_guest(db_session, "web1")

    assert len(launch.calls) == 1
    argv = launch.calls[0]
    assert argv[0] == "bhyve"
    assert argv[-1] == "web1"
    assert any("tap7" in part for part in argv)

    assert (guest_dir / "bhyad.pid").read_text() == "4242"
    assert (guest_dir / "bhyad.taps").read_text().strip() == "tap7"
    assert (guest_dir / "run.lock").exists()


def test_start_guest_wait_for_vnc_appends_wait_to_fbuf(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    row = db_session.get(GuestRecord, "web1")
    row.graphics_enabled = True
    row.extra_conf = {"graphics_port": "5900"}
    db_session.commit()
    launch = FakeLaunch()
    monkeypatch.setattr(actions, "_launch_bhyve", launch)
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    monkeypatch.setattr(netconf, "create_tap", lambda guest_name, index, switch: "tap7")

    actions.start_guest(db_session, "web1", wait_for_vnc=True)

    argv = launch.calls[0]
    fbuf_arg = next(part for part in argv if ",fbuf," in part)
    assert fbuf_arg.endswith(",wait")


def test_start_guest_rejects_already_running(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("123")
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")

    with pytest.raises(actions.VmActionError, match="already running"):
        actions.start_guest(db_session, "web1")


def test_start_guest_cleans_up_stale_state_first(guest, db_session, monkeypatch):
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

    actions.start_guest(db_session, "web1")

    assert destroyed == ["tap9"]
    assert (guest_dir / "run.lock").read_text() != "oldhost"
    assert (guest_dir / "bhyad.taps").read_text().strip() == "tap10"


def test_start_guest_reclaims_process_stuck_waiting_for_vnc(guest, db_session, monkeypatch):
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

    actions.start_guest(db_session, "web1")

    assert killed == [(123, actions.signal.SIGKILL)]


def test_start_guest_raises_if_stuck_process_wont_die(guest, db_session, monkeypatch):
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
        actions.start_guest(db_session, "web1")


def test_start_guest_retries_on_port_race(guest, db_session, monkeypatch, tmp_path):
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

    actions.start_guest(db_session, "web1")

    assert (guest_dir / "bhyad.pid").read_text() == "2222"
    assert destroyed == ["tap7"]  # the failed attempt's tap was torn down
    assert any(argv[0] == "bhyvectl" for argv in bhyvectl_calls)


def test_start_guest_gives_up_after_max_attempts(guest, db_session, monkeypatch):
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
        actions.start_guest(db_session, "web1")


def test_start_guest_does_not_retry_unrelated_crash(guest, db_session, monkeypatch):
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
        actions.start_guest(db_session, "web1")

    assert len(calls) == 1  # no retry for a non-port-race failure


def test_stop_guest_sends_sigterm_twice(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")

    signals = []
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(actions.time, "sleep", lambda seconds: None)

    actions.stop_guest(db_session, "web1")

    assert signals == [(555, actions.signal.SIGTERM), (555, actions.signal.SIGTERM)]


def test_stop_guest_kills_directly_when_stuck_waiting_for_vnc(guest, db_session, monkeypatch):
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

    actions.stop_guest(db_session, "web1")

    assert signals == [(555, actions.signal.SIGKILL)]
    assert destroyed == [["bhyvectl", "--vm=web1", "--destroy"]]


def test_stop_guest_not_running_raises(guest, db_session, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    with pytest.raises(actions.VmActionError, match="not running"):
        actions.stop_guest(db_session, "web1")


def test_destroy_guest_removes_directory(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    actions.destroy_guest(db_session, "web1")

    assert not guest_dir.exists()
    assert db_session.get(GuestRecord, "web1") is None


def test_destroy_guest_rejects_running_guest(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")

    with pytest.raises(actions.VmActionError, match="stop it first"):
        actions.destroy_guest(db_session, "web1")

    assert guest_dir.exists()
    assert db_session.get(GuestRecord, "web1") is not None


def test_destroy_guest_leaves_external_passthrough_disk_alone(guest, db_session, monkeypatch, tmp_path_factory):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    external_dir = tmp_path_factory.mktemp("external")
    external_disk = external_dir / "DISK-REAL"
    external_disk.write_text("not actually a block device, just proving it's untouched")
    db_session.add(
        GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="custom", name=str(external_disk))
    )
    db_session.commit()

    actions.destroy_guest(db_session, "web1")

    assert not guest_dir.exists()
    assert external_disk.exists()


def test_destroy_guest_preserves_unrequested_disk_by_moving_it_out(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    (guest_dir / "disk0.img").write_bytes(b"x" * 10)
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    actions.destroy_guest(db_session, "web1")

    assert not guest_dir.exists()
    preserved = datastore_path / "web1-disk0.img"
    assert preserved.is_file()
    assert preserved.read_bytes() == b"x" * 10


def test_destroy_guest_deletes_only_requested_disk(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    (guest_dir / "disk0.img").write_bytes(b"x")
    (guest_dir / "disk1.img").write_bytes(b"x")
    db_session.add_all(
        [
            GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(guest_name="web1", disk_index=1, type="virtio-blk", dev="file", name="disk1.img"),
        ]
    )
    db_session.commit()

    actions.destroy_guest(db_session, "web1", delete_disk_indexes=frozenset({1}))

    assert not guest_dir.exists()
    assert (datastore_path / "web1-disk0.img").is_file()  # preserved, not requested
    assert not (datastore_path / "web1-disk1.img").exists()  # requested — deleted, not moved


def test_destroy_guest_deletes_external_disk_when_requested(guest, db_session, monkeypatch, tmp_path_factory):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    external_dir = tmp_path_factory.mktemp("external")
    external_disk = external_dir / "reused.img"
    external_disk.write_bytes(b"x")
    db_session.add(
        GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="custom", name=str(external_disk))
    )
    db_session.commit()

    actions.destroy_guest(db_session, "web1", delete_disk_indexes=frozenset({0}))

    assert not guest_dir.exists()
    assert not external_disk.exists()


def test_destroy_guest_never_deletes_attached_iso_even_if_requested(guest, db_session, monkeypatch, tmp_path):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="ahci-cd", dev="custom", name=str(iso)))
    db_session.commit()

    actions.destroy_guest(db_session, "web1", delete_disk_indexes=frozenset({0}))

    assert not guest_dir.exists()
    assert iso.exists()


def test_force_poweroff_runs_bhyvectl(guest, db_session, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_find_live_pid", lambda guest_dir, name: 4242)
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return actions.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(actions.subprocess, "run", fake_run)

    actions.force_poweroff(db_session, "web1")

    assert calls == [["bhyvectl", "--vm=web1", "--force-poweroff"]]


def test_force_poweroff_not_running_raises(guest, db_session, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: False)

    with pytest.raises(actions.VmActionError, match="not running"):
        actions.force_poweroff(db_session, "web1")


def test_force_poweroff_raises_on_bhyvectl_failure(guest, db_session, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)
    monkeypatch.setattr(actions, "_find_live_pid", lambda guest_dir, name: 4242)
    monkeypatch.setattr(
        actions.subprocess,
        "run",
        lambda argv, **kwargs: actions.subprocess.CompletedProcess(argv, 1, stdout="", stderr="nope"),
    )

    with pytest.raises(actions.VmActionError, match="nope"):
        actions.force_poweroff(db_session, "web1")


def test_force_poweroff_destroys_stale_device_when_no_process(guest, db_session, monkeypatch):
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

    actions.force_poweroff(db_session, "web1")  # must not raise

    assert calls == [["bhyvectl", "--vm=web1", "--destroy"]]


def test_force_poweroff_kills_directly_when_stuck_waiting_for_vnc(guest, db_session, monkeypatch):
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

    actions.force_poweroff(db_session, "web1")

    assert killed == [(4242, actions.signal.SIGKILL)]
    assert calls == [["bhyvectl", "--vm=web1", "--destroy"]]


def test_restart_guest_waits_then_starts(guest, db_session, monkeypatch):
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

    actions.restart_guest(db_session, "web1")

    assert (guest_dir / "bhyad.pid").read_text() == "4242"


def test_restart_guest_raises_if_guest_never_powers_off(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    (guest_dir / "bhyad.pid").write_text("555")

    monkeypatch.setattr(actions, "_vmm_exists", lambda name: True)  # never actually stops
    monkeypatch.setattr(actions, "guest_process_state", lambda pid, name: "running")
    monkeypatch.setattr(actions.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(actions, "_RESTART_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(actions, "_RESTART_POLL_SECONDS", 0.01)

    with pytest.raises(actions.VmActionError, match="didn't power off"):
        actions.restart_guest(db_session, "web1")


def test_create_guest_writes_conf_and_allocates_disk(tmp_path, db_session, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="4",
        memory="2G",
        disks=[{"size": "10G", "directory": None}],
        switch="public",
        graphics=True,
    )

    guest_dir = tmp_path / "newvm"
    row = db_session.get(GuestRecord, "newvm")
    assert row is not None
    assert row.cpu == "4"
    assert row.memory == "2G"
    assert row.graphics_enabled is True
    networks = storage_guests.list_networks(db_session, "newvm")
    assert networks[0].switch == "public"
    assert (guest_dir / "disk0.img").exists()


def _fake_build_seed_iso(dest_path, **kwargs):
    dest_path.write_bytes(b"fake-seed-iso")


def test_deploy_preset_guest_copies_base_image_and_creates_disks(tmp_path, db_session, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    monkeypatch.setattr(actions.cloud_init, "build_seed_iso", _fake_build_seed_iso)
    base_image = tmp_path / "ubuntu-24.04.raw"
    base_image.write_bytes(b"x" * 1024)

    actions.deploy_preset_guest(
        db_session,
        tmp_path,
        "web1",
        base_image_path=base_image,
        cpu="2",
        memory="1G",
        disk_size="1M",
        switch="public",
        graphics=False,
        graphics_res=None,
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA me@laptop",
        packages=["nginx"],
        runcmd=["echo hi"],
    )

    guest_dir = tmp_path / "web1"
    disk0 = guest_dir / "disk0.img"
    assert disk0.stat().st_size == 1024 * 1024
    assert disk0.read_bytes()[:1024] == b"x" * 1024
    assert (guest_dir / "seed.iso").read_bytes() == b"fake-seed-iso"

    row = db_session.get(GuestRecord, "web1")
    assert row is not None
    assert row.cpu == "2"
    assert row.memory == "1G"
    assert row.loader == "uefi"
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].type == "virtio-blk"
    assert disks[0].dev == "file"
    assert disks[0].name == "disk0.img"
    assert disks[1].type == "ahci-cd"
    assert disks[1].dev == "file"
    assert disks[1].name == "seed.iso"
    networks = storage_guests.list_networks(db_session, "web1")
    assert networks[0].switch == "public"


def test_deploy_preset_guest_skips_phone_home_without_public_url(tmp_path, db_session, monkeypatch):
    seed_calls = []
    monkeypatch.setattr(
        actions.cloud_init,
        "build_seed_iso",
        lambda dest_path, **kwargs: (seed_calls.append(kwargs), dest_path.write_bytes(b"x"))[1],
    )
    base_image = tmp_path / "ubuntu-24.04.raw"
    base_image.write_bytes(b"x")

    actions.deploy_preset_guest(
        db_session,
        tmp_path,
        "web1",
        base_image_path=base_image,
        cpu="2",
        memory="1G",
        disk_size="1M",
        switch=None,
        graphics=False,
        graphics_res=None,
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA",
        packages=[],
        runcmd=[],
    )

    assert seed_calls[0]["phone_home"] is None
    row = db_session.get(GuestRecord, "web1")
    assert row.phone_home_token is None


def test_deploy_preset_guest_enables_phone_home_with_public_url(tmp_path, db_session, monkeypatch):
    seed_calls = []
    monkeypatch.setattr(
        actions.cloud_init,
        "build_seed_iso",
        lambda dest_path, **kwargs: (seed_calls.append(kwargs), dest_path.write_bytes(b"x"))[1],
    )
    base_image = tmp_path / "ubuntu-24.04.raw"
    base_image.write_bytes(b"x")

    actions.deploy_preset_guest(
        db_session,
        tmp_path,
        "web1",
        base_image_path=base_image,
        cpu="2",
        memory="1G",
        disk_size="1M",
        switch=None,
        graphics=False,
        graphics_res=None,
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA",
        packages=[],
        runcmd=[],
        public_url="https://bhyad.example.com",
    )

    url, token = seed_calls[0]["phone_home"]
    assert url == "https://bhyad.example.com/api/vms/web1/phone-home"
    assert token
    row = db_session.get(GuestRecord, "web1")
    assert row.phone_home_token == token


def test_deploy_preset_guest_forwards_os_family_to_seed_iso(tmp_path, db_session, monkeypatch):
    seed_calls = []
    monkeypatch.setattr(
        actions.cloud_init,
        "build_seed_iso",
        lambda dest_path, **kwargs: (seed_calls.append(kwargs), dest_path.write_bytes(b"x"))[1],
    )
    base_image = tmp_path / "freebsd-15.2.raw"
    base_image.write_bytes(b"x")

    actions.deploy_preset_guest(
        db_session,
        tmp_path,
        "bsd1",
        base_image_path=base_image,
        cpu="2",
        memory="1G",
        disk_size="1M",
        switch=None,
        graphics=False,
        graphics_res=None,
        hostname="bsd1",
        ssh_authorized_key="ssh-ed25519 AAAA",
        packages=[],
        runcmd=[],
        os_family="freebsd",
    )

    assert seed_calls[0]["os_family"] == "freebsd"


def test_deploy_preset_guest_rejects_missing_base_image(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="not downloaded yet"):
        actions.deploy_preset_guest(
            db_session,
            tmp_path,
            "web1",
            base_image_path=tmp_path / "ghost.raw",
            cpu="2",
            memory="1G",
            disk_size="1M",
            switch=None,
            graphics=False,
            graphics_res=None,
            hostname="web1",
            ssh_authorized_key="ssh-ed25519 AAAA",
            packages=[],
            runcmd=[],
        )
    assert db_session.get(GuestRecord, "web1") is None


def test_deploy_preset_guest_translates_cloud_init_error(tmp_path, db_session, monkeypatch):
    # A bare CloudInitError (e.g. mkisofs missing from PATH — the real
    # production bug this regression-tests) must surface as a
    # VmActionError, not escape uncaught past the API layer's
    # `except actions.VmActionError` handling as a raw 500.
    def fail(dest_path, **kwargs):
        raise actions.cloud_init.CloudInitError("mkisofs not found — install the cdrtools package")

    monkeypatch.setattr(actions.cloud_init, "build_seed_iso", fail)
    base_image = tmp_path / "ubuntu-24.04.raw"
    base_image.write_bytes(b"x")

    with pytest.raises(actions.VmActionError, match="mkisofs not found"):
        actions.deploy_preset_guest(
            db_session,
            tmp_path,
            "web1",
            base_image_path=base_image,
            cpu="2",
            memory="1G",
            disk_size="1M",
            switch=None,
            graphics=False,
            graphics_res=None,
            hostname="web1",
            ssh_authorized_key="ssh-ed25519 AAAA",
            packages=[],
            runcmd=[],
        )
    assert db_session.get(GuestRecord, "web1") is None
    assert not (tmp_path / "web1").exists()


def test_deploy_preset_guest_rejects_disk_size_smaller_than_base_image(tmp_path, db_session):
    base_image = tmp_path / "ubuntu-24.04.raw"
    base_image.write_bytes(b"x" * (2 * 1024 * 1024))

    with pytest.raises(actions.VmActionError, match="smaller than the base image"):
        actions.deploy_preset_guest(
            db_session,
            tmp_path,
            "web1",
            base_image_path=base_image,
            cpu="2",
            memory="1G",
            disk_size="1M",
            switch=None,
            graphics=False,
            graphics_res=None,
            hostname="web1",
            ssh_authorized_key="ssh-ed25519 AAAA",
            packages=[],
            runcmd=[],
        )
    assert db_session.get(GuestRecord, "web1") is None
    assert not (tmp_path / "web1").exists()


def test_deploy_preset_guest_rejects_existing_name(tmp_path, db_session):
    base_image = tmp_path / "ubuntu-24.04.raw"
    base_image.write_bytes(b"x")
    insert_guest(db_session, "web1", datastore_path=tmp_path)

    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.deploy_preset_guest(
            db_session,
            tmp_path,
            "web1",
            base_image_path=base_image,
            cpu="2",
            memory="1G",
            disk_size="1M",
            switch=None,
            graphics=False,
            graphics_res=None,
            hostname="web1",
            ssh_authorized_key="ssh-ed25519 AAAA",
            packages=[],
            runcmd=[],
        )


def test_reattach_seed_iso_adds_ahci_cd_disk(guest, db_session):
    datastore_path, guest_dir = guest
    (guest_dir / "seed.iso").write_bytes(b"fake-iso")

    disk_name = actions.reattach_seed_iso(db_session, "web1")

    assert disk_name == "disk0"
    disks = storage_guests.list_disks(db_session, "web1")
    assert len(disks) == 1
    assert disks[0].type == "ahci-cd"
    assert disks[0].dev == "file"
    assert disks[0].name == "seed.iso"


def test_reattach_seed_iso_rejects_missing_file(guest, db_session):
    with pytest.raises(actions.VmActionError, match="seed.iso not found"):
        actions.reattach_seed_iso(db_session, "web1")


def test_reattach_seed_iso_rejects_already_attached(guest, db_session):
    datastore_path, guest_dir = guest
    (guest_dir / "seed.iso").write_bytes(b"fake-iso")
    actions.reattach_seed_iso(db_session, "web1")

    with pytest.raises(actions.VmActionError, match="already attached"):
        actions.reattach_seed_iso(db_session, "web1")


def test_reattach_seed_iso_rejects_missing_guest(db_session):
    with pytest.raises(actions.VmActionError, match="guest not found"):
        actions.reattach_seed_iso(db_session, "ghost")


def test_create_guest_uses_custom_graphics_resolution(tmp_path, db_session):
    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"size": "10G", "directory": None}],
        switch=None,
        graphics=True,
        graphics_res="1280x1024",
    )

    row = db_session.get(GuestRecord, "newvm")
    assert row.graphics_res == "1280x1024"


def test_create_guest_rejects_unsupported_graphics_resolution(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="resolution"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "10G", "directory": None}],
            switch=None,
            graphics=True,
            graphics_res="4096x2160",
        )
    assert db_session.get(GuestRecord, "newvm") is None


def test_create_guest_multiple_disks_and_custom_directory(tmp_path, db_session, monkeypatch, tmp_path_factory):
    other_dir = tmp_path_factory.mktemp("otherpool")

    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"size": "10G", "directory": None}, {"size": "20G", "directory": str(other_dir)}],
        switch=None,
        graphics=False,
    )

    guest_dir = tmp_path / "newvm"
    disks = storage_guests.list_disks(db_session, "newvm")
    assert disks[0].type == "virtio-blk"
    assert disks[0].name == "disk0.img"
    assert disks[0].dev == "file"
    assert disks[1].dev == "custom"
    assert disks[1].name == str(other_dir / "newvm-disk1.img")
    assert (guest_dir / "disk0.img").exists()
    assert (other_dir / "newvm-disk1.img").exists()


def test_create_guest_uses_custom_disk_filename(tmp_path, db_session):
    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"size": "10G", "directory": None, "filename": "root.img"}],
        switch=None,
        graphics=False,
    )

    guest_dir = tmp_path / "newvm"
    disks = storage_guests.list_disks(db_session, "newvm")
    assert disks[0].name == "root.img"
    assert (guest_dir / "root.img").exists()
    assert not (guest_dir / "disk0.img").exists()


def test_create_guest_rejects_disk_filename_with_path_separator(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="not a valid disk filename"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "10G", "directory": None, "filename": "sub/root.img"}],
            switch=None,
            graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_disk_filename_collision(tmp_path, db_session):
    guest_dir = tmp_path / "newvm"
    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[
                {"size": "10G", "directory": None, "filename": "root.img"},
                {"size": "5G", "directory": None, "filename": "root.img"},
            ],
            switch=None,
            graphics=False,
        )
    assert not guest_dir.exists()


def test_create_guest_attaches_existing_disk(tmp_path, db_session, tmp_path_factory):
    other_dir = tmp_path_factory.mktemp("otherpool")
    existing = other_dir / "reused.img"
    existing.write_bytes(b"x" * 10)

    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"existing_path": str(existing)}],
        switch=None,
        graphics=False,
    )

    guest_dir = tmp_path / "newvm"
    disks = storage_guests.list_disks(db_session, "newvm")
    assert disks[0].type == "virtio-blk"
    assert disks[0].dev == "custom"
    assert disks[0].name == str(existing)
    # Attaching doesn't move or copy it — it's used right where it is.
    assert not (guest_dir / "reused.img").exists()


def test_create_guest_rejects_missing_existing_disk(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"existing_path": "/no/such/disk.img"}],
            switch=None,
            graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_with_iso_attaches_ahci_cd(tmp_path, db_session, tmp_path_factory):
    iso_dir = tmp_path_factory.mktemp("isos")
    iso = iso_dir / "install.iso"
    iso.write_bytes(b"x")

    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"size": "10G", "directory": None}],
        switch=None,
        graphics=False,
        iso_path=str(iso),
    )

    disks = storage_guests.list_disks(db_session, "newvm")
    assert disks[1].type == "ahci-cd"
    assert disks[1].dev == "custom"
    assert disks[1].name == str(iso)


def test_create_guest_rejects_missing_iso(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "10G", "directory": None}],
            switch=None,
            graphics=False,
            iso_path="/no/such.iso",
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_bad_disk_size(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="disk size"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "lots", "directory": None}],
            switch=None,
            graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_bad_disk_directory(tmp_path, db_session):
    with pytest.raises(actions.VmActionError, match="not a directory"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "10G", "directory": "/no/such/dir"}],
            switch=None,
            graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_create_guest_rejects_existing_db_row(tmp_path, db_session):
    insert_guest(db_session, "newvm", datastore_path=tmp_path)

    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "10G", "directory": None}],
            switch=None,
            graphics=False,
        )


def test_create_guest_allows_preexisting_directory(tmp_path, db_session):
    # A pre-existing guest_dir isn't itself "already exists" — e.g. a
    # disk import that landed a file at datastore_path/name before the
    # guest was created around it (the Storage page's own documented
    # "import disk, then create a new VM here with it as an existing
    # disk" workflow). Confirmed the hard way: this used to 409 even
    # though no guest actually existed yet.
    guest_dir = tmp_path / "newvm"
    guest_dir.mkdir()
    imported = guest_dir / "newvm_disk1.img"
    imported.write_bytes(b"x" * 10)

    actions.create_guest(
        db_session,
        tmp_path,
        "newvm",
        cpu="2",
        memory="1G",
        disks=[{"existing_path": str(imported)}],
        switch=None,
        graphics=False,
    )

    disks = storage_guests.list_disks(db_session, "newvm")
    assert disks[0].name == str(imported)
    assert imported.exists()


def test_create_guest_failure_never_deletes_a_preexisting_directory(tmp_path, db_session):
    # Same pre-existing directory as above, but this time disk
    # allocation itself fails partway through (after guest_dir.mkdir()
    # already ran) -- the pre-existing file the user put there must
    # survive the rollback regardless, unlike the fresh-directory case
    # (test_create_guest_rejects_disk_filename_collision), where the
    # whole directory is expected to be cleaned up.
    guest_dir = tmp_path / "newvm"
    guest_dir.mkdir()
    imported = guest_dir / "newvm_disk1.img"
    imported.write_bytes(b"x" * 10)

    with pytest.raises(actions.VmActionError, match="not a directory"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"existing_path": str(imported)}, {"size": "10G", "directory": "/no/such/dir"}],
            switch=None,
            graphics=False,
        )

    assert imported.exists()
    assert db_session.get(GuestRecord, "newvm") is None


def test_create_guest_rejects_unknown_switch(tmp_path, db_session, monkeypatch):
    monkeypatch.setattr(
        netconf, "switch_interface", lambda name: (_ for _ in ()).throw(netconf.NetworkError("nope"))
    )

    with pytest.raises(actions.VmActionError, match="nope"):
        actions.create_guest(
            db_session,
            tmp_path,
            "newvm",
            cpu="2",
            memory="1G",
            disks=[{"size": "10G", "directory": None}],
            switch="missing",
            graphics=False,
        )
    assert not (tmp_path / "newvm").exists()


def test_update_guest_writes_cpu_and_memory(guest, db_session):
    datastore_path, guest_dir = guest

    actions.update_guest(db_session, "web1", cpu="4", memory="4G")

    row = db_session.get(GuestRecord, "web1")
    assert row.cpu == "4"
    assert row.memory == "4G"


def test_update_guest_partial_update_leaves_other_field(guest, db_session):
    datastore_path, guest_dir = guest

    actions.update_guest(db_session, "web1", cpu="8", memory=None)

    row = db_session.get(GuestRecord, "web1")
    assert row.cpu == "8"
    assert row.memory == "1G"


def test_update_guest_rejects_bad_memory(guest, db_session):
    datastore_path, _ = guest

    with pytest.raises(actions.VmActionError, match="memory"):
        actions.update_guest(db_session, "web1", cpu=None, memory="lots")


def test_update_guest_missing_guest_raises(db_session):
    with pytest.raises(actions.VmActionError, match="not found"):
        actions.update_guest(db_session, "ghost", cpu="2", memory=None)


def test_update_guest_changes_graphics_resolution(guest, db_session):
    actions.update_guest(db_session, "web1", cpu=None, memory=None, graphics_res="800x600")

    row = db_session.get(GuestRecord, "web1")
    assert row.graphics_res == "800x600"


def test_update_guest_rejects_unsupported_graphics_resolution(guest, db_session):
    with pytest.raises(actions.VmActionError, match="resolution"):
        actions.update_guest(db_session, "web1", cpu=None, memory=None, graphics_res="4096x2160")


def test_update_disk_type_changes_controller(guest, db_session):
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    actions.update_disk_type(db_session, "web1", index=0, disk_type="ahci-hd")

    disk = db_session.query(GuestDisk).filter_by(guest_name="web1", disk_index=0).one()
    assert disk.type == "ahci-hd"
    assert disk.dev == "file"
    assert disk.name == "disk0.img"


def test_update_disk_type_rejects_unsupported_type(guest, db_session):
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    with pytest.raises(actions.VmActionError, match="unsupported disk type"):
        actions.update_disk_type(db_session, "web1", index=0, disk_type="nvme")


def test_update_disk_type_rejects_cdrom(guest, db_session):
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="ahci-cd", dev="file", name="seed.iso"))
    db_session.commit()

    with pytest.raises(actions.VmActionError, match="CD-ROM"):
        actions.update_disk_type(db_session, "web1", index=0, disk_type="ahci-hd")


def test_update_disk_type_missing_disk_raises(guest, db_session):
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.update_disk_type(db_session, "web1", index=0, disk_type="ahci-hd")


def test_update_disk_type_missing_guest_raises(db_session):
    with pytest.raises(actions.VmActionError, match="not found"):
        actions.update_disk_type(db_session, "ghost", index=0, disk_type="ahci-hd")


def test_add_disk_allocates_next_index(guest, db_session):
    datastore_path, guest_dir = guest
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    disk_name = actions.add_disk(db_session, "web1", size="5G")

    assert disk_name == "disk1.img"
    assert (guest_dir / "disk1.img").exists()
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[1].type == "virtio-blk"
    assert disks[1].name == "disk1.img"


def test_add_disk_in_custom_directory(guest, db_session, tmp_path_factory):
    datastore_path, guest_dir = guest
    other_dir = tmp_path_factory.mktemp("otherpool")

    disk_path = actions.add_disk(db_session, "web1", size="5G", directory=str(other_dir))

    assert disk_path == str(other_dir / "web1-disk0.img")
    assert (other_dir / "web1-disk0.img").exists()
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].dev == "custom"


def test_add_disk_with_custom_filename(guest, db_session):
    datastore_path, guest_dir = guest

    disk_name = actions.add_disk(db_session, "web1", size="5G", filename="data.img")

    assert disk_name == "data.img"
    assert (guest_dir / "data.img").exists()
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].name == "data.img"


def test_add_disk_rejects_bad_filename(guest, db_session):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="not a valid disk filename"):
        actions.add_disk(db_session, "web1", size="5G", filename="../escape.img")


def test_add_disk_rejects_filename_collision(guest, db_session):
    datastore_path, guest_dir = guest
    (guest_dir / "data.img").write_bytes(b"x")

    with pytest.raises(actions.VmActionError, match="already exists"):
        actions.add_disk(db_session, "web1", size="5G", filename="data.img")


def test_add_disk_rejects_bad_directory(guest, db_session):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="not a directory"):
        actions.add_disk(db_session, "web1", size="5G", directory="/no/such/dir")


def test_add_disk_rejects_bad_size(guest, db_session):
    datastore_path, _ = guest

    with pytest.raises(actions.VmActionError, match="size"):
        actions.add_disk(db_session, "web1", size="huge")


def test_add_network_appends_next_index(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-dmz")

    name = actions.add_network(db_session, "web1", switch="dmz")

    assert name == "network1"
    networks = storage_guests.list_networks(db_session, "web1")
    assert networks[1].type == "virtio-net"
    assert networks[1].switch == "dmz"
    assert networks[1].mac is None


def test_add_network_without_switch(guest, db_session):
    datastore_path, guest_dir = guest

    actions.add_network(db_session, "web1", switch=None)

    networks = storage_guests.list_networks(db_session, "web1")
    assert networks[1].type == "virtio-net"
    assert networks[1].switch is None


def test_add_network_rejects_unknown_switch(guest, db_session, monkeypatch):
    datastore_path, _ = guest
    monkeypatch.setattr(
        netconf, "switch_interface", lambda name: (_ for _ in ()).throw(netconf.NetworkError("nope"))
    )

    with pytest.raises(actions.VmActionError, match="nope"):
        actions.add_network(db_session, "web1", switch="missing")


def test_remove_network_requires_highest_index(guest, db_session):
    datastore_path, guest_dir = guest
    db_session.add(GuestNetwork(guest_name="web1", network_index=1, type="virtio-net"))
    db_session.commit()

    with pytest.raises(actions.VmActionError, match="isn't the last interface"):
        actions.remove_network(db_session, "web1", index=0)


def test_remove_network(guest, db_session):
    datastore_path, guest_dir = guest

    actions.remove_network(db_session, "web1", index=0)

    assert storage_guests.list_networks(db_session, "web1") == []


def test_remove_network_missing_index_raises(guest, db_session):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.remove_network(db_session, "web1", index=5)


def test_attach_iso_appends_ahci_cd_disk(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    disk = actions.attach_iso(db_session, "web1", iso_path=str(iso))

    assert disk == "disk0"
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].type == "ahci-cd"
    assert disks[0].dev == "custom"
    assert disks[0].name == str(iso)


def test_attach_iso_rejects_missing_file(guest, db_session):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.attach_iso(db_session, "web1", iso_path="/no/such.iso")


def test_attach_iso_boot_first_sets_bootindex_on_iso_and_existing_disks(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    db_session.add_all(
        [
            GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(guest_name="web1", disk_index=1, type="virtio-blk", dev="file", name="disk1.img"),
        ]
    )
    db_session.commit()
    iso = tmp_path / "netboot.iso"
    iso.write_bytes(b"x")

    disk = actions.attach_iso(db_session, "web1", iso_path=str(iso), boot_first=True)

    assert disk == "disk2"
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[2].opts == "bootindex=0"
    assert disks[0].opts == "bootindex=1"
    assert disks[1].opts == "bootindex=2"


def test_attach_iso_without_boot_first_sets_no_bootindex(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(db_session, "web1", iso_path=str(iso))

    disks = storage_guests.list_disks(db_session, "web1")
    assert all(d.opts is None for d in disks)


def test_attach_iso_boot_first_deletes_stale_uefi_vars(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "uefi-vars.fd").write_bytes(b"stale nvram from a prior boot")
    iso = tmp_path / "netboot.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(db_session, "web1", iso_path=str(iso), boot_first=True)

    assert not (guest_dir / "uefi-vars.fd").exists()


def test_attach_iso_boot_first_fine_with_no_existing_uefi_vars(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "netboot.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(db_session, "web1", iso_path=str(iso), boot_first=True)

    assert not (guest_dir / "uefi-vars.fd").exists()


def test_attach_iso_without_boot_first_leaves_uefi_vars_alone(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    (guest_dir / "uefi-vars.fd").write_bytes(b"existing nvram")
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    actions.attach_iso(db_session, "web1", iso_path=str(iso))

    assert (guest_dir / "uefi-vars.fd").read_bytes() == b"existing nvram"


def test_attach_iso_stacks_on_existing_disks(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")

    disk = actions.attach_iso(db_session, "web1", iso_path=str(iso))

    assert disk == "disk1"


def test_detach_disk_keeps_file_by_default(guest, db_session):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x" * 10)
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0)

    assert storage_guests.list_disks(db_session, "web1") == []
    assert (guest_dir / "disk0.img").exists()


def test_detach_disk_delete_file_removes_bhyad_owned_file(guest, db_session):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x" * 10)
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert storage_guests.list_disks(db_session, "web1") == []
    assert not (guest_dir / "disk0.img").exists()


def test_detach_disk_leaves_custom_dev_file_alone(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="ahci-cd", dev="custom", name=str(iso)))
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0)

    assert storage_guests.list_disks(db_session, "web1") == []
    assert iso.exists()


def test_detach_disk_delete_file_still_leaves_attached_iso_alone(guest, db_session, tmp_path):
    # An ISO is a shared repo file, never bhyad's to delete, no matter
    # which button was clicked — the one case excluded regardless of
    # disk_dev or whether the path happens to be a regular file.
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="ahci-cd", dev="custom", name=str(iso)))
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert storage_guests.list_disks(db_session, "web1") == []
    assert iso.exists()


def test_detach_disk_delete_file_removes_custom_dir_virtio_blk_disk(guest, db_session, tmp_path_factory):
    # A bhyad-allocated disk in a custom directory is dev="custom" too
    # (indistinguishable from an attached-existing disk by that field
    # alone), but it's still a regular file bhyad can safely delete.
    datastore_path, guest_dir = guest
    other_dir = tmp_path_factory.mktemp("otherpool")
    disk_file = other_dir / "web1-disk0.img"
    disk_file.write_bytes(b"x" * 10)
    db_session.add(
        GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="custom", name=str(disk_file))
    )
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert not disk_file.exists()


def test_detach_disk_delete_file_removes_attached_existing_disk(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    existing = tmp_path / "reused.img"
    existing.write_bytes(b"x" * 10)
    actions.attach_existing_disk(db_session, "web1", disk_path=str(existing))

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert not existing.exists()


def test_detach_disk_delete_file_only_removes_regular_files(guest, db_session, tmp_path):
    # Stands in for a raw passthrough device: dev="custom" pointing at
    # something that isn't a regular file. delete_file's is_file() gate
    # must leave it alone regardless.
    datastore_path, guest_dir = guest
    not_a_file = tmp_path / "devicelike"
    not_a_file.mkdir()
    db_session.add(
        GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="custom", name=str(not_a_file))
    )
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert storage_guests.list_disks(db_session, "web1") == []
    assert not_a_file.exists()


def test_detach_disk_requires_highest_index_while_running(guest, db_session, monkeypatch):
    datastore_path, guest_dir = guest
    db_session.add_all(
        [
            GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(guest_name="web1", disk_index=1, type="virtio-blk", dev="file", name="disk1.img"),
        ]
    )
    db_session.commit()
    monkeypatch.setattr(
        actions,
        "load_guest",
        lambda session, name: type("FakeGuest", (), {"status": actions.GuestStatus.RUNNING})(),
    )

    with pytest.raises(actions.VmActionError, match="isn't the last disk"):
        actions.detach_disk(db_session, "web1", index=0)


def test_detach_disk_renumbers_higher_disk_when_stopped(guest, db_session):
    # The guest fixture's guest is never actually running (no real
    # /dev/vmm device for it), so detaching a non-last disk here exercises
    # the stopped-guest renumbering path with no mocking needed.
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x")
    db_session.add_all(
        [
            GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(
                guest_name="web1", disk_index=1, type="virtio-blk", dev="custom", name="/zfs2/extra/disk1.img"
            ),
        ]
    )
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0)

    disks = storage_guests.list_disks(db_session, "web1")
    assert len(disks) == 1
    assert disks[0].disk_index == 0
    assert disks[0].type == "virtio-blk"
    assert disks[0].dev == "custom"
    assert disks[0].name == "/zfs2/extra/disk1.img"
    # Only the detached disk's own (bhyad-owned) file was ever a candidate
    # for deletion, and delete_file wasn't even set — it's untouched.
    assert (guest_dir / "disk0.img").exists()


def test_detach_disk_renumbers_multiple_higher_disks(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    (guest_dir / "disk0.img").write_bytes(b"x")
    (guest_dir / "disk1.img").write_bytes(b"x")
    db_session.add_all(
        [
            GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(guest_name="web1", disk_index=1, type="virtio-blk", dev="file", name="disk1.img"),
            GuestDisk(guest_name="web1", disk_index=2, type="ahci-cd", dev="custom", name=str(iso)),
        ]
    )
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0)

    disks = storage_guests.list_disks(db_session, "web1")
    assert len(disks) == 2
    assert disks[0].disk_index == 0
    assert disks[0].name == "disk1.img"
    assert disks[1].disk_index == 1
    assert disks[1].type == "ahci-cd"
    assert disks[1].name == str(iso)


def test_detach_disk_delete_file_with_renumbering_only_deletes_detached_file(guest, db_session):
    datastore_path, guest_dir = guest
    (guest_dir / "disk0.img").write_bytes(b"x" * 5)
    (guest_dir / "disk1.img").write_bytes(b"x" * 5)
    db_session.add_all(
        [
            GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"),
            GuestDisk(guest_name="web1", disk_index=1, type="virtio-blk", dev="file", name="disk1.img"),
        ]
    )
    db_session.commit()

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert not (guest_dir / "disk0.img").exists()
    assert (guest_dir / "disk1.img").exists()
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].name == "disk1.img"


def test_detach_disk_missing_index_raises(guest, db_session):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.detach_disk(db_session, "web1", index=0)


def test_attach_existing_disk_appends_next_index(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    disk_image = tmp_path / "reused-disk0.img"
    disk_image.write_bytes(b"x" * 10)

    disk_name = actions.attach_existing_disk(db_session, "web1", disk_path=str(disk_image))

    assert disk_name == "disk0"
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].type == "virtio-blk"
    assert disks[0].dev == "custom"
    assert disks[0].name == str(disk_image)


def test_attach_existing_disk_inside_guest_dir_uses_relative_file_dev(guest, db_session):
    datastore_path, guest_dir = guest
    seed_path = guest_dir / "seed.iso"
    seed_path.write_bytes(b"fake-iso")

    disk_name = actions.attach_existing_disk(db_session, "web1", disk_path=str(seed_path))

    assert disk_name == "disk0"
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].dev == "file"
    assert disks[0].name == "seed.iso"


def test_attach_existing_disk_is_cdrom_sets_ahci_cd_type(guest, db_session):
    datastore_path, guest_dir = guest
    seed_path = guest_dir / "seed.iso"
    seed_path.write_bytes(b"fake-iso")

    actions.attach_existing_disk(db_session, "web1", disk_path=str(seed_path), is_cdrom=True)

    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].type == "ahci-cd"
    assert disks[0].dev == "file"


def test_attach_existing_disk_is_cdrom_protects_file_from_delete(guest, db_session):
    datastore_path, guest_dir = guest
    seed_path = guest_dir / "seed.iso"
    seed_path.write_bytes(b"fake-iso")
    actions.attach_existing_disk(db_session, "web1", disk_path=str(seed_path), is_cdrom=True)

    actions.detach_disk(db_session, "web1", index=0, delete_file=True)

    assert seed_path.exists()


def test_attach_existing_disk_rejects_missing_file(guest, db_session):
    datastore_path, _ = guest
    with pytest.raises(actions.VmActionError, match="does not exist"):
        actions.attach_existing_disk(db_session, "web1", disk_path="/no/such/disk.img")


def test_attach_existing_disk_missing_guest_raises(db_session, tmp_path):
    disk_image = tmp_path / "disk.img"
    disk_image.write_bytes(b"x")
    with pytest.raises(actions.VmActionError, match="not found"):
        actions.attach_existing_disk(db_session, "ghost", disk_path=str(disk_image))


def test_attach_existing_disk_detach_leaves_file_alone(guest, db_session, tmp_path):
    datastore_path, guest_dir = guest
    disk_image = tmp_path / "reused-disk0.img"
    disk_image.write_bytes(b"x" * 10)
    actions.attach_existing_disk(db_session, "web1", disk_path=str(disk_image))

    actions.detach_disk(db_session, "web1", index=0)

    assert storage_guests.list_disks(db_session, "web1") == []
    assert disk_image.exists()


def test_stop_guest_falls_back_to_pgrep_when_pidfile_stale(guest, db_session, monkeypatch):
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

    actions.stop_guest(db_session, "web1")

    assert signals == [(777, actions.signal.SIGTERM), (777, actions.signal.SIGTERM)]
