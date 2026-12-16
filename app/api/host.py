from __future__ import annotations

from fastapi import APIRouter, Depends

from ..auth import User, require_viewer
from ..config import get_settings
from ..host import get_host_info
from ..schemas import HostInfoOut

router = APIRouter(prefix="/api/host", tags=["host"])


@router.get("", response_model=HostInfoOut)
def get_host(user: User = Depends(require_viewer)) -> HostInfoOut:
    settings = get_settings()
    return HostInfoOut.from_host_info(get_host_info(settings.datastore_paths))
