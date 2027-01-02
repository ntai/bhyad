"""CRUD/lifecycle routes for native FreeBSD jails, plus a jexec shell
console -- the jail equivalent of app/api/vms.py and the serial half of
app/api/console.py. Deliberately its own router/module rather than
folded into either of those: jails are a separate guest kind with their
own table (app/models.py's JailRecord) and their own, much simpler
lifecycle (see app/vmbhyve/jail.py)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import tty

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, WebSocket, status

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..db import get_session, get_session_factory
from ..schemas import JailCreate, JailReleaseDownloadJobOut, JailReleaseOut, JailSummary, JailUpdate
from ..storage import jail_releases
from ..storage import jails as storage_jails
from ..vmbhyve import jail as vmjail
from ..vmbhyve import serial_log
from ..vmbhyve.guest import GuestStatus
from .console import _authorized, _bridge

router = APIRouter(prefix="/api/jails", tags=["jails"])

_NOT_FOUND = 4404
_UNAVAILABLE = 4409


def _autostart(session, name: str) -> bool:
    row = storage_jails.get_jail(session, name)
    return row is not None and row.autostart


@router.get("", response_model=list[JailSummary])
def list_jails(session=Depends(get_session), user: User = Depends(require_viewer)) -> list[JailSummary]:
    return [JailSummary.from_jail(j) for j in vmjail.list_jails(session)]


@router.post("", status_code=201, response_model=JailSummary)
def create_jail(
    payload: JailCreate, session=Depends(get_session), user: User = Depends(require_operator)
) -> JailSummary:
    settings = get_settings()
    if not jail_releases.is_cached(settings, payload.release):
        raise HTTPException(
            status_code=409, detail=f"release {payload.release!r} hasn't been downloaded yet"
        )
    try:
        vmjail.create_jail(
            session,
            settings.datastore_paths[0],
            payload.name,
            release=payload.release,
            ip4_addr=payload.ip4_addr,
            use_dhcp=payload.use_dhcp,
            switch=payload.switch,
            base_tarball_path=jail_releases.tarball_path(settings, payload.release),
        )
    except vmjail.JailActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    jail = vmjail.load_jail(session, payload.name)
    assert jail is not None
    return JailSummary.from_jail(jail)


def _require_jail(session, name: str):
    jail = vmjail.load_jail(session, name)
    if jail is None:
        raise HTTPException(status_code=404, detail=f"no such jail: {name!r}")
    return jail


@router.get("/{name}", response_model=JailSummary)
def get_jail(
    name: str, session=Depends(get_session), user: User = Depends(require_viewer)
) -> JailSummary:
    return JailSummary.from_jail(_require_jail(session, name))


@router.patch("/{name}", response_model=JailSummary)
def update_jail(
    name: str,
    payload: JailUpdate,
    session=Depends(get_session),
    user: User = Depends(require_operator),
) -> JailSummary:
    _require_jail(session, name)
    try:
        vmjail.update_jail(
            session, name, ip4_addr=payload.ip4_addr, use_dhcp=payload.use_dhcp, switch=payload.switch
        )
    except vmjail.JailActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JailSummary.from_jail(_require_jail(session, name))


@router.delete("/{name}", status_code=204, response_model=None)
def destroy_jail(name: str, session=Depends(get_session), user: User = Depends(require_operator)) -> None:
    _require_jail(session, name)
    try:
        vmjail.destroy_jail(session, name)
    except vmjail.JailActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{name}/start", status_code=202, response_model=JailSummary)
def start_jail(
    name: str, session=Depends(get_session), user: User = Depends(require_operator)
) -> JailSummary:
    _require_jail(session, name)
    try:
        vmjail.start_jail(session, name)
    except vmjail.JailActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JailSummary.from_jail(_require_jail(session, name))


@router.post("/{name}/stop", status_code=202, response_model=JailSummary)
def stop_jail(
    name: str, session=Depends(get_session), user: User = Depends(require_operator)
) -> JailSummary:
    _require_jail(session, name)
    try:
        vmjail.stop_jail(session, name)
    except vmjail.JailActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JailSummary.from_jail(_require_jail(session, name))


# --- release tarball cache/download (mirrors app/api/presets.py) ---

_releases_router = APIRouter(prefix="/api/jail-releases", tags=["jails"])


@_releases_router.get("", response_model=list[JailReleaseOut])
def get_releases(user: User = Depends(require_viewer)) -> list[JailReleaseOut]:
    settings = get_settings()
    return [
        JailReleaseOut(
            release=release,
            cached=jail_releases.is_cached(settings, release),
            size_bytes=jail_releases.cached_size(settings, release),
        )
        for release in jail_releases.KNOWN_RELEASES
    ]


@_releases_router.post(
    "/{release}/download", status_code=202, response_model=JailReleaseDownloadJobOut
)
def download_release(
    release: str,
    background_tasks: BackgroundTasks,
    session=Depends(get_session),
    user: User = Depends(require_operator),
) -> JailReleaseDownloadJobOut:
    settings = get_settings()
    try:
        job = jail_releases.create_download_job(session, settings, release)
    except jail_releases.JailReleaseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(jail_releases.run_download_job, get_session_factory(), job.id)
    return JailReleaseDownloadJobOut.from_job(job)


@_releases_router.get("/download-jobs", response_model=list[JailReleaseDownloadJobOut])
def get_download_jobs(
    session=Depends(get_session), user: User = Depends(require_viewer)
) -> list[JailReleaseDownloadJobOut]:
    return [JailReleaseDownloadJobOut.from_job(j) for j in jail_releases.list_jobs(session)]


@_releases_router.get("/download-jobs/{job_id}", response_model=JailReleaseDownloadJobOut)
def get_download_job(
    job_id: str, session=Depends(get_session), user: User = Depends(require_viewer)
) -> JailReleaseDownloadJobOut:
    job = jail_releases.get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"no such job: {job_id!r}")
    return JailReleaseDownloadJobOut.from_job(job)


@_releases_router.delete("/{release}/cache", response_model=JailReleaseOut)
def purge_release(
    release: str, session=Depends(get_session), user: User = Depends(require_operator)
) -> JailReleaseOut:
    settings = get_settings()
    try:
        jail_releases.purge(session, settings, release)
    except jail_releases.JailReleaseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JailReleaseOut(
        release=release,
        cached=jail_releases.is_cached(settings, release),
        size_bytes=jail_releases.cached_size(settings, release),
    )


# --- jexec shell console ---


async def _open_jail(websocket: WebSocket, name: str):
    """Authorize and accept, returning the jail if it's running -- same
    shape as console.py's _open, for a jail instead of a VM."""
    if not _authorized(websocket):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return None
    await websocket.accept()

    def load():
        with get_session_factory()() as session:
            return vmjail.load_jail(session, name)

    jail = await asyncio.to_thread(load)
    if jail is None:
        await websocket.close(code=_NOT_FOUND, reason="no such jail")
    elif jail.status != GuestStatus.RUNNING:
        await websocket.close(code=_UNAVAILABLE, reason="jail is not running")
    else:
        return jail
    return None


@router.websocket("/{name}/console/shell")
async def jail_console_shell(websocket: WebSocket, name: str) -> None:
    jail = await _open_jail(websocket, name)
    if jail is None:
        return

    master_fd, slave_fd = os.openpty()
    tty.setraw(master_fd)
    process = subprocess.Popen(
        ["jexec", name, "/bin/sh"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        start_new_session=True,
    )
    os.close(slave_fd)
    # Reaps the shell once it exits (e.g. the user types "exit") so it
    # never lingers as a zombie -- nothing else in this request ever
    # calls wait() on it, since the read side learns about the exit
    # independently (EOF on master_fd once the slave side has no more
    # writers) via serial_log's own capture thread.
    threading.Thread(target=process.wait, daemon=True).start()

    serial_log.start_fd(name, master_fd)
    entry = serial_log.subscribe(name)
    if entry is None:
        await websocket.close(code=_UNAVAILABLE, reason="could not start a shell session")
        return
    _, queue = entry

    async def read() -> bytes:
        return await queue.get()

    async def write(data: bytes) -> None:
        serial_log.write(name, data)

    try:
        await _bridge(websocket, read, write)
    finally:
        serial_log.unsubscribe(name, entry)
