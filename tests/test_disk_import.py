from __future__ import annotations

import subprocess as subprocess_module
import tarfile
from pathlib import Path

import pytest

from app.db import get_session_factory
from app.storage import disk_import


@pytest.fixture
def session():
    factory = get_session_factory()
    s = factory()
    try:
        yield s
    finally:
        s.close()


def test_create_import_job_rejects_missing_source(session, tmp_path):
    with pytest.raises(disk_import.DiskImportError, match="does not exist"):
        disk_import.create_import_job(
            session, source_path=str(tmp_path / "nope.vmdk"), destination_directory=str(tmp_path)
        )


def test_create_import_job_rejects_unsupported_suffix(session, tmp_path):
    source = tmp_path / "disk.qcow2"
    source.write_bytes(b"x")
    with pytest.raises(disk_import.DiskImportError, match="unsupported source format"):
        disk_import.create_import_job(
            session, source_path=str(source), destination_directory=str(tmp_path)
        )


def test_create_import_job_rejects_nonexistent_destination_dir(session, tmp_path):
    source = tmp_path / "disk.vmdk"
    source.write_bytes(b"x")
    with pytest.raises(disk_import.DiskImportError, match="is not a directory on this host"):
        disk_import.create_import_job(
            session, source_path=str(source), destination_directory=str(tmp_path / "no-such-dir")
        )


def test_create_import_job_rejects_existing_destination(session, tmp_path):
    source = tmp_path / "disk.vmdk"
    source.write_bytes(b"x")
    (tmp_path / "disk.raw").write_bytes(b"already here")
    with pytest.raises(disk_import.DiskImportError, match="already exists"):
        disk_import.create_import_job(
            session, source_path=str(source), destination_directory=str(tmp_path)
        )


def test_create_import_job_defaults_filename_from_source_stem(session, tmp_path):
    source = tmp_path / "mymachine.vmdk"
    source.write_bytes(b"x")
    job = disk_import.create_import_job(
        session, source_path=str(source), destination_directory=str(tmp_path)
    )
    assert job.destination_path == str(tmp_path / "mymachine.raw")


def test_create_import_job_accepts_custom_filename(session, tmp_path):
    source = tmp_path / "mymachine.vmdk"
    source.write_bytes(b"x")
    job = disk_import.create_import_job(
        session,
        source_path=str(source),
        destination_directory=str(tmp_path),
        filename="imported.raw",
    )
    assert job.destination_path == str(tmp_path / "imported.raw")


def _fake_qemu_img_success(monkeypatch):
    def fake(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"raw-image-bytes")
        return subprocess_module.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(disk_import.subprocess, "run", fake)


def test_run_import_job_converts_vmdk_and_marks_done(session, tmp_path, monkeypatch):
    source = tmp_path / "mymachine.vmdk"
    source.write_bytes(b"fake vmdk contents")
    job = disk_import.create_import_job(
        session, source_path=str(source), destination_directory=str(tmp_path)
    )
    _fake_qemu_img_success(monkeypatch)

    disk_import.run_import_job(get_session_factory(), job.id)

    destination = tmp_path / "mymachine.raw"
    assert destination.read_bytes() == b"raw-image-bytes"
    assert not destination.with_name(destination.name + ".tmp").exists()

    session.expire_all()
    refreshed = disk_import.get_job(session, job.id)
    assert refreshed.status == "done"


def test_run_import_job_marks_error_when_conversion_fails(session, tmp_path, monkeypatch):
    source = tmp_path / "mymachine.vdi"
    source.write_bytes(b"fake vdi contents")
    job = disk_import.create_import_job(
        session, source_path=str(source), destination_directory=str(tmp_path)
    )

    def fake_fails(cmd, **kwargs):
        return subprocess_module.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="bad image")

    monkeypatch.setattr(disk_import.subprocess, "run", fake_fails)

    disk_import.run_import_job(get_session_factory(), job.id)

    destination = tmp_path / "mymachine.raw"
    assert not destination.exists()
    assert not destination.with_name(destination.name + ".tmp").exists()

    session.expire_all()
    refreshed = disk_import.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "bad image" in refreshed.error


def _make_ova(path: Path, vmdk_members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w") as tf:
        for name, content in vmdk_members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            import io

            tf.addfile(info, io.BytesIO(content))


def test_run_import_job_extracts_single_vmdk_from_ova_then_converts(session, tmp_path, monkeypatch):
    ova = tmp_path / "machine.ova"
    _make_ova(ova, {"machine.ovf": b"<ovf/>", "machine-disk1.vmdk": b"fake vmdk payload"})
    job = disk_import.create_import_job(
        session, source_path=str(ova), destination_directory=str(tmp_path)
    )

    seen_sources = []

    def fake(cmd, **kwargs):
        seen_sources.append(cmd[-2])
        Path(cmd[-1]).write_bytes(b"raw-image-bytes")
        return subprocess_module.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(disk_import.subprocess, "run", fake)

    disk_import.run_import_job(get_session_factory(), job.id)

    destination = tmp_path / "machine.raw"
    assert destination.read_bytes() == b"raw-image-bytes"
    assert seen_sources and seen_sources[0].endswith("machine-disk1.vmdk")
    # the extraction temp dir is cleaned up either way
    assert not destination.with_name(destination.name + ".extract-tmp").exists()

    session.expire_all()
    refreshed = disk_import.get_job(session, job.id)
    assert refreshed.status == "done"


def test_run_import_job_errors_on_ova_with_no_vmdk(session, tmp_path, monkeypatch):
    ova = tmp_path / "machine.ova"
    _make_ova(ova, {"machine.ovf": b"<ovf/>"})
    job = disk_import.create_import_job(
        session, source_path=str(ova), destination_directory=str(tmp_path)
    )

    called = []
    monkeypatch.setattr(disk_import.subprocess, "run", lambda *a, **k: called.append(1))

    disk_import.run_import_job(get_session_factory(), job.id)

    assert not called  # qemu-img is never invoked
    session.expire_all()
    refreshed = disk_import.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "no .vmdk found" in refreshed.error
    assert not (tmp_path / "machine.raw.extract-tmp").exists()


def test_run_import_job_errors_on_ova_with_multiple_vmdks(session, tmp_path, monkeypatch):
    ova = tmp_path / "machine.ova"
    _make_ova(
        ova,
        {
            "machine.ovf": b"<ovf/>",
            "machine-disk1.vmdk": b"disk one",
            "machine-disk2.vmdk": b"disk two",
        },
    )
    job = disk_import.create_import_job(
        session, source_path=str(ova), destination_directory=str(tmp_path)
    )

    called = []
    monkeypatch.setattr(disk_import.subprocess, "run", lambda *a, **k: called.append(1))

    disk_import.run_import_job(get_session_factory(), job.id)

    assert not called
    session.expire_all()
    refreshed = disk_import.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "2 disks" in refreshed.error
