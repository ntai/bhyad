from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy.orm import Session, sessionmaker

from ..config import CloudImagePreset, Settings
from . import jobs as jobs_storage
from . import template_repo

_CHUNK_SIZE = 1024 * 1024
_KIND = "cloud_image_download"
_QEMU_IMG_TIMEOUT = 1800
# Once a download finishes (success or error), the preset's own `cached`
# flag is the lasting record of whether it worked — a job row beyond
# this many past attempts for the same preset isn't worth keeping
# around, so run_download_job prunes down to this count every time one
# finishes.
_KEEP_RECENT_JOBS_PER_PRESET = 3


class CloudImageError(RuntimeError):
    pass


def all_presets(settings: Settings) -> list[CloudImagePreset]:
    """template_dirs -> git-synced templates (template_repo_url) ->
    bhyad.yaml overrides (settings.cloud_image_presets — see config.py,
    that field holds only the bhyad.yaml-sourced half), merged by id,
    later wins. No presets are hardcoded in Python — see templates/ at
    the repo root for the ones bhyad ships with; list that path in
    template_dirs to get them. Deliberately not folded into Settings/
    get_settings() itself: that's @lru_cache'd for the process lifetime,
    but both a template_dirs edit and "Sync now" need to show up
    immediately, so both halves are read fresh from disk on every call —
    cheap (a handful of small YAML files), unlike settings' other
    one-time-at-startup work."""
    by_id = {p.id: p for p in template_repo.list_local_dir_presets(settings)}
    by_id.update({p.id: p for p in template_repo.list_synced_presets(settings)})
    by_id.update({p.id: p for p in settings.cloud_image_presets})
    return list(by_id.values())


def _find_preset(settings: Settings, preset_id: str) -> CloudImagePreset:
    preset = next((p for p in all_presets(settings) if p.id == preset_id), None)
    if preset is None:
        raise CloudImageError(f"unknown preset: {preset_id!r}")
    return preset


def cache_dir(settings: Settings) -> Path:
    return settings.datastore_paths[0] / ".cloud-images"


def raw_path(settings: Settings, preset_id: str) -> Path:
    return cache_dir(settings) / f"{preset_id}.raw"


def is_cached(settings: Settings, preset_id: str) -> bool:
    return raw_path(settings, preset_id).is_file()


def cached_size(settings: Settings, preset_id: str) -> int | None:
    path = raw_path(settings, preset_id)
    return path.stat().st_size if path.is_file() else None


def purge(session: Session, settings: Settings, preset_id: str) -> None:
    """Deletes the cached raw image so disk space can be reclaimed. Safe
    regardless of how many VMs were already deployed from it — deploy
    copies the base image into each guest's own disk file (see
    actions.deploy_preset_guest) rather than referencing it, so existing
    VMs are untouched. Only blocked while a download/convert for this
    preset is actively running, to avoid deleting out from under it."""
    if not is_cached(settings, preset_id):
        raise CloudImageError(f"{preset_id!r} isn't downloaded")
    active = any(
        job.payload.get("preset_id") == preset_id
        and job.status in ("pending", "downloading", "converting")
        for job in jobs_storage.list_jobs(session, _KIND)
    )
    if active:
        raise CloudImageError(f"a download for {preset_id!r} is already in progress")
    raw_path(settings, preset_id).unlink()


@dataclass(frozen=True)
class DownloadJobView:
    id: str
    preset_id: str
    status: str
    bytes_downloaded: int
    total_bytes: int | None
    error: str | None


def _to_view(job) -> DownloadJobView:
    return DownloadJobView(
        id=job.id,
        preset_id=job.payload["preset_id"],
        status=job.status,
        bytes_downloaded=job.progress_bytes,
        total_bytes=job.total_bytes,
        error=job.error,
    )


def create_download_job(session: Session, settings: Settings, preset_id: str) -> DownloadJobView:
    preset = _find_preset(settings, preset_id)
    if is_cached(settings, preset_id):
        raise CloudImageError(f"{preset_id!r} is already downloaded")

    directory = cache_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    src_path = directory / f"{preset_id}.src"

    job = jobs_storage.create_job(
        session,
        _KIND,
        {
            "preset_id": preset_id,
            "url": preset.url,
            "src_path": str(src_path),
            "raw_path": str(raw_path(settings, preset_id)),
        },
    )
    return _to_view(job)


def get_job(session: Session, job_id: str) -> DownloadJobView | None:
    job = jobs_storage.get_job(session, job_id)
    return _to_view(job) if job is not None and job.kind == _KIND else None


def list_jobs(session: Session) -> list[DownloadJobView]:
    return [_to_view(job) for job in jobs_storage.list_jobs(session, _KIND)]


_XZ_MAGIC = b"\xfd7zXZ\x00"


def _decompress_if_needed(src_path: Path) -> Path:
    """Sniffs for xz's magic bytes rather than trusting the URL's own
    extension — FreeBSD's official VM-IMAGES are published .xz-compressed
    only (https://download.freebsd.org/releases/VM-IMAGES/), unlike
    Ubuntu/Debian's plain qcow2 cloud images, so qemu-img would otherwise
    fail to recognize the compressed stream as any known disk format.
    Returns src_path itself, untouched, for anything that isn't xz."""
    with open(src_path, "rb") as f:
        if f.read(len(_XZ_MAGIC)) != _XZ_MAGIC:
            return src_path
    decompressed = src_path.with_name(src_path.name + ".decompressed")
    with open(decompressed, "wb") as out:
        result = subprocess.run(
            ["xz", "-dc", str(src_path)], stdout=out, stderr=subprocess.PIPE, timeout=_QEMU_IMG_TIMEOUT
        )
    if result.returncode != 0:
        decompressed.unlink(missing_ok=True)
        raise CloudImageError(f"xz decompress failed: {result.stderr.decode(errors='replace').strip()}")
    return decompressed


def _convert_to_raw(src_path: Path, raw_path: Path) -> None:
    """qemu-img autodetects the source format (qcow2 either way — Ubuntu's
    cloud image is qcow2 despite its .img extension, Debian's is an
    explicit .qcow2; FreeBSD's is raw, post-decompression), so no format
    needs to be told upfront. Converts to a .tmp sibling first so a
    crash/failure never leaves a half-written file at raw_path looking
    like a valid cached image."""
    tmp_raw = raw_path.with_name(raw_path.name + ".tmp")
    decompressed_path: Path | None = None
    try:
        convert_source = _decompress_if_needed(src_path)
        if convert_source != src_path:
            decompressed_path = convert_source
        result = subprocess.run(
            ["qemu-img", "convert", "-O", "raw", str(convert_source), str(tmp_raw)],
            capture_output=True,
            text=True,
            timeout=_QEMU_IMG_TIMEOUT,
        )
        if result.returncode != 0:
            raise CloudImageError(f"qemu-img convert failed: {result.stderr.strip()}")
        tmp_raw.rename(raw_path)
    finally:
        tmp_raw.unlink(missing_ok=True)
        if decompressed_path is not None:
            decompressed_path.unlink(missing_ok=True)
        # Only the converted raw image is cached long-term — the
        # downloaded qcow2 is pure intermediate state, whether conversion
        # just succeeded or failed; either way the next attempt (if any)
        # downloads fresh rather than guessing whether a leftover .src is
        # still intact.
        src_path.unlink(missing_ok=True)


def _prune_old_jobs(session: Session, preset_id: str) -> None:
    jobs = [
        job for job in jobs_storage.list_jobs(session, _KIND) if job.payload.get("preset_id") == preset_id
    ]
    stale = jobs[_KEEP_RECENT_JOBS_PER_PRESET:]  # list_jobs is already newest-first
    if not stale:
        return
    for job in stale:
        session.delete(job)
    session.commit()


def run_download_job(session_factory: sessionmaker[Session], job_id: str) -> None:
    """Downloads the preset's image to a .src file, then converts it to
    the raw format bhyve's virtio-blk needs — see
    jobs_storage.run_stream_to_file_job for the shared chunked-copy-with-
    progress download mechanics (identical to isos.run_download_job) and
    its on_complete hook, which is what the conversion step runs under."""
    session = session_factory()
    try:
        job = jobs_storage.get_job(session, job_id)
        if job is None:
            return
        url = job.payload["url"]
        preset_id = job.payload["preset_id"]
        src_path = Path(job.payload["src_path"])
        target_raw_path = Path(job.payload["raw_path"])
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
        dest_path=src_path,
        running_status="downloading",
        on_complete=lambda path: _convert_to_raw(path, target_raw_path),
        on_complete_status="converting",
    )

    # run_stream_to_file_job never raises — it catches everything itself
    # and leaves the job in "done" or "error" — so this always runs right
    # after the job has reached its final status, regardless of outcome.
    session = session_factory()
    try:
        _prune_old_jobs(session, preset_id)
    finally:
        session.close()
