from __future__ import annotations

import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from . import jobs as jobs_storage

_KIND = "disk_import"
_QEMU_IMG_TIMEOUT = 1800
_SUPPORTED_SUFFIXES = {".vmdk", ".vdi", ".ova"}


class DiskImportError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImportJobView:
    id: str
    source_path: str
    destination_path: str
    status: str
    error: str | None


def _to_view(job) -> ImportJobView:
    return ImportJobView(
        id=job.id,
        source_path=job.payload["source_path"],
        destination_path=job.payload["destination_path"],
        status=job.status,
        error=job.error,
    )


def create_import_job(
    session: Session,
    *,
    source_path: str,
    destination_directory: str,
    filename: str | None = None,
) -> ImportJobView:
    source = Path(source_path)
    if not source.is_file():
        raise DiskImportError(f"{source_path!r} does not exist")
    if source.suffix.lower() not in _SUPPORTED_SUFFIXES:
        raise DiskImportError(
            f"unsupported source format: {source.suffix!r} (expected .vmdk, .vdi, or .ova)"
        )

    directory = Path(destination_directory)
    if not directory.is_dir():
        raise DiskImportError(f"{destination_directory!r} is not a directory on this host")

    destination = directory / (filename or f"{source.stem}.raw")
    if destination.exists():
        raise DiskImportError(f"{destination} already exists")

    job = jobs_storage.create_job(
        session,
        _KIND,
        {"source_path": str(source), "destination_path": str(destination)},
    )
    return _to_view(job)


def get_job(session: Session, job_id: str) -> ImportJobView | None:
    job = jobs_storage.get_job(session, job_id)
    return _to_view(job) if job is not None and job.kind == _KIND else None


def list_jobs(session: Session) -> list[ImportJobView]:
    return [_to_view(job) for job in jobs_storage.list_jobs(session, _KIND)]


def _extract_vmdk_from_ova(ova_path: Path, tmp_dir: Path) -> Path:
    """OVAs bundle an .ovf descriptor plus one .vmdk per disk in a plain
    tar — qemu-img can't read the tar directly, so the member has to land
    on disk first. Only single-disk OVAs are supported for now: picking
    the "right" one among several would need parsing the .ovf descriptor,
    which isn't worth it until an actual multi-disk case shows up."""
    with tarfile.open(ova_path) as tf:
        members = [m for m in tf.getmembers() if m.name.lower().endswith(".vmdk")]
        if not members:
            raise DiskImportError("no .vmdk found inside the OVA")
        if len(members) > 1:
            raise DiskImportError(
                f"OVA contains {len(members)} disks — only single-disk OVAs are supported; "
                "extract and import the one you want directly instead"
            )
        member = members[0]
        tf.extract(member, tmp_dir, filter="data")
        return tmp_dir / member.name


def run_import_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """Converts a VMDK/VDI (or the .vmdk extracted from an OVA) to the raw
    format bhyve's virtio-blk needs — same qemu-img-convert-to-a-.tmp-
    sibling-then-atomic-rename safety as cloud_images._convert_to_raw, so
    a crash mid-conversion never leaves something that looks like a
    finished import at the destination path."""
    session = session_factory()
    try:
        job = jobs_storage.get_job(session, job_id)
        if job is None:
            return
        source = Path(job.payload["source_path"])
        destination = Path(job.payload["destination_path"])
    finally:
        session.close()

    tmp_extract_dir = destination.with_name(destination.name + ".extract-tmp")
    tmp_raw = destination.with_name(destination.name + ".tmp")

    session = session_factory()
    try:
        job = jobs_storage.get_job(session, job_id)
        if job is None:
            return
        try:
            convert_source = source
            if source.suffix.lower() == ".ova":
                job.status = "extracting"
                session.commit()
                tmp_extract_dir.mkdir(exist_ok=True)
                convert_source = _extract_vmdk_from_ova(source, tmp_extract_dir)

            job.status = "converting"
            session.commit()
            result = subprocess.run(
                ["qemu-img", "convert", "-O", "raw", str(convert_source), str(tmp_raw)],
                capture_output=True,
                text=True,
                timeout=_QEMU_IMG_TIMEOUT,
            )
            if result.returncode != 0:
                raise DiskImportError(f"qemu-img convert failed: {result.stderr.strip()}")

            tmp_raw.rename(destination)
            job.status = "done"
            session.commit()
        except Exception as exc:
            job.status = "error"
            job.error = str(exc)
            session.commit()
    finally:
        tmp_raw.unlink(missing_ok=True)
        shutil.rmtree(tmp_extract_dir, ignore_errors=True)
        session.close()
