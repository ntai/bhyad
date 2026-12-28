from __future__ import annotations

import dataclasses
import subprocess

import pytest

from app import auth
from app.storage import template_repo

_GIT_ENV = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]


def _run_git(repo_dir, *args):
    subprocess.run(["git", *_GIT_ENV, "-C", str(repo_dir), *args], check=True, capture_output=True, text=True)


def _init_source_repo(path, template_files: dict[str, str]):
    path.mkdir(parents=True, exist_ok=True)
    _run_git(path, "init", "-q")
    for rel_path, content in template_files.items():
        file_path = path / rel_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content)
    _run_git(path, "add", "-A")
    _run_git(path, "commit", "-q", "-m", "templates")
    return path


@pytest.fixture
def settings(tmp_path, tmp_path_factory):
    source_repo = tmp_path_factory.mktemp("source-repo-parent") / "repo"
    _init_source_repo(
        source_repo,
        {
            "templates/ubuntu-24.04/template.yaml": (
                "label: Ubuntu 24.04 LTS\n"
                "os_family: ubuntu\n"
                "url: https://example.com/ubuntu-24.04.img\n"
                "filename: ubuntu-24.04.img\n"
                "disk_size: 20G\n"
                "packages: [nginx, git]\n"
                "runcmd: ['echo hi']\n"
                "description: \"Log in as 'ubuntu' with your SSH key, no password is set.\"\n"
            ),
        },
    )
    return dataclasses.replace(
        auth._settings, datastore_paths=[tmp_path], template_repo_url=str(source_repo)
    ), source_repo


def test_list_synced_presets_empty_before_any_sync(settings):
    s, _source = settings
    assert template_repo.list_synced_presets(s) == []


def test_sync_clones_then_list_synced_presets_parses_manifest(settings):
    s, _source = settings
    template_repo.sync(s)

    presets = template_repo.list_synced_presets(s)
    assert [p.id for p in presets] == ["ubuntu-24.04"]
    preset = presets[0]
    assert preset.label == "Ubuntu 24.04 LTS"
    assert preset.os_family == "ubuntu"
    assert preset.url == "https://example.com/ubuntu-24.04.img"
    assert preset.disk_size == "20G"
    assert preset.packages == ["nginx", "git"]
    assert preset.runcmd == ["echo hi"]
    assert preset.description == "Log in as 'ubuntu' with your SSH key, no password is set."


def test_list_local_dir_presets_empty_when_unconfigured(tmp_path):
    s = dataclasses.replace(auth._settings, datastore_paths=[tmp_path], template_dirs=[])
    assert template_repo.list_local_dir_presets(s) == []


def test_list_local_dir_presets_parses_manifests_directly(tmp_path):
    # Unlike the repo-synced case, a template_dirs entry points straight
    # at the directory containing <id>/template.yaml entries — no extra
    # "templates/" nesting, since the caller is already naming "my
    # templates folder" directly.
    template_dir = tmp_path / "my-templates"
    (template_dir / "ubuntu-24.04").mkdir(parents=True)
    (template_dir / "ubuntu-24.04" / "template.yaml").write_text(
        "label: Ubuntu 24.04 LTS\nos_family: ubuntu\nurl: https://example.com/ubuntu-24.04.img\n"
        "filename: ubuntu-24.04.img\ndisk_size: 20G\n"
    )
    s = dataclasses.replace(auth._settings, datastore_paths=[tmp_path], template_dirs=[template_dir])

    presets = template_repo.list_local_dir_presets(s)

    assert [p.id for p in presets] == ["ubuntu-24.04"]
    assert presets[0].label == "Ubuntu 24.04 LTS"


def test_list_local_dir_presets_skips_malformed_manifest(tmp_path):
    template_dir = tmp_path / "my-templates"
    (template_dir / "broken").mkdir(parents=True)
    (template_dir / "broken" / "template.yaml").write_text("url: https://example.com/x.img\n")
    s = dataclasses.replace(auth._settings, datastore_paths=[tmp_path], template_dirs=[template_dir])

    assert template_repo.list_local_dir_presets(s) == []


def test_list_local_dir_presets_merges_multiple_dirs_later_wins(tmp_path):
    first = tmp_path / "collection-a"
    (first / "ubuntu-24.04").mkdir(parents=True)
    (first / "ubuntu-24.04" / "template.yaml").write_text(
        "label: From collection A\nos_family: ubuntu\nurl: https://example.com/a.img\nfilename: a.img\n"
    )
    (first / "debian-12").mkdir(parents=True)
    (first / "debian-12" / "template.yaml").write_text(
        "label: Debian 12\nos_family: debian\nurl: https://example.com/debian.img\nfilename: debian.img\n"
    )

    second = tmp_path / "collection-b"
    (second / "ubuntu-24.04").mkdir(parents=True)
    (second / "ubuntu-24.04" / "template.yaml").write_text(
        "label: From collection B\nos_family: ubuntu\nurl: https://example.com/b.img\nfilename: b.img\n"
    )

    s = dataclasses.replace(auth._settings, datastore_paths=[tmp_path], template_dirs=[first, second])

    presets = {p.id: p for p in template_repo.list_local_dir_presets(s)}

    assert set(presets) == {"ubuntu-24.04", "debian-12"}
    # collection-b is later in the list, so it wins the shared id
    assert presets["ubuntu-24.04"].label == "From collection B"
    assert presets["debian-12"].label == "Debian 12"


def test_sync_pulls_updates_on_second_call(settings):
    s, source = settings
    template_repo.sync(s)
    assert [p.id for p in template_repo.list_synced_presets(s)] == ["ubuntu-24.04"]

    (source / "templates" / "debian-12").mkdir()
    (source / "templates" / "debian-12" / "template.yaml").write_text(
        "label: Debian 12\nos_family: debian\nurl: https://example.com/debian-12.qcow2\n"
        "filename: debian-12.qcow2\n"
    )
    _run_git(source, "add", "-A")
    _run_git(source, "commit", "-q", "-m", "add debian")

    template_repo.sync(s)
    assert sorted(p.id for p in template_repo.list_synced_presets(s)) == ["debian-12", "ubuntu-24.04"]


def test_sync_raises_when_not_configured(tmp_path):
    s = dataclasses.replace(auth._settings, datastore_paths=[tmp_path], template_repo_url=None)
    with pytest.raises(template_repo.TemplateRepoError, match="not configured"):
        template_repo.sync(s)


def test_sync_raises_on_invalid_remote(tmp_path):
    s = dataclasses.replace(
        auth._settings, datastore_paths=[tmp_path], template_repo_url=str(tmp_path / "nonexistent")
    )
    with pytest.raises(template_repo.TemplateRepoError, match="git sync failed"):
        template_repo.sync(s)


def test_list_synced_presets_skips_malformed_manifest(settings):
    s, source = settings
    (source / "templates" / "broken").mkdir()
    (source / "templates" / "broken" / "template.yaml").write_text("url: https://example.com/x.img\n")
    # missing required "filename" key
    _run_git(source, "add", "-A")
    _run_git(source, "commit", "-q", "-m", "add broken template")

    template_repo.sync(s)

    presets = template_repo.list_synced_presets(s)
    assert [p.id for p in presets] == ["ubuntu-24.04"]
