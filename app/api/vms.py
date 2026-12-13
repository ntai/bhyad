from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..schemas import VmDetail, VmSummary
from ..vmbhyve import actions
from ..vmbhyve.guest import list_guests, load_guest

router = APIRouter(prefix="/api/vms", tags=["vms"])


@router.get("", response_model=list[VmSummary])
def get_vms(user: User = Depends(require_viewer)) -> list[VmSummary]:
    settings = get_settings()
    return [VmSummary.from_guest(guest) for guest in list_guests(settings.default_datastore)]


@router.get("/{name}", response_model=VmDetail)
def get_vm(name: str, user: User = Depends(require_viewer)) -> VmDetail:
    settings = get_settings()
    guest = load_guest(settings.default_datastore, name)
    if guest is None:
        raise HTTPException(status_code=404, detail=f"VM {name!r} not found")
    return VmDetail.from_guest(guest)


@router.post("/{name}/start", status_code=202)
def start_vm(name: str, user: User = Depends(require_operator)) -> dict[str, str]:
    settings = get_settings()
    if load_guest(settings.default_datastore, name) is None:
        raise HTTPException(status_code=404, detail=f"VM {name!r} not found")
    try:
        actions.start_guest(settings.default_datastore, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"name": name, "action": "start"}


@router.post("/{name}/stop", status_code=202)
def stop_vm(name: str, user: User = Depends(require_operator)) -> dict[str, str]:
    settings = get_settings()
    if load_guest(settings.default_datastore, name) is None:
        raise HTTPException(status_code=404, detail=f"VM {name!r} not found")
    try:
        actions.stop_guest(settings.default_datastore, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"name": name, "action": "stop"}
