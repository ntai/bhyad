from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api import vms as vms_module
from app.db import get_session_factory
from app.models import GuestDisk, GuestNetwork, GuestRecord
from app.main import app
from app.storage import guests as storage_guests
from app.storage import isos
from app.vmbhyve import actions
from tests.conftest import insert_guest, make_token

client = TestClient(app)


@pytest.fixture
def datastore(tmp_path, monkeypatch, db_session):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(db_session, "web1", datastore_path=tmp_path)
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[tmp_path])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)
    return tmp_path


def test_list_vms(datastore):
    token = make_token(["vm-operator"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "name": "web1",
            "status": "stopped",
            "cpu": "2",
            "cpu_percent": None,
            "memory": "1G",
            "loader": "uefi",
            "vnc": None,
            "switches": [],
            "disks": [],
            "autostart": False,
            "datastore": str(datastore),
        }
    ]


def test_list_vms_shows_switches(datastore, db_session):
    db_session.add_all(
        [
            GuestNetwork(guest_name="web1", network_index=0, type="virtio-net", switch="public"),
            GuestNetwork(guest_name="web1", network_index=1, type="virtio-net", switch="dmz"),
        ]
    )
    db_session.commit()
    token = make_token(["vm-operator"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()[0]["switches"] == ["public", "dmz"]


def test_get_vm_shows_network_detail(datastore, db_session):
    db_session.add(
        GuestNetwork(
            guest_name="web1", network_index=0, type="virtio-net", switch="public", mac="58:9c:fc:00:00:01"
        )
    )
    db_session.commit()
    token = make_token(["vm-operator"])
    resp = client.get("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()["networks"] == [
        {
            "index": 0,
            "type": "virtio-net",
            "switch": "public",
            "mac": "58:9c:fc:00:00:01",
            "reported_ip": None,
        }
    ]


def test_get_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.get("/api/vms/missing", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_create_vm_requires_operator_role(datastore):
    token = make_token([])
    resp = client.post(
        "/api/vms", json={"name": "newvm"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def _fake_create_on_disk(session, datastore_path, name, **kwargs):
    (datastore_path / name).mkdir()
    insert_guest(session, name, datastore_path=datastore_path, cpu="2", memory="2G")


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
    def raise_conflict(session, datastore_path, name, **kwargs):
        raise actions.VmActionError("create", name, "already exists")

    monkeypatch.setattr(actions, "create_guest", raise_conflict)
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms", json={"name": "web1"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


@pytest.fixture
def two_datastores(tmp_path_factory, monkeypatch, db_session):
    ds1 = tmp_path_factory.mktemp("ds1")
    ds2 = tmp_path_factory.mktemp("ds2")
    guest_dir = ds1 / "web1"
    guest_dir.mkdir()
    insert_guest(db_session, "web1", datastore_path=ds1)
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[ds1, ds2])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)
    return ds1, ds2


def test_list_vms_aggregates_across_datastores(two_datastores, db_session):
    ds1, ds2 = two_datastores
    guest_dir = ds2 / "web2"
    guest_dir.mkdir()
    insert_guest(db_session, "web2", datastore_path=ds2, cpu="4", memory="2G")

    token = make_token(["vm-operator"])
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
    # since guest names are globally unique (the guests table's own
    # primary key).
    _ds1, ds2 = two_datastores
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms",
        json={"name": "web1", "datastore": str(ds2)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_action_on_guest_in_second_datastore_resolves_correct_path(two_datastores, db_session, monkeypatch):
    ds1, ds2 = two_datastores
    guest_dir = ds2 / "web2"
    guest_dir.mkdir()
    insert_guest(db_session, "web2", datastore_path=ds2)

    captured = {}
    monkeypatch.setattr(
        actions, "start_guest", lambda session, name, **kwargs: captured.update(name=name)
    )

    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web2/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert captured["name"] == "web2"


def test_create_vm_with_multiple_disks(datastore, monkeypatch, tmp_path_factory):
    captured = {}
    other_dir = tmp_path_factory.mktemp("otherpool")

    def fake_create_guest(session, datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(session, datastore_path, name, **kwargs)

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

    def fake_create_guest(session, datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(session, datastore_path, name, **kwargs)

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

    def fake_create_guest(session, datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(session, datastore_path, name, **kwargs)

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

    def fake_create_guest(session, datastore_path, name, **kwargs):
        captured.update(kwargs)
        _fake_create_on_disk(session, datastore_path, name, **kwargs)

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


def test_update_vm_sets_graphics_resolution(tmp_path, monkeypatch, db_session):
    # graphics_res only surfaces in the read model (and so the API
    # response) once graphics_enabled is set — see guest.to_config_dict —
    # so this needs its own guest rather than the shared `datastore`
    # fixture's graphics-disabled "web1".
    guest_dir = tmp_path / "gfxvm"
    guest_dir.mkdir()
    insert_guest(db_session, "gfxvm", datastore_path=tmp_path, graphics_enabled=True)
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[tmp_path])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)

    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/gfxvm", json={"graphics_res": "1280x1024"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert resp.json()["graphics_res"] == "1280x1024"


def test_update_vm_rejects_unsupported_graphics_resolution(datastore):
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/web1", json={"graphics_res": "4096x2160"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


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
    monkeypatch.setattr(vms_module.host, "list_disks", lambda session: [_fake_physical_disk("da1")])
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
    monkeypatch.setattr(vms_module.host, "list_disks", lambda session: [])

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/physical",
        json={"device": "ghost"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


def test_attach_physical_disk_rejects_in_use_device(datastore, monkeypatch):
    monkeypatch.setattr(
        vms_module.host, "list_disks", lambda session: [_fake_physical_disk("da1", used_by=["zpool:zroot"])]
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


def test_attach_existing_disk_is_cdrom_inside_guest_dir(datastore):
    seed_path = datastore / "web1" / "seed.iso"
    seed_path.write_bytes(b"fake-iso")
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/vms/web1/disks/existing",
        json={"path": str(seed_path), "is_cdrom": True},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_type"] == "ahci-cd"
    assert resp.json()["config"]["disk0_dev"] == "file"
    assert resp.json()["config"]["disk0_name"] == "seed.iso"


def test_attach_existing_disk_rejects_missing_file(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/existing",
        json={"path": "/no/such/disk.img"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_reattach_seed_iso_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/disks/reattach-seed-iso", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_reattach_seed_iso(datastore):
    (datastore / "web1" / "seed.iso").write_bytes(b"fake-iso")
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/vms/web1/disks/reattach-seed-iso", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 201
    assert resp.json()["config"]["disk0_type"] == "ahci-cd"
    assert resp.json()["config"]["disk0_name"] == "seed.iso"


def test_reattach_seed_iso_rejects_missing_file(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/reattach-seed-iso", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


def test_reattach_seed_iso_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/missing/disks/reattach-seed-iso", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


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


def test_attach_cdrom_boot_first(datastore, db_session, tmp_path):
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()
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

    def fake_detach(session, name, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(actions, "detach_disk", fake_detach)
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1/disks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert captured == {"index": 0, "delete_file": False}


def test_detach_disk_with_delete_file(datastore, monkeypatch):
    captured = {}

    def fake_detach(session, name, **kwargs):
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


def test_update_disk_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.patch(
        "/api/vms/web1/disks/0", json={"type": "ahci-hd"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_update_disk(datastore, monkeypatch):
    captured = {}

    def fake_update(session, name, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(actions, "update_disk_type", fake_update)
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/web1/disks/0", json={"type": "ahci-hd"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert captured == {"index": 0, "disk_type": "ahci-hd"}


def test_update_disk_conflict_surfaces_as_409(datastore, monkeypatch):
    def fake_update(session, name, **kwargs):
        raise actions.VmActionError("update-disk", name, "disk0 is a CD-ROM, not a changeable disk type")

    monkeypatch.setattr(actions, "update_disk_type", fake_update)
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/web1/disks/0", json={"type": "ahci-hd"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


def test_update_disk_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.patch(
        "/api/vms/missing/disks/0", json={"type": "ahci-hd"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_convert_to_dataset_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/convert-to-dataset", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_convert_to_dataset(datastore, monkeypatch):
    captured = []

    def fake_convert(session, name):
        captured.append(name)

    monkeypatch.setattr(actions, "convert_guest_to_dataset", fake_convert)
    monkeypatch.setattr(
        actions, "snapshot_info", lambda session, name: (True, [], [])
    )
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/convert-to-dataset", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"supported": True, "snapshots": [], "uncovered_disks": []}
    assert captured == ["web1"]


def test_convert_to_dataset_conflict_surfaces_as_409(datastore, monkeypatch):
    def fake_convert(session, name):
        raise actions.VmActionError("convert-to-dataset", name, "guest is running — stop it first")

    monkeypatch.setattr(actions, "convert_guest_to_dataset", fake_convert)
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/convert-to-dataset", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


def test_convert_to_dataset_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/missing/convert-to-dataset", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_add_network_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/networks", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_add_network(datastore, monkeypatch):
    monkeypatch.setattr(actions, "add_network", lambda session, name, **kwargs: "network0")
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
    monkeypatch.setattr(actions, "remove_network", lambda session, name, **kwargs: None)
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1/networks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200


def test_remove_network_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/missing/networks/0", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_locate_network_ip_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/networks/0/locate-ip", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_locate_network_ip_not_found_vm(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/missing/networks/0/locate-ip", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_locate_network_ip_not_found_index(datastore):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/networks/0/locate-ip", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_locate_network_ip_returns_none_without_switch_or_mac(datastore, db_session):
    db_session.add(GuestNetwork(guest_name="web1", network_index=0, type="virtio-net"))
    db_session.commit()
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/vms/web1/networks/0/locate-ip", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 200
    assert resp.json() == {"ip": None}


def test_locate_network_ip_calls_netconf(datastore, db_session, monkeypatch):
    db_session.add(
        GuestNetwork(
            guest_name="web1", network_index=0, type="virtio-net", switch="public", mac="58:9c:fc:00:00:01"
        )
    )
    db_session.commit()
    calls = []
    monkeypatch.setattr(
        vms_module.netconf,
        "locate_ip_by_mac",
        lambda switch, mac: calls.append((switch, mac)) or "192.168.10.50",
    )
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/vms/web1/networks/0/locate-ip", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 200
    assert resp.json() == {"ip": "192.168.10.50"}
    assert calls == [("public", "58:9c:fc:00:00:01")]


def test_start_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post("/api/vms/web1/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_start_vm_with_operator_role(datastore, monkeypatch):
    monkeypatch.setattr(actions, "start_guest", lambda session, name, **kwargs: None)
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
        actions, "start_guest", lambda session, name, **kwargs: captured.update(kwargs)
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
        actions, "start_guest", lambda session, name, **kwargs: captured.update(kwargs)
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
    monkeypatch.setattr(actions, "force_poweroff", lambda session, name: None)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/poweroff", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert resp.json()["name"] == "web1"


def test_poweroff_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/missing/poweroff", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_poweroff_vm_maps_action_error_to_409(datastore, monkeypatch):
    def boom(session, name):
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
    monkeypatch.setattr(actions, "restart_guest", lambda session, name, **kwargs: None)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert resp.json()["name"] == "web1"


def test_restart_vm_not_found(datastore):
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/missing/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_restart_vm_maps_action_error_to_409(datastore, monkeypatch):
    def boom(session, name, **kwargs):
        raise actions.VmActionError("restart", name, "guest didn't power off within 30s")

    monkeypatch.setattr(actions, "restart_guest", boom)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/restart", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409


def test_restart_vm_passes_wait_for_vnc(datastore, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        actions, "restart_guest", lambda session, name, **kwargs: captured.update(kwargs)
    )
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/restart?wait_for_vnc=true", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 202
    assert captured == {"wait_for_vnc": True}


def test_start_unknown_vm_404s_before_calling_vm_cli(datastore, monkeypatch):
    called = False

    def fail_if_called(session, name):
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


def test_delete_vm_with_disk_indexes_to_delete(datastore, db_session):
    guest_dir = datastore / "web1"
    (guest_dir / "disk0.img").write_bytes(b"x")
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

    token = make_token(["vm-operator"])
    resp = client.delete(
        "/api/vms/web1", params={"delete_disk_indexes": [0]}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 204
    assert not guest_dir.exists()
    assert not (datastore / "web1-disk0.img").exists()


def test_delete_vm_preserves_disk_not_in_delete_indexes(datastore, db_session):
    guest_dir = datastore / "web1"
    (guest_dir / "disk0.img").write_bytes(b"x")
    db_session.add(GuestDisk(guest_name="web1", disk_index=0, type="virtio-blk", dev="file", name="disk0.img"))
    db_session.commit()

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
    def boom(session, name, **kwargs):
        raise actions.VmActionError("destroy", name, "guest is running — stop it first")

    monkeypatch.setattr(actions, "destroy_guest", boom)
    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409


def test_delete_vm_removes_autostart_entry(datastore, db_session):
    storage_guests.set_autostart(db_session, "web1", True)

    token = make_token(["vm-operator"])
    resp = client.delete("/api/vms/web1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 204

    assert "web1" not in storage_guests.list_autostart_names(db_session)


def test_phone_home_needs_no_authorization_header(datastore, db_session):
    row = storage_guests.get_guest(db_session, "web1")
    row.phone_home_token = "secrettok"
    db_session.commit()

    resp = client.post(
        "/api/vms/web1/phone-home", params={"token": "secrettok", "mac": "58:9c:fc:00:00:01", "ip": "1.2.3.4"}
    )

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_phone_home_updates_matching_network(datastore, db_session):
    db_session.add(
        GuestNetwork(guest_name="web1", network_index=0, type="virtio-net", mac="58:9c:fc:00:00:01")
    )
    row = storage_guests.get_guest(db_session, "web1")
    row.phone_home_token = "secrettok"
    db_session.commit()

    resp = client.post(
        "/api/vms/web1/phone-home",
        params={"token": "secrettok", "mac": "58:9c:fc:00:00:01", "ip": "192.168.10.50"},
    )

    assert resp.status_code == 200
    db_session.expire_all()
    net = storage_guests.list_networks(db_session, "web1")[0]
    assert net.reported_ip == "192.168.10.50"


def test_phone_home_wrong_token_rejected(datastore, db_session):
    row = storage_guests.get_guest(db_session, "web1")
    row.phone_home_token = "secrettok"
    db_session.commit()

    resp = client.post(
        "/api/vms/web1/phone-home", params={"token": "wrong", "mac": "58:9c:fc:00:00:01", "ip": "1.2.3.4"}
    )

    assert resp.status_code == 403


def test_phone_home_no_token_configured_rejected(datastore, db_session):
    resp = client.post(
        "/api/vms/web1/phone-home", params={"token": "anything", "mac": "58:9c:fc:00:00:01", "ip": "1.2.3.4"}
    )

    assert resp.status_code == 403


def test_phone_home_unknown_guest_404(datastore):
    resp = client.post(
        "/api/vms/missing/phone-home", params={"token": "x", "mac": "58:9c:fc:00:00:01", "ip": "1.2.3.4"}
    )

    assert resp.status_code == 404


def test_phone_home_unmatched_mac_is_a_noop(datastore, db_session):
    db_session.add(
        GuestNetwork(guest_name="web1", network_index=0, type="virtio-net", mac="58:9c:fc:00:00:01")
    )
    row = storage_guests.get_guest(db_session, "web1")
    row.phone_home_token = "secrettok"
    db_session.commit()

    resp = client.post(
        "/api/vms/web1/phone-home",
        params={"token": "secrettok", "mac": "aa:bb:cc:dd:ee:ff", "ip": "192.168.10.50"},
    )

    assert resp.status_code == 200
    db_session.expire_all()
    net = storage_guests.list_networks(db_session, "web1")[0]
    assert net.reported_ip is None
