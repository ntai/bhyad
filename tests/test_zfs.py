from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.vmbhyve import actions, zfs
from app.vmbhyve import guest as guest_module

from .conftest import insert_guest


class FakeZfs:
    """Just enough of the zfs command to exercise app.vmbhyve.zfs."""

    def __init__(self, root: Path):
        self.root = root
        self.datasets = {"tank/vm": root}
        self.snapshots: list[tuple[str, str, int]] = []  # dataset, name, txg
        self.commands: list[list[str]] = []
        self.txg = 0

    def __call__(self, *args: str, timeout: int = 60) -> str:
        self.commands.append(list(args))
        verb, target = args[0], args[-1]
        if verb == "create":
            mountpoint_override = None
            if "-o" in args:
                opt = args[args.index("-o") + 1]
                if opt.startswith("mountpoint="):
                    mountpoint_override = Path(opt.split("=", 1)[1])
            if mountpoint_override is not None:
                self.datasets[target] = mountpoint_override
            else:
                parent, _, name = target.rpartition("/")
                # A pool's own root dataset is never explicitly `create`d in
                # these tests (same as real zfs — it exists once the pool
                # does) — synthesize a mountpoint for one the first time
                # something's created directly under it (e.g. <pool>/bhyad),
                # scoped under the test's own sandbox rather than a real
                # absolute path this process can't actually write to.
                parent_mountpoint = self.datasets.get(parent, self.root / "_pool_root" / parent)
                self.datasets[target] = parent_mountpoint / name
            self.datasets[target].mkdir(parents=True, exist_ok=True)
        elif verb == "snapshot":
            dataset, _, name = target.partition("@")
            self.txg += 1
            self.snapshots += [(d, name, self.txg) for d in self._tree(dataset)]
        elif verb == "destroy":
            if "@" in target:
                dataset, _, name = target.partition("@")
                self.snapshots = [s for s in self.snapshots if s[1] != name or s[0] not in self._tree(dataset)]
            else:
                self.datasets.pop(target).rmdir()
        elif verb == "rollback":
            dataset, _, name = target.partition("@")
            txg = next(t for d, n, t in self.snapshots if d == dataset and n == name)
            self.snapshots = [s for s in self.snapshots if s[0] != dataset or s[2] <= txg]
        elif verb == "list":
            if "name,mountpoint" in args:
                return "".join(f"{d}\t{m}\n" for d, m in self.datasets.items())
            rows = [s for s in self.snapshots if s[0] in self._tree(target)]
            if "snapshot" in args:
                return "".join(f"{d}@{n}\t100\t10\t{t}\n" for d, n, t in rows)
            names = self._tree(target)
            if "all" in args:
                names += [f"{d}@{n}" for d, n, _ in rows]
            return "".join(f"{n}\n" for n in names)
        return ""

    def _tree(self, dataset: str) -> list[str]:
        return [d for d in self.datasets if d == dataset or d.startswith(f"{dataset}/")]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    fake = FakeZfs(tmp_path.resolve())
    monkeypatch.setattr(zfs, "_zfs", fake)
    return fake


@pytest.fixture
def guest(fake, db_session, tmp_path, monkeypatch):
    zfs.create_guest_dir(tmp_path.resolve(), "web")
    insert_guest(db_session, "web", datastore_path=tmp_path.resolve())
    monkeypatch.setattr(guest_module, "_is_running", lambda name: False)
    monkeypatch.setattr(actions, "_ensure_stopped", lambda name, guest_dir: None)
    return tmp_path.resolve() / "web"


def test_new_guest_dir_is_a_dataset(fake, tmp_path):
    zfs.create_guest_dir(tmp_path.resolve(), "web")
    assert "tank/vm/web" in fake.datasets


def test_detached_dataset_when_the_datastore_itself_is_not_one(fake, tmp_path):
    """The datastore directory isn't a dataset's own mountpoint, but it's
    still physically on a real pool (tank, via tank/vm's mountpoint being
    an ancestor) — the guest should still get its own dataset, just a
    detached one under <pool>/bhyad rather than a nested child."""
    other = tmp_path / "plain"
    other.mkdir()
    zfs.create_guest_dir(other, "web")
    assert (other / "web").is_dir()
    assert fake.datasets["tank/bhyad/web"] == other / "web"


def test_plain_directory_when_nothing_is_zfs_backed_at_all(monkeypatch, tmp_path):
    monkeypatch.setattr(zfs, "_zfs", lambda *a, **k: (_ for _ in ()).throw(zfs.ZfsError("no zfs here")))
    zfs.create_guest_dir(tmp_path, "web")
    assert (tmp_path / "web").is_dir()


def test_convert_to_dataset_is_a_noop_if_already_one(fake, tmp_path):
    zfs.create_guest_dir(tmp_path.resolve(), "web")
    before = dict(fake.datasets)
    assert zfs.convert_to_dataset(tmp_path.resolve() / "web") == "tank/vm/web"
    assert fake.datasets == before


def test_convert_to_dataset_rejects_a_missing_directory(fake, tmp_path):
    with pytest.raises(zfs.ZfsError, match="does not exist"):
        zfs.convert_to_dataset(tmp_path / "ghost")


def test_convert_to_dataset_preserves_existing_content_as_a_child(fake, tmp_path):
    guest_dir = tmp_path.resolve() / "web"
    guest_dir.mkdir()
    (guest_dir / "disk0.img").write_text("data")

    dataset = zfs.convert_to_dataset(guest_dir)

    assert dataset == "tank/vm/web"
    assert (guest_dir / "disk0.img").read_text() == "data"
    assert not guest_dir.with_name("web.bhyad-convert").exists()


def test_convert_to_dataset_preserves_existing_content_detached(fake, tmp_path):
    other = tmp_path / "plain"
    other.mkdir()
    guest_dir = other / "web"
    guest_dir.mkdir()
    (guest_dir / "disk0.img").write_text("data")

    dataset = zfs.convert_to_dataset(guest_dir)

    assert dataset == "tank/bhyad/web"
    assert (guest_dir / "disk0.img").read_text() == "data"


def test_plain_directory_guest_cannot_be_snapshotted(fake, db_session, tmp_path):
    (tmp_path / "old").mkdir()
    insert_guest(db_session, "old", datastore_path=tmp_path.resolve())
    assert actions.snapshot_info(db_session, "old") == (False, [], [])
    with pytest.raises(actions.VmActionError, match="not its own ZFS dataset"):
        actions.create_snapshot(db_session, "old", "s1")


def test_create_list_delete(guest, db_session):
    actions.create_snapshot(db_session, "web", "s1")
    actions.create_snapshot(db_session, "web", "s2")
    assert [s.name for s in actions.snapshot_info(db_session, "web")[1]] == ["s2", "s1"]
    actions.delete_snapshot(db_session, "web", "s1")
    assert [s.name for s in actions.snapshot_info(db_session, "web")[1]] == ["s2"]


@pytest.mark.parametrize("name", ["-r", "a@b", "a/b", "", "a b", "a%b"])
def test_bad_snapshot_names_are_rejected(guest, db_session, name):
    with pytest.raises(actions.VmActionError):
        actions.create_snapshot(db_session, "web", name)


def test_rollback_keeps_newer_snapshots_unless_asked(guest, db_session, fake):
    actions.create_snapshot(db_session, "web", "s1")
    actions.create_snapshot(db_session, "web", "s2")
    with pytest.raises(actions.VmActionError, match="newer snapshots"):
        actions.rollback_snapshot(db_session, "web", "s1")
    assert not any(c[0] == "rollback" for c in fake.commands)
    actions.rollback_snapshot(db_session, "web", "s1", destroy_newer=True)
    assert [s.name for s in actions.snapshot_info(db_session, "web")[1]] == ["s1"]


def test_rollback_drops_restored_runtime_files(guest, db_session):
    actions.create_snapshot(db_session, "web", "s1")
    for filename in ("bhyad.pid", "bhyad.taps", "run.lock", "console"):
        (guest / filename).write_text("stale\n")
    actions.rollback_snapshot(db_session, "web", "s1")
    assert list(guest.iterdir()) == []


def test_rollback_refused_while_running(guest, db_session, monkeypatch):
    monkeypatch.setattr(guest_module, "_is_running", lambda name: True)
    with pytest.raises(actions.VmActionError, match="running"):
        actions.rollback_snapshot(db_session, "web", "s1")


def test_convert_guest_to_dataset(fake, db_session, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    other = root / "plain"
    other.mkdir()
    (other / "old").mkdir()
    (other / "old" / "disk0.img").write_text("data")
    insert_guest(db_session, "old", datastore_path=other)
    monkeypatch.setattr(guest_module, "_is_running", lambda name: False)

    assert actions.snapshot_info(db_session, "old") == (False, [], [])
    actions.convert_guest_to_dataset(db_session, "old")

    assert fake.datasets["tank/bhyad/old"] == other / "old"
    assert (other / "old" / "disk0.img").read_text() == "data"
    assert actions.snapshot_info(db_session, "old")[0] is True


def test_convert_guest_to_dataset_refused_while_running(fake, db_session, tmp_path, monkeypatch):
    other = tmp_path.resolve() / "plain"
    other.mkdir()
    (other / "old").mkdir()
    insert_guest(db_session, "old", datastore_path=other)
    monkeypatch.setattr(guest_module, "_is_running", lambda name: True)

    with pytest.raises(actions.VmActionError, match="running"):
        actions.convert_guest_to_dataset(db_session, "old")


def test_convert_guest_to_dataset_missing_guest_raises(db_session):
    with pytest.raises(actions.VmActionError, match="not found"):
        actions.convert_guest_to_dataset(db_session, "ghost")


def test_destroy_refuses_while_snapshots_exist(guest, db_session, fake):
    actions.create_snapshot(db_session, "web", "s1")
    with pytest.raises(actions.VmActionError, match="delete them first"):
        actions.destroy_guest(db_session, "web")
    assert "tank/vm/web" in fake.datasets
    actions.delete_snapshot(db_session, "web", "s1")
    actions.destroy_guest(db_session, "web")
    assert "tank/vm/web" not in fake.datasets


def test_destroy_keeps_unselected_disk(fake, db_session, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    zfs.create_guest_dir(root, "web")
    (root / "web" / "disk0.img").write_text("data")
    insert_guest(db_session, "web", datastore_path=root, disks=[{"type": "virtio-blk", "name": "disk0.img"}])
    monkeypatch.setattr(actions, "_ensure_stopped", lambda name, guest_dir: None)
    actions.destroy_guest(db_session, "web")
    assert (root / "web-disk0.img").read_text() == "data"


def test_missing_zfs_binary(monkeypatch, tmp_path):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    assert zfs.dataset_for(tmp_path) is None
