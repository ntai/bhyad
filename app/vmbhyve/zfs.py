"""Per-guest ZFS datasets and snapshots.

A guest can be snapshotted when its directory is itself a ZFS dataset's
mountpoint (what vm-bhyve does on a zfs: datastore, and what create_guest_dir
does for new guests). A guest that's a plain directory can't be: snapshotting
the dataset around it would capture, and roll back, every other guest too.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SNAPSHOT_NAME_RE = re.compile(r"^[A-Za-z0-9_.:][A-Za-z0-9_.:-]{0,127}$")


class ZfsError(RuntimeError):
    """A zfs command failed, or the request doesn't make sense for it."""


@dataclass(frozen=True)
class Snapshot:
    name: str
    created: int  # unix time
    used_bytes: int  # summed over the guest's dataset and its children


def _zfs(*args: str, timeout: int = 60) -> str:
    try:
        result = subprocess.run(["zfs", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise ZfsError("zfs is not available on this host") from exc
    except subprocess.TimeoutExpired as exc:
        raise ZfsError(f"zfs {args[0]} timed out") from exc
    if result.returncode != 0:
        raise ZfsError(result.stderr.strip() or f"zfs {args[0]} failed")
    return result.stdout


def dataset_for(path: Path) -> str | None:
    """The dataset mounted exactly at `path`, or None."""
    try:
        output = _zfs("list", "-H", "-t", "filesystem", "-o", "name,mountpoint")
    except ZfsError:
        return None
    wanted = path.resolve()
    for line in output.splitlines():
        name, _, mountpoint = line.partition("\t")
        if mountpoint.startswith("/") and Path(mountpoint) == wanted:
            return name
    return None


def create_guest_dir(datastore_path: Path, name: str) -> None:
    """Make <datastore_path>/<name>, as its own dataset if the datastore is one."""
    guest_dir = datastore_path / name
    parent = dataset_for(datastore_path)
    if parent is None or guest_dir.exists():
        guest_dir.mkdir(parents=True, exist_ok=True)
        return
    _zfs("create", f"{parent}/{name}")
    if not guest_dir.is_dir():
        raise ZfsError(f"created {parent}/{name}, but it isn't mounted at {guest_dir}")


def require_removable(guest_dir: Path) -> None:
    """Raise if removing this guest's directory would also destroy snapshots
    or child datasets/zvols. Those are only ever destroyed on request."""
    dataset = dataset_for(guest_dir)
    if dataset is None:
        return
    entries = _zfs("list", "-H", "-r", "-t", "all", "-o", "name", dataset).split()
    extra = [entry for entry in entries if entry != dataset]
    if extra:
        raise ZfsError(
            f"{dataset} still has snapshots or child datasets ({', '.join(extra[:3])}"
            f"{', ...' if len(extra) > 3 else ''}) — delete them first"
        )


def remove_guest_dir(guest_dir: Path) -> None:
    dataset = dataset_for(guest_dir)
    if dataset is None:
        shutil.rmtree(guest_dir)
        return
    # No -r: zfs itself refuses if there's anything else to lose.
    _zfs("destroy", dataset)


def check_snapshot_name(snapshot: str) -> None:
    if not _SNAPSHOT_NAME_RE.fullmatch(snapshot):
        raise ZfsError("snapshot names may only use letters, digits, and _ . : - (not starting with -)")


def _all_snapshots(dataset: str) -> list[tuple[str, str, int, int, int]]:
    """(dataset, snapshot, created, used, createtxg) for the whole tree."""
    output = _zfs(
        "list", "-H", "-p", "-r", "-t", "snapshot", "-o", "name,creation,used,createtxg", dataset
    )
    rows = []
    for line in output.splitlines():
        full_name, created, used, txg = line.split("\t")
        owner, _, snapshot = full_name.partition("@")
        rows.append((owner, snapshot, int(created), int(used), int(txg)))
    return rows


def list_snapshots(dataset: str) -> list[Snapshot]:
    """The guest dataset's snapshots, newest first."""
    rows = _all_snapshots(dataset)
    own = sorted((r for r in rows if r[0] == dataset), key=lambda r: r[4], reverse=True)
    return [
        Snapshot(
            name=snapshot,
            created=created,
            used_bytes=sum(r[3] for r in rows if r[1] == snapshot),
        )
        for _, snapshot, created, _, _ in own
    ]


def create_snapshot(dataset: str, snapshot: str) -> None:
    check_snapshot_name(snapshot)
    _zfs("snapshot", "-r", f"{dataset}@{snapshot}")


def destroy_snapshot(dataset: str, snapshot: str) -> None:
    check_snapshot_name(snapshot)
    if snapshot not in {s.name for s in list_snapshots(dataset)}:
        raise ZfsError(f"no such snapshot: {snapshot}")
    _zfs("destroy", "-r", f"{dataset}@{snapshot}")


def rollback(dataset: str, snapshot: str, *, destroy_newer: bool = False) -> None:
    """Roll the dataset and every child back to `snapshot`. Checks all of them
    first, so a missing snapshot doesn't leave the guest half rolled back."""
    check_snapshot_name(snapshot)
    datasets = _zfs("list", "-H", "-r", "-t", "filesystem,volume", "-o", "name", dataset).split()
    rows = _all_snapshots(dataset)
    newer: set[str] = set()
    for child in datasets:
        own = {r[1]: r[4] for r in rows if r[0] == child}
        if snapshot not in own:
            raise ZfsError(f"{child} has no snapshot named {snapshot}")
        newer.update(name for name, txg in own.items() if txg > own[snapshot])
    if newer and not destroy_newer:
        raise ZfsError(
            f"newer snapshots exist ({', '.join(sorted(newer))}) and rolling back would destroy them"
        )
    flags = ["-r"] if destroy_newer else []
    for child in datasets:
        _zfs("rollback", *flags, f"{child}@{snapshot}", timeout=300)
