from __future__ import annotations

import dataclasses

import pytest

from app import auth
from app.config import CloudImagePreset
from app.db import get_session_factory
from app.storage import cloud_images


@pytest.fixture
def session():
    factory = get_session_factory()
    s = factory()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def settings(tmp_path):
    preset = CloudImagePreset(
        id="ubuntu-24.04",
        label="Ubuntu 24.04 LTS",
        os_family="ubuntu",
        url="https://example.com/ubuntu-24.04.img",
        filename="ubuntu-24.04.img",
        disk_size="20G",
    )
    return dataclasses.replace(
        auth._settings, datastore_paths=[tmp_path], cloud_image_presets=[preset]
    )


def test_is_cached_false_when_no_raw_image(settings):
    assert cloud_images.is_cached(settings, "ubuntu-24.04") is False


def test_is_cached_true_once_raw_image_exists(settings):
    path = cloud_images.raw_path(settings, "ubuntu-24.04")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    assert cloud_images.is_cached(settings, "ubuntu-24.04") is True


def test_create_download_job_rejects_unknown_preset(session, settings):
    with pytest.raises(cloud_images.CloudImageError, match="unknown preset"):
        cloud_images.create_download_job(session, settings, "nonexistent")


def test_create_download_job_rejects_already_cached(session, settings):
    path = cloud_images.raw_path(settings, "ubuntu-24.04")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    with pytest.raises(cloud_images.CloudImageError, match="already downloaded"):
        cloud_images.create_download_job(session, settings, "ubuntu-24.04")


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


def test_run_download_job_converts_and_marks_done(session, settings, monkeypatch):
    import subprocess as subprocess_module
    from pathlib import Path

    job = cloud_images.create_download_job(session, settings, "ubuntu-24.04")
    monkeypatch.setattr(cloud_images.httpx, "stream", lambda *a, **k: FakeStream())

    def fake_qemu_img(cmd, **kwargs):
        # cmd == ["qemu-img", "convert", "-O", "raw", src, dst]
        Path(cmd[-1]).write_bytes(b"raw-image-bytes")
        return subprocess_module.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(cloud_images.subprocess, "run", fake_qemu_img)

    cloud_images.run_download_job(get_session_factory(), job.id)

    raw = cloud_images.raw_path(settings, "ubuntu-24.04")
    assert raw.read_bytes() == b"raw-image-bytes"
    assert not raw.with_name(raw.name + ".tmp").exists()
    assert not (raw.parent / "ubuntu-24.04.src").exists()

    session.expire_all()
    refreshed = cloud_images.get_job(session, job.id)
    assert refreshed.status == "done"


def test_run_download_job_marks_error_when_conversion_fails(session, settings, monkeypatch):
    job = cloud_images.create_download_job(session, settings, "ubuntu-24.04")
    monkeypatch.setattr(cloud_images.httpx, "stream", lambda *a, **k: FakeStream())

    def fake_qemu_img_fails(cmd, **kwargs):
        import subprocess as subprocess_module

        return subprocess_module.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="bad image")

    monkeypatch.setattr(cloud_images.subprocess, "run", fake_qemu_img_fails)

    cloud_images.run_download_job(get_session_factory(), job.id)

    raw = cloud_images.raw_path(settings, "ubuntu-24.04")
    assert not raw.exists()
    assert not raw.with_name(raw.name + ".tmp").exists()
    assert not (raw.parent / "ubuntu-24.04.src").exists()

    session.expire_all()
    refreshed = cloud_images.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "bad image" in refreshed.error
