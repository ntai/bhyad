from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api import vms as vms_module
from app.config import Settings
from app.main import app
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
    fake_settings = dataclasses.replace(auth._settings, default_datastore=tmp_path)
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)
    return tmp_path


def test_list_vms(datastore):
    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [
        {"name": "web1", "status": "stopped", "cpu": "2", "memory": "1G", "loader": "uefi"}
    ]


def test_get_vm_not_found(datastore):
    token = make_token(["vm-viewer"])
    resp = client.get("/api/vms/missing", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404


def test_start_vm_requires_operator_role(datastore):
    token = make_token(["vm-viewer"])
    resp = client.post("/api/vms/web1/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_start_vm_with_operator_role(datastore, monkeypatch):
    monkeypatch.setattr(actions, "start_guest", lambda datastore_path, name: None)
    token = make_token(["vm-operator"])
    resp = client.post("/api/vms/web1/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 202
    assert resp.json() == {"name": "web1", "action": "start"}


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
