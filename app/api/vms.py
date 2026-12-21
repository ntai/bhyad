from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import Settings, get_settings
from ..db import get_session, get_session_factory
from .. import host
from ..schemas import (
    CdromAttach,
    DiskAttach,
    DiskAttachExisting,
    DiskCopyJobOut,
    DiskCopyRequest,
    DiskCreate,
    NetworkCreate,
    VmCreate,
    VmDetail,
    VmSummary,
    VmUpdate,
)
from ..storage import disk_copy
from ..storage import isos
from ..storage import settings as settings_storage
from ..vmbhyve import actions
from ..vmbhyve.guest import Guest, find_guest_datastore, list_guests, load_guest

router = APIRouter(prefix="/api/vms", tags=["vms"])


def _check_iso_path(session: Session, iso_path: str | None) -> None:
    if iso_path is None:
        return
    directories = isos.list_iso_directories(session)
    known_isos = {iso.path for iso in isos.list_isos(directories)}
    if iso_path not in known_isos:
        raise HTTPException(status_code=409, detail=f"{iso_path!r} is not in a configured ISO directory")


def _resolve_datastore(settings: Settings, name: str) -> Path:
    """Which configured datastore an *existing* guest lives in, or a 404
    — the multi-datastore equivalent of the old single-path 'does this
    guest exist' check every route used to do via load_guest(...) is None."""
    datastore_path = find_guest_datastore(settings.datastore_paths, name)
    if datastore_path is None:
        raise HTTPException(status_code=404, detail=f"VM {name!r} not found")
    return datastore_path


def _autostart(session: Session, name: str) -> bool:
    return name in settings_storage.get_autostart_names(session)


def _summary(session: Session, guest: Guest) -> VmSummary:
    return VmSummary.from_guest(guest, autostart=_autostart(session, guest.name))


def _detail(session: Session, guest: Guest) -> VmDetail:
    return VmDetail.from_guest(guest, autostart=_autostart(session, guest.name))


@router.get("", response_model=list[VmSummary])
def get_vms(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[VmSummary]:
    settings = get_settings()
    return [_summary(session, guest) for guest in list_guests(settings.datastore_paths)]


@router.post("", status_code=201, response_model=VmSummary)
def create_vm(
    payload: VmCreate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmSummary:
    settings = get_settings()
    if find_guest_datastore(settings.datastore_paths, payload.name) is not None:
        raise HTTPException(status_code=409, detail=f"vm {payload.name!r} already exists")

    datastore_path = settings.datastore_paths[0]
    if payload.datastore is not None:
        candidates = [p for p in settings.datastore_paths if str(p) == payload.datastore]
        if not candidates:
            raise HTTPException(
                status_code=409, detail=f"{payload.datastore!r} is not a configured datastore"
            )
        datastore_path = candidates[0]

    _check_iso_path(session, payload.iso_path)

    try:
        actions.create_guest(
            datastore_path,
            payload.name,
            cpu=payload.cpu,
            memory=payload.memory,
            disks=[
                {
                    "size": d.size,
                    "directory": d.directory,
                    "existing_path": d.existing_path,
                    "filename": d.filename,
                }
                for d in payload.disks
            ],
            switch=payload.switch,
            graphics=payload.graphics,
            iso_path=payload.iso_path,
        )
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, payload.name)
    assert guest is not None
    return _summary(session, guest)


@router.get("/{name}", response_model=VmDetail)
def get_vm(
    name: str, user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.patch("/{name}", response_model=VmDetail)
def update_vm(
    name: str,
    payload: VmUpdate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.update_guest(datastore_path, name, cpu=payload.cpu, memory=payload.memory)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if payload.autostart is not None:
        settings_storage.set_autostart(session, name, payload.autostart)
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks", status_code=201, response_model=VmDetail)
def add_disk(
    name: str,
    payload: DiskCreate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.add_disk(
            datastore_path, name, size=payload.size, directory=payload.directory, filename=payload.filename
        )
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks/physical", status_code=201, response_model=VmDetail)
def attach_physical_disk(
    name: str,
    payload: DiskAttach,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)

    disk = next((d for d in host.list_disks(settings.datastore_paths) if d.device == payload.device), None)
    if disk is None:
        raise HTTPException(status_code=404, detail=f"no such disk device: {payload.device!r}")
    if disk.used_by:
        raise HTTPException(
            status_code=409, detail=f"{payload.device} is already in use by {', '.join(disk.used_by)}"
        )

    device_path = host.resolve_stable_path(payload.device)
    try:
        actions.attach_physical_disk(datastore_path, name, device_path=device_path)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks/existing", status_code=201, response_model=VmDetail)
def attach_existing_disk(
    name: str,
    payload: DiskAttachExisting,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.attach_existing_disk(datastore_path, name, disk_path=payload.path)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/cdrom", status_code=201, response_model=VmDetail)
def attach_cdrom(
    name: str,
    payload: CdromAttach,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    _check_iso_path(session, payload.iso_path)

    try:
        actions.attach_iso(datastore_path, name, iso_path=payload.iso_path, boot_first=payload.boot_first)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.delete("/{name}/disks/{index}", response_model=VmDetail)
def detach_disk(
    name: str,
    index: int,
    delete_file: bool = False,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.detach_disk(datastore_path, name, index=index, delete_file=delete_file)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks/{index}/copy", status_code=202, response_model=DiskCopyJobOut)
def copy_disk(
    name: str,
    index: int,
    payload: DiskCopyRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> DiskCopyJobOut:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        job = disk_copy.create_copy_job(
            session,
            datastore_path,
            name,
            index,
            destination_directory=payload.destination_directory,
            filename=payload.filename,
        )
    except disk_copy.DiskCopyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(disk_copy.run_copy_job, get_session_factory(), job.id)
    return DiskCopyJobOut.from_job(job)


@router.post("/{name}/networks", status_code=201, response_model=VmDetail)
def add_network(
    name: str,
    payload: NetworkCreate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.add_network(datastore_path, name, switch=payload.switch)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.delete("/{name}/networks/{index}", response_model=VmDetail)
def remove_network(
    name: str,
    index: int,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.remove_network(datastore_path, name, index=index)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.delete("/{name}", status_code=204)
def destroy_vm(
    name: str,
    delete_disk_indexes: list[int] = Query(default=[]),
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.destroy_guest(datastore_path, name, delete_disk_indexes=frozenset(delete_disk_indexes))
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    settings_storage.set_autostart(session, name, False)


@router.post("/{name}/start", status_code=202, response_model=VmDetail)
def start_vm(
    name: str,
    wait_for_vnc: bool = False,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    """wait_for_vnc holds the guest's vCPUs until a VNC client actually
    connects (see bhyve.build_plan) — lets the UI's auto-open-VNC-on-start
    action catch the BIOS screen every time, with no race against however
    long the OS takes to launch the viewer. Returns as soon as the bhyve
    process itself is confirmed alive, same as any other start — this
    doesn't block the HTTP request on a client actually connecting."""
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.start_guest(datastore_path, name, wait_for_vnc=wait_for_vnc)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/stop", status_code=202)
def stop_vm(name: str, user: User = Depends(require_operator)) -> dict[str, str]:
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.stop_guest(datastore_path, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"name": name, "action": "stop"}


@router.post("/{name}/poweroff", status_code=202, response_model=VmDetail)
def poweroff_vm(
    name: str, user: User = Depends(require_operator), session: Session = Depends(get_session)
) -> VmDetail:
    """Hard power off — bypasses the guest entirely (bhyvectl
    --force-poweroff), unlike /stop's graceful ACPI event. For a guest
    that won't respond to /stop (e.g. an installer with no acpid)."""
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.force_poweroff(datastore_path, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/restart", status_code=202, response_model=VmDetail)
def restart_vm(
    name: str,
    wait_for_vnc: bool = False,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    """Soft restart — the same graceful ACPI event /stop sends, then
    starts the guest again once it's actually finished powering off.
    Blocks for up to actions.restart_guest's timeout; doesn't escalate to
    a hard power off on its own if the guest ignores ACPI. wait_for_vnc —
    see start_vm."""
    settings = get_settings()
    datastore_path = _resolve_datastore(settings, name)
    try:
        actions.restart_guest(datastore_path, name, wait_for_vnc=wait_for_vnc)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(datastore_path, name)
    assert guest is not None
    return _detail(session, guest)
