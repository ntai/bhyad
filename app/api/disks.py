from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..db import get_session, get_session_factory
from ..schemas import DiskCopyJobOut, DiskImportJobOut, DiskImportRequest
from ..storage import disk_copy, disk_import

router = APIRouter(prefix="/api/disks", tags=["disks"])


@router.get("/copy-jobs", response_model=list[DiskCopyJobOut])
def get_copy_jobs(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[DiskCopyJobOut]:
    return [DiskCopyJobOut.from_job(job) for job in disk_copy.list_jobs(session)]


@router.post("/import", status_code=202, response_model=DiskImportJobOut)
def import_disk(
    payload: DiskImportRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> DiskImportJobOut:
    try:
        job = disk_import.create_import_job(
            session,
            source_path=payload.source_path,
            destination_directory=payload.destination_directory,
            filename=payload.filename,
        )
    except disk_import.DiskImportError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(disk_import.run_import_job, get_session_factory(), job.id)
    return DiskImportJobOut.from_job(job)


@router.get("/import-jobs", response_model=list[DiskImportJobOut])
def get_import_jobs(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[DiskImportJobOut]:
    return [DiskImportJobOut.from_job(job) for job in disk_import.list_jobs(session)]
