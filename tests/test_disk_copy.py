from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api import vms as vms_module
from app.db import get_session_factory
from app.main import app
from app.storage import disk_copy
from app.storage import disks as disks_storage
from app.storage import settings as settings_storage
from app.vmbhyve import guest as guest_module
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


@pytest.fixture
def guest(tmp_path):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    (guest_dir / "disk0.img").write_bytes(b"x" * 1024)
    (guest_dir / "web1.conf").write_text(
        'cpu="2"\nmemory="1G"\ndisk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
    )
    return tmp_path, guest_dir


def test_create_copy_job_rejects_unregistered_destination(guest, session):
    datastore_path, _guest_dir = guest
    with pytest.raises(disk_copy.DiskCopyError, match="isn't a configured"):
        disk_copy.create_copy_job(
            session, datastore_path, "web1", 0, destination_directory="/not/registered"
        )


def test_create_copy_job_rejects_missing_disk(guest, session, tmp_path_factory):
    datastore_path, _guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))
    with pytest.raises(disk_copy.DiskCopyError, match="disk5 not found"):
        disk_copy.create_copy_job(
            session, datastore_path, "web1", 5, destination_directory=str(backup_dir)
        )


def test_create_copy_job_rejects_raw_passthrough_disk(guest, session, tmp_path_factory):
    datastore_path, guest_dir = guest
    (guest_dir / "web1.conf").write_text(
        'cpu="2"\nmemory="1G"\ndisk0_type="virtio-blk"\ndisk0_dev="custom"\ndisk0_name="/dev/da9"\n'
    )
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))
    with pytest.raises(disk_copy.DiskCopyError, match="raw passthrough"):
        disk_copy.create_copy_job(
            session, datastore_path, "web1", 0, destination_directory=str(backup_dir)
        )


def test_create_copy_job_rejects_running_vm(guest, session, monkeypatch, tmp_path_factory):
    datastore_path, _guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))
    monkeypatch.setattr(guest_module, "_is_running", lambda name: name == "web1")
    with pytest.raises(disk_copy.DiskCopyError, match="stop the VM"):
        disk_copy.create_copy_job(
            session, datastore_path, "web1", 0, destination_directory=str(backup_dir)
        )


def test_create_copy_job_rejects_existing_destination_file(guest, session, tmp_path_factory):
    datastore_path, _guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    (backup_dir / "disk0.img").write_bytes(b"already here")
    disks_storage.add_disk_directory(session, str(backup_dir))
    with pytest.raises(disk_copy.DiskCopyError, match="already exists"):
        disk_copy.create_copy_job(
            session, datastore_path, "web1", 0, destination_directory=str(backup_dir)
        )


def test_create_copy_job_accepts_vm_dir_as_destination(guest, session, tmp_path_factory):
    datastore_path, _guest_dir = guest
    other_datastore = tmp_path_factory.mktemp("other-datastore")
    settings_storage.add_vm_dir(session, str(other_datastore))

    job = disk_copy.create_copy_job(
        session, datastore_path, "web1", 0, destination_directory=str(other_datastore)
    )

    assert job.destination_path == str(other_datastore / "disk0.img")


def test_create_copy_job_accepts_custom_filename(guest, session, tmp_path_factory):
    datastore_path, _guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))

    job = disk_copy.create_copy_job(
        session,
        datastore_path,
        "web1",
        0,
        destination_directory=str(backup_dir),
        filename="web1-backup.img",
    )

    assert job.destination_path == str(backup_dir / "web1-backup.img")


def test_run_copy_job_copies_file_and_marks_done(guest, session, tmp_path_factory):
    datastore_path, guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))
    job = disk_copy.create_copy_job(
        session, datastore_path, "web1", 0, destination_directory=str(backup_dir)
    )

    disk_copy.run_copy_job(get_session_factory(), job.id)

    assert (backup_dir / "disk0.img").read_bytes() == (guest_dir / "disk0.img").read_bytes()
    assert not (backup_dir / "disk0.img.part").exists()
    session.expire_all()
    refreshed = disk_copy.get_job(session, job.id)
    assert refreshed.status == "done"
    assert refreshed.bytes_copied == 1024
    assert refreshed.total_bytes == 1024


def test_run_copy_job_marks_error_on_failure(guest, session, tmp_path_factory, monkeypatch):
    datastore_path, guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))
    job = disk_copy.create_copy_job(
        session, datastore_path, "web1", 0, destination_directory=str(backup_dir)
    )
    (guest_dir / "disk0.img").unlink()  # source vanishes before the job actually runs

    disk_copy.run_copy_job(get_session_factory(), job.id)

    assert not (backup_dir / "disk0.img").exists()
    assert not (backup_dir / "disk0.img.part").exists()
    session.expire_all()
    refreshed = disk_copy.get_job(session, job.id)
    assert refreshed.status == "error"
    assert refreshed.error


def test_api_copy_disk_requires_operator(guest, monkeypatch):
    datastore_path, _guest_dir = guest
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[datastore_path])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)

    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/vms/web1/disks/0/copy",
        json={"destination_directory": "/whatever"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_api_copy_disk_not_found_vm(guest, monkeypatch):
    datastore_path, _guest_dir = guest
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[datastore_path])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/missing/disks/0/copy",
        json={"destination_directory": "/whatever"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


def test_api_copy_disk_kicks_off_job(guest, monkeypatch, tmp_path_factory, session):
    datastore_path, guest_dir = guest
    backup_dir = tmp_path_factory.mktemp("backup")
    disks_storage.add_disk_directory(session, str(backup_dir))
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[datastore_path])
    monkeypatch.setattr(vms_module, "get_settings", lambda: fake_settings)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/vms/web1/disks/0/copy",
        json={"destination_directory": str(backup_dir)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["guest_name"] == "web1"
    assert body["disk_index"] == 0
    assert body["destination_path"] == str(backup_dir / "disk0.img")

    # BackgroundTasks runs synchronously (in-process, no event loop) under
    # TestClient once the response is sent — give it a beat, then check.
    import time

    for _ in range(50):
        session.expire_all()
        job = disk_copy.get_job(session, body["id"])
        if job.status in ("done", "error"):
            break
        time.sleep(0.05)
    assert job.status == "done"
    assert (backup_dir / "disk0.img").read_bytes() == (guest_dir / "disk0.img").read_bytes()


def test_api_get_copy_jobs_requires_auth():
    resp = client.get("/api/disks/copy-jobs")
    assert resp.status_code == 401
