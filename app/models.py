from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Setting(Base):
    """Generic key/value settings store — currently holds vm_dir and
    vm_list, the same two rc.conf variables vm-bhyve itself reads (see
    /usr/local/lib/vm-bhyve/vm-core's core::startall/stopall and
    config.py's resolve_datastore_path), just relocated from /etc/rc.conf
    into Postgres so bhyad can run as its own daemon without editing
    rc.conf on every change. app/storage/settings.py can import from, and
    export back out to, the real rc.conf via sysrc for migration either
    direction."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


class IsoDirectory(Base):
    __tablename__ = "iso_directories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    path: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class Job(Base):
    """Generic background-job tracker — one table for every long-running,
    progress-reporting operation (ISO download, disk copy, and anything
    added later, e.g. VM clone), superseding what used to be a separate
    near-identical table per kind (the old IsoDownloadJob/DiskCopyJob).
    `kind` discriminates ("iso_download" | "disk_copy" | ...); `payload`
    holds whatever fields that kind needs to identify/describe itself
    (e.g. {"url", "directory", "filename"} for a download). See
    app/storage/jobs.py for the shared create/runner logic, and
    app/storage/isos.py / disk_copy.py for the thin kind-specific
    wrappers that keep each one's existing public API unchanged."""

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind: Mapped[str] = mapped_column(String, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    progress_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(String, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )


class GuestRecord(Base):
    """A guest's own config — cpu/memory/loader/etc. — the database's
    source of truth for it (see app/vmbhyve/migration.py). Named
    GuestRecord rather than Guest to not collide with
    app.vmbhyve.guest.Guest, the read-model dataclass assembled from this
    row plus its disks/networks plus live process/VNC state.

    name is the primary key — already globally unique in practice (one
    guest directory per name, enforced by guest.is_valid_name plus the
    filesystem itself) and there's no rename operation anywhere in this
    app, so a surrogate id would just be indirection with no benefit.

    extra_conf is a lossless catch-all for any vm-bhyve .conf key this
    app doesn't model as its own column (cpu_sockets, vnc_password,
    comports, or any future surprise) — populated by migration.py's
    import, re-emitted verbatim by its export. Keeps "unknown .conf
    field" a non-event instead of a data-loss risk or a blocked import."""

    __tablename__ = "guests"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    datastore_path: Mapped[str] = mapped_column(String, nullable=False)
    cpu: Mapped[str] = mapped_column(String, nullable=False)
    memory: Mapped[str] = mapped_column(String, nullable=False)
    loader: Mapped[str] = mapped_column(String, nullable=False, default="uefi")
    uuid: Mapped[str | None] = mapped_column(String, nullable=True)
    autostart: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Controls whether UEFI NVRAM persists across boots — unlike
    # graphics/xhci_mouse below, bhyve.py's own default for this one is
    # "off", so it must always be written out explicitly on export/start
    # (see to_config_dict) rather than omitted when true.
    uefi_vars: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    graphics_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    graphics_res: Mapped[str | None] = mapped_column(String, nullable=True)
    xhci_mouse: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extra_conf: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    # Set only for guests deployed from a preset with a seed ISO's
    # "call home" step enabled (see app/vmbhyve/cloud_init.py) — the
    # random token that step's runcmd sends back with its MAC/IP report,
    # checked by POST /api/vms/{name}/phone-home instead of a normal
    # bearer token (the guest has no bhyad user credentials to present).
    phone_home_token: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class JailRecord(Base):
    """A native FreeBSD jail's own config -- deliberately a separate table
    from GuestRecord rather than a kind-discriminated extension of it:
    GuestRecord carries several bhyve-only fields (loader, uuid,
    uefi_vars, graphics_enabled, graphics_res, xhci_mouse) that are
    meaningless for a jail, and a jail needs its own fields (release,
    ip4_addr) with no VM analog -- overloading one table would just mean
    a lot of permanently-null columns either way. No JailDisk/JailNetwork
    child tables (yet): a jail root is a plain directory tree, not a set
    of indexed disk/network attachments, so there's no child-table
    flush-ordering/cascade-delete concern to replicate from
    GuestRecord's children.

    name is the primary key, same rationale as GuestRecord's (one jail
    root per name, enforced by guest.is_valid_name plus the filesystem,
    no rename operation anywhere)."""

    __tablename__ = "jails"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    datastore_path: Mapped[str] = mapped_column(String, nullable=False)
    release: Mapped[str] = mapped_column(String, nullable=False)
    # Null exactly when use_dhcp is True -- a DHCP jail's actual leased
    # address is never stored (it can change on every lease renewal),
    # only ever queried live (see jail.py's _live_ip4).
    ip4_addr: Mapped[str | None] = mapped_column(String, nullable=True)
    use_dhcp: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    switch: Mapped[str] = mapped_column(String, nullable=False)
    autostart: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extra_conf: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class GuestDisk(Base):
    """One disk{N} entry belonging to a GuestRecord. size_bytes is
    deliberately not stored here — it's a live stat() of the backing
    file, same as app.vmbhyve.guest.DiskInfo computes it today, so it
    can never go stale relative to the actual file on disk."""

    __tablename__ = "guest_disks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guest_name: Mapped[str] = mapped_column(ForeignKey("guests.name"), nullable=False, index=True)
    disk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)
    dev: Mapped[str] = mapped_column(String, nullable=False, default="file")
    name: Mapped[str] = mapped_column(String, nullable=False)
    opts: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (UniqueConstraint("guest_name", "disk_index", name="uq_guest_disks_guest_index"),)


class GuestNetwork(Base):
    """One networkN entry belonging to a GuestRecord."""

    __tablename__ = "guest_networks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guest_name: Mapped[str] = mapped_column(ForeignKey("guests.name"), nullable=False, index=True)
    network_index: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)
    switch: Mapped[str | None] = mapped_column(String, nullable=True)
    mac: Mapped[str | None] = mapped_column(String, nullable=True)
    # Set by POST /api/vms/{name}/phone-home once this interface's guest
    # self-reports — a one-shot thing (cloud-init's runcmd only ever runs
    # on first boot), so this can go stale after a later reboot changes
    # the DHCP lease; "Locate IP" (netconf.locate_ip_by_mac) is the
    # manual fallback for that case.
    reported_ip: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("guest_name", "network_index", name="uq_guest_networks_guest_index"),
    )


