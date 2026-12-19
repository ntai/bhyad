from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import User, require_viewer
from ..db import get_session
from ..schemas import DiskCopyJobOut
from ..storage import disk_copy

router = APIRouter(prefix="/api/disks", tags=["disks"])


@router.get("/copy-jobs", response_model=list[DiskCopyJobOut])
def get_copy_jobs(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[DiskCopyJobOut]:
    return [DiskCopyJobOut.from_job(job) for job in disk_copy.list_jobs(session)]
