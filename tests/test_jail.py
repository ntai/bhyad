from __future__ import annotations

import subprocess
import tarfile
from pathlib import Path

import pytest

from app.models import JailRecord
from app.vmbhyve import jail as vmjail
from app.vmbhyve import netconf
from app.vmbhyve.guest import GuestStatus

# jail(8)/ifconfig calls actually mutate live kernel/network state on
# this real FreeBSD host (unlike e.g. test_actions.py's zfs.create_guest_dir
# calls against tmp_path, which only ever touch a throwaway dataset under
# zroot/bhyad -- already the existing, accepted pattern across this test
# suite) -- so start_jail/stop_jail's own `jail -c`/`jail -r` subprocess
# calls and the bridge-alias add/remove are monkeypatched here rather than
# exercised for real. `jls` itself is a read-only kernel query (safe
# against a name that doesn't exist), so _is_jail_running is allowed to
# run for real in the tests that aren't specifically about it.


@pytest.fixture
def real_release_tarball(tmp_path) -> Path:
    """A real, tiny release tarball -- enough for create_jail to really
    extract via `tar`, which is itself perfectly safe (plain filesystem
    operations under tmp_path, no shared system state)."""
    root = tmp_path / "fake-release"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "rc.conf").write_text("")
    tarball = tmp_path / "base.txz"
    with tarfile.open(tarball, "w:xz") as tar:
        for entry in ["etc", "etc/rc.conf"]:
            tar.add(root / entry, arcname=entry)
    return tarball


def test_create_jail_extracts_tarball_and_inserts_row(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    vmjail.create_jail(
        db_session,
        tmp_path,
        "web1",
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        switch="public",
        base_tarball_path=real_release_tarball,
    )

    jail_dir = vmjail.jail_root(tmp_path, "web1")
    assert (jail_dir / "etc" / "rc.conf").is_file()
    rc_conf = (jail_dir / "etc" / "rc.conf").read_text()
    assert 'hostname="web1"' in rc_conf

    row = db_session.get(JailRecord, "web1")
    assert row is not None
    assert row.release == "14.5-RELEASE"
    assert row.ip4_addr == "192.168.10.50/24"
    assert row.switch == "public"
    assert row.autostart is False


def test_create_jail_copies_host_resolv_conf(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    fake_resolv_conf = tmp_path / "host-resolv.conf"
    fake_resolv_conf.write_text("nameserver 192.168.10.1\n")
    monkeypatch.setattr(vmjail, "_HOST_RESOLV_CONF", fake_resolv_conf)

    vmjail.create_jail(
        db_session,
        tmp_path,
        "web1",
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        switch="public",
        base_tarball_path=real_release_tarball,
    )

    jail_dir = vmjail.jail_root(tmp_path, "web1")
    assert (jail_dir / "etc" / "resolv.conf").read_text() == "nameserver 192.168.10.1\n"


def test_create_jail_skips_resolv_conf_if_host_has_none(
    db_session, tmp_path, real_release_tarball, monkeypatch
):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    monkeypatch.setattr(vmjail, "_HOST_RESOLV_CONF", tmp_path / "does-not-exist")

    vmjail.create_jail(
        db_session,
        tmp_path,
        "web1",
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        switch="public",
        base_tarball_path=real_release_tarball,
    )

    jail_dir = vmjail.jail_root(tmp_path, "web1")
    assert not (jail_dir / "etc" / "resolv.conf").exists()


def test_create_jail_rejects_invalid_name(db_session, tmp_path, real_release_tarball):
    with pytest.raises(vmjail.JailActionError, match="invalid"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "../etc",
            release="14.5-RELEASE",
            ip4_addr="192.168.10.50/24",
            switch="public",
            base_tarball_path=real_release_tarball,
        )


def test_create_jail_rejects_bad_ip(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    with pytest.raises(vmjail.JailActionError, match="not a valid IPv4"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "web1",
            release="14.5-RELEASE",
            ip4_addr="not-an-ip",
            switch="public",
            base_tarball_path=real_release_tarball,
        )


def test_create_jail_rejects_ip_and_dhcp_together(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    with pytest.raises(vmjail.JailActionError, match="must not be set"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "web1",
            release="14.5-RELEASE",
            ip4_addr="192.168.10.50/24",
            use_dhcp=True,
            switch="public",
            base_tarball_path=real_release_tarball,
        )


def test_create_jail_accepts_dhcp_with_no_ip(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    vmjail.create_jail(
        db_session,
        tmp_path,
        "web1",
        release="14.5-RELEASE",
        use_dhcp=True,
        switch="public",
        base_tarball_path=real_release_tarball,
    )

    row = db_session.get(JailRecord, "web1")
    assert row.use_dhcp is True
    assert row.ip4_addr is None


def test_create_jail_rejects_missing_tarball(db_session, tmp_path):
    with pytest.raises(vmjail.JailActionError, match="not downloaded yet"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "web1",
            release="14.5-RELEASE",
            ip4_addr="192.168.10.50/24",
            switch="public",
            base_tarball_path=tmp_path / "does-not-exist.txz",
        )


def test_create_jail_rejects_duplicate_name(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    vmjail.create_jail(
        db_session,
        tmp_path,
        "web1",
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        switch="public",
        base_tarball_path=real_release_tarball,
    )
    with pytest.raises(vmjail.JailActionError, match="already exists"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "web1",
            release="14.5-RELEASE",
            ip4_addr="192.168.10.51/24",
            switch="public",
            base_tarball_path=real_release_tarball,
        )


def test_create_jail_rejects_unresolvable_switch(db_session, tmp_path, real_release_tarball, monkeypatch):
    def fail(name):
        raise netconf.NetworkError(f"no bridge found for switch {name!r}")

    monkeypatch.setattr(netconf, "switch_interface", fail)
    with pytest.raises(vmjail.JailActionError, match="no bridge found"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "web1",
            release="14.5-RELEASE",
            ip4_addr="192.168.10.50/24",
            switch="no-such-switch",
            base_tarball_path=real_release_tarball,
        )
    # Nothing left behind from the failed attempt.
    assert db_session.get(JailRecord, "web1") is None


def test_create_jail_cleans_up_directory_on_extract_failure(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    bad_tarball = tmp_path / "corrupt.txz"
    bad_tarball.write_bytes(b"not a real tarball")

    with pytest.raises(vmjail.JailActionError, match="failed to extract"):
        vmjail.create_jail(
            db_session,
            tmp_path,
            "web1",
            release="14.5-RELEASE",
            ip4_addr="192.168.10.50/24",
            switch="public",
            base_tarball_path=bad_tarball,
        )
    assert not vmjail.jail_root(tmp_path, "web1").exists()
    assert db_session.get(JailRecord, "web1") is None


def test_is_jail_running_false_for_a_name_that_does_not_exist():
    # Real `jls` call -- read-only, safe against a name guaranteed not
    # to be a live jail.
    assert vmjail._is_jail_running("bhyad-test-jail-does-not-exist") is False


def _insert_jail_row(session, name, **overrides):
    defaults = dict(
        name=name,
        datastore_path="/tmp/bhyad-test-datastore",
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        switch="public",
    )
    defaults.update(overrides)
    row = JailRecord(**defaults)
    session.add(row)
    session.commit()
    return row


def test_start_jail_rejects_unknown_name(db_session):
    with pytest.raises(vmjail.JailActionError, match="no such jail"):
        vmjail.start_jail(db_session, "does-not-exist")


def test_start_jail_rejects_already_running(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)
    with pytest.raises(vmjail.JailActionError, match="already running"):
        vmjail.start_jail(db_session, "web1")


def test_start_jail_builds_expected_jail_argv_and_adds_bridge_alias(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)

    alias_calls = []
    monkeypatch.setattr(netconf, "add_bridge_alias", lambda switch, cidr: alias_calls.append((switch, cidr)))

    run_calls = []

    def fake_run(argv, **kwargs):
        run_calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmjail.subprocess, "run", fake_run)

    vmjail.start_jail(db_session, "web1")

    assert alias_calls == [("public", "192.168.10.50/24")]
    assert len(run_calls) == 1
    argv = run_calls[0]
    assert argv[:2] == ["jail", "-c"]
    assert "name=web1" in argv
    assert "ip4.addr=192.168.10.50" in argv
    assert "persist" in argv
    assert "exec.start=/bin/sh /etc/rc" in argv


def test_start_jail_removes_bridge_alias_on_failure(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)
    monkeypatch.setattr(netconf, "add_bridge_alias", lambda switch, cidr: None)
    remove_calls = []
    monkeypatch.setattr(
        netconf, "remove_bridge_alias", lambda switch, cidr: remove_calls.append((switch, cidr))
    )
    monkeypatch.setattr(
        vmjail.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(args=argv, returncode=1, stdout="", stderr="boom"),
    )

    with pytest.raises(vmjail.JailActionError, match="boom"):
        vmjail.start_jail(db_session, "web1")
    assert remove_calls == [("public", "192.168.10.50/24")]


def test_start_jail_dhcp_mode_creates_epair_and_vnet_jail(db_session, tmp_path, monkeypatch):
    _insert_jail_row(db_session, "web1", datastore_path=str(tmp_path), ip4_addr=None, use_dhcp=True)
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)
    monkeypatch.setattr(netconf, "create_epair", lambda guest_name, index, switch: ("epair9a", "epair9b"))
    # Never actually write to this real host's /etc/devfs.rules from a test.
    monkeypatch.setattr(netconf, "ensure_bpf_devfs_ruleset", lambda: 100)

    run_calls = []

    def fake_run(argv, **kwargs):
        run_calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmjail.subprocess, "run", fake_run)

    vmjail.start_jail(db_session, "web1")

    assert len(run_calls) == 1
    argv = run_calls[0]
    assert argv[:2] == ["jail", "-c"]
    assert "name=web1" in argv
    assert "vnet" in argv
    assert "vnet.interface=epair9b" in argv
    assert "devfs_ruleset=100" in argv
    assert not any(a.startswith("ip4.addr=") for a in argv)

    rc_conf_d = vmjail.jail_root(tmp_path, "web1") / "etc" / "rc.conf.d" / "jail_network"
    assert rc_conf_d.read_text() == 'ifconfig_epair9b="SYNCDHCP"\n'


def test_start_jail_dhcp_mode_destroys_epair_on_failure(db_session, tmp_path, monkeypatch):
    _insert_jail_row(db_session, "web1", datastore_path=str(tmp_path), ip4_addr=None, use_dhcp=True)
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)
    monkeypatch.setattr(netconf, "create_epair", lambda guest_name, index, switch: ("epair9a", "epair9b"))
    monkeypatch.setattr(netconf, "ensure_bpf_devfs_ruleset", lambda: 100)
    destroy_calls = []
    monkeypatch.setattr(netconf, "destroy_epair", lambda a_side: destroy_calls.append(a_side))
    monkeypatch.setattr(
        vmjail.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(args=argv, returncode=1, stdout="", stderr="boom"),
    )

    with pytest.raises(vmjail.JailActionError, match="boom"):
        vmjail.start_jail(db_session, "web1")
    assert destroy_calls == ["epair9a"]


def test_stop_jail_rejects_not_running(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)
    with pytest.raises(vmjail.JailActionError, match="not running"):
        vmjail.stop_jail(db_session, "web1")


def test_stop_jail_removes_jail_and_bridge_alias(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)
    run_calls = []

    def fake_run(argv, **kwargs):
        run_calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmjail.subprocess, "run", fake_run)
    remove_calls = []
    monkeypatch.setattr(
        netconf, "remove_bridge_alias", lambda switch, cidr: remove_calls.append((switch, cidr))
    )

    vmjail.stop_jail(db_session, "web1")

    assert run_calls == [["jail", "-r", "web1"]]
    assert remove_calls == [("public", "192.168.10.50/24")]


def test_stop_jail_dhcp_mode_destroys_epair(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1", ip4_addr=None, use_dhcp=True)
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)
    monkeypatch.setattr(vmjail, "_jail_vnet_interface", lambda name: "epair9b")
    run_calls = []

    def fake_run(argv, **kwargs):
        run_calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmjail.subprocess, "run", fake_run)
    destroy_calls = []
    monkeypatch.setattr(netconf, "destroy_epair", lambda a_side: destroy_calls.append(a_side))

    vmjail.stop_jail(db_session, "web1")

    assert run_calls == [["jail", "-r", "web1"]]
    assert destroy_calls == ["epair9a"]


def test_stop_jail_dhcp_mode_tolerates_unknown_interface(db_session, monkeypatch):
    """If the interface can't be determined (jexec failed, e.g.) stop
    still proceeds -- an orphaned epair pair is a minor leak, not a
    reason to block stopping the jail."""
    _insert_jail_row(db_session, "web1", ip4_addr=None, use_dhcp=True)
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)
    monkeypatch.setattr(vmjail, "_jail_vnet_interface", lambda name: None)
    monkeypatch.setattr(
        vmjail.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr=""),
    )
    destroy_calls = []
    monkeypatch.setattr(netconf, "destroy_epair", lambda a_side: destroy_calls.append(a_side))

    vmjail.stop_jail(db_session, "web1")

    assert destroy_calls == []


def test_destroy_jail_refuses_while_running(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)
    with pytest.raises(vmjail.JailActionError, match="running"):
        vmjail.destroy_jail(db_session, "web1")
    assert db_session.get(JailRecord, "web1") is not None


def test_destroy_jail_removes_row_and_directory(db_session, tmp_path, real_release_tarball, monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    vmjail.create_jail(
        db_session,
        tmp_path,
        "web1",
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        switch="public",
        base_tarball_path=real_release_tarball,
    )
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)

    vmjail.destroy_jail(db_session, "web1")

    assert db_session.get(JailRecord, "web1") is None
    assert not vmjail.jail_root(tmp_path, "web1").exists()


def test_load_jail_reports_status_from_is_jail_running(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)
    monkeypatch.setattr(vmjail, "_live_ip4", lambda name: "192.168.10.50")

    info = vmjail.load_jail(db_session, "web1")

    assert info is not None
    assert info.status == GuestStatus.RUNNING
    assert info.release == "14.5-RELEASE"
    assert info.ip4_addr == "192.168.10.50/24"
    assert info.use_dhcp is False
    assert info.switch == "public"
    assert info.live_ip4_addr == "192.168.10.50"


def test_load_jail_live_ip4_is_none_while_stopped(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)

    info = vmjail.load_jail(db_session, "web1")

    assert info.live_ip4_addr is None


def test_live_ip4_parses_first_non_loopback_inet_line(monkeypatch):
    stdout = (
        "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> metric 0 mtu 16384\n"
        "\tinet 127.0.0.1 netmask 0xff000000\n"
        "epair9b: flags=8943<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> metric 0 mtu 1500\n"
        "\tinet 192.168.10.143 netmask 0xffffff00 broadcast 192.168.10.255\n"
    )
    monkeypatch.setattr(
        vmjail.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(args=argv, returncode=0, stdout=stdout, stderr=""),
    )
    assert vmjail._live_ip4("web1") == "192.168.10.143"


def test_jail_vnet_interface_skips_lo0(monkeypatch):
    monkeypatch.setattr(
        vmjail.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(args=argv, returncode=0, stdout="lo0 epair9b\n", stderr=""),
    )
    assert vmjail._jail_vnet_interface("web1") == "epair9b"


def test_update_jail_switches_static_to_dhcp_clears_ip(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    vmjail.update_jail(db_session, "web1", use_dhcp=True)

    row = db_session.get(JailRecord, "web1")
    assert row.use_dhcp is True
    assert row.ip4_addr is None


def test_update_jail_switches_dhcp_to_static_requires_ip(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1", ip4_addr=None, use_dhcp=True)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    with pytest.raises(vmjail.JailActionError, match="not a valid IPv4"):
        vmjail.update_jail(db_session, "web1", use_dhcp=False)

    vmjail.update_jail(db_session, "web1", use_dhcp=False, ip4_addr="192.168.10.60/24")
    row = db_session.get(JailRecord, "web1")
    assert row.use_dhcp is False
    assert row.ip4_addr == "192.168.10.60/24"


def test_update_jail_changes_switch(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge1")

    vmjail.update_jail(db_session, "web1", switch="private")

    row = db_session.get(JailRecord, "web1")
    assert row.switch == "private"
    assert row.ip4_addr == "192.168.10.50/24"  # unchanged


def test_update_jail_rejects_unresolvable_switch(db_session, monkeypatch):
    _insert_jail_row(db_session, "web1")

    def fail(name):
        raise netconf.NetworkError(f"no bridge found for switch {name!r}")

    monkeypatch.setattr(netconf, "switch_interface", fail)

    with pytest.raises(vmjail.JailActionError, match="no bridge found"):
        vmjail.update_jail(db_session, "web1", switch="no-such-switch")


def test_update_jail_rejects_unknown_name(db_session):
    with pytest.raises(vmjail.JailActionError, match="no such jail"):
        vmjail.update_jail(db_session, "does-not-exist", switch="public")


def test_load_jail_returns_none_for_unknown_name(db_session):
    assert vmjail.load_jail(db_session, "does-not-exist") is None


def test_list_jails_sorted_by_name(db_session, monkeypatch):
    _insert_jail_row(db_session, "zeta")
    _insert_jail_row(db_session, "alpha")
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)

    names = [j.name for j in vmjail.list_jails(db_session)]

    assert names == ["alpha", "zeta"]


def test_find_jail_datastore(db_session):
    _insert_jail_row(db_session, "web1", datastore_path="/zfssd1/vms")
    assert vmjail.find_jail_datastore(db_session, "web1") == Path("/zfssd1/vms")
    assert vmjail.find_jail_datastore(db_session, "does-not-exist") is None
