from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api import presets as presets_module
from app.config import CloudImagePreset
from app.db import get_session_factory
from app.main import app
from app.storage import cloud_images
from app.vmbhyve import actions
from tests.conftest import insert_guest, make_token

client = TestClient(app)


@pytest.fixture
def session():
    factory = get_session_factory()
    s = factory()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def preset_settings(tmp_path, monkeypatch):
    preset = CloudImagePreset(
        id="ubuntu-24.04",
        label="Ubuntu 24.04 LTS",
        os_family="ubuntu",
        url="https://example.com/ubuntu-24.04.img",
        filename="ubuntu-24.04.img",
        disk_size="20G",
    )
    fake_settings = dataclasses.replace(
        auth._settings, datastore_paths=[tmp_path], cloud_image_presets=[preset]
    )
    monkeypatch.setattr(presets_module, "get_settings", lambda: fake_settings)
    return fake_settings


def test_api_list_presets_shows_cached_state(preset_settings):
    token = make_token(["vm-viewer"])

    resp = client.get("/api/presets", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [
        {"id": "ubuntu-24.04", "label": "Ubuntu 24.04 LTS", "os_family": "ubuntu", "cached": False}
    ]

    raw = cloud_images.raw_path(preset_settings, "ubuntu-24.04")
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"x")

    resp = client.get("/api/presets", headers={"Authorization": f"Bearer {token}"})
    assert resp.json()[0]["cached"] is True


def test_api_download_job_lifecycle(preset_settings, monkeypatch):
    token = make_token(["vm-operator"])
    monkeypatch.setattr(cloud_images, "run_download_job", lambda *a, **k: None)

    resp = client.post(
        "/api/presets/ubuntu-24.04/download", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "pending"
    job_id = resp.json()["id"]

    resp = client.get(
        f"/api/presets/download-jobs/{job_id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == job_id

    resp = client.get(
        "/api/presets/download-jobs/nonexistent", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def test_api_download_rejects_already_cached(preset_settings):
    raw = cloud_images.raw_path(preset_settings, "ubuntu-24.04")
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"x")
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/presets/ubuntu-24.04/download", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


def test_api_download_rejects_unknown_preset(preset_settings):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/presets/nonexistent/download", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404


def _fake_deploy(session, datastore_path, name, **kwargs):
    (datastore_path / name).mkdir()
    insert_guest(session, name, datastore_path=datastore_path, cpu=kwargs["cpu"], memory=kwargs["memory"])


def test_api_deploy_creates_and_starts_vm(preset_settings, monkeypatch):
    raw = cloud_images.raw_path(preset_settings, "ubuntu-24.04")
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"x")
    monkeypatch.setattr(actions, "deploy_preset_guest", _fake_deploy)
    start_calls = []
    monkeypatch.setattr(actions, "start_guest", lambda session, name: start_calls.append(name))
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/presets/ubuntu-24.04/deploy",
        json={"name": "web1", "ssh_authorized_key": "ssh-ed25519 AAAA"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "web1"
    assert start_calls == ["web1"]


def test_api_deploy_rejects_when_not_downloaded(preset_settings):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/presets/ubuntu-24.04/deploy",
        json={"name": "web1", "ssh_authorized_key": "ssh-ed25519 AAAA"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_api_deploy_rejects_unknown_preset(preset_settings):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/presets/nonexistent/deploy",
        json={"name": "web1", "ssh_authorized_key": "ssh-ed25519 AAAA"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


def test_api_requires_operator_for_write_endpoints(preset_settings):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/presets/ubuntu-24.04/download", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403
