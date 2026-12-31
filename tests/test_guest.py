from __future__ import annotations

from app.storage import guests as storage_guests
from app.vmbhyve import guest as guest_module
from tests.conftest import insert_guest


def _fake_run(returncode: int, stdout: str):
    return lambda *a, **k: type("R", (), {"returncode": returncode, "stdout": stdout})()


def test_is_running_false_when_vmm_device_missing(monkeypatch):
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: False)
    called = []
    monkeypatch.setattr(guest_module.subprocess, "run", lambda *a, **k: called.append(1))

    assert guest_module._is_running("ghost") is False
    assert called == []  # no point pgrep-ing if the device isn't even there


def test_is_running_false_when_vmm_device_stale_no_process(monkeypatch):
    # The exact bug this reproduces: a vmm device left over with no real
    # bhyve process behind it (confirmed on testvm — a force-poweroff or
    # crash can leave this state) used to read as "running" just because
    # the device existed.
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: True)
    monkeypatch.setattr(guest_module.subprocess, "run", _fake_run(1, ""))

    assert guest_module._is_running("ghost") is False


def test_is_running_true_when_vmm_exists_and_process_alive(monkeypatch):
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: True)

    def fake_run(argv, **kwargs):
        if argv[0] == "pgrep":
            return type("R", (), {"returncode": 0, "stdout": "1234\n"})()
        if argv[1] == "-p":  # ps -p <pid> -o command=
            return type("R", (), {"returncode": 0, "stdout": "bhyve: web1 (bhyve)\n"})()
        return type("R", (), {"returncode": 0, "stdout": "S\n"})()  # ps -o state= -p <pid>

    monkeypatch.setattr(guest_module.subprocess, "run", fake_run)

    assert guest_module._is_running("web1") is True


def test_is_running_true_when_process_stuck_mid_device_init(monkeypatch):
    # Confirmed empirically: a bhyve process blocked in fbuf's "wait"
    # option for a VNC client that never connects sits indefinitely
    # showing its original launch argv rather than "bhyve: <name>" (the
    # rename only happens once it's past device init) — this still
    # counts as "running" for status/safety purposes, since it's alive
    # and holding its tap device open the whole time.
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: True)

    def fake_run(argv, **kwargs):
        if argv[0] == "pgrep":
            return type("R", (), {"returncode": 0, "stdout": "1234\n"})()
        if argv[1] == "-p":
            return type("R", (), {"returncode": 0, "stdout": "bhyve -c 2 -m 1G web1\n"})()
        return type("R", (), {"returncode": 0, "stdout": "S\n"})()

    monkeypatch.setattr(guest_module.subprocess, "run", fake_run)

    assert guest_module._is_running("web1") is True


def test_find_pid_returns_the_matching_pid(monkeypatch):
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: True)

    def fake_run(argv, **kwargs):
        if argv[0] == "pgrep":
            return type("R", (), {"returncode": 0, "stdout": "1234\n"})()
        if argv[1] == "-p":
            return type("R", (), {"returncode": 0, "stdout": "bhyve: web1 (bhyve)\n"})()
        return type("R", (), {"returncode": 0, "stdout": "S\n"})()

    monkeypatch.setattr(guest_module.subprocess, "run", fake_run)

    assert guest_module._find_pid("web1") == 1234


def test_find_pid_none_when_not_running(monkeypatch):
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: False)
    assert guest_module._find_pid("ghost") is None


def test_cpu_percent_parses_ps_output(monkeypatch):
    monkeypatch.setattr(guest_module.subprocess, "run", _fake_run(0, "12.3\n"))
    assert guest_module._cpu_percent(1234) == 12.3


def test_cpu_percent_none_when_ps_fails(monkeypatch):
    monkeypatch.setattr(guest_module.subprocess, "run", _fake_run(1, ""))
    assert guest_module._cpu_percent(1234) is None


def test_cpu_percent_none_on_unparseable_output(monkeypatch):
    # e.g. the pid already exited between _find_pid and this call, and
    # ps printed nothing or a header instead of a number.
    monkeypatch.setattr(guest_module.subprocess, "run", _fake_run(0, ""))
    assert guest_module._cpu_percent(1234) is None


def test_load_guest_reports_cpu_percent_while_running(tmp_path, db_session, monkeypatch):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(db_session, "web1", datastore_path=tmp_path)

    monkeypatch.setattr(guest_module, "_is_running", lambda name: True)
    monkeypatch.setattr(guest_module, "_find_pid", lambda name: 4242)
    monkeypatch.setattr(guest_module, "_cpu_percent", lambda pid: 57.1)
    g = guest_module.load_guest(db_session, "web1")

    assert g is not None
    assert g.status == guest_module.GuestStatus.RUNNING
    assert g.cpu_percent == 57.1


def test_load_guest_cpu_percent_none_while_stopped(tmp_path, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(db_session, "web1", datastore_path=tmp_path)

    g = guest_module.load_guest(db_session, "web1")
    assert g is not None
    assert g.status == guest_module.GuestStatus.STOPPED
    assert g.cpu_percent is None


def test_guest_process_state_running_when_renamed(monkeypatch):
    # The plain renamed form with no "ps" cosmetic suffix — not what this
    # host's FreeBSD ps actually produces (see the suffixed variant
    # below), but worth keeping covered in case that ever varies.
    monkeypatch.setattr(
        guest_module.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "bhyve: web1\n"})(),
    )
    assert guest_module.guest_process_state(1234, "web1") == "running"


def test_guest_process_state_running_when_renamed_with_freebsd_ps_suffix(monkeypatch):
    # Confirmed empirically on this host: FreeBSD's ps appends
    # " (realname)" whenever a process's displayed title (set via
    # setproctitle — here "bhyve: <name>") differs from its actual
    # executable's basename, e.g. "bhyve: immich (bhyve)" rather than the
    # bare "bhyve: immich" — a real, currently-running VM was wrongly
    # reported as not running until this was handled.
    monkeypatch.setattr(
        guest_module.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "bhyve: web1 (bhyve)\n"})(),
    )
    assert guest_module.guest_process_state(1234, "web1") == "running"


def test_guest_process_state_gone_when_renamed_suffix_belongs_to_different_guest(monkeypatch):
    monkeypatch.setattr(
        guest_module.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "bhyve: web2 (bhyve)\n"})(),
    )
    assert guest_module.guest_process_state(1234, "web1") == "gone"


def test_guest_process_state_stuck_when_still_launch_argv(monkeypatch):
    monkeypatch.setattr(
        guest_module.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "bhyve -c 2 -m 1G web1\n"})(),
    )
    assert guest_module.guest_process_state(1234, "web1") == "stuck"


def test_guest_process_state_gone_when_no_such_process(monkeypatch):
    monkeypatch.setattr(
        guest_module.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 1, "stdout": ""})(),
    )
    assert guest_module.guest_process_state(1234, "web1") == "gone"


def test_guest_process_state_gone_for_a_different_guest(monkeypatch):
    monkeypatch.setattr(
        guest_module.subprocess,
        "run",
        lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "bhyve -c 2 -m 1G web2\n"})(),
    )
    assert guest_module.guest_process_state(1234, "web1") == "gone"


def test_disks_reports_size_and_dev(tmp_path, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    (guest_dir / "disk0.img").write_bytes(b"x" * 1024)
    insert_guest(
        db_session, "web1", datastore_path=tmp_path, disks=[{"type": "virtio-blk", "name": "disk0.img"}]
    )
    g = guest_module.load_guest(db_session, "web1")
    assert g is not None

    assert g.disks == [
        guest_module.DiskInfo(index=0, type="virtio-blk", dev="file", name="disk0.img", size_bytes=1024)
    ]


def test_disks_custom_dev_resolves_absolute_path(tmp_path, tmp_path_factory, db_session):
    other = tmp_path_factory.mktemp("otherpool")
    disk = other / "web1-disk1.img"
    disk.write_bytes(b"x" * 2048)
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session,
        "web1",
        datastore_path=tmp_path,
        disks=[{"type": "virtio-blk", "dev": "custom", "name": str(disk)}],
    )
    g = guest_module.load_guest(db_session, "web1")
    assert g is not None

    assert g.disks == [
        guest_module.DiskInfo(index=0, type="virtio-blk", dev="custom", name=str(disk), size_bytes=2048)
    ]


def test_disks_missing_file_has_no_size(tmp_path, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session, "web1", datastore_path=tmp_path, disks=[{"type": "virtio-blk", "name": "disk0.img"}]
    )
    g = guest_module.load_guest(db_session, "web1")
    assert g is not None

    assert g.disks[0].size_bytes is None


def test_networks_and_switches(tmp_path, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session,
        "web1",
        datastore_path=tmp_path,
        networks=[
            {"type": "virtio-net", "switch": "public", "mac": "58:9c:fc:00:00:01"},
            {"type": "virtio-net", "switch": "dmz"},
        ],
    )
    g = guest_module.load_guest(db_session, "web1")
    assert g is not None

    assert g.networks == [
        guest_module.NetworkInterface(
            index=0, type="virtio-net", switch="public", mac="58:9c:fc:00:00:01", reported_ip=None
        ),
        guest_module.NetworkInterface(index=1, type="virtio-net", switch="dmz", mac=None, reported_ip=None),
    ]
    assert g.switches == ["public", "dmz"]


def test_networks_surfaces_reported_ip(tmp_path, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session,
        "web1",
        datastore_path=tmp_path,
        networks=[{"type": "virtio-net", "switch": "public", "mac": "58:9c:fc:00:00:01"}],
    )
    row = storage_guests.list_networks(db_session, "web1")[0]
    row.reported_ip = "192.168.10.50"
    db_session.commit()

    g = guest_module.load_guest(db_session, "web1")
    assert g is not None
    assert g.networks[0].reported_ip == "192.168.10.50"


def test_list_guests_aggregates_across_datastores(tmp_path_factory, db_session):
    ds1 = tmp_path_factory.mktemp("ds1")
    ds2 = tmp_path_factory.mktemp("ds2")
    insert_guest(db_session, "web1", datastore_path=ds1)
    insert_guest(db_session, "web2", datastore_path=ds2, cpu="4", memory="2G")

    guests = guest_module.list_guests(db_session)

    assert [g.name for g in guests] == ["web1", "web2"]  # sorted by name


def test_find_guest_datastore_searches_in_order(tmp_path_factory, db_session):
    ds1 = tmp_path_factory.mktemp("ds1")
    ds2 = tmp_path_factory.mktemp("ds2")
    insert_guest(db_session, "web2", datastore_path=ds2)

    assert guest_module.find_guest_datastore(db_session, "web2") == ds2
    assert guest_module.find_guest_datastore(db_session, "missing") is None


def test_find_guest_datastore_rejects_invalid_name(db_session):
    assert guest_module.find_guest_datastore(db_session, "../etc") is None


def test_is_running_false_and_reaps_zombie_process(monkeypatch):
    # pgrep matches a zombie by its old command-line title just like a
    # live process — reproduces the real bug: a poweroff'd guest's bhyve
    # process became <defunct> and was never reaped (nothing else in this
    # process ever calls wait()/poll() on the Popen that launched it), so
    # _is_running kept reporting the guest as still running indefinitely.
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: True)

    def fake_run(argv, **kwargs):
        if argv[0] == "pgrep":
            return type("R", (), {"returncode": 0, "stdout": "1234\n"})()
        if argv[1] == "-p":
            return type("R", (), {"returncode": 0, "stdout": "bhyve: web1 (bhyve)\n"})()
        assert argv[:3] == ["ps", "-o", "state="]
        return type("R", (), {"returncode": 0, "stdout": "Z\n"})()

    monkeypatch.setattr(guest_module.subprocess, "run", fake_run)
    reaped = []
    monkeypatch.setattr(guest_module.os, "waitpid", lambda pid, flags: reaped.append(pid))

    assert guest_module._is_running("web1") is False
    assert reaped == [1234]


def test_is_running_true_when_process_alive_not_zombie(monkeypatch):
    monkeypatch.setattr(guest_module.Path, "exists", lambda self: True)

    def fake_run(argv, **kwargs):
        if argv[0] == "pgrep":
            return type("R", (), {"returncode": 0, "stdout": "1234\n"})()
        if argv[1] == "-p":
            return type("R", (), {"returncode": 0, "stdout": "bhyve: web1 (bhyve)\n"})()
        return type("R", (), {"returncode": 0, "stdout": "S\n"})()

    monkeypatch.setattr(guest_module.subprocess, "run", fake_run)

    assert guest_module._is_running("web1") is True
