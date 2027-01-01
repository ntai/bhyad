from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..db import get_session, get_session_factory
from ..schemas import CloudImageDownloadJobOut, CloudImagePresetOut, PresetDeployRequest, VmSummary
from ..storage import cloud_images
from ..storage import guests as guests_storage
from ..storage import template_repo
from ..vmbhyve import actions
from ..vmbhyve.guest import find_guest_datastore, load_guest

router = APIRouter(prefix="/api/presets", tags=["presets"])


def _find_preset_or_404(preset_id: str):
    settings = get_settings()
    preset = next((p for p in cloud_images.all_presets(settings) if p.id == preset_id), None)
    if preset is None:
        raise HTTPException(status_code=404, detail=f"preset {preset_id!r} not found")
    return settings, preset


def _preset_out(settings, p) -> CloudImagePresetOut:
    return CloudImagePresetOut(
        id=p.id,
        label=p.label,
        os_family=p.os_family,
        cached=cloud_images.is_cached(settings, p.id),
        size_bytes=cloud_images.cached_size(settings, p.id),
        packages=p.packages,
        runcmd=p.runcmd,
        description=p.description,
    )


@router.get("", response_model=list[CloudImagePresetOut])
def get_presets(user: User = Depends(require_viewer)) -> list[CloudImagePresetOut]:
    settings = get_settings()
    return [_preset_out(settings, p) for p in cloud_images.all_presets(settings)]


@router.post("/sync", response_model=list[CloudImagePresetOut])
def sync_templates(
    user: User = Depends(require_operator),
) -> list[CloudImagePresetOut]:
    settings = get_settings()
    try:
        template_repo.sync(settings)
    except template_repo.TemplateRepoError as exc:
        status_code = 503 if "not configured" in str(exc) else 409
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return [_preset_out(settings, p) for p in cloud_images.all_presets(settings)]


@router.post("/{preset_id}/download", status_code=202, response_model=CloudImageDownloadJobOut)
def download_preset_image(
    preset_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> CloudImageDownloadJobOut:
    settings, _preset = _find_preset_or_404(preset_id)
    try:
        job = cloud_images.create_download_job(session, settings, preset_id)
    except cloud_images.CloudImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(cloud_images.run_download_job, get_session_factory(), job.id)
    return CloudImageDownloadJobOut.from_job(job)


@router.get("/download-jobs", response_model=list[CloudImageDownloadJobOut])
def get_download_jobs(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[CloudImageDownloadJobOut]:
    return [CloudImageDownloadJobOut.from_job(job) for job in cloud_images.list_jobs(session)]


@router.get("/download-jobs/{job_id}", response_model=CloudImageDownloadJobOut)
def get_download_job(
    job_id: str, user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> CloudImageDownloadJobOut:
    job = cloud_images.get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return CloudImageDownloadJobOut.from_job(job)


@router.delete("/{preset_id}/cache", response_model=CloudImagePresetOut)
def purge_preset_image(
    preset_id: str,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> CloudImagePresetOut:
    settings, preset = _find_preset_or_404(preset_id)
    try:
        cloud_images.purge(session, settings, preset_id)
    except cloud_images.CloudImageError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _preset_out(settings, preset)


@router.post("/{preset_id}/deploy", status_code=201, response_model=VmSummary)
def deploy_preset(
    preset_id: str,
    payload: PresetDeployRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> VmSummary:
    settings, preset = _find_preset_or_404(preset_id)
    if find_guest_datastore(session, payload.name) is not None:
        raise HTTPException(status_code=409, detail=f"vm {payload.name!r} already exists")
    if not cloud_images.is_cached(settings, preset_id):
        raise HTTPException(
            status_code=409, detail=f"{preset.label} hasn't been downloaded yet — download it first"
        )

    try:
        actions.deploy_preset_guest(
            session,
            settings.datastore_paths[0],
            payload.name,
            base_image_path=cloud_images.raw_path(settings, preset_id),
            cpu=payload.cpu,
            memory=payload.memory,
            disk_size=payload.disk_size or preset.disk_size,
            switch=payload.switch,
            graphics=payload.graphics,
            graphics_res=payload.graphics_res,
            hostname=payload.hostname or payload.name,
            ssh_authorized_key=payload.ssh_authorized_key,
            packages=payload.packages,
            runcmd=payload.runcmd,
            public_url=settings.public_url,
            os_family=preset.os_family,
        )
        actions.start_guest(session, payload.name)
    except actions.VmActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    guest = load_guest(session, payload.name)
    assert guest is not None
    row = guests_storage.get_guest(session, payload.name)
    autostart = row is not None and row.autostart
    return VmSummary.from_guest(guest, autostart=autostart)
