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


def scan_templates_dir(templates_dir: Path) -> list[CloudImagePreset]:
    """Scans <templates_dir>/*/template.yaml — [] if the directory doesn't
    exist. A malformed manifest is logged and skipped, same isolate-and-
    continue style as migration.py's sweep_import_untracked_guests — one
    bad template.yaml never hides the rest of the catalog. Shared by
    list_synced_presets (templates_dir = <repo_dir>/templates) and
    list_local_dir_presets (templates_dir = each entry of Settings.template_dirs itself
    — no extra "templates/" nesting needed when you're already pointing
    straight at it)."""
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


def list_synced_presets(settings: Settings) -> list[CloudImagePreset]:
    """[] if sync() has never run yet (or templates/ doesn't exist)."""
    return scan_templates_dir(repo_dir(settings) / "templates")


def list_local_dir_presets(settings: Settings) -> list[CloudImagePreset]:
    """[] if no template_dirs are configured. Scans every configured
    directory and merges the results by id — a later directory in the
    list wins over an earlier one for the same id, same "later wins"
    rule all_presets uses across its own merge layers — so e.g. a
    second, more-specific collection can override one entry from a
    shared general-purpose one without needing to duplicate the rest."""
    by_id: dict[str, CloudImagePreset] = {}
    for templates_dir in settings.template_dirs:
        for preset in scan_templates_dir(templates_dir):
            by_id[preset.id] = preset
    return list(by_id.values())
