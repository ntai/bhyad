from __future__ import annotations

import subprocess
from pathlib import Path


def parse_conf(path: Path) -> dict[str, str]:
    """Parse a vm-bhyve guest .conf file.

    Mirrors vm-bhyve's own (deliberately simple) parser: only lines whose
    first character is a lowercase letter are config; '#' starts a comment
    even inside quotes; trailing whitespace and all double quotes are
    stripped.
    """
    values: dict[str, str] = {}
    for raw_line in path.read_text().splitlines():
        if not raw_line[:1].islower():
            continue
        line = raw_line.split("#", 1)[0].rstrip().replace('"', "")
        key, sep, value = line.partition("=")
        if sep:
            values[key] = value
    return values


def write_conf_value(path: Path, key: str, value: str) -> None:
    """Persist a key into a guest .conf file the same way vm-bhyve's own
    config::set does, so hand-edits or `vm` itself stay compatible: sysrc's
    in-place rewrite (which also leaves a path.conf~ backup)."""
    subprocess.run(
        ["sysrc", "-inqf", str(path), f"{key}={value}"],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )


def remove_conf_value(path: Path, key: str) -> None:
    """Remove a key from a guest .conf file — the counterpart to
    write_conf_value, used when detaching a disk/cdrom. Written directly
    (rather than shelling out to `sysrc -x`, the natural choice to mirror
    write_conf_value) because `sysrc -x` hits a broken bsdconfig templating
    code path on FreeBSD 14.4 unrelated to anything we're doing with it.
    Uses the same line-classification rules as parse_conf."""
    lines = path.read_text().splitlines()
    kept = []
    for raw_line in lines:
        if raw_line[:1].islower():
            line = raw_line.split("#", 1)[0].rstrip().replace('"', "")
            line_key, sep, _ = line.partition("=")
            if sep and line_key == key:
                continue
        kept.append(raw_line)
    path.write_text("\n".join(kept) + ("\n" if kept else ""))
