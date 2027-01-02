from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings
from . import jobs as jobs_storage

_CHUNK_SIZE = 1024 * 1024
_KIND = "jail_release_download"
_KEEP_RECENT_JOBS_PER_RELEASE = 3
_URL_TEMPLATE = "https://download.freebsd.org/releases/amd64/amd64/{release}/base.txz"
# A small, known-good set rather than scraping download.freebsd.org's own
# directory listing at runtime -- one more network call bhyad would
# depend on just to populate a dropdown, for a list that changes maybe
# twice a year. Update this list by hand as new releases ship.
KNOWN_RELEASES: tuple[str, ...] = ("14.4-RELEASE", "14.5-RELEASE", "15.1-RELEASE", "15.2-RELEASE")


class JailReleaseError(RuntimeError):
    pass


def cache_dir(settings: Settings) -> Path:
    return settings.datastore_paths[0] / ".jail-releases"


def tarball_path(settings: Settings, release: str) -> Path:
    return cache_dir(settings) / release / "base.txz"


def is_cached(settings: Settings, release: str) -> bool:
    return tarball_path(settings, release).is_file()


def cached_size(settings: Settings, release: str) -> int | None:
    path = tarball_path(settings, release)
    return path.stat().st_size if path.is_file() else None


def purge(session: Session, settings: Settings, release: str) -> None:
    if not is_cached(settings, release):
        raise JailReleaseError(f"{release!r} isn't downloaded")
    active = any(
        job.payload.get("release") == release and job.status in ("pending", "downloading")
        for job in jobs_storage.list_jobs(session, _KIND)
    )
    if active:
        raise JailReleaseError(f"a download for {release!r} is already in progress")
    tarball_path(settings, release).unlink()


@dataclass(frozen=True)
class DownloadJobView:
    id: str
    release: str
    status: str
    bytes_downloaded: int
    total_bytes: int | None
    error: str | None


def _to_view(job) -> DownloadJobView:
    return DownloadJobView(
        id=job.id,
        release=job.payload["release"],
        status=job.status,
        bytes_downloaded=job.progress_bytes,
        total_bytes=job.total_bytes,
        error=job.error,
    )


def create_download_job(session: Session, settings: Settings, release: str) -> DownloadJobView:
    if release not in KNOWN_RELEASES:
        raise JailReleaseError(f"unknown release: {release!r}")
    if is_cached(settings, release):
        raise JailReleaseError(f"{release!r} is already downloaded")

    dest = tarball_path(settings, release)
    dest.parent.mkdir(parents=True, exist_ok=True)

    job = jobs_storage.create_job(
        session,
        _KIND,
        {"release": release, "url": _URL_TEMPLATE.format(release=release), "dest_path": str(dest)},
    )
    return _to_view(job)


def get_job(session: Session, job_id: str) -> DownloadJobView | None:
    job = jobs_storage.get_job(session, job_id)
    return _to_view(job) if job is not None and job.kind == _KIND else None


def list_jobs(session: Session) -> list[DownloadJobView]:
    return [_to_view(job) for job in jobs_storage.list_jobs(session, _KIND)]


def _prune_old_jobs(session: Session, release: str) -> None:
    jobs = [job for job in jobs_storage.list_jobs(session, _KIND) if job.payload.get("release") == release]
    stale = jobs[_KEEP_RECENT_JOBS_PER_RELEASE:]  # list_jobs is already newest-first
    if not stale:
        return
    for job in stale:
        session.delete(job)
    session.commit()


def run_download_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """Downloads a release's base.txz straight to its cache path -- no
    conversion step (unlike cloud_images.py's qemu-img/xz handling for
    VM disk images): a release tarball is extracted as-is by `tar` into
    each jail's root, so the cached file IS the final artifact."""
    session = session_factory()
    try:
        job = jobs_storage.get_job(session, job_id)
        if job is None:
            return
        url = job.payload["url"]
        release = job.payload["release"]
        dest_path = Path(job.payload["dest_path"])
    finally:
        session.close()

    def open_stream() -> tuple:
        stream_cm = httpx.stream("GET", url, follow_redirects=True, timeout=30)
        response = stream_cm.__enter__()
        try:
            response.raise_for_status()
        except Exception:
            stream_cm.__exit__(None, None, None)
            raise
        content_length = response.headers.get("content-length")
        total = int(content_length) if content_length else None

        def chunks():
            try:
                yield from response.iter_bytes(_CHUNK_SIZE)
            finally:
                stream_cm.__exit__(None, None, None)

        return chunks(), total

    jobs_storage.run_stream_to_file_job(
        session_factory,
        job_id,
        open_stream=open_stream,
        dest_path=dest_path,
        running_status="downloading",
    )

    session = session_factory()
    try:
        _prune_old_jobs(session, release)
    finally:
        session.close()
