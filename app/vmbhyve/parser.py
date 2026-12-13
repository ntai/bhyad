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
