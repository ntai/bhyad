from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..db import get_session, get_session_factory
from ..schemas import (
    IsoDeleteRequest,
    IsoDirectoryRequest,
    IsoDownloadJobOut,
    IsoDownloadRequest,
    IsoFileOut,
    IsoRenameRequest,
    PxeIsoOut,
)
from ..storage import isos

router = APIRouter(prefix="/api/isos", tags=["isos"])


@router.get("/pxe-isos", response_model=list[PxeIsoOut])
def get_pxe_isos(user: User = Depends(require_viewer)) -> list[PxeIsoOut]:
    settings = get_settings()
    return [PxeIsoOut(label=p.label, url=p.url, filename=p.filename) for p in settings.pxe_isos]


@router.get("/directories", response_model=list[str])
def get_iso_directories(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[str]:
    return isos.list_iso_directories(session)


@router.post("/directories", response_model=list[str], status_code=201)
def add_iso_directory(
    payload: IsoDirectoryRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> list[str]:
    try:
        return isos.add_iso_directory(session, payload.path)
    except isos.IsoError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/directories", response_model=list[str])
def remove_iso_directory(
    payload: IsoDirectoryRequest = Body(...),
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> list[str]:
    return isos.remove_iso_directory(session, payload.path)


@router.get("", response_model=list[IsoFileOut])
def get_isos(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[IsoFileOut]:
    directories = isos.list_iso_directories(session)
    return [IsoFileOut(**vars(iso)) for iso in isos.list_isos(directories)]


@router.delete("", status_code=204)
def delete_iso(
    payload: IsoDeleteRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    directories = isos.list_iso_directories(session)
    try:
        isos.delete_iso(directories, payload.path)
    except isos.IsoError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("", response_model=IsoFileOut)
def rename_iso(
    payload: IsoRenameRequest,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> IsoFileOut:
    directories = isos.list_iso_directories(session)
    try:
        iso = isos.rename_iso(directories, payload.path, payload.new_name)
    except isos.IsoError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return IsoFileOut(**vars(iso))


@router.get("/file")
def download_iso_file(
    path: str, user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> FileResponse:
    directories = isos.list_iso_directories(session)
    try:
        target = isos.resolve_iso_path(directories, path)
    except isos.IsoError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return FileResponse(target, filename=target.name, media_type="application/octet-stream")


@router.post("/upload", response_model=IsoFileOut, status_code=201)
async def upload_iso(
    directory: str,
    file: UploadFile,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> IsoFileOut:
    if directory not in isos.list_iso_directories(session):
        raise HTTPException(status_code=409, detail=f"{directory!r} is not a configured ISO directory")
    if not file.filename or not file.filename.lower().endswith(".iso"):
        raise HTTPException(status_code=422, detail="only .iso files are accepted")

    target = Path(directory) / Path(file.filename).name
    with target.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            out.write(chunk)
    stat = target.stat()
    return IsoFileOut(name=target.name, directory=directory, path=str(target), size=stat.st_size)


@router.post("/download", response_model=IsoDownloadJobOut, status_code=202)
def download_iso(
    payload: IsoDownloadRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> IsoDownloadJobOut:
    try:
        job = isos.create_download_job(
            session, url=payload.url, directory=payload.directory, filename=payload.filename
        )
    except isos.IsoError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(isos.run_download_job, get_session_factory(), job.id)
    return IsoDownloadJobOut.from_job(job)


@router.get("/download-jobs", response_model=list[IsoDownloadJobOut])
def get_download_jobs(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[IsoDownloadJobOut]:
    return [IsoDownloadJobOut.from_job(job) for job in isos.list_jobs(session)]


@router.get("/download-jobs/{job_id}", response_model=IsoDownloadJobOut)
def get_download_job(
    job_id: str, user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> IsoDownloadJobOut:
    job = isos.get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return IsoDownloadJobOut.from_job(job)
