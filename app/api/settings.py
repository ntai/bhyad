from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import resolve_datastore_path
from ..db import get_session
from ..schemas import RestoreRequest, RestoreResultOut, SettingsOut, VmDirRequest
from ..storage import backup as backup_storage
from ..storage import settings as settings_storage

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _settings_out(session: Session) -> SettingsOut:
    return SettingsOut(
        vm_dirs=settings_storage.get_vm_dirs(session),
        autostart=settings_storage.get_autostart_names(session),
    )


@router.get("", response_model=SettingsOut)
def get_settings_endpoint(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> SettingsOut:
    return _settings_out(session)


@router.post("/vm_dirs", response_model=SettingsOut, status_code=201)
def add_vm_dir(
    payload: VmDirRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SettingsOut:
    if resolve_datastore_path(payload.spec) is None:
        raise HTTPException(status_code=409, detail=f"{payload.spec!r} does not resolve to a path")
    settings_storage.add_vm_dir(session, payload.spec)
    return _settings_out(session)


@router.delete("/vm_dirs", response_model=SettingsOut)
def remove_vm_dir(
    payload: VmDirRequest = Body(...),
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SettingsOut:
    remaining = settings_storage.get_vm_dirs(session)
    if payload.spec in remaining and len(remaining) <= 1:
        raise HTTPException(status_code=409, detail="can't remove the last datastore")
    settings_storage.remove_vm_dir(session, payload.spec)
    return _settings_out(session)


@router.post("/import", response_model=SettingsOut)
def import_settings(
    user: User = Depends(require_operator), session: Session = Depends(get_session)
) -> SettingsOut:
    try:
        settings_storage.import_from_rc_conf(session)
    except settings_storage.SettingsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _settings_out(session)


@router.post("/export", response_model=SettingsOut)
def export_settings(
    user: User = Depends(require_operator), session: Session = Depends(get_session)
) -> SettingsOut:
    try:
        settings_storage.export_to_rc_conf(session)
    except settings_storage.SettingsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _settings_out(session)


@router.get("/backup")
def backup_settings(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> PlainTextResponse:
    return PlainTextResponse(
        backup_storage.export_yaml(session),
        media_type="application/yaml",
        headers={"Content-Disposition": 'attachment; filename="bhyad-backup.yaml"'},
    )


@router.post("/restore", response_model=RestoreResultOut)
def restore_settings(
    payload: RestoreRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> RestoreResultOut:
    try:
        result = backup_storage.restore_yaml(session, payload.yaml)
    except backup_storage.BackupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RestoreResultOut(
        vm_dirs=result.vm_dirs,
        autostart=result.autostart,
        iso_directories=result.iso_directories,
        disk_directories=result.disk_directories,
        warnings=result.warnings,
    )
