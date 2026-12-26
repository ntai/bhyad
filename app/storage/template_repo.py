from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from ruamel.yaml import YAML

from ..config import CloudImagePreset, Settings

logger = logging.getLogger(__name__)
_yaml = YAML(typ="safe")
_GIT_TIMEOUT = 60


class TemplateRepoError(RuntimeError):
    pass


def repo_dir(settings: Settings) -> Path:
    return settings.datastore_paths[0] / ".template-repo"


def sync(settings: Settings) -> None:
    """Clones template_repo_url on first use, pulls on every call after —
    a plain git repo, no new dependency (git's already on this host) and
    no GitHub-specific API, so any git remote works. Raises
    TemplateRepoError if unconfigured or git itself fails; callers
    (app/main.py's startup sync, the /sync API route) decide whether
    that's fatal."""
    if not settings.template_repo_url:
        raise TemplateRepoError("template_repo_url is not configured")

    path = repo_dir(settings)
    if (path / ".git").is_dir():
        argv = ["git", "-C", str(path), "pull", "--ff-only"]
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        argv = ["git", "clone", "--depth", "1", settings.template_repo_url, str(path)]

    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=_GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise TemplateRepoError(f"git sync timed out: {exc}") from exc
    if result.returncode != 0:
        raise TemplateRepoError(f"git sync failed: {result.stderr.strip()}")


def list_synced_presets(settings: Settings) -> list[CloudImagePreset]:
    """Scans <repo_dir>/templates/*/template.yaml — [] if sync() has never
    run yet (or templates/ doesn't exist). A malformed manifest is logged
    and skipped, same isolate-and-continue style as migration.py's
    sweep_import_untracked_guests — one bad template.yaml never hides the
    rest of the catalog."""
    templates_dir = repo_dir(settings) / "templates"
    if not templates_dir.is_dir():
        return []

    presets: list[CloudImagePreset] = []
    for entry in sorted(templates_dir.iterdir()):
        manifest = entry / "template.yaml"
        if not entry.is_dir() or not manifest.is_file():
            continue
        try:
            data = _yaml.load(manifest.read_text()) or {}
            presets.append(CloudImagePreset.from_mapping(entry.name, data))
        except Exception:
            logger.warning("skipping invalid template manifest %s", manifest, exc_info=True)
    return presets
