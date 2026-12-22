from __future__ import annotations

import pytest

from app.db import get_session_factory
from app.storage import jobs


@pytest.fixture
def session():
    factory = get_session_factory()
    s = factory()
    try:
        yield s
    finally:
        s.close()


def test_create_get_and_list_jobs_filters_by_kind(session):
    a = jobs.create_job(session, "iso_download", {"url": "https://example.com/a.iso"})
    b = jobs.create_job(session, "disk_copy", {"guest_name": "web1"})

    assert jobs.get_job(session, a.id).kind == "iso_download"
    assert [j.id for j in jobs.list_jobs(session, "iso_download")] == [a.id]
    assert [j.id for j in jobs.list_jobs(session, "disk_copy")] == [b.id]
    assert jobs.get_job(session, "nonexistent") is None


def test_create_job_defaults_to_pending_with_zero_progress(session):
    job = jobs.create_job(session, "iso_download", {"url": "https://example.com/a.iso"})

    assert job.status == "pending"
    assert job.progress_bytes == 0
    assert job.total_bytes is None
    assert job.error is None


def test_run_stream_to_file_job_writes_file_and_marks_done(tmp_path, session):
    job = jobs.create_job(session, "disk_copy", {})
    dest = tmp_path / "out.img"

    def open_stream():
        return iter([b"abcd", b"efgh"]), 8

    jobs.run_stream_to_file_job(
        get_session_factory(), job.id, open_stream=open_stream, dest_path=dest, running_status="copying"
    )

    assert dest.read_bytes() == b"abcdefgh"
    assert not dest.with_name("out.img.part").exists()
    session.expire_all()
    refreshed = jobs.get_job(session, job.id)
    assert refreshed.status == "done"
    assert refreshed.progress_bytes == 8
    assert refreshed.total_bytes == 8


def test_run_stream_to_file_job_cleans_up_part_file_on_error(tmp_path, session):
    job = jobs.create_job(session, "disk_copy", {})
    dest = tmp_path / "out.img"

    def open_stream():
        raise RuntimeError("source vanished")

    jobs.run_stream_to_file_job(
        get_session_factory(), job.id, open_stream=open_stream, dest_path=dest, running_status="copying"
    )

    assert not dest.exists()
    assert not dest.with_name("out.img.part").exists()
    session.expire_all()
    refreshed = jobs.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "source vanished" in refreshed.error


def test_run_stream_to_file_job_cleans_up_part_file_on_mid_stream_error(tmp_path, session):
    job = jobs.create_job(session, "disk_copy", {})
    dest = tmp_path / "out.img"

    def chunks():
        yield b"partial"
        raise RuntimeError("connection reset")

    def open_stream():
        return chunks(), None

    jobs.run_stream_to_file_job(
        get_session_factory(), job.id, open_stream=open_stream, dest_path=dest, running_status="copying"
    )

    assert not dest.exists()
    assert not dest.with_name("out.img.part").exists()
    session.expire_all()
    refreshed = jobs.get_job(session, job.id)
    assert refreshed.status == "error"
    assert "connection reset" in refreshed.error


def test_run_stream_to_file_job_missing_job_is_a_noop(tmp_path):
    dest = tmp_path / "out.img"

    def open_stream():
        raise AssertionError("should not be called for a missing job")

    jobs.run_stream_to_file_job(
        get_session_factory(),
        "nonexistent",
        open_stream=open_stream,
        dest_path=dest,
        running_status="copying",
    )

    assert not dest.exists()
