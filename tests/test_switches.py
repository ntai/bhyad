from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.vmbhyve import netconf, switches
from tests.conftest import insert_guest, make_token

client = TestClient(app)


def test_create_switch_writes_system_conf(tmp_path, monkeypatch):
    monkeypatch.setattr(switches, "_create_bridge", lambda name: "vm-test")
    monkeypatch.setattr(switches, "_run", lambda args: "")

    switch = switches.create_switch([tmp_path], "test", vlan=10, addr="10.0.0.1/24", mtu=9000)

    assert switch.bridge == "vm-test"
    conf = (tmp_path / ".config" / "system.conf").read_text()
    assert 'switch_list="test"' in conf
    assert 'type_test="standard"' in conf
    assert 'vlan_test="10"' in conf
    assert 'addr_test="10.0.0.1/24"' in conf
    assert 'mtu_test="9000"' in conf


def test_create_switch_appends_to_existing_list(tmp_path, monkeypatch):
    monkeypatch.setattr(switches, "_create_bridge", lambda name: "vm-second")
    monkeypatch.setattr(switches, "_run", lambda args: "")
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text('switch_list="first"\ntype_first="standard"\n')

    switches.create_switch([tmp_path], "second")

    conf = (tmp_path / ".config" / "system.conf").read_text()
    assert 'switch_list="first second"' in conf


def test_create_switch_rejects_duplicate(tmp_path):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text('switch_list="public"\n')
    with pytest.raises(switches.SwitchActionError, match="already exists"):
        switches.create_switch([tmp_path], "public")


def test_create_switch_rejects_bad_vlan(tmp_path):
    with pytest.raises(switches.SwitchActionError, match="vlan"):
        switches.create_switch([tmp_path], "test", vlan=5000)


def test_create_switch_rolls_back_bridge_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(switches, "_create_bridge", lambda name: "vm-test")

    def boom(args):
        raise RuntimeError("ifconfig exploded")

    monkeypatch.setattr(switches, "_run", boom)
    destroyed = []
    monkeypatch.setattr(switches, "_run_best_effort", lambda args: destroyed.append(args))

    with pytest.raises(switches.SwitchActionError, match="ifconfig exploded"):
        switches.create_switch([tmp_path], "test")

    assert destroyed == [["ifconfig", "vm-test", "destroy"]]
    assert not (tmp_path / ".config" / "system.conf").exists()


def test_destroy_switch_removes_config_and_bridge(tmp_path, db_session, monkeypatch):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text(
        'switch_list="public other"\ntype_public="standard"\nports_public="em0"\n'
    )
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    destroyed = []
    monkeypatch.setattr(switches, "_run_best_effort", lambda args: destroyed.append(args))

    switches.destroy_switch(db_session, [tmp_path], "public")

    conf = (tmp_path / ".config" / "system.conf").read_text()
    assert 'switch_list="other"' in conf
    assert "type_public" not in conf
    assert "ports_public" not in conf
    assert ["ifconfig", "vm-public", "destroy"] in destroyed


def test_destroy_switch_blocked_when_guest_uses_it(tmp_path, db_session):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text('switch_list="public"\n')
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session, "web1", datastore_path=tmp_path, networks=[{"type": "virtio-net", "switch": "public"}]
    )

    with pytest.raises(switches.SwitchActionError, match="in use by guest"):
        switches.destroy_switch(db_session, [tmp_path], "public")


def test_destroy_switch_missing_raises(tmp_path, db_session):
    with pytest.raises(switches.SwitchActionError, match="does not exist"):
        switches.destroy_switch(db_session, [tmp_path], "ghost")


def test_add_port(tmp_path, db_session, monkeypatch):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text('switch_list="public"\ntype_public="standard"\n')
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    calls = []
    monkeypatch.setattr(switches, "_run", lambda args: calls.append(args) or "")

    switch = switches.add_port(db_session, [tmp_path], "public", port="em0")

    assert switch.ports == ["em0"]
    assert ["ifconfig", "vm-public", "addm", "em0"] in calls
    conf = (tmp_path / ".config" / "system.conf").read_text()
    assert 'ports_public="em0"' in conf


def test_add_port_rejects_duplicate(tmp_path, db_session, monkeypatch):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text(
        'switch_list="public"\nports_public="em0"\n'
    )
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")

    with pytest.raises(switches.SwitchActionError, match="already a member"):
        switches.add_port(db_session, [tmp_path], "public", port="em0")


def test_remove_port(tmp_path, db_session, monkeypatch):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text(
        'switch_list="public"\nports_public="em0 em1"\n'
    )
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    deleted = []
    monkeypatch.setattr(switches, "_run_best_effort", lambda args: deleted.append(args))

    switch = switches.remove_port(db_session, [tmp_path], "public", port="em0")

    assert switch.ports == ["em1"]
    assert ["ifconfig", "vm-public", "deletem", "em0"] in deleted


def test_list_switches(tmp_path, db_session, monkeypatch):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text(
        'switch_list="public"\ntype_public="standard"\nports_public="em0"\nvlan_public="10"\n'
    )
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")

    result = switches.list_switches(db_session, [tmp_path])

    assert len(result) == 1
    assert result[0].name == "public"
    assert result[0].bridge == "vm-public"
    assert result[0].ports == ["em0"]
    assert result[0].vlan == 10


def test_list_switches_reports_in_use_by(tmp_path, db_session, monkeypatch):
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "system.conf").write_text('switch_list="public"\n')
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session, "web1", datastore_path=tmp_path, networks=[{"type": "virtio-net", "switch": "public"}]
    )

    result = switches.list_switches(db_session, [tmp_path])

    assert result[0].in_use_by == ["web1"]


def test_api_requires_operator_for_create():
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/switches", json={"name": "test"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_api_create_and_list(monkeypatch, tmp_path):
    import dataclasses

    from app import auth
    from app.api import switches as switches_api

    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[tmp_path])
    monkeypatch.setattr(switches_api, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(switches, "_create_bridge", lambda name: "vm-test")
    monkeypatch.setattr(switches, "_run", lambda args: "")

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/switches", json={"name": "test"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "test"

    resp = client.get("/api/switches", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert [s["name"] for s in resp.json()] == ["test"]


class TestEnsureSwitches:
    def test_skips_a_switch_whose_bridge_already_exists(self, tmp_path, monkeypatch):
        (tmp_path / ".config").mkdir()
        (tmp_path / ".config" / "system.conf").write_text(
            'switch_list="public"\ntype_public="standard"\nports_public="em0"\n'
        )
        monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
        calls = []
        monkeypatch.setattr(switches, "_create_bridge", lambda name: calls.append(name) or "vm-public")

        switches.ensure_switches([tmp_path])

        assert calls == []

    def test_recreates_a_missing_bridge_and_its_ports(self, tmp_path, monkeypatch):
        (tmp_path / ".config").mkdir()
        (tmp_path / ".config" / "system.conf").write_text(
            'switch_list="public"\ntype_public="standard"\nports_public="em0"\n'
            'addr_public="10.0.0.1/24"\nmtu_public="9000"\n'
        )
        monkeypatch.setattr(netconf, "switch_interface", _raise_network_error)
        monkeypatch.setattr(switches, "_create_bridge", lambda name: "vm-public")
        run_calls = []
        monkeypatch.setattr(switches, "_run", lambda args: run_calls.append(args) or "")
        monkeypatch.setattr(switches, "_run_best_effort", lambda args: None)
        member_calls = []
        monkeypatch.setattr(
            switches,
            "_add_member",
            lambda bridge, port, *, vlan, mtu: member_calls.append((bridge, port, vlan, mtu)),
        )

        switches.ensure_switches([tmp_path])

        assert ["ifconfig", "vm-public", "group", netconf.viid_group("public")] in run_calls
        assert ["ifconfig", "vm-public", "inet", "10.0.0.1/24"] in run_calls
        assert ["ifconfig", "vm-public", "mtu", "9000"] in run_calls
        assert member_calls == [("vm-public", "em0", None, "9000")]

    def test_one_switch_failing_does_not_block_the_rest(self, tmp_path, monkeypatch, capsys):
        (tmp_path / ".config").mkdir()
        (tmp_path / ".config" / "system.conf").write_text(
            'switch_list="broken ok"\ntype_broken="standard"\ntype_ok="standard"\n'
        )
        monkeypatch.setattr(netconf, "switch_interface", _raise_network_error)

        def fake_create_bridge(name):
            if name == "broken":
                raise RuntimeError("ifconfig exploded")
            return "vm-ok"

        monkeypatch.setattr(switches, "_create_bridge", fake_create_bridge)
        monkeypatch.setattr(switches, "_run", lambda args: "")
        monkeypatch.setattr(switches, "_run_best_effort", lambda args: None)

        switches.ensure_switches([tmp_path])

        err = capsys.readouterr().err
        assert "broken" in err
        assert "ifconfig exploded" in err

    def test_no_switches_configured_is_a_no_op(self, tmp_path):
        switches.ensure_switches([tmp_path])


def _raise_network_error(name):
    raise netconf.NetworkError(f"no bridge found for switch {name!r}")
