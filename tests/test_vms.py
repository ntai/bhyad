from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api import vms as vms_module
from app.config import Settings
from app.db import get_session_factory
from app.main import app
from app.storage import isos
from app.vmbhyve import actions
from tests.conftest import make_token

client = TestClient(app)


@pytest.fixture
def datastore(tmp_path, monkeypatch):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    (guest_dir / "web1.conf").write_text(
        'guest="web1"\ncpu="2"\nmemory="1G"\nloader="uefi"\n'
    )
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[tmp_path])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)
    return tmp_path


def test_list_vms(datastore):
    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "name": "web1",
            "status": "stopped",
            "cpu": "2",
            "memory": "1G",
            "loader": "uefi",
            "vnc": None,
            "switches": [],
            "disks": [],
            "autostart": False,
            "datastore": str(datastore),
        }
    ]


def test_list_vms_shows_switches(datastore):
    guest_dir = datastore / "web1"
    (guest_dir / "web1.conf").write_text(
        'guest="web1"\ncpu="2"\nmemory="1G"\nloader="uefi"\n'
        'network0_type="virtio-net"\nnetwork0_switch="public"\n'
        'network1_type="virtio-net"\nnetwork1_switch="dmz"\n'
    )
    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()[0]["switches"] == ["public", "dmz"]


def test_get_vm_shows_network_detail(datastore):
    guest_dir = datastore / "web1"
    (guest_dir / "web1.conf").write_text(
        'guest="web1"\ncpu="2"\nmemory="1G"\nloader="uefi"\n'
        'network0_type="virtio-net"\nnetwork0_switch="public"\nnetwork0_mac="58:9c:fc:00:00:01"\n'
    )
    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()["networks"] == [
        {"index": 0, "type": "virtio-net", "switch": "public", "mac": "58:9c:fc:00:00:01"}
    ]


def test_get_vm_not_found(datastore):
    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms/missing", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_create_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms", json={"name": "newvm"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def _fake_create_on_disk(datastore_path, name, **kwargs):
    (datastore_path / name).mkdir()
    (datastore_path / name / f"{name}.conf").write_text('cpu="2"\nmemory="2G"\nloader="uefi"\n')


def test_create_vm(datastore, monkeypatch):
    monkeypatch.setattr(actions, "create_guest", _fake_create_on_disk)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms", json={"name": "newvm"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "newvm"


def test_create_vm_rejects_invalid_name(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms", json={"name": "../etc"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 422


def test_create_vm_conflict(datastore, monkeypatch):
    def raise_conflict(datastore_path, name, **kwargs):
        raise actions.VmActionError("create", name, "already exists")

    monkeypatch.setattr(actions, "create_guest", raise_conflict)
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms", json={"name": "web1"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


@pytest.fixture
def two_datastores(tmp_path_factory, monkeypatch):
    ds1 = tmp_path_factory.mktemp("ds1")
    ds2 = tmp_path_factory.mktemp("ds2")
    guest_dir = ds1 / "web1"
    guest_dir.mkdir()
    (guest_dir / "web1.conf").write_text('guest="web1"\ncpu="2"\nmemory="1G"\nloader="uefi"\n')
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[ds1, ds2])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)
    return ds1, ds2


def test_list_vms_aggregates_across_datastores(two_datastores):
    ds1, ds2 = two_datastores
    guest_dir = ds2 / "web2"
    guest_dir.mkdir()
    (guest_dir / "web2.conf").write_text('cpu="4"\nmemory="2G"\nloader="uefi"\n')

    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    names_and_datastores = {v["name"]: v["datastore"] for v in resp.json()}
    assert names_and_datastores == {"web1": str(ds1), "web2": str(ds2)}


def test_create_vm_in_chosen_datastore(two_datastores, monkeypatch):
    ds1, ds2 = two_datastores
    monkeypatch.setattr(actions, "create_guest", _fake_create_on_disk)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "datastore": str(ds2)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["datastore"] == str(ds2)
    assert (ds2 / "newvm").is_dir()
    assert not (ds1 / "newvm").exists()


def test_create_vm_defaults_to_first_datastore(two_datastores, monkeypatch):
    ds1, _ds2 = two_datastores
    monkeypatch.setattr(actions, "create_guest", _fake_create_on_disk)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms", json={"name": "newvm"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json()["datastore"] == str(ds1)


def test_create_vm_rejects_unconfigured_datastore(two_datastores):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "datastore": "/not/a/configured/datastore"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_create_vm_rejects_name_already_used_in_other_datastore(two_datastores):
    # "web1" already exists in ds1 — even targeting ds2 should be a conflict,
    # since guest names must be unique across every configured datastore.
    _ds1, ds2 = two_datastores
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "web1", "datastore": str(ds2)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_action_on_guest_in_second_datastore_resolves_correct_path(two_datastores, monkeypatch):
    ds1, ds2 = two_datastores
    guest_dir = ds2 / "web2"
    guest_dir.mkdir()
    (guest_dir / "web2.conf").write_text('cpu="2"\nmemory="1G"\nloader="uefi"\n')

    captured = {}
    monkeypatch.setattr(
        actions,
        "start_guest",
        lambda datastore_path, name, **kwargs: captured.update(path=datastore_path),
    )

    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web2/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert captured["path"] == ds2


def test_create_vm_with_multiple_disks(datastore, monkeypatch, tmp_path_factory):
    captured = {}
    other_dir = tmp_path_factory.mktemp("otherpool")

    def fake_create_guest(datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(datastore_path, name, **kwargs)

    monkeypatch.setattr(actions, "create_guest", fake_create_guest)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={
            "name": "newvm",
            "disks": [{"size": "10G"}, {"size": "20G", "directory": str(other_dir)}],
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert captured["disks"] == [
        {"size": "10G", "directory": None, "existing_path": None, "filename": None},
        {"size": "20G", "directory": str(other_dir), "existing_path": None, "filename": None},
    ]


def test_create_vm_accepts_unregistered_disk_directory(datastore, monkeypatch, tmp_path_factory):
    # The disk-directories registry (GET /api/disks/directories) is just a
    # list of UI suggestions now, not an allowlist — any real directory on
    # the host is accepted, registered or not.
    captured = {}
    other_dir = tmp_path_factory.mktemp("unregistered")

    def fake_create_guest(datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(datastore_path, name, **kwargs)

    monkeypatch.setattr(actions, "create_guest", fake_create_guest)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "disks": [{"size": "10G", "directory": str(other_dir)}]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert captured["disks"] == [
        {"size": "10G", "directory": str(other_dir), "existing_path": None, "filename": None}
    ]


def test_create_vm_rejects_nonexistent_disk_directory(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "disks": [{"size": "10G", "directory": "/no/such/directory"}]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_create_vm_with_existing_disk(datastore, monkeypatch, tmp_path_factory):
    captured = {}
    other_dir = tmp_path_factory.mktemp("otherpool")
    existing = other_dir / "reused.img"
    existing.write_bytes(b"x" * 10)

    def fake_create_guest(datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(datastore_path, name, **kwargs)

    monkeypatch.setattr(actions, "create_guest", fake_create_guest)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "disks": [{"existing_path": str(existing)}]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert captured["disks"] == [
        {"size": "20G", "directory": None, "existing_path": str(existing), "filename": None}
    ]


def test_create_vm_with_iso(datastore, monkeypatch, tmp_path_factory):
    captured = {}
    iso_dir = tmp_path_factory.mktemp("isos")
    iso = iso_dir / "install.iso"
    iso.write_bytes(b"x")

    def fake_create_guest(datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(datastore_path, name, **kwargs)

    monkeypatch.setattr(actions, "create_guest", fake_create_guest)

    session = get_session_factory()()
    isos.add_iso_directory(session, str(iso_dir))
    session.close()

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "iso_path": str(iso)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert captured["iso_path"] == str(iso)


def test_create_vm_rejects_unregistered_iso(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "newvm", "iso_path": "/not/registered.iso"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_update_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.patch(
        "/api/vms/web1", json={"cpu": "4"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_update_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/web1", json={"cpu": "4", "memory": "4G"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json()["cpu"] == "4"
    assert resp.json()["memory"] == "4G"


def test_update_vm_sets_autostart(datastore):
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/web1", json={"autostart": True}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert resp.json()["autostart"] is True

    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.json()[0]["autostart"] is True

    resp = client.patch(
        "/api/vms/web1", json={"autostart": False}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.json()["autostart"] is False


def test_update_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/missing", json={"cpu": "4"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_add_disk_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/disks", json={"size": "10G"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_add_disk(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks", json={"size": "10G"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_name"] == "disk0.img"


def test_add_disk_with_custom_filename(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks",
        json={"size": "10G", "filename": "data.img"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_name"] == "data.img"


def test_add_disk_accepts_unregistered_directory(datastore, tmp_path_factory):
    other_dir = tmp_path_factory.mktemp("unregistered")
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks",
        json={"size": "10G", "directory": str(other_dir)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_name"] == str(other_dir / "web1-disk0.img")


def test_add_disk_rejects_nonexistent_directory(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks",
        json={"size": "10G", "directory": "/no/such/directory"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_add_disk_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/missing/disks", json={"size": "10G"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def _fake_physical_disk(device: str, used_by: list[str] | None = None):
    from app.host import PhysicalDisk

    return PhysicalDisk(
        device=device,
        model="Test Disk",
        bus="sata",
        size_bytes=1_000_000_000,
        rotational=False,
        used_by=used_by or [],
    )


def test_attach_physical_disk_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/disks/physical",
        json={"device": "da1"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_attach_physical_disk(datastore, monkeypatch):
    monkeypatch.setattr(vms_module.host, "list_disks", lambda paths: [_fake_physical_disk("da1")])
    monkeypatch.setattr(vms_module.host, "resolve_stable_path", lambda device: f"/dev/diskid/FAKE-{device}")

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/physical",
        json={"device": "da1"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_dev"] == "custom"
    assert resp.json()["config"]["disk0_name"] == "/dev/diskid/FAKE-da1"


def test_attach_physical_disk_rejects_unknown_device(datastore, monkeypatch):
    monkeypatch.setattr(vms_module.host, "list_disks", lambda paths: [])

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/physical",
        json={"device": "ghost"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


def test_attach_physical_disk_rejects_in_use_device(datastore, monkeypatch):
    monkeypatch.setattr(
        vms_module.host, "list_disks", lambda paths: [_fake_physical_disk("da1", used_by=["zpool:zroot"])]
    )

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/physical",
        json={"device": "da1"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_attach_existing_disk_requires_operator_role(datastore, tmp_path_factory):
    disk_image = tmp_path_factory.mktemp("disks") / "reused.img"
    disk_image.write_bytes(b"x")
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/disks/existing",
        json={"path": str(disk_image)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_attach_existing_disk(datastore, tmp_path_factory):
    disk_image = tmp_path_factory.mktemp("disks") / "reused.img"
    disk_image.write_bytes(b"x" * 10)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/existing",
        json={"path": str(disk_image)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_dev"] == "custom"
    assert resp.json()["config"]["disk0_name"] == str(disk_image)


def test_attach_existing_disk_rejects_missing_file(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/existing",
        json={"path": "/no/such/disk.img"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_attach_cdrom_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/cdrom", json={"iso_path": "/x.iso"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_attach_cdrom_rejects_unregistered_iso(datastore, tmp_path):
    iso = tmp_path / "ubuntu.iso"
    iso.write_bytes(b"x")
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/cdrom", json={"iso_path": str(iso)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


def test_attach_cdrom(datastore, tmp_path):
    iso_dir = tmp_path / "isos"
    iso_dir.mkdir()
    iso = iso_dir / "ubuntu.iso"
    iso.write_bytes(b"x")
    session = get_session_factory()()
    isos.add_iso_directory(session, str(iso_dir))
    session.close()

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/cdrom", json={"iso_path": str(iso)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_type"] == "ahci-cd"


def test_attach_cdrom_boot_first(datastore, tmp_path):
    guest_dir = datastore / "web1"
    (guest_dir / "web1.conf").write_text(
        (guest_dir / "web1.conf").read_text() + 'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )
    iso_dir = tmp_path / "isos"
    iso_dir.mkdir()
    iso = iso_dir / "netboot.iso"
    iso.write_bytes(b"x")
    session = get_session_factory()()
    isos.add_iso_directory(session, str(iso_dir))
    session.close()

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/cdrom",
        json={"iso_path": str(iso), "boot_first": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    config = resp.json()["config"]
    assert config["disk1_opts"] == "bootindex=0"
    assert config["disk0_opts"] == "bootindex=1"
    assert config["disk1_name"] == str(iso)


def test_detach_disk_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.delete("/api/vms/web1/disks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_detach_disk(datastore, monkeypatch):
    captured = {}

    def fake_detach(datastore_path, name, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(actions, "detach_disk", fake_detach)
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1/disks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert captured == {"index": 0, "delete_file": False}


def test_detach_disk_with_delete_file(datastore, monkeypatch):
    captured = {}

    def fake_detach(datastore_path, name, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(actions, "detach_disk", fake_detach)
    token = make_token(["vm-operator"])
    resp = client.delete(
        "/api/vms/web1/disks/0", params={"delete_file": "true"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert captured == {"index": 0, "delete_file": True}


def test_detach_disk_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/missing/disks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_add_network_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/networks", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_add_network(datastore, monkeypatch):
    monkeypatch.setattr(actions, "add_network", lambda datastore_path, name, **kwargs: "network0")
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/networks", json={"switch": "public"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201


def test_add_network_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/missing/networks", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_remove_network_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.delete("/api/vms/web1/networks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_remove_network(datastore, monkeypatch):
    monkeypatch.setattr(actions, "remove_network", lambda datastore_path, name, **kwargs: None)
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1/networks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


def test_remove_network_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/missing/networks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_start_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post("/api/vms/web1/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_start_vm_with_operator_role(datastore, monkeypatch):
    monkeypatch.setattr(actions, "start_guest", lambda datastore_path, name, **kwargs: None)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    # start_guest is mocked to a no-op here, so the real bhyve process never
    # actually comes up — just check the response is now the guest detail
    # (not the old bare {"name", "action"} dict), vnc included once running.
    assert resp.json()["name"] == "web1"
    assert "vnc" in resp.json()


def test_start_vm_passes_wait_for_vnc(datastore, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        actions, "start_guest", lambda datastore_path, name, **kwargs: captured.update(kwargs)
    )
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/start?wait_for_vnc=true", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 202
    assert captured == {"wait_for_vnc": True}


def test_start_vm_wait_for_vnc_defaults_false(datastore, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        actions, "start_guest", lambda datastore_path, name, **kwargs: captured.update(kwargs)
    )
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert captured == {"wait_for_vnc": False}


def test_poweroff_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post("/api/vms/web1/poweroff", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_poweroff_vm_with_operator_role(datastore, monkeypatch):
    monkeypatch.setattr(actions, "force_poweroff", lambda datastore_path, name: None)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/poweroff", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert resp.json()["name"] == "web1"


def test_poweroff_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/missing/poweroff", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_poweroff_vm_maps_action_error_to_409(datastore, monkeypatch):
    def boom(datastore_path, name):
        raise actions.VmActionError("poweroff", name, "not running")

    monkeypatch.setattr(actions, "force_poweroff", boom)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/poweroff", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409


def test_restart_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post("/api/vms/web1/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_restart_vm_with_operator_role(datastore, monkeypatch):
    monkeypatch.setattr(actions, "restart_guest", lambda datastore_path, name, **kwargs: None)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert resp.json()["name"] == "web1"


def test_restart_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/missing/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_restart_vm_maps_action_error_to_409(datastore, monkeypatch):
    def boom(datastore_path, name, **kwargs):
        raise actions.VmActionError("restart", name, "guest didn't power off within 30s")

    monkeypatch.setattr(actions, "restart_guest", boom)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409


def test_restart_vm_passes_wait_for_vnc(datastore, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        actions, "restart_guest", lambda datastore_path, name, **kwargs: captured.update(kwargs)
    )
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/restart?wait_for_vnc=true", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 202
    assert captured == {"wait_for_vnc": True}


def test_start_unknown_vm_404s_before_calling_vm_cli(datastore, monkeypatch):
    called = False

    def fail_if_called(datastore_path, name):
        nonlocal called
        called = True

    monkeypatch.setattr(actions, "start_guest", fail_if_called)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/missing/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404
    assert not called


def test_delete_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_delete_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 204
    assert not (datastore / "web1").exists()


def test_delete_vm_with_disk_indexes_to_delete(datastore):
    guest_dir = datastore / "web1"
    (guest_dir / "disk0.img").write_bytes(b"x")
    actions.write_conf_value(guest_dir / "web1.conf", "disk0_type", "virtio-blk")
    actions.write_conf_value(guest_dir / "web1.conf", "disk0_name", "disk0.img")

    token = make_token(["vm-operator"])
    resp = client.delete(
        "/api/vms/web1", params={"delete_disk_indexes": [0]}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 204
    assert not guest_dir.exists()
    assert not (datastore / "web1-disk0.img").exists()


def test_delete_vm_preserves_disk_not_in_delete_indexes(datastore):
    guest_dir = datastore / "web1"
    (guest_dir / "disk0.img").write_bytes(b"x")
    actions.write_conf_value(guest_dir / "web1.conf", "disk0_type", "virtio-blk")
    actions.write_conf_value(guest_dir / "web1.conf", "disk0_name", "disk0.img")

    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 204
    assert not guest_dir.exists()
    assert (datastore / "web1-disk0.img").is_file()


def test_delete_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/missing", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_delete_vm_rejects_running(datastore, monkeypatch):
    def boom(datastore_path, name, **kwargs):
        raise actions.VmActionError("destroy", name, "guest is running — stop it first")

    monkeypatch.setattr(actions, "destroy_guest", boom)
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409


def test_delete_vm_removes_autostart_entry(datastore):
    from app.storage import settings as settings_storage
    from app.db import get_session_factory

    session_factory = get_session_factory()
    with session_factory() as session:
        settings_storage.set_autostart(session, "web1", True)
        session.commit()

    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 204

    with session_factory() as session:
        assert "web1" not in settings_storage.get_autostart_names(session)
