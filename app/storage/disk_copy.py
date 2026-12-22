from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from ..vmbhyve.guest import GuestStatus, load_guest
from . import jobs as jobs_storage

_CHUNK_SIZE = 4 * 1024 * 1024
_KIND = "disk_copy"


class DiskCopyError(RuntimeError):
    pass


def _disk_source_path(session: Session, guest_name: str, disk_index: int) -> Path:
    guest = load_guest(session, guest_name)
    if guest is None:
        raise DiskCopyError(f"vm {guest_name!r} not found")
    if guest.status == GuestStatus.RUNNING:
        raise DiskCopyError("stop the VM before copying its disk — a live copy wouldn't be consistent")

    disk = next((d for d in guest.disks if d.index == disk_index), None)
    if disk is None:
        raise DiskCopyError(f"disk{disk_index} not found")

    source = Path(disk.name) if disk.dev == "custom" else guest.path / disk.name
    if not source.is_file():
        # Either missing, or a raw device node (passthrough physical disk,
        # e.g. /dev/da2) — only plain files can be copied this way.
        raise DiskCopyError(
            f"disk{disk_index} isn't a file-backed disk — can't copy a raw passthrough device"
        )
    return source


@dataclass(frozen=True)
class CopyJobView:
    """Same attribute names the old dedicated DiskCopyJob ORM model
    exposed — keeps schemas.DiskCopyJobOut.from_job, the API routes, and
    existing tests unchanged while the actual storage is now the shared
    `jobs` table (see app/storage/jobs.py)."""

    id: str
    guest_name: str
    disk_index: int
    source_path: str
    destination_path: str
    status: str
    bytes_copied: int
    total_bytes: int | None
    error: str | None


def _to_view(job) -> CopyJobView:
    return CopyJobView(
        id=job.id,
        guest_name=job.payload["guest_name"],
        disk_index=job.payload["disk_index"],
        source_path=job.payload["source_path"],
        destination_path=job.payload["destination_path"],
        status=job.status,
        bytes_copied=job.progress_bytes,
        total_bytes=job.total_bytes,
        error=job.error,
    )


def create_copy_job(
    session: Session,
    guest_name: str,
    disk_index: int,
    *,
    destination_directory: str,
    filename: str | None = None,
) -> CopyJobView:
    source = _disk_source_path(session, guest_name, disk_index)

    directory = Path(destination_directory)
    if not directory.is_dir():
        raise DiskCopyError(f"{destination_directory!r} is not a directory on this host")

    destination = directory / (filename or source.name)
    if destination == source:
        raise DiskCopyError("destination is the same file as the source")
    if destination.exists():
        raise DiskCopyError(f"{destination} already exists")

    job = jobs_storage.create_job(
        session,
        _KIND,
        {
            "guest_name": guest_name,
            "disk_index": disk_index,
            "source_path": str(source),
            "destination_path": str(destination),
        },
    )
    return _to_view(job)


def get_job(session: Session, job_id: str) -> CopyJobView | None:
    job = jobs_storage.get_job(session, job_id)
    return _to_view(job) if job is not None and job.kind == _KIND else None


def list_jobs(session: Session) -> list[CopyJobView]:
    return [_to_view(job) for job in jobs_storage.list_jobs(session, _KIND)]


def run_copy_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """This is a plain chunked read/write, not a sparse-aware copy — a
    mostly-empty sparse disk image will fully materialize at the
    destination, using its logical (not just its actual-on-disk) size.
    See jobs_storage.run_stream_to_file_job for the shared chunked-copy-
    with-progress implementation."""
    session = session_factory()
    try:
        job = jobs_storage.get_job(session, job_id)
        if job is None:
            return
        source = Path(job.payload["source_path"])
        destination = Path(job.payload["destination_path"])
    finally:
        session.close()

    def open_stream():
        total = source.stat().st_size

        def chunks():
            with source.open("rb") as src:
                while chunk := src.read(_CHUNK_SIZE):
                    yield chunk

        return chunks(), total

    jobs_storage.run_stream_to_file_job(
        session_factory,
        job_id,
        open_stream=open_stream,
        dest_path=destination,
        running_status="copying",
    )
