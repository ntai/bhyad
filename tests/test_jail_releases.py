from __future__ import annotations

import dataclasses

import pytest

from app import auth
from app.db import get_session_factory
from app.storage import jail_releases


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
    return dataclasses.replace(auth._settings, datastore_paths=[tmp_path])


def test_is_cached_false_when_no_tarball(settings):
    assert jail_releases.is_cached(settings, "14.5-RELEASE") is False


def test_is_cached_true_once_tarball_exists(settings):
    path = jail_releases.tarball_path(settings, "14.5-RELEASE")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    assert jail_releases.is_cached(settings, "14.5-RELEASE") is True


def test_cached_size_matches_file_size(settings):
    path = jail_releases.tarball_path(settings, "14.5-RELEASE")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"xxxx")
    assert jail_releases.cached_size(settings, "14.5-RELEASE") == 4


def test_purge_rejects_when_not_cached(session, settings):
    with pytest.raises(jail_releases.JailReleaseError, match="isn't downloaded"):
        jail_releases.purge(session, settings, "14.5-RELEASE")


def test_purge_removes_cached_tarball(session, settings):
    path = jail_releases.tarball_path(settings, "14.5-RELEASE")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    jail_releases.purge(session, settings, "14.5-RELEASE")

    assert not path.exists()


def test_purge_rejects_while_download_in_progress(session, settings):
    path = jail_releases.tarball_path(settings, "14.5-RELEASE")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    from app.storage import jobs as jobs_storage

    job = jobs_storage.create_job(session, jail_releases._KIND, {"release": "14.5-RELEASE"})
    job.status = "downloading"
    session.commit()

    with pytest.raises(jail_releases.JailReleaseError, match="in progress"):
        jail_releases.purge(session, settings, "14.5-RELEASE")


def test_create_download_job_rejects_unknown_release(session, settings):
    with pytest.raises(jail_releases.JailReleaseError, match="unknown release"):
        jail_releases.create_download_job(session, settings, "9.9-RELEASE")


def test_create_download_job_rejects_already_cached(session, settings):
    path = jail_releases.tarball_path(settings, "14.5-RELEASE")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")

    with pytest.raises(jail_releases.JailReleaseError, match="already downloaded"):
        jail_releases.create_download_job(session, settings, "14.5-RELEASE")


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


def test_run_download_job_writes_file_and_marks_done(session, settings, monkeypatch):
    job = jail_releases.create_download_job(session, settings, "14.5-RELEASE")
    monkeypatch.setattr(jail_releases.httpx, "stream", lambda *a, **k: FakeStream())

    jail_releases.run_download_job(get_session_factory(), job.id)

    path = jail_releases.tarball_path(settings, "14.5-RELEASE")
    assert path.read_bytes() == b"data"
    assert not path.with_name(path.name + ".part").exists()

    session.expire_all()
    refreshed = jail_releases.get_job(session, job.id)
    assert refreshed.status == "done"


def test_prune_old_jobs_keeps_only_most_recent_per_release(session, settings):
    from app.storage import jobs as jobs_storage

    for _ in range(5):
        jobs_storage.create_job(session, jail_releases._KIND, {"release": "14.5-RELEASE"})
    other = jobs_storage.create_job(session, jail_releases._KIND, {"release": "15.2-RELEASE"})

    jail_releases._prune_old_jobs(session, "14.5-RELEASE")

    session.expire_all()
    remaining = jobs_storage.list_jobs(session, jail_releases._KIND)
    matching = [j for j in remaining if j.payload.get("release") == "14.5-RELEASE"]
    assert len(matching) == jail_releases._KEEP_RECENT_JOBS_PER_RELEASE
    assert any(j.id == other.id for j in remaining)
