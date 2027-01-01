from __future__ import annotations

import shutil
import subprocess

import pytest

from app.vmbhyve import cloud_init

_HAS_MKISOFS = shutil.which("mkisofs") is not None


def test_render_user_data_includes_hostname_and_ssh_key():
    doc = cloud_init.render_user_data(
        hostname="web1", ssh_authorized_key="ssh-ed25519 AAAA me@laptop", packages=[], runcmd=[]
    )

    assert doc.startswith("#cloud-config\n")
    assert "hostname: web1" in doc
    assert "ssh-ed25519 AAAA me@laptop" in doc
    assert "packages" not in doc
    assert "runcmd" not in doc


def test_render_user_data_includes_packages_and_runcmd_when_given():
    doc = cloud_init.render_user_data(
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA me@laptop",
        packages=["nginx", "git"],
        runcmd=["echo hi"],
    )

    assert "nginx" in doc
    assert "git" in doc
    assert "echo hi" in doc
    assert "package_update: true" in doc


def test_render_user_data_includes_phone_home_runcmd_when_given():
    doc = cloud_init.render_user_data(
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA me@laptop",
        packages=[],
        runcmd=["echo custom"],
        phone_home=("https://bhyad.example.com/api/vms/web1/phone-home", "tok-123"),
    )

    assert "echo custom" in doc
    assert "https://bhyad.example.com/api/vms/web1/phone-home" in doc
    assert "tok-123" in doc
    assert "--data-urlencode" in doc


def test_render_user_data_uses_freebsd_discovery_script_for_freebsd_os_family():
    doc = cloud_init.render_user_data(
        hostname="bsd1",
        ssh_authorized_key="ssh-ed25519 AAAA me@laptop",
        packages=[],
        runcmd=[],
        phone_home=("https://bhyad.example.com/api/vms/bsd1/phone-home", "tok-123"),
        os_family="freebsd",
    )

    assert "ifconfig" in doc
    assert "/sys/class/net" not in doc
    assert "hostname -I" not in doc


def test_render_user_data_uses_linux_discovery_script_by_default():
    doc = cloud_init.render_user_data(
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA me@laptop",
        packages=[],
        runcmd=[],
        phone_home=("https://bhyad.example.com/api/vms/web1/phone-home", "tok-123"),
    )

    assert "/sys/class/net" in doc
    assert "ifconfig" not in doc


def test_render_user_data_omits_phone_home_when_not_given():
    doc = cloud_init.render_user_data(
        hostname="web1", ssh_authorized_key="ssh-ed25519 AAAA me@laptop", packages=[], runcmd=[]
    )

    assert "curl" not in doc
    assert "phone-home" not in doc


def test_render_meta_data_includes_instance_id_and_hostname():
    doc = cloud_init.render_meta_data(hostname="web1", instance_id="abc-123")

    assert "instance-id: abc-123" in doc
    assert "local-hostname: web1" in doc


@pytest.mark.skipif(not _HAS_MKISOFS, reason="mkisofs (cdrtools) not installed on this host")
def test_build_seed_iso_contains_user_data_and_meta_data(tmp_path):
    dest = tmp_path / "seed.iso"

    cloud_init.build_seed_iso(
        dest,
        hostname="web1",
        ssh_authorized_key="ssh-ed25519 AAAA me@laptop",
        instance_id="abc-123",
        packages=["nginx"],
        runcmd=["echo hi"],
    )

    assert dest.is_file()
    listing = subprocess.run(["bsdtar", "-tf", str(dest)], capture_output=True, text=True, timeout=10)
    assert listing.returncode == 0
    assert "user-data" in listing.stdout
    assert "meta-data" in listing.stdout

    user_data = subprocess.run(
        ["bsdtar", "-xOf", str(dest), "user-data"], capture_output=True, text=True, timeout=10
    )
    assert "hostname: web1" in user_data.stdout
    assert "ssh-ed25519 AAAA me@laptop" in user_data.stdout


def test_build_seed_iso_raises_clear_error_without_mkisofs(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_init.shutil, "which", lambda _name: None)

    with pytest.raises(cloud_init.CloudInitError, match="mkisofs"):
        cloud_init.build_seed_iso(
            tmp_path / "seed.iso", hostname="web1", ssh_authorized_key="ssh-ed25519 AAAA"
        )
