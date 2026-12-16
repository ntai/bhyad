from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import get_session_factory
from app.main import app
from app.storage import settings as settings_storage
from tests.conftest import make_token

client = TestClient(app)


@pytest.fixture
def session():
    factory = get_session_factory()
    s = factory()
    try:
        yield s
    finally:
        s.close()


def test_get_and_set_setting(session):
    assert settings_storage.get_setting(session, "vm_dir") is None
    settings_storage.set_setting(session, "vm_dir", "/vm")
    assert settings_storage.get_setting(session, "vm_dir") == "/vm"
    settings_storage.set_setting(session, "vm_dir", "/other")
    assert settings_storage.get_setting(session, "vm_dir") == "/other"


def test_autostart_add_and_remove(session):
    assert settings_storage.get_autostart_names(session) == []
    settings_storage.set_autostart(session, "web1", True)
    settings_storage.set_autostart(session, "web2", True)
    assert settings_storage.get_autostart_names(session) == ["web1", "web2"]
    settings_storage.set_autostart(session, "web1", False)
    assert settings_storage.get_autostart_names(session) == ["web2"]


def test_autostart_enable_idempotent(session):
    settings_storage.set_autostart(session, "web1", True)
    settings_storage.set_autostart(session, "web1", True)
    assert settings_storage.get_autostart_names(session) == ["web1"]


def test_import_from_rc_conf_requires_vm_dir(session, monkeypatch):
    monkeypatch.setattr(settings_storage, "_sysrc_get", lambda name: None)
    with pytest.raises(settings_storage.SettingsError, match="vm_dir is not set"):
        settings_storage.import_from_rc_conf(session)


def test_import_from_rc_conf(session, monkeypatch):
    monkeypatch.setattr(
        settings_storage, "_sysrc_get", lambda name: {"vm_dir": "/vm", "vm_list": "web1 web2"}.get(name)
    )
    result = settings_storage.import_from_rc_conf(session)
    assert result == {"vm_dir": "/vm", "vm_list": "web1 web2"}
    assert settings_storage.get_vm_dirs(session) == ["/vm"]
    assert settings_storage.get_autostart_names(session) == ["web1", "web2"]


def test_vm_dirs_add_and_remove(session):
    assert settings_storage.get_vm_dirs(session) == []
    settings_storage.add_vm_dir(session, "/vm")
    settings_storage.add_vm_dir(session, "/vm2")
    assert settings_storage.get_vm_dirs(session) == ["/vm", "/vm2"]
    settings_storage.remove_vm_dir(session, "/vm")
    assert settings_storage.get_vm_dirs(session) == ["/vm2"]


def test_vm_dirs_add_idempotent(session):
    settings_storage.add_vm_dir(session, "/vm")
    settings_storage.add_vm_dir(session, "/vm")
    assert settings_storage.get_vm_dirs(session) == ["/vm"]


def test_export_to_rc_conf_requires_vm_dir(session):
    with pytest.raises(settings_storage.SettingsError, match="vm_dir is not set"):
        settings_storage.export_to_rc_conf(session)


def test_export_to_rc_conf(session, monkeypatch):
    settings_storage.add_vm_dir(session, "/vm")
    settings_storage.set_autostart(session, "web1", True)
    calls = []
    monkeypatch.setattr(settings_storage, "_sysrc_set", lambda name, value: calls.append((name, value)))

    result = settings_storage.export_to_rc_conf(session)

    assert result == {"vm_dir": "/vm", "vm_list": "web1"}
    assert ("vm_dir", "/vm") in calls
    assert ("vm_list", "web1") in calls


def test_api_get_settings_requires_auth():
    resp = client.get("/api/settings")
    assert resp.status_code == 401


def test_api_add_vm_dir_requires_operator():
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/settings/vm_dirs", json={"spec": "/vm"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_api_add_vm_dir(tmp_path):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/settings/vm_dirs",
        json={"spec": str(tmp_path)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert str(tmp_path) in resp.json()["vm_dirs"]


def test_api_add_vm_dir_rejects_unresolvable_spec():
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/settings/vm_dirs",
        json={"spec": "zfs:nonexistent-pool/does-not-exist"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_api_remove_vm_dir(tmp_path):
    token = make_token(["vm-operator"])
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/settings/vm_dirs", json={"spec": str(tmp_path)}, headers=headers)
    client.post("/api/settings/vm_dirs", json={"spec": "/vm2"}, headers=headers)

    resp = client.request(
        "DELETE", "/api/settings/vm_dirs", json={"spec": str(tmp_path)}, headers=headers
    )
    assert resp.status_code == 200
    assert str(tmp_path) not in resp.json()["vm_dirs"]


def test_api_remove_last_vm_dir_rejected():
    token = make_token(["vm-operator"])
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/settings/vm_dirs", json={"spec": "/only-one"}, headers=headers)

    resp = client.request(
        "DELETE", "/api/settings/vm_dirs", json={"spec": "/only-one"}, headers=headers
    )
    assert resp.status_code == 409


def test_api_import_requires_operator():
    token = make_token(["vm-viewer"])
    resp = client.post("/api/settings/import", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_api_import_failure_maps_to_409(monkeypatch):
    def boom(session):
        raise settings_storage.SettingsError("vm_dir is not set in /etc/rc.conf — nothing to import")

    monkeypatch.setattr(settings_storage, "import_from_rc_conf", boom)
    token = make_token(["vm-operator"])
    resp = client.post("/api/settings/import", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409


def test_api_export_failure_maps_to_409(monkeypatch):
    def boom(session):
        raise settings_storage.SettingsError("vm_dir is not set in the database — nothing to export")

    monkeypatch.setattr(settings_storage, "export_to_rc_conf", boom)
    token = make_token(["vm-operator"])
    resp = client.post("/api/settings/export", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 409
