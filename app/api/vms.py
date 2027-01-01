from __future__ import annotations

import secrets

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..db import get_session, get_session_factory
from .. import host
from ..schemas import (
    CdromAttach,
    DiskAttach,
    DiskAttachExisting,
    DiskCopyJobOut,
    DiskCopyRequest,
    DiskCreate,
    DiskTypeUpdate,
    LocateIpResult,
    NetworkCreate,
    SnapshotCreate,
    SnapshotList,
    SnapshotOut,
    VmCreate,
    VmDetail,
    VmSummary,
    VmUpdate,
)
from ..storage import disk_copy
from ..storage import guests as guests_storage
from ..storage import isos
from ..vmbhyve import actions, netconf
from ..vmbhyve.guest import Guest, find_guest_datastore, list_guests, load_guest

router = APIRouter(prefix="/api/vms", tags=["vms"])


def _check_iso_path(session: Session, iso_path: str | None) -> None:
    if iso_path is None:
        return
    directories = isos.list_iso_directories(session)
    known_isos = {iso.path for iso in isos.list_isos(directories)}
    if iso_path not in known_isos:
        raise HTTPException(status_code=409, detail=f"{iso_path!r} is not in a configured ISO directory")


def _require_guest(session: Session, name: str) -> None:
    """404 if no guest named `name` exists — every route that operates on
    an existing guest checks this first, same as the old single-path
    'does this guest exist' check via load_guest(...) is None, just
    backed by a database lookup instead of scanning datastore
    directories for a matching .conf file."""
    if find_guest_datastore(session, name) is None:
        raise HTTPException(status_code=404, detail=f"VM {name!r} not found")


def _autostart(session: Session, name: str) -> bool:
    row = guests_storage.get_guest(session, name)
    return row is not None and row.autostart


def _summary(session: Session, guest: Guest) -> VmSummary:
    return VmSummary.from_guest(guest, autostart=_autostart(session, guest.name))


def _detail(session: Session, guest: Guest) -> VmDetail:
    return VmDetail.from_guest(guest, autostart=_autostart(session, guest.name))


@router.get("", response_model=list[VmSummary])
def get_vms(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[VmSummary]:
    return [_summary(session, guest) for guest in list_guests(session)]


@router.post("", status_code=201, response_model=VmSummary)
def create_vm(
    payload: VmCreate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmSummary:
    settings = get_settings()
    if find_guest_datastore(session, payload.name) is not None:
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
            session,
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
            graphics_res=payload.graphics_res,
            iso_path=payload.iso_path,
        )
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, payload.name)
    assert guest is not None
    return _summary(session, guest)


@router.get("/{name}", response_model=VmDetail)
def get_vm(
    name: str, user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> VmDetail:
    _require_guest(session, name)
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.patch("/{name}", response_model=VmDetail)
def update_vm(
    name: str,
    payload: VmUpdate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    try:
        actions.update_guest(
            session, name, cpu=payload.cpu, memory=payload.memory, graphics_res=payload.graphics_res
        )
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if payload.autostart is not None:
        guests_storage.set_autostart(session, name, payload.autostart)
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks", status_code=201, response_model=VmDetail)
def add_disk(
    name: str,
    payload: DiskCreate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    try:
        actions.add_disk(session, name, size=payload.size, directory=payload.directory, filename=payload.filename)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks/physical", status_code=201, response_model=VmDetail)
def attach_physical_disk(
    name: str,
    payload: DiskAttach,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)

    disk = next((d for d in host.list_disks(session) if d.device == payload.device), None)
    if disk is None:
        raise HTTPException(status_code=404, detail=f"no such disk device: {payload.device!r}")
    if disk.used_by:
        raise HTTPException(
            status_code=409, detail=f"{payload.device} is already in use by {', '.join(disk.used_by)}"
        )

    device_path = host.resolve_stable_path(payload.device)
    try:
        actions.attach_physical_disk(session, name, device_path=device_path)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks/existing", status_code=201, response_model=VmDetail)
def attach_existing_disk(
    name: str,
    payload: DiskAttachExisting,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    try:
        actions.attach_existing_disk(session, name, disk_path=payload.path, is_cdrom=payload.is_cdrom)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/disks/reattach-seed-iso", status_code=201, response_model=VmDetail)
def reattach_seed_iso(
    name: str,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    try:
        actions.reattach_seed_iso(session, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/cdrom", status_code=201, response_model=VmDetail)
def attach_cdrom(
    name: str,
    payload: CdromAttach,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    _check_iso_path(session, payload.iso_path)

    try:
        actions.attach_iso(session, name, iso_path=payload.iso_path, boot_first=payload.boot_first)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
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
    _require_guest(session, name)
    try:
        actions.detach_disk(session, name, index=index, delete_file=delete_file)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.patch("/{name}/disks/{index}", response_model=VmDetail)
def update_disk(
    name: str,
    index: int,
    payload: DiskTypeUpdate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    try:
        actions.update_disk_type(session, name, index=index, disk_type=payload.type)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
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
    _require_guest(session, name)
    try:
        job = disk_copy.create_copy_job(
            session,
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
    _require_guest(session, name)
    try:
        actions.add_network(session, name, switch=payload.switch)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.delete("/{name}/networks/{index}", response_model=VmDetail)
def remove_network(
    name: str,
    index: int,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmDetail:
    _require_guest(session, name)
    try:
        actions.remove_network(session, name, index=index)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/networks/{index}/locate-ip", response_model=LocateIpResult)
def locate_network_ip(
    name: str,
    index: int,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> LocateIpResult:
    """Best-effort: pings every host on this network's physical subnet
    (populating the host's own ARP cache) and checks it for this
    interface's MAC — see netconf.locate_ip_by_mac for why this exists
    (bhyad has no visibility into whatever's actually handing out DHCP
    leases). Takes a few seconds; None back doesn't necessarily mean the
    guest's down, just that it didn't answer a ping in time."""
    _require_guest(session, name)
    net = next((n for n in guests_storage.list_networks(session, name) if n.network_index == index), None)
    if net is None:
        raise HTTPException(status_code=404, detail=f"network {index} not found")
    if not net.switch or not net.mac:
        return LocateIpResult(ip=None)
    try:
        ip = netconf.locate_ip_by_mac(net.switch, net.mac)
    except netconf.NetworkError:
        ip = None
    return LocateIpResult(ip=ip)


@router.post("/{name}/phone-home")
def phone_home(
    name: str,
    token: str,
    mac: str,
    ip: str,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    """Deliberately **not** behind Depends(require_viewer/operator) — the
    caller here is a guest VM's own first-boot runcmd (see
    app/vmbhyve/cloud_init.py's _phone_home_runcmd_entry), which has no
    bhyad user credentials to present. Authorized instead by the random
    per-guest token actions.deploy_preset_guest generates and embeds in
    the seed ISO, checked against GuestRecord.phone_home_token — wrong or
    missing token (including a guest never deployed with call-home
    enabled, which has no token at all) is rejected the same way. A MAC
    that doesn't match any of this guest's own network rows is a no-op,
    not an error, since a spoofed/foreign MAC reaching this far isn't
    this caller's problem to be told about."""
    row = guests_storage.get_guest(session, name)
    if row is None:
        raise HTTPException(status_code=404, detail=f"VM {name!r} not found")
    if not row.phone_home_token or not secrets.compare_digest(row.phone_home_token, token):
        raise HTTPException(status_code=403, detail="invalid token")
    net = next((n for n in guests_storage.list_networks(session, name) if n.mac == mac), None)
    if net is not None:
        net.reported_ip = ip
        session.commit()
    return {"status": "ok"}


@router.delete("/{name}", status_code=204)
def destroy_vm(
    name: str,
    delete_disk_indexes: list[int] = Query(default=[]),
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    _require_guest(session, name)
    try:
        actions.destroy_guest(session, name, delete_disk_indexes=frozenset(delete_disk_indexes))
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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
    _require_guest(session, name)
    try:
        actions.start_guest(session, name, wait_for_vnc=wait_for_vnc)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


@router.post("/{name}/stop", status_code=202)
def stop_vm(
    name: str, user: User = Depends(require_operator), session: Session = Depends(get_session)
) -> dict[str, str]:
    _require_guest(session, name)
    try:
        actions.stop_guest(session, name)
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
    _require_guest(session, name)
    try:
        actions.force_poweroff(session, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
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
    _require_guest(session, name)
    try:
        actions.restart_guest(session, name, wait_for_vnc=wait_for_vnc)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    guest = load_guest(session, name)
    assert guest is not None
    return _detail(session, guest)


def _snapshot_list(session: Session, name: str) -> SnapshotList:
    try:
        supported, snapshots, uncovered = actions.snapshot_info(session, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return SnapshotList(
        supported=supported,
        snapshots=[SnapshotOut(name=s.name, created=s.created, used_bytes=s.used_bytes) for s in snapshots],
        uncovered_disks=uncovered,
    )


@router.post("/{name}/convert-to-dataset", response_model=SnapshotList)
def convert_to_dataset(
    name: str, user: User = Depends(require_operator), session: Session = Depends(get_session)
) -> SnapshotList:
    _require_guest(session, name)
    try:
        actions.convert_guest_to_dataset(session, name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _snapshot_list(session, name)


@router.get("/{name}/snapshots", response_model=SnapshotList)
def get_snapshots(
    name: str, user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> SnapshotList:
    _require_guest(session, name)
    return _snapshot_list(session, name)


@router.post("/{name}/snapshots", status_code=201, response_model=SnapshotList)
def create_snapshot(
    name: str,
    payload: SnapshotCreate,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SnapshotList:
    _require_guest(session, name)
    try:
        actions.create_snapshot(session, name, payload.name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _snapshot_list(session, name)


@router.post("/{name}/snapshots/{snapshot}/rollback", response_model=SnapshotList)
def rollback_snapshot(
    name: str,
    snapshot: str,
    destroy_newer: bool = False,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SnapshotList:
    _require_guest(session, name)
    try:
        actions.rollback_snapshot(session, name, snapshot, destroy_newer=destroy_newer)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _snapshot_list(session, name)


@router.delete("/{name}/snapshots/{snapshot}", response_model=SnapshotList)
def delete_snapshot(
    name: str,
    snapshot: str,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SnapshotList:
    _require_guest(session, name)
    try:
        actions.delete_snapshot(session, name, snapshot)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _snapshot_list(session, name)
