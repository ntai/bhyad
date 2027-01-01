from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth
from app import config as config_module
from app.api import isos as isos_module
from app.db import get_session_factory
from app.main import app
from app.storage import isos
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


def test_add_and_list_iso_directories(tmp_path, session):
    result = isos.add_iso_directory(session, str(tmp_path))
    assert result == [str(tmp_path)]
    assert isos.list_iso_directories(session) == [str(tmp_path)]


def test_add_iso_directory_rejects_nonexistent_path(session):
    with pytest.raises(isos.IsoError, match="not a directory"):
        isos.add_iso_directory(session, "/no/such/path")


def test_add_iso_directory_is_idempotent(tmp_path, session):
    isos.add_iso_directory(session, str(tmp_path))
    isos.add_iso_directory(session, str(tmp_path))
    assert isos.list_iso_directories(session) == [str(tmp_path)]


def test_get_pxe_isos_unconfigured_returns_the_builtins():
    token = make_token(["vm-operator"])
    resp = client.get("/api/isos/pxe-isos", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert [p["filename"] for p in resp.json()] == ["netboot.xyz.iso", "ipxe.iso"]


def test_get_pxe_isos_returns_configured_values(monkeypatch):
    fake_settings = dataclasses.replace(
        auth._settings,
        pxe_isos=[
            config_module.PxeIsoConfig(
                label="netboot.xyz (menu)",
                url="https://boot.netboot.xyz/ipxe/netboot.xyz.iso",
                filename="netboot.xyz.iso",
            ),
            config_module.PxeIsoConfig(
                label="iPXE (plain PXE)", url="https://boot.ipxe.org/ipxe.iso", filename="ipxe.iso"
            ),
        ],
    )
    monkeypatch.setattr(isos_module, "get_settings", lambda: fake_settings)

    token = make_token(["vm-operator"])
    resp = client.get("/api/isos/pxe-isos", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "label": "netboot.xyz (menu)",
            "url": "https://boot.netboot.xyz/ipxe/netboot.xyz.iso",
            "filename": "netboot.xyz.iso",
        },
        {"label": "iPXE (plain PXE)", "url": "https://boot.ipxe.org/ipxe.iso", "filename": "ipxe.iso"},
    ]


def test_remove_iso_directory(tmp_path, session):
    isos.add_iso_directory(session, str(tmp_path))
    isos.remove_iso_directory(session, str(tmp_path))
    assert isos.list_iso_directories(session) == []


def test_list_isos_finds_iso_files_only(tmp_path):
    (tmp_path / "ubuntu.iso").write_bytes(b"x" * 100)
    (tmp_path / "notes.txt").write_text("hi")
    (tmp_path / "sub").mkdir()

    found = isos.list_isos([str(tmp_path)])

    assert [f.name for f in found] == ["ubuntu.iso"]
    assert found[0].size == 100
    assert found[0].directory == str(tmp_path)


def test_delete_iso_removes_the_file(tmp_path):
    iso_path = tmp_path / "ubuntu.iso"
    iso_path.write_bytes(b"x")

    isos.delete_iso([str(tmp_path)], str(iso_path))

    assert not iso_path.exists()


def test_delete_iso_rejects_path_outside_configured_directories(tmp_path):
    iso_path = tmp_path / "ubuntu.iso"
    iso_path.write_bytes(b"x")

    with pytest.raises(isos.IsoError, match="not inside a configured ISO directory"):
        isos.delete_iso(["/some/other/dir"], str(iso_path))
    assert iso_path.exists()


def test_delete_iso_rejects_non_iso_file(tmp_path):
    (tmp_path / "isos.py").write_text("sneaky")
    with pytest.raises(isos.IsoError, match="not an ISO file"):
        isos.delete_iso([str(tmp_path)], str(tmp_path / "isos.py"))


def test_rename_iso_renames_in_place(tmp_path):
    iso_path = tmp_path / "old.iso"
    iso_path.write_bytes(b"x" * 10)

    renamed = isos.rename_iso([str(tmp_path)], str(iso_path), "new.iso")

    assert not iso_path.exists()
    assert (tmp_path / "new.iso").exists()
    assert renamed.name == "new.iso"
    assert renamed.path == str(tmp_path / "new.iso")
    assert renamed.size == 10


def test_rename_iso_rejects_path_separator_in_new_name(tmp_path):
    iso_path = tmp_path / "old.iso"
    iso_path.write_bytes(b"x")
    with pytest.raises(isos.IsoError, match="invalid filename"):
        isos.rename_iso([str(tmp_path)], str(iso_path), "sub/new.iso")


def test_rename_iso_rejects_non_iso_new_name(tmp_path):
    iso_path = tmp_path / "old.iso"
    iso_path.write_bytes(b"x")
    with pytest.raises(isos.IsoError, match=r"\.iso"):
        isos.rename_iso([str(tmp_path)], str(iso_path), "new.txt")


def test_rename_iso_rejects_a_known_pxe_iso(tmp_path, monkeypatch):
    iso_path = tmp_path / "netboot.xyz.iso"
    iso_path.write_bytes(b"x")
    fake_settings = dataclasses.replace(
        config_module.get_settings(),
        pxe_isos=[
            config_module.PxeIsoConfig(
                label="netboot.xyz (menu)", url="https://boot.netboot.xyz/ipxe/netboot.xyz.iso",
                filename="netboot.xyz.iso",
            )
        ],
    )
    monkeypatch.setattr(isos, "get_settings", lambda: fake_settings)

    with pytest.raises(isos.IsoError, match="known PXE ISO"):
        isos.rename_iso([str(tmp_path)], str(iso_path), "renamed.iso")
    assert iso_path.exists()


def test_rename_iso_rejects_existing_target(tmp_path):
    iso_path = tmp_path / "old.iso"
    iso_path.write_bytes(b"x")
    (tmp_path / "new.iso").write_bytes(b"y")
    with pytest.raises(isos.IsoError, match="already exists"):
        isos.rename_iso([str(tmp_path)], str(iso_path), "new.iso")


def test_create_download_job_rejects_unknown_directory(session):
    with pytest.raises(isos.IsoError, match="not a configured"):
        isos.create_download_job(session, url="https://example.com/x.iso", directory="/nope", filename="x.iso")


def test_create_download_job_rejects_bad_filename(tmp_path, session):
    isos.add_iso_directory(session, str(tmp_path))
    with pytest.raises(isos.IsoError, match="invalid filename"):
        isos.create_download_job(
            session, url="https://example.com/x.iso", directory=str(tmp_path), filename="../x.iso"
        )


def test_create_download_job_rejects_existing_file(tmp_path, session):
    isos.add_iso_directory(session, str(tmp_path))
    (tmp_path / "x.iso").write_bytes(b"x")
    with pytest.raises(isos.IsoError, match="already exists"):
        isos.create_download_job(
            session, url="https://example.com/x.iso", directory=str(tmp_path), filename="x.iso"
        )


def test_run_download_job_writes_file_and_marks_done(tmp_path, session, monkeypatch):
    isos.add_iso_directory(session, str(tmp_path))
    job = isos.create_download_job(
        session, url="https://example.com/x.iso", directory=str(tmp_path), filename="x.iso"
    )

    class FakeResponse:
        headers = {"content-length": "4"}

        def raise_for_status(self):
            pass

        def iter_bytes(self, chunk_size):
            yield b"data"

    class FakeStream:
        def __enter__(self):
            return FakeResponse()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(isos.httpx, "stream", lambda *a, **k: FakeStream())

    isos.run_download_job(get_session_factory(), job.id)

    assert (tmp_path / "x.iso").read_bytes() == b"data"
    assert not (tmp_path / "x.iso.part").exists()
    session.expire_all()
    refreshed = isos.get_job(session, job.id)
    assert refreshed.status == "done"
    assert refreshed.bytes_downloaded == 4


def test_run_download_job_marks_error_on_failure(tmp_path, session, monkeypatch):
    isos.add_iso_directory(session, str(tmp_path))
    job = isos.create_download_job(
        session, url="https://example.com/x.iso", directory=str(tmp_path), filename="x.iso"
    )

    def boom(*a, **k):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(isos.httpx, "stream", boom)

    isos.run_download_job(get_session_factory(), job.id)

    assert not (tmp_path / "x.iso").exists()
    assert not (tmp_path / "x.iso.part").exists()
    session.expire_all()
    refreshed = isos.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "connection reset" in refreshed.error


def test_api_requires_operator_for_write_endpoints(tmp_path):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/isos/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_api_add_and_list_directories_and_isos(tmp_path):
    (tmp_path / "freebsd.iso").write_bytes(b"x" * 10)
    token = make_token(["vm-operator"])

    resp = client.post(
        "/api/isos/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 201
    assert resp.json() == [str(tmp_path)]

    resp = client.get("/api/isos", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == [
        {"name": "freebsd.iso", "directory": str(tmp_path), "path": str(tmp_path / "freebsd.iso"), "size": 10}
    ]


def test_api_download_iso_file(tmp_path):
    (tmp_path / "freebsd.iso").write_bytes(b"x" * 10)
    token = make_token(["vm-operator"])
    client.post(
        "/api/isos/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )

    resp = client.get(
        "/api/isos/file", params={"path": str(tmp_path / "freebsd.iso")}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert resp.content == b"x" * 10
    assert 'filename="freebsd.iso"' in resp.headers["content-disposition"]


def test_api_download_iso_file_outside_configured_directory_is_409(tmp_path):
    (tmp_path / "freebsd.iso").write_bytes(b"x")
    token = make_token(["vm-operator"])
    resp = client.get(
        "/api/isos/file", params={"path": str(tmp_path / "freebsd.iso")}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 409


def test_api_delete_iso(tmp_path):
    (tmp_path / "freebsd.iso").write_bytes(b"x")
    token = make_token(["vm-operator"])
    client.post(
        "/api/isos/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )

    resp = client.request(
        "DELETE",
        "/api/isos",
        json={"path": str(tmp_path / "freebsd.iso")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 204
    assert not (tmp_path / "freebsd.iso").exists()


def test_api_delete_iso_requires_operator_role(tmp_path):
    (tmp_path / "freebsd.iso").write_bytes(b"x")
    token = make_token(["vm-viewer"])
    resp = client.request(
        "DELETE",
        "/api/isos",
        json={"path": str(tmp_path / "freebsd.iso")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_api_delete_iso_outside_configured_directory_is_409(tmp_path):
    (tmp_path / "freebsd.iso").write_bytes(b"x")
    token = make_token(["vm-operator"])
    resp = client.request(
        "DELETE",
        "/api/isos",
        json={"path": str(tmp_path / "freebsd.iso")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 409
    assert (tmp_path / "freebsd.iso").exists()


def test_api_rename_iso(tmp_path):
    (tmp_path / "old.iso").write_bytes(b"x" * 5)
    token = make_token(["vm-operator"])
    client.post(
        "/api/isos/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )

    resp = client.patch(
        "/api/isos",
        json={"path": str(tmp_path / "old.iso"), "new_name": "new.iso"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "name": "new.iso",
        "directory": str(tmp_path),
        "path": str(tmp_path / "new.iso"),
        "size": 5,
    }
    assert (tmp_path / "new.iso").exists()
    assert not (tmp_path / "old.iso").exists()


def test_api_rename_iso_requires_operator_role(tmp_path):
    (tmp_path / "old.iso").write_bytes(b"x")
    token = make_token(["vm-viewer"])
    resp = client.patch(
        "/api/isos",
        json={"path": str(tmp_path / "old.iso"), "new_name": "new.iso"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_api_download_job_lifecycle(tmp_path, monkeypatch):
    token = make_token(["vm-operator"])
    client.post(
        "/api/isos/directories", json={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )

    # BackgroundTasks run after the response in TestClient too; stub the
    # worker so this test doesn't need a real network call.
    monkeypatch.setattr(isos, "run_download_job", lambda *a, **k: None)

    resp = client.post(
        "/api/isos/download",
        json={"url": "https://example.com/x.iso", "directory": str(tmp_path), "filename": "x.iso"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    job_id = resp.json()["id"]
    assert resp.json()["status"] == "pending"

    resp = client.get(f"/api/isos/download-jobs/{job_id}", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()["id"] == job_id

    resp = client.get("/api/isos/download-jobs/nonexistent", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 404
