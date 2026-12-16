from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import get_session_factory
from app.main import app
from app.storage import disks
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


def test_add_and_list_disk_directories(tmp_path, session):
    result = disks.add_disk_directory(session, str(tmp_path))
    assert result == [str(tmp_path)]
    assert disks.list_disk_directories(session) == [str(tmp_path)]


def test_add_disk_directory_rejects_nonexistent_path(session):
    with pytest.raises(disks.DiskStorageError, match="not a directory"):
        disks.add_disk_directory(session, "/no/such/path")


def test_add_disk_directory_is_idempotent(tmp_path, session):
    disks.add_disk_directory(session, str(tmp_path))
    disks.add_disk_directory(session, str(tmp_path))
    assert disks.list_disk_directories(session) == [str(tmp_path)]


def test_remove_disk_directory(tmp_path, session):
    disks.add_disk_directory(session, str(tmp_path))
    disks.remove_disk_directory(session, str(tmp_path))
    assert disks.list_disk_directories(session) == []


def test_api_requires_operator_for_write(tmp_path):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/disks/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_api_add_and_list(tmp_path):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/disks/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json() == [str(tmp_path)]

    resp = client.get("/api/disks/directories", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [str(tmp_path)]
