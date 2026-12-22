from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models import Job

_PROGRESS_EVERY_BYTES = 32 * 1024 * 1024


def create_job(session: Session, kind: str, payload: dict) -> Job:
    job = Job(kind=kind, payload=payload)
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def get_job(session: Session, job_id: str) -> Job | None:
    return session.get(Job, job_id)


def list_jobs(session: Session, kind: str) -> list[Job]:
    return list(
        session.scalars(
            select(Job).where(Job.kind == kind).order_by(Job.created_at.desc())
        )
    )


def run_stream_to_file_job(
    session_factory: sessionmaker[Session],
    job_id: str,
    *,
    open_stream: Callable[[], tuple[Iterable[bytes], int | None]],
    dest_path: Path,
    running_status: str,
) -> None:
    """Runs in a background thread (via FastAPI's BackgroundTasks) with its
    own session — a Session isn't safe to share across threads. Shared by
    every byte-stream-to-file job kind (ISO download, disk copy): copies
    to a `.part` file first so a crash mid-copy doesn't leave something
    that looks like a finished file, committing progress periodically so
    the UI can poll it. `open_stream()` is the only kind-specific part —
    it returns the chunk iterator and, if known upfront, the total byte
    count (e.g. an HTTP Content-Length header; a local file's size is
    always known)."""
    session = session_factory()
    try:
        job = session.get(Job, job_id)
        if job is None:
            return
        job.status = running_status
        session.commit()

        part = dest_path.with_name(dest_path.name + ".part")
        try:
            chunks, total = open_stream()
            job.total_bytes = total
            session.commit()

            copied = 0
            next_update = _PROGRESS_EVERY_BYTES
            with part.open("wb") as out:
                for chunk in chunks:
                    out.write(chunk)
                    copied += len(chunk)
                    if copied >= next_update:
                        job.progress_bytes = copied
                        session.commit()
                        next_update = copied + _PROGRESS_EVERY_BYTES

            part.rename(dest_path)
            job.progress_bytes = copied
            job.status = "done"
            session.commit()
        except Exception as exc:
            part.unlink(missing_ok=True)
            job.status = "error"
            job.error = str(exc)
            session.commit()
    finally:
        session.close()
