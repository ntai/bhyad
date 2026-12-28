from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.db import get_session_factory
from app.main import app
from app.storage import disk_import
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


def test_api_import_disk_requires_operator(tmp_path):
    source = tmp_path / "disk.vmdk"
    source.write_bytes(b"x")
    token = make_token(["vm-viewer"])

    resp = client.post(
        "/api/disks/import",
        json={"source_path": str(source), "destination_directory": str(tmp_path)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_api_import_disk_rejects_bad_input(tmp_path):
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/disks/import",
        json={"source_path": str(tmp_path / "missing.vmdk"), "destination_directory": str(tmp_path)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409


def test_api_import_disk_kicks_off_job_and_appears_in_import_jobs(tmp_path, monkeypatch, session):
    source = tmp_path / "mymachine.vmdk"
    source.write_bytes(b"fake vmdk contents")

    def fake_qemu_img(cmd, **kwargs):
        from pathlib import Path
        import subprocess as subprocess_module

        Path(cmd[-1]).write_bytes(b"raw-image-bytes")
        return subprocess_module.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(disk_import.subprocess, "run", fake_qemu_img)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/disks/import",
        json={"source_path": str(source), "destination_directory": str(tmp_path)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["source_path"] == str(source)
    assert body["destination_path"] == str(tmp_path / "mymachine.raw")

    for _ in range(50):
        session.expire_all()
        job = disk_import.get_job(session, body["id"])
        if job.status in ("done", "error"):
            break
        time.sleep(0.05)
    assert job.status == "done"

    list_resp = client.get("/api/disks/import-jobs", headers={"Authorization": f"Bearer {token}"})
    assert list_resp.status_code == 200
    assert any(j["id"] == body["id"] and j["status"] == "done" for j in list_resp.json())


def test_api_get_import_jobs_requires_auth():
    resp = client.get("/api/disks/import-jobs")
    assert resp.status_code == 401
