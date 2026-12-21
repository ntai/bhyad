from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..db import get_session
from ..host import BrowseError, create_directory, get_host_info, list_directory_entries, list_zfs_datasets
from ..schemas import CreateDirectoryRequest, DirectoryEntryOut, DirectoryListingOut, HostInfoOut, ZfsDatasetOut

router = APIRouter(prefix="/api/host", tags=["host"])


@router.get("", response_model=HostInfoOut)
def get_host(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> HostInfoOut:
    settings = get_settings()
    return HostInfoOut.from_host_info(get_host_info(session, settings.datastore_paths))


@router.get("/zfs-datasets", response_model=list[ZfsDatasetOut])
def get_zfs_datasets(user: User = Depends(require_viewer)) -> list[ZfsDatasetOut]:
    return [ZfsDatasetOut(name=d.name, mountpoint=d.mountpoint) for d in list_zfs_datasets()]


@router.get("/browse", response_model=DirectoryListingOut)
def browse_directory(
    path: str | None = None, include_files: bool = False, user: User = Depends(require_operator)
) -> DirectoryListingOut:
    """Backs the directory-picker dialog used wherever a VM disk's
    location is chosen — operator-gated since it exposes the host's
    filesystem layout (not just VM-related paths) and is only ever a
    prelude to an operator-only write. include_files=true switches it to
    also list regular files, not just directories — e.g. picking an
    existing disk image to attach rather than a directory to put a new
    one in."""
    try:
        listing = list_directory_entries(path, include_files=include_files)
    except BrowseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return DirectoryListingOut.from_listing(listing)


@router.post("/browse", response_model=DirectoryEntryOut, status_code=201)
def make_directory(
    payload: CreateDirectoryRequest, user: User = Depends(require_operator)
) -> DirectoryEntryOut:
    """The directory-picker's "New folder" action."""
    try:
        entry = create_directory(payload.parent, payload.name)
    except BrowseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return DirectoryEntryOut(name=entry.name, path=entry.path)
