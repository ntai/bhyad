from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models import IsoDirectory, IsoDownloadJob

_CHUNK_SIZE = 1024 * 1024
_PROGRESS_EVERY_BYTES = 16 * _CHUNK_SIZE


class IsoError(RuntimeError):
    pass


def list_iso_directories(session: Session) -> list[str]:
    rows = session.scalars(select(IsoDirectory).order_by(IsoDirectory.path)).all()
    return [row.path for row in rows]


def add_iso_directory(session: Session, path: str) -> list[str]:
    """Registers a directory as an ISO source. Deliberately just a list of
    paths bhyad is told to look in — no attempt to "own" or manage the
    storage itself the way a traditional SR abstraction would."""
    directory = Path(path)
    if not directory.is_dir():
        raise IsoError(f"{path!r} is not a directory on this host")
    normalized = str(directory)
    exists = session.scalar(select(IsoDirectory).where(IsoDirectory.path == normalized))
    if exists is None:
        session.add(IsoDirectory(path=normalized))
        session.commit()
    return list_iso_directories(session)


def remove_iso_directory(session: Session, path: str) -> list[str]:
    session.query(IsoDirectory).filter(IsoDirectory.path == path).delete()
    session.commit()
    return list_iso_directories(session)


@dataclass(frozen=True)
class IsoFile:
    name: str
    directory: str
    path: str
    size: int


def list_isos(directories: list[str]) -> list[IsoFile]:
    isos: list[IsoFile] = []
    for directory in directories:
        dir_path = Path(directory)
        if not dir_path.is_dir():
            continue
        for entry in sorted(dir_path.iterdir()):
            if entry.is_file() and entry.suffix.lower() == ".iso":
                isos.append(
                    IsoFile(name=entry.name, directory=directory, path=str(entry), size=entry.stat().st_size)
                )
    return isos


def create_download_job(session: Session, *, url: str, directory: str, filename: str) -> IsoDownloadJob:
    if directory not in list_iso_directories(session):
        raise IsoError(f"{directory!r} is not a configured ISO directory")
    if not filename or "/" in filename or filename in (".", ".."):
        raise IsoError("invalid filename")

    target = Path(directory) / filename
    if target.exists():
        raise IsoError(f"{filename!r} already exists in {directory!r}")

    job = IsoDownloadJob(id=str(uuid.uuid4()), url=url, directory=directory, filename=filename)
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def get_job(session: Session, job_id: str) -> IsoDownloadJob | None:
    return session.get(IsoDownloadJob, job_id)


def list_jobs(session: Session) -> list[IsoDownloadJob]:
    return list(session.scalars(select(IsoDownloadJob).order_by(IsoDownloadJob.created_at.desc())))


def run_download_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """Runs in a background thread (via FastAPI's BackgroundTasks) with its
    own session — a Session isn't safe to share across threads. Streams the
    URL to a .part file in the target directory so a crash mid-download
    doesn't leave something that looks like a finished ISO, updating
    progress in the DB periodically so the UI can poll it."""
    session = session_factory()
    try:
        job = session.get(IsoDownloadJob, job_id)
        if job is None:
            return
        job.status = "downloading"
        session.commit()

        target = Path(job.directory) / job.filename
        part = target.with_name(target.name + ".part")
        try:
            with httpx.stream("GET", job.url, follow_redirects=True, timeout=30) as response:
                response.raise_for_status()
                content_length = response.headers.get("content-length")
                job.total_bytes = int(content_length) if content_length else None
                session.commit()

                downloaded = 0
                next_update = _PROGRESS_EVERY_BYTES
                with part.open("wb") as out:
                    for chunk in response.iter_bytes(_CHUNK_SIZE):
                        out.write(chunk)
                        downloaded += len(chunk)
                        if downloaded >= next_update:
                            job.bytes_downloaded = downloaded
                            session.commit()
                            next_update = downloaded + _PROGRESS_EVERY_BYTES

            part.rename(target)
            job.bytes_downloaded = downloaded
            job.status = "done"
            session.commit()
        except Exception as exc:
            part.unlink(missing_ok=True)
            job.status = "error"
            job.error = str(exc)
            session.commit()
    finally:
        session.close()
