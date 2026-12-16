from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models import DiskCopyJob
from ..vmbhyve.guest import GuestStatus, load_guest
from . import disks as disks_storage
from . import settings as settings_storage

_CHUNK_SIZE = 4 * 1024 * 1024
_PROGRESS_EVERY_BYTES = 32 * _CHUNK_SIZE


class DiskCopyError(RuntimeError):
    pass


def _disk_source_path(datastore_path: Path, guest_name: str, disk_index: int) -> Path:
    guest = load_guest(datastore_path, guest_name)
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


def create_copy_job(
    session: Session,
    datastore_path: Path,
    guest_name: str,
    disk_index: int,
    *,
    destination_directory: str,
    filename: str | None = None,
) -> DiskCopyJob:
    source = _disk_source_path(datastore_path, guest_name, disk_index)

    # Same "must already be registered" rule as every other directory this
    # app accepts from the API — a datastore or a disk storage directory —
    # rather than taking an arbitrary host path straight from a request.
    allowed = set(settings_storage.get_vm_dirs(session)) | set(disks_storage.list_disk_directories(session))
    if destination_directory not in allowed:
        raise DiskCopyError(
            f"{destination_directory!r} isn't a configured datastore or disk storage directory"
        )

    directory = Path(destination_directory)
    if not directory.is_dir():
        raise DiskCopyError(f"{destination_directory!r} is not a directory on this host")

    destination = directory / (filename or source.name)
    if destination == source:
        raise DiskCopyError("destination is the same file as the source")
    if destination.exists():
        raise DiskCopyError(f"{destination} already exists")

    job = DiskCopyJob(
        id=str(uuid.uuid4()),
        guest_name=guest_name,
        disk_index=disk_index,
        source_path=str(source),
        destination_path=str(destination),
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def get_job(session: Session, job_id: str) -> DiskCopyJob | None:
    return session.get(DiskCopyJob, job_id)


def list_jobs(session: Session) -> list[DiskCopyJob]:
    return list(session.scalars(select(DiskCopyJob).order_by(DiskCopyJob.created_at.desc())))


def run_copy_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """Runs in a background thread (via FastAPI's BackgroundTasks) with its
    own session — a Session isn't safe to share across threads. Copies to
    a .part file first so a crash mid-copy doesn't leave something that
    looks like a finished disk, updating progress in the DB periodically
    so the UI can poll it (same pattern as isos.run_download_job).

    This is a plain chunked read/write, not a sparse-aware copy — a mostly
    -empty sparse disk image will fully materialize at the destination,
    using its logical (not just its actual-on-disk) size."""
    session = session_factory()
    try:
        job = session.get(DiskCopyJob, job_id)
        if job is None:
            return
        job.status = "copying"
        session.commit()

        source = Path(job.source_path)
        destination = Path(job.destination_path)
        part = destination.with_name(destination.name + ".part")
        try:
            total = source.stat().st_size
            job.total_bytes = total
            session.commit()

            copied = 0
            next_update = _PROGRESS_EVERY_BYTES
            with source.open("rb") as src, part.open("wb") as dst:
                while chunk := src.read(_CHUNK_SIZE):
                    dst.write(chunk)
                    copied += len(chunk)
                    if copied >= next_update:
                        job.bytes_copied = copied
                        session.commit()
                        next_update = copied + _PROGRESS_EVERY_BYTES

            part.rename(destination)
            job.bytes_copied = copied
            job.status = "done"
            session.commit()
        except Exception as exc:
            part.unlink(missing_ok=True)
            job.status = "error"
            job.error = str(exc)
            session.commit()
    finally:
        session.close()
