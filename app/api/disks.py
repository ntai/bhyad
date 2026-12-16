from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..db import get_session
from ..schemas import DiskCopyJobOut, DiskDirectoryRequest
from ..storage import disk_copy
from ..storage import disks

router = APIRouter(prefix="/api/disks", tags=["disks"])


@router.get("/directories", response_model=list[str])
def get_disk_directories(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[str]:
    return disks.list_disk_directories(session)


@router.post("/directories", response_model=list[str], status_code=201)
def add_disk_directory(
    payload: DiskDirectoryRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> list[str]:
    try:
        return disks.add_disk_directory(session, payload.path)
    except disks.DiskStorageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/directories", response_model=list[str])
def remove_disk_directory(
    payload: DiskDirectoryRequest = Body(...),
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> list[str]:
    return disks.remove_disk_directory(session, payload.path)


@router.get("/copy-jobs", response_model=list[DiskCopyJobOut])
def get_copy_jobs(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[DiskCopyJobOut]:
    return [DiskCopyJobOut.from_job(job) for job in disk_copy.list_jobs(session)]
