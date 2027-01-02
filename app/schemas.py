from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .vmbhyve.guest import Guest, GuestStatus, is_valid_name


class VncOut(BaseModel):
    listen: str
    port: int
    resolution: str | None


class DiskOut(BaseModel):
    index: int
    type: str
    dev: str
    name: str
    size_bytes: int | None


class VmSummary(BaseModel):
    name: str
    status: GuestStatus
    cpu: str | None
    cpu_percent: float | None
    memory: str | None
    loader: str | None
    vnc: VncOut | None
    switches: list[str]
    disks: list[DiskOut]
    autostart: bool
    datastore: str

    @classmethod
    def from_guest(cls, guest: Guest, *, autostart: bool = False) -> VmSummary:
        return cls(
            name=guest.name,
            status=guest.status,
            cpu=guest.cpu,
            cpu_percent=guest.cpu_percent,
            memory=guest.memory,
            loader=guest.loader,
            vnc=VncOut(**guest.vnc.__dict__) if guest.vnc else None,
            switches=guest.switches,
            disks=[DiskOut(**d.__dict__) for d in guest.disks],
            autostart=autostart,
            datastore=str(guest.path.parent),
        )


class NetworkInterfaceOut(BaseModel):
    index: int
    type: str
    switch: str | None
    mac: str | None
    reported_ip: str | None


class LocateIpResult(BaseModel):
    ip: str | None


class VmDetail(VmSummary):
    uuid: str | None
    networks: list[NetworkInterfaceOut]
    config: dict[str, str]
    graphics: bool
    graphics_res: str | None

    @classmethod
    def from_guest(cls, guest: Guest, *, autostart: bool = False) -> VmDetail:
        return cls(
            name=guest.name,
            status=guest.status,
            cpu=guest.cpu,
            cpu_percent=guest.cpu_percent,
            memory=guest.memory,
            loader=guest.loader,
            uuid=guest.uuid,
            vnc=VncOut(**guest.vnc.__dict__) if guest.vnc else None,
            switches=guest.switches,
            disks=[DiskOut(**d.__dict__) for d in guest.disks],
            autostart=autostart,
            datastore=str(guest.path.parent),
            networks=[NetworkInterfaceOut(**n.__dict__) for n in guest.networks],
            config=guest.config,
            graphics=guest.graphics,
            graphics_res=guest.graphics_res,
        )


class DiskSpec(BaseModel):
    # Exactly one of these two is used: existing_path attaches an already-
    # existing disk image as-is (size/directory are ignored); otherwise a
    # new sparse image of `size` is allocated in `directory` (None = inside
    # the guest's own directory) — same as before this field existed.
    size: str = "20G"
    # None = inside the guest's own directory (the datastore); otherwise
    # any absolute, existing directory on the host, picked via the
    # GET /api/host/browse file-chooser dialog or typed directly — no
    # pre-registered allowlist.
    directory: str | None = None
    # None = auto-named ("disk{N}.img", or "{vm}-disk{N}.img" in `directory`)
    existing_path: str | None = None
    filename: str | None = None


class VmCreate(BaseModel):
    name: str
    cpu: str = "2"
    memory: str = "2G"
    disks: list[DiskSpec] = Field(default_factory=lambda: [DiskSpec()])
    switch: str | None = None
    graphics: bool = True
    graphics_res: str | None = None
    iso_path: str | None = None
    # None = the first configured datastore (GET /api/settings' vm_dirs[0]).
    datastore: str | None = None

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not is_valid_name(value):
            raise ValueError("invalid guest name")
        return value

    @field_validator("disks")
    @classmethod
    def _at_least_one_disk(cls, value: list[DiskSpec]) -> list[DiskSpec]:
        if not value:
            raise ValueError("at least one disk is required")
        return value


class VmUpdate(BaseModel):
    cpu: str | None = None
    memory: str | None = None
    autostart: bool | None = None
    graphics_res: str | None = None


class DiskCreate(BaseModel):
    size: str = "20G"
    directory: str | None = None
    filename: str | None = None


class CdromAttach(BaseModel):
    iso_path: str
    boot_first: bool = False


class DiskTypeUpdate(BaseModel):
    type: str


class PxeIsoOut(BaseModel):
    label: str
    url: str
    filename: str


class DiskAttach(BaseModel):
    device: str


class DiskAttachExisting(BaseModel):
    path: str
    is_cdrom: bool = False


class NetworkCreate(BaseModel):
    switch: str | None = None


class IsoDirectoryRequest(BaseModel):
    path: str


class IsoFileOut(BaseModel):
    name: str
    directory: str
    path: str
    size: int


class IsoDownloadRequest(BaseModel):
    url: str
    directory: str
    filename: str


class IsoDeleteRequest(BaseModel):
    path: str


class IsoRenameRequest(BaseModel):
    path: str
    new_name: str


class IsoDownloadJobOut(BaseModel):
    id: str
    url: str
    directory: str
    filename: str
    status: str
    bytes_downloaded: int
    total_bytes: int | None
    error: str | None

    @classmethod
    def from_job(cls, job) -> IsoDownloadJobOut:
        return cls(
            id=job.id,
            url=job.url,
            directory=job.directory,
            filename=job.filename,
            status=job.status,
            bytes_downloaded=job.bytes_downloaded,
            total_bytes=job.total_bytes,
            error=job.error,
        )


class DiskCopyRequest(BaseModel):
    destination_directory: str
    filename: str | None = None


class DiskCopyJobOut(BaseModel):
    id: str
    guest_name: str
    disk_index: int
    source_path: str
    destination_path: str
    status: str
    bytes_copied: int
    total_bytes: int | None
    error: str | None

    @classmethod
    def from_job(cls, job) -> DiskCopyJobOut:
        return cls(
            id=job.id,
            guest_name=job.guest_name,
            disk_index=job.disk_index,
            source_path=job.source_path,
            destination_path=job.destination_path,
            status=job.status,
            bytes_copied=job.bytes_copied,
            total_bytes=job.total_bytes,
            error=job.error,
        )


class DiskImportRequest(BaseModel):
    source_path: str
    destination_directory: str
    filename: str | None = None


class DiskImportJobOut(BaseModel):
    id: str
    source_path: str
    destination_path: str
    status: str
    error: str | None

    @classmethod
    def from_job(cls, job) -> DiskImportJobOut:
        return cls(
            id=job.id,
            source_path=job.source_path,
            destination_path=job.destination_path,
            status=job.status,
            error=job.error,
        )


class CloudImagePresetOut(BaseModel):
    id: str
    label: str
    os_family: str
    cached: bool
    size_bytes: int | None = None
    packages: list[str]
    runcmd: list[str]
    description: str


class CloudImageDownloadJobOut(BaseModel):
    id: str
    preset_id: str
    status: str
    bytes_downloaded: int
    total_bytes: int | None
    error: str | None

    @classmethod
    def from_job(cls, job) -> CloudImageDownloadJobOut:
        return cls(
            id=job.id,
            preset_id=job.preset_id,
            status=job.status,
            bytes_downloaded=job.bytes_downloaded,
            total_bytes=job.total_bytes,
            error=job.error,
        )


class PresetDeployRequest(BaseModel):
    name: str
    cpu: str = "2"
    memory: str = "2G"
    disk_size: str | None = None  # None = the preset's own default
    switch: str | None = None
    graphics: bool = True
    graphics_res: str | None = None
    hostname: str | None = None  # None = same as name
    ssh_authorized_key: str
    packages: list[str] = Field(default_factory=list)
    runcmd: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not is_valid_name(value):
            raise ValueError("invalid guest name")
        return value


class UserOut(BaseModel):
    id: str
    username: str
    email: str | None
    enabled: bool
    # Whether this user carries the one role bhyad checks now (no more
    # separate viewer tier) — see app/keycloak_admin.py.
    has_access: bool

    @classmethod
    def from_record(cls, record) -> UserOut:
        return cls(
            id=record.id,
            username=record.username,
            email=record.email,
            enabled=record.enabled,
            has_access=record.has_access,
        )


class UserCreate(BaseModel):
    username: str
    email: str
    # Every user created through this portal gets full access — there's
    # no separate viewer tier to choose between any more.


class UserRoleUpdate(BaseModel):
    has_access: bool


class SwitchOut(BaseModel):
    name: str
    type: str
    bridge: str | None
    ports: list[str]
    vlan: int | None
    addr: str | None
    mtu: int | None
    in_use_by: list[str]

    @classmethod
    def from_switch(cls, switch) -> SwitchOut:
        return cls(
            name=switch.name,
            type=switch.type,
            bridge=switch.bridge,
            ports=switch.ports,
            vlan=switch.vlan,
            addr=switch.addr,
            mtu=switch.mtu,
            in_use_by=switch.in_use_by,
        )


class SwitchCreate(BaseModel):
    name: str
    vlan: int | None = None
    addr: str | None = None
    mtu: int | None = None

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not is_valid_name(value):
            raise ValueError("invalid switch name")
        return value


class SwitchPort(BaseModel):
    port: str


class DiskHardwareOut(BaseModel):
    device: str
    model: str
    bus: str
    size_bytes: int
    rotational: bool | None
    used_by: list[str]


class NetworkInterfaceHardwareOut(BaseModel):
    name: str
    mac: str | None
    used_by: list[str]


class DatastoreUsageOut(BaseModel):
    path: str
    total_bytes: int
    used_bytes: int
    free_bytes: int


class ZfsDatasetOut(BaseModel):
    name: str
    mountpoint: str


class HostInfoOut(BaseModel):
    hostname: str
    os: str
    uptime_seconds: int | None
    load_average: tuple[float, float, float]
    cpu_count: int | None
    memory_total_bytes: int | None
    memory_free_bytes: int | None
    datastores: list[DatastoreUsageOut]
    disks: list[DiskHardwareOut]
    network_interfaces: list[NetworkInterfaceHardwareOut]

    @classmethod
    def from_host_info(cls, info) -> HostInfoOut:
        return cls(
            hostname=info.hostname,
            os=info.os,
            uptime_seconds=info.uptime_seconds,
            load_average=info.load_average,
            cpu_count=info.cpu_count,
            memory_total_bytes=info.memory_total_bytes,
            memory_free_bytes=info.memory_free_bytes,
            datastores=[
                DatastoreUsageOut(
                    path=d.path,
                    total_bytes=d.total_bytes,
                    used_bytes=d.used_bytes,
                    free_bytes=d.free_bytes,
                )
                for d in info.datastores
            ],
            disks=[
                DiskHardwareOut(
                    device=d.device,
                    model=d.model,
                    bus=d.bus,
                    size_bytes=d.size_bytes,
                    rotational=d.rotational,
                    used_by=d.used_by,
                )
                for d in info.disks
            ],
            network_interfaces=[
                NetworkInterfaceHardwareOut(name=n.name, mac=n.mac, used_by=n.used_by)
                for n in info.network_interfaces
            ],
        )


class SettingsOut(BaseModel):
    vm_dirs: list[str]
    autostart: list[str]


class VmDirRequest(BaseModel):
    spec: str


class RestoreRequest(BaseModel):
    yaml: str


class RestoreResultOut(BaseModel):
    vm_dirs: list[str]
    autostart: list[str]
    iso_directories: list[str]
    warnings: list[str]


class DirectoryEntryOut(BaseModel):
    name: str
    path: str
    is_dir: bool = True


class DirectoryListingOut(BaseModel):
    path: str
    parent: str | None
    entries: list[DirectoryEntryOut]

    @classmethod
    def from_listing(cls, listing) -> DirectoryListingOut:
        parent = str(Path(listing.path).parent)
        return cls(
            path=listing.path,
            parent=None if parent == listing.path else parent,
            entries=[DirectoryEntryOut(name=e.name, path=e.path, is_dir=e.is_dir) for e in listing.entries],
        )


class CreateDirectoryRequest(BaseModel):
    parent: str
    name: str


class FrontendConfigOut(BaseModel):
    auth_backend: str
    keycloak_url: str | None
    keycloak_realm: str | None
    keycloak_client_id: str | None
    vm_poll_interval_ms: int


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserMeOut(BaseModel):
    subject: str
    username: str | None
    roles: list[str]


class SnapshotOut(BaseModel):
    name: str
    created: int
    used_bytes: int


class SnapshotList(BaseModel):
    supported: bool
    snapshots: list[SnapshotOut]
    # Disks living outside the guest's dataset, which no snapshot includes.
    uncovered_disks: list[str]


class SnapshotCreate(BaseModel):
    name: str


class JailSummary(BaseModel):
    name: str
    status: GuestStatus
    release: str
    ip4_addr: str | None
    use_dhcp: bool
    switch: str
    autostart: bool
    live_ip4_addr: str | None

    @classmethod
    def from_jail(cls, jail) -> JailSummary:
        return cls(
            name=jail.name,
            status=jail.status,
            release=jail.release,
            ip4_addr=jail.ip4_addr,
            use_dhcp=jail.use_dhcp,
            switch=jail.switch,
            autostart=jail.autostart,
            live_ip4_addr=jail.live_ip4_addr,
        )


class JailCreate(BaseModel):
    name: str
    release: str
    switch: str
    ip4_addr: str | None = None
    use_dhcp: bool = False

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not is_valid_name(value):
            raise ValueError("invalid jail name")
        return value


class JailUpdate(BaseModel):
    ip4_addr: str | None = None
    use_dhcp: bool | None = None
    switch: str | None = None


class JailReleaseOut(BaseModel):
    release: str
    cached: bool
    size_bytes: int | None = None


class JailReleaseDownloadJobOut(BaseModel):
    id: str
    release: str
    status: str
    bytes_downloaded: int
    total_bytes: int | None
    error: str | None

    @classmethod
    def from_job(cls, job) -> JailReleaseDownloadJobOut:
        return cls(
            id=job.id,
            release=job.release,
            status=job.status,
            bytes_downloaded=job.bytes_downloaded,
            total_bytes=job.total_bytes,
            error=job.error,
        )
