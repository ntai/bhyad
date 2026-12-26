from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from ruamel.yaml import YAML

_yaml = YAML(typ="safe")
_yaml.default_flow_style = False


class CloudInitError(RuntimeError):
    pass


def render_user_data(
    *, hostname: str, ssh_authorized_key: str, packages: list[str], runcmd: list[str]
) -> str:
    """Builds a #cloud-config document for cloud-init's NoCloud datasource.
    No `users:` block on purpose — leaving it unset makes cloud-init use
    the image's own default_user (e.g. "ubuntu"/"debian"), and a top-level
    ssh_authorized_keys list is added to that default user automatically;
    this is the most portable option across distros rather than hardcoding
    a username that might differ between them."""
    config: dict = {
        "hostname": hostname,
        "ssh_authorized_keys": [ssh_authorized_key],
    }
    if packages:
        config["package_update"] = True
        config["packages"] = packages
    if runcmd:
        config["runcmd"] = runcmd

    buf = io.StringIO()
    buf.write("#cloud-config\n")
    _yaml.dump(config, buf)
    return buf.getvalue()


def render_meta_data(*, hostname: str, instance_id: str) -> str:
    buf = io.StringIO()
    _yaml.dump({"instance-id": instance_id, "local-hostname": hostname}, buf)
    return buf.getvalue()


def build_seed_iso(
    dest_path: Path,
    *,
    hostname: str,
    ssh_authorized_key: str,
    instance_id: str | None = None,
    packages: list[str] | None = None,
    runcmd: list[str] | None = None,
) -> None:
    """Writes a cidata-labeled ISO9660 volume containing user-data/meta-
    data — the NoCloud datasource cloud-init looks for on any attached
    CD-ROM. Attached as a guest's seed disk (ahci-cd) the same way an
    installer ISO is (see actions.attach_iso)."""
    if shutil.which("mkisofs") is None:
        raise CloudInitError("mkisofs not found — install the cdrtools package")

    user_data = render_user_data(
        hostname=hostname,
        ssh_authorized_key=ssh_authorized_key,
        packages=packages or [],
        runcmd=runcmd or [],
    )
    meta_data = render_meta_data(hostname=hostname, instance_id=instance_id or str(uuid.uuid4()))

    with tempfile.TemporaryDirectory(prefix="bhyad-seed-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "user-data").write_text(user_data)
        (tmp_path / "meta-data").write_text(meta_data)

        result = subprocess.run(
            ["mkisofs", "-output", str(dest_path), "-volid", "cidata", "-joliet", "-rock", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            raise CloudInitError(f"mkisofs failed: {result.stderr.strip()}")
