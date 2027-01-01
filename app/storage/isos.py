from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..config import get_settings
from ..models import IsoDirectory
from . import jobs as jobs_storage

_CHUNK_SIZE = 1024 * 1024
_KIND = "iso_download"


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


def resolve_iso_path(directories: list[str], path: str) -> Path:
    """path comes from the file list the frontend already has (an
    IsoFileOut.path), but it's still user-supplied on the way back in —
    re-check it's actually a .iso file directly inside one of the
    configured directories (not some arbitrary host path) before
    deleting, renaming, or serving it for download."""
    target = Path(path)
    if str(target.parent) not in directories:
        raise IsoError(f"{path!r} is not inside a configured ISO directory")
    if not target.is_file() or target.suffix.lower() != ".iso":
        raise IsoError(f"{path!r} is not an ISO file")
    return target


def delete_iso(directories: list[str], path: str) -> None:
    """No check for whether some guest's cdrom still points at this path
    — same as detach_disk's own delete_file option, deleting a file any
    other reference to it is the caller's responsibility, not something
    re-derived here from every guest's config on every delete."""
    target = resolve_iso_path(directories, path)
    target.unlink()


def rename_iso(directories: list[str], path: str, new_name: str) -> IsoFile:
    if "/" in new_name or new_name in (".", ".."):
        raise IsoError("invalid filename")
    if not new_name.lower().endswith(".iso"):
        raise IsoError("new name must end with .iso")

    target = resolve_iso_path(directories, path)
    # The PXE ISOs table (see api/isos.py's get_pxe_isos) detects
    # "already downloaded" by exact filename match against the ISO
    # library — renaming one out from under it would make a real file
    # look not-yet-downloaded, inviting a confusing duplicate download.
    # Enforced here, not just hidden in the UI, so this can't be done by
    # calling the API directly either.
    pxe_filenames = {p.filename for p in get_settings().pxe_isos}
    if target.name in pxe_filenames:
        raise IsoError(f"{target.name!r} is a known PXE ISO — delete and re-download instead of renaming it")

    new_path = target.parent / new_name
    if new_path.exists():
        raise IsoError(f"{new_name!r} already exists in {str(target.parent)!r}")

    target.rename(new_path)
    return IsoFile(
        name=new_path.name, directory=str(target.parent), path=str(new_path), size=new_path.stat().st_size
    )


@dataclass(frozen=True)
class DownloadJobView:
    """Same attribute names the old dedicated IsoDownloadJob ORM model
    exposed — keeps schemas.IsoDownloadJobOut.from_job, the API routes,
    and existing tests unchanged while the actual storage is now the
    shared `jobs` table (see app/storage/jobs.py)."""

    id: str
    url: str
    directory: str
    filename: str
    status: str
    bytes_downloaded: int
    total_bytes: int | None
    error: str | None


def _to_view(job) -> DownloadJobView:
    return DownloadJobView(
        id=job.id,
        url=job.payload["url"],
        directory=job.payload["directory"],
        filename=job.payload["filename"],
        status=job.status,
        bytes_downloaded=job.progress_bytes,
        total_bytes=job.total_bytes,
        error=job.error,
    )


def create_download_job(session: Session, *, url: str, directory: str, filename: str) -> DownloadJobView:
    if directory not in list_iso_directories(session):
        raise IsoError(f"{directory!r} is not a configured ISO directory")
    if not filename or "/" in filename or filename in (".", ".."):
        raise IsoError("invalid filename")

    target = Path(directory) / filename
    if target.exists():
        raise IsoError(f"{filename!r} already exists in {directory!r}")

    job = jobs_storage.create_job(
        session, _KIND, {"url": url, "directory": directory, "filename": filename}
    )
    return _to_view(job)


def get_job(session: Session, job_id: str) -> DownloadJobView | None:
    job = jobs_storage.get_job(session, job_id)
    return _to_view(job) if job is not None and job.kind == _KIND else None


def list_jobs(session: Session) -> list[DownloadJobView]:
    return [_to_view(job) for job in jobs_storage.list_jobs(session, _KIND)]


def run_download_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """Streams the URL to a .part file in the target directory so a crash
    mid-download doesn't leave something that looks like a finished ISO —
    see jobs_storage.run_stream_to_file_job for the shared chunked-copy-
    with-progress implementation; this just supplies the URL as a byte
    stream and the ISO's target path."""
    session = session_factory()
    try:
        job = jobs_storage.get_job(session, job_id)
        if job is None:
            return
        url = job.payload["url"]
        target = Path(job.payload["directory"]) / job.payload["filename"]
    finally:
        session.close()

    def open_stream() -> tuple:
        # httpx.stream()'s context manager doesn't fit open_stream()'s
        # "return now, consume later" shape — enter it manually and close
        # it (via its own __exit__, not the response's) once chunks() is
        # fully drained.
        stream_cm = httpx.stream("GET", url, follow_redirects=True, timeout=30)
        response = stream_cm.__enter__()
        try:
            response.raise_for_status()
        except Exception:
            stream_cm.__exit__(None, None, None)
            raise
        content_length = response.headers.get("content-length")
        total = int(content_length) if content_length else None

        def chunks():
            try:
                yield from response.iter_bytes(_CHUNK_SIZE)
            finally:
                stream_cm.__exit__(None, None, None)

        return chunks(), total

    jobs_storage.run_stream_to_file_job(
        session_factory,
        job_id,
        open_stream=open_stream,
        dest_path=target,
        running_status="downloading",
    )
