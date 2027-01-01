"""Per-guest ZFS datasets and snapshots.

A guest can be snapshotted when its directory is itself a ZFS dataset's
mountpoint (what vm-bhyve does on a zfs: datastore, what create_guest_dir
does for new guests by default, and what convert_to_dataset does for an
existing guest retroactively). A guest that's a plain directory can't be:
snapshotting the dataset around it would capture, and roll back, every
other guest too.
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


def _enclosing_dataset(path: Path) -> str | None:
    """The dataset that actually backs `path` on disk -- its own
    mountpoint if it has one (same match as dataset_for), otherwise
    whichever ancestor directory's mountpoint is the closest. Used to
    find which pool a *plain* (non-dataset) directory physically lives
    on, e.g. a datastore that's just a folder inside the root dataset
    rather than its own mountpoint."""
    try:
        output = _zfs("list", "-H", "-t", "filesystem", "-o", "name,mountpoint")
    except ZfsError:
        return None
    wanted = path.resolve()
    best_name: str | None = None
    best_depth = -1
    for line in output.splitlines():
        name, _, mountpoint = line.partition("\t")
        if not mountpoint.startswith("/"):
            continue
        mp = Path(mountpoint)
        if wanted == mp or mp in wanted.parents:
            depth = len(mp.parts)
            if depth > best_depth:
                best_depth, best_name = depth, name
    return best_name


def _pool_for(path: Path) -> str | None:
    dataset = _enclosing_dataset(path)
    return dataset.split("/", 1)[0] if dataset is not None else None


def _ensure_namespace(pool: str) -> str:
    """Every "detached" dataset this module creates (one with an explicit
    mountpoint rather than inheriting one from a parent in its own
    hierarchy) lives under <pool>/bhyad, never directly at the pool root
    -- avoids colliding with some unrelated top-level dataset the pool
    might already have, and keeps them grouped together in `zfs list`."""
    namespace = f"{pool}/bhyad"
    existing = set(_zfs("list", "-H", "-o", "name").split())
    if namespace not in existing:
        _zfs("create", namespace)
    return namespace


def convert_to_dataset(guest_dir: Path) -> str:
    """Makes an existing guest directory its own ZFS dataset in place,
    preserving whatever's already in it. Returns the dataset name; a
    no-op (just returns it) if guest_dir already is one. Raises if
    guest_dir doesn't exist yet, or isn't on a ZFS pool at all.

    Prefers nesting as a child of the parent directory's own dataset if
    it has one (matching vm-bhyve's own convention on a zfs: datastore,
    and create_guest_dir's previous behavior) -- otherwise creates a
    detached dataset under <pool>/bhyad/<name> with an explicit
    mountpoint, since nothing in guest_dir's own path is a dataset to
    nest under (e.g. a datastore that's just a plain directory)."""
    existing = dataset_for(guest_dir)
    if existing is not None:
        return existing
    if not guest_dir.is_dir():
        raise ZfsError(f"{guest_dir} does not exist")

    parent = dataset_for(guest_dir.parent)
    if parent is not None:
        dataset = f"{parent}/{guest_dir.name}"
        create_args: list[str] = []
    else:
        pool = _pool_for(guest_dir)
        if pool is None:
            raise ZfsError(f"{guest_dir} is not on a ZFS pool")
        namespace = _ensure_namespace(pool)
        dataset = f"{namespace}/{guest_dir.name}"
        create_args = ["-o", f"mountpoint={guest_dir}"]

    # zfs create refuses to mount a dataset over a non-empty directory,
    # so any existing content has to move out of the way and back --
    # same dance as the manual recipe this automates.
    backup = guest_dir.with_name(guest_dir.name + ".bhyad-convert")
    if backup.exists():
        raise ZfsError(f"{backup} already exists — remove it first")
    guest_dir.rename(backup)
    try:
        _zfs("create", *create_args, dataset)
    except ZfsError:
        backup.rename(guest_dir)
        raise
    try:
        for entry in backup.iterdir():
            shutil.move(str(entry), str(guest_dir / entry.name))
        backup.rmdir()
    except OSError as exc:
        raise ZfsError(
            f"created {dataset}, but failed moving files back from {backup}: {exc} "
            "— guest directory may be incomplete, check both locations"
        ) from exc
    return dataset


def create_guest_dir(datastore_path: Path, name: str, *, use_dataset: bool = True) -> None:
    """Make <datastore_path>/<name>. When use_dataset (the default),
    also tries to make it its own ZFS dataset (see convert_to_dataset)
    -- silently falling back to a plain directory if this host has no
    usable ZFS pool behind datastore_path at all. Safe to call when
    guest_dir already has content in it (e.g. a disk just imported
    there before creating this guest around it): that content is
    preserved, not overwritten, either way."""
    guest_dir = datastore_path / name
    guest_dir.mkdir(parents=True, exist_ok=True)
    if use_dataset:
        try:
            convert_to_dataset(guest_dir)
        except ZfsError:
            pass  # a plain directory is a perfectly fine fallback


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
