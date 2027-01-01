from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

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


def test_cached_size_none_when_not_cached(settings):
    assert cloud_images.cached_size(settings, "ubuntu-24.04") is None


def test_cached_size_matches_file_size_once_cached(settings):
    path = cloud_images.raw_path(settings, "ubuntu-24.04")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"12345")

    assert cloud_images.cached_size(settings, "ubuntu-24.04") == 5


def test_purge_rejects_when_not_cached(session, settings):
    with pytest.raises(cloud_images.CloudImageError, match="isn't downloaded"):
        cloud_images.purge(session, settings, "ubuntu-24.04")


def test_purge_removes_cached_image(session, settings):
    path = cloud_images.raw_path(settings, "ubuntu-24.04")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    cloud_images.purge(session, settings, "ubuntu-24.04")

    assert not path.exists()
    assert cloud_images.is_cached(settings, "ubuntu-24.04") is False


def test_purge_rejects_while_download_in_progress(session, settings):
    # Simulates the narrow window inside run_download_job where the raw
    # image has just been renamed into place but the job row hasn't been
    # flipped to "done" yet (see jobs.run_stream_to_file_job) — purge
    # should still refuse rather than race a conversion that might still
    # be touching the file.
    path = cloud_images.raw_path(settings, "ubuntu-24.04")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    from app.storage import jobs as jobs_storage

    job = jobs_storage.create_job(
        session, cloud_images._KIND, {"preset_id": "ubuntu-24.04"}
    )
    job.status = "converting"
    session.commit()

    with pytest.raises(cloud_images.CloudImageError, match="in progress"):
        cloud_images.purge(session, settings, "ubuntu-24.04")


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


_HAS_XZ_AND_QEMU_IMG = shutil.which("xz") is not None and shutil.which("qemu-img") is not None


def test_decompress_if_needed_passes_through_non_xz_content(tmp_path):
    src = tmp_path / "plain.src"
    src.write_bytes(b"not-xz-data")

    assert cloud_images._decompress_if_needed(src) == src


@pytest.mark.skipif(not shutil.which("xz"), reason="xz not installed on this host")
def test_decompress_if_needed_decompresses_xz_content(tmp_path):
    import subprocess

    original = tmp_path / "disk.raw"
    original.write_bytes(b"raw-disk-bytes" * 64)
    compressed = tmp_path / "disk.raw.src"
    compressed.write_bytes(subprocess.run(["xz", "-c", str(original)], capture_output=True).stdout)

    result = cloud_images._decompress_if_needed(compressed)

    assert result != compressed
    assert result.read_bytes() == original.read_bytes()


@pytest.mark.skipif(not _HAS_XZ_AND_QEMU_IMG, reason="xz and/or qemu-img not installed on this host")
def test_convert_to_raw_handles_an_xz_compressed_freebsd_style_source(tmp_path):
    """FreeBSD's official VM-IMAGES (unlike Ubuntu/Debian's cloud images)
    are only published .xz-compressed -- qemu-img can't read the
    compressed stream directly, so _convert_to_raw has to decompress
    first. Uses the real xz/qemu-img binaries end to end rather than
    mocking either, same as test_cloud_init.py's real-mkisofs test."""
    import subprocess

    raw_content = b"raw-disk-bytes--" * 64  # qemu-img pads to a 512-byte sector boundary
    original = tmp_path / "disk.raw"
    original.write_bytes(raw_content)
    src = tmp_path / "freebsd-15.2.src"
    src.write_bytes(subprocess.run(["xz", "-c", str(original)], capture_output=True).stdout)
    raw_out = tmp_path / "freebsd-15.2.raw"

    cloud_images._convert_to_raw(src, raw_out)

    assert raw_out.read_bytes() == raw_content
    assert not src.exists()
    assert not raw_out.with_name(raw_out.name + ".tmp").exists()
    assert not raw_out.with_name(raw_out.name + ".src.decompressed").exists()


def test_prune_old_jobs_keeps_only_most_recent_per_preset(session, settings):
    from app.storage import jobs as jobs_storage

    for _ in range(5):
        jobs_storage.create_job(session, cloud_images._KIND, {"preset_id": "ubuntu-24.04"})
    other = jobs_storage.create_job(session, cloud_images._KIND, {"preset_id": "debian-12"})

    cloud_images._prune_old_jobs(session, "ubuntu-24.04")

    session.expire_all()
    remaining = jobs_storage.list_jobs(session, cloud_images._KIND)
    ubuntu_jobs = [j for j in remaining if j.payload.get("preset_id") == "ubuntu-24.04"]
    assert len(ubuntu_jobs) == cloud_images._KEEP_RECENT_JOBS_PER_PRESET
    # a different preset's history is untouched
    assert any(j.id == other.id for j in remaining)


def test_run_download_job_prunes_old_rows_for_same_preset_once_finished(session, settings, monkeypatch):
    import subprocess as subprocess_module
    from pathlib import Path

    from app.storage import jobs as jobs_storage

    for _ in range(4):
        old_job = jobs_storage.create_job(session, cloud_images._KIND, {"preset_id": "ubuntu-24.04"})
        old_job.status = "done"
    session.commit()

    job = cloud_images.create_download_job(session, settings, "ubuntu-24.04")
    monkeypatch.setattr(cloud_images.httpx, "stream", lambda *a, **k: FakeStream())

    def fake_qemu_img(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"raw-image-bytes")
        return subprocess_module.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(cloud_images.subprocess, "run", fake_qemu_img)

    cloud_images.run_download_job(get_session_factory(), job.id)

    session.expire_all()
    remaining = [
        j
        for j in jobs_storage.list_jobs(session, cloud_images._KIND)
        if j.payload.get("preset_id") == "ubuntu-24.04"
    ]
    assert len(remaining) == cloud_images._KEEP_RECENT_JOBS_PER_PRESET
    # the job that just finished is the newest and always among those kept
    assert job.id in {j.id for j in remaining}


def _preset(preset_id, label):
    return CloudImagePreset(
        id=preset_id, label=label, os_family="linux", url="https://example.com/x.img", filename="x.img",
        disk_size="20G",
    )


def test_all_presets_precedence_local_dir_repo_yaml(settings, monkeypatch):
    # settings (the fixture) already carries a bhyad.yaml-style override
    # for "ubuntu-24.04" with label "Ubuntu 24.04 LTS".
    monkeypatch.setattr(
        cloud_images.template_repo,
        "list_local_dir_presets",
        lambda s: [_preset("debian-12", "local debian"), _preset("ubuntu-24.04", "local ubuntu")],
    )
    monkeypatch.setattr(
        cloud_images.template_repo,
        "list_synced_presets",
        lambda s: [_preset("debian-12", "repo debian"), _preset("ubuntu-24.04", "repo ubuntu")],
    )

    by_id = {p.id: p for p in cloud_images.all_presets(settings)}

    # repo wins over template_dirs' debian-12 (untouched by yaml)
    assert by_id["debian-12"].label == "repo debian"
    # yaml override wins over template_dirs and repo both, for the same id
    assert by_id["ubuntu-24.04"].label == "Ubuntu 24.04 LTS"


def test_all_presets_empty_with_nothing_configured(tmp_path):
    # No presets are hardcoded in Python any more — an unconfigured
    # host's catalog is genuinely empty until template_dirs/
    # template_repo_url/cloud_image_presets: points somewhere.
    s = dataclasses.replace(auth._settings, datastore_paths=[tmp_path], cloud_image_presets=[], template_dirs=[])
    assert cloud_images.all_presets(s) == []


def test_all_presets_includes_bundled_templates_via_template_dirs():
    # The templates/ directory at the repo root ships the Ubuntu/Debian
    # presets that used to be hardcoded in config.py — this confirms
    # they're real, parseable template.yaml files, not just prose.
    repo_root = Path(__file__).resolve().parent.parent
    s = dataclasses.replace(
        auth._settings, cloud_image_presets=[], template_dirs=[repo_root / "templates"]
    )
    ids = {p.id for p in cloud_images.all_presets(s)}
    assert {"ubuntu-24.04", "ubuntu-26.04", "debian-12", "debian-13"} <= ids


def test_all_presets_includes_builtin_templates_by_default():
    # Unlike the test above, this doesn't configure template_dirs at
    # all — confirms app.config._BUILTIN_TEMPLATES_DIR (always
    # prepended by get_settings(), see app/config.py) is enough on its
    # own for a fresh install to have templates with zero config.
    s = dataclasses.replace(auth._settings, cloud_image_presets=[])
    ids = {p.id for p in cloud_images.all_presets(s)}
    assert {"ubuntu-24.04", "ubuntu-26.04", "debian-12", "debian-13"} <= ids
