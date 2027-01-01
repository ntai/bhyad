import { useEffect, useRef, useState, type ReactNode } from "react";
import { Edit, ListButton, RefreshButton, useForm } from "@refinedev/antd";
import { useGo, useList, type HttpError } from "@refinedev/core";
import {
  Alert,
  AutoComplete,
  Button,
  Checkbox,
  Dropdown,
  Form,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Tooltip,
  TreeSelect,
  Typography,
  type FormInstance,
  type MenuProps,
} from "antd";
import {
  DeleteOutlined,
  MoreOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  PoweroffOutlined,
  ReloadOutlined,
  StopOutlined,
} from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { useVmAction } from "../../providers/actions";
import {
  useDiskCopyJobs,
  useDiskCopyMutation,
  useDiskImportJobs,
  useDiskImportMutation,
} from "../../providers/disks";
import { useHostInfo } from "../../providers/host";
import { useIsoFiles } from "../../providers/isos";
import { useSwitches } from "../../providers/switches";
import { computeAvailableMemoryBytes, formatBytes, parseMemoryBytes } from "../../utils/format";
import { MemorySizeInput } from "../../components/memory-size-input";
import { DiskSizeInput } from "../../components/disk-size-input";
import { DirectoryPicker, splitPath } from "../../components/directory-picker";
import { LocateIpButton } from "../../components/locate-ip-button";
import { Snapshots } from "../../components/snapshots";
import { DISK_TYPES, GRAPHICS_RESOLUTIONS } from "../../providers/constants";

type VmDetail = components["schemas"]["VmDetail"];
type VmUpdate = components["schemas"]["VmUpdate"];
type VmSummary = components["schemas"]["VmSummary"];

// Every disk/ISO attach tab below is the same shape — a Form plus its
// own submit button and some explanatory text — so each tab owns its
// own submission rather than a single Modal-level OK button having to
// know which of several forms is currently active.
function ModalActionForm<Values extends Record<string, unknown>>({
  form,
  initialValues,
  onFinish,
  submitting,
  submitText,
  footer,
  children,
}: {
  form: FormInstance<Values>;
  initialValues?: Partial<Values>;
  onFinish: (values: Values) => void;
  submitting: boolean;
  submitText: string;
  footer?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Form<Values> form={form} layout="vertical" initialValues={initialValues} onFinish={onFinish}>
      {children}
      <Form.Item style={{ marginBottom: footer ? 12 : 0 }}>
        <Button type="primary" htmlType="submit" loading={submitting}>
          {submitText}
        </Button>
      </Form.Item>
      {footer}
    </Form>
  );
}

export function VmEditPage() {
  const { formProps, saveButtonProps, query } = useForm<VmDetail, HttpError, VmUpdate>({
    resource: "vms",
  });
  const vm = query?.data?.data;
  const running = vm?.status === "running";

  const {
    start,
    stop,
    poweroff,
    restart,
    addDisk,
    attachPhysicalDisk,
    attachExistingDisk,
    reattachSeedIso,
    attachCdrom,
    detachDisk,
    updateDiskType,
    addNetwork,
    removeNetwork,
    deleteVm,
  } = useVmAction();
  const go = useGo();
  const { data: host } = useHostInfo();
  const { data: isoFiles } = useIsoFiles();
  const { data: copyJobs } = useDiskCopyJobs();
  const copyDisk = useDiskCopyMutation();
  const { data: importJobs } = useDiskImportJobs();
  const importDisk = useDiskImportMutation();
  const { data: switchList } = useSwitches();
  const { result: vmsResult } = useList<VmSummary>({ resource: "vms" });

  const switchTreeData = (switchList ?? []).map((sw) => ({
    title: `${sw.name} (${sw.bridge ?? "no bridge yet"})`,
    value: sw.name,
    key: sw.name,
    children: sw.ports.map((port) => ({
      title: port,
      value: `${sw.name}/${port}`,
      key: `${sw.name}/${port}`,
      selectable: false,
    })),
  }));

  const [addDiskModalOpen, setAddDiskModalOpen] = useState(false);
  const [diskForm] = Form.useForm<{ size: string; diskPath?: string }>();
  const [physicalDiskForm] = Form.useForm<{ device: string }>();
  const [existingDiskForm] = Form.useForm<{ path: string; is_cdrom?: boolean }>();
  const [importDiskForm] = Form.useForm<{ source_path: string; filename?: string }>();
  const [importingJobId, setImportingJobId] = useState<string>();
  const attachedImportJobIds = useRef(new Set<string>());
  const [isoModalOpen, setIsoModalOpen] = useState(false);
  const [isoForm] = Form.useForm<{ iso_path: string; boot_first: boolean }>();
  const [networkModalOpen, setNetworkModalOpen] = useState(false);
  const [networkForm] = Form.useForm<{ switch?: string }>();
  const [copyModalDiskIndex, setCopyModalDiskIndex] = useState<number>();
  const [copyForm] = Form.useForm<{ destination_directory: string; filename?: string }>();
  const [deleteDiskConfirmIndex, setDeleteDiskConfirmIndex] = useState<number>();
  const [deleteModalOpen, setDeleteModalOpen] = useState(false);
  const [deleteDiskIndexes, setDeleteDiskIndexes] = useState<Set<number>>(new Set());

  const disks = vm?.disks ?? [];
  const seedIsoAttached = disks.some((d) => d.name === "seed.iso");
  const openDeleteModal = () => {
    // Deleting the VM deletes its disks too by default — matches what
    // destroying it used to do unconditionally for one living in its own
    // directory — but an attached ISO is never offered, same as it's
    // never offered on a single disk's own Delete button.
    setDeleteDiskIndexes(new Set(disks.filter((d) => d.type !== "ahci-cd").map((d) => d.index)));
    setDeleteModalOpen(true);
  };
  const lastDiskIndex = disks.length - 1;
  const vmConfigDir = vm ? `${vm.datastore}/${vm.name}` : undefined;
  const availablePhysicalDisks = (host?.disks ?? []).filter((d) => d.used_by.length === 0);
  const cpuOptions = Array.from({ length: host?.cpu_count ?? 0 }, (_, i) => {
    const n = String(i + 1);
    return { value: n, label: n };
  });
  const availableMemoryBytes = computeAvailableMemoryBytes(
    host?.memory_total_bytes,
    vmsResult.data,
    vm?.name,
  );
  const networks = vm?.networks ?? [];
  const lastNetworkIndex = networks.length - 1;
  const guestCopyJobs = (copyJobs ?? []).filter((job) => job.guest_name === vm?.name);
  const importingJob = importJobs?.find((j) => j.id === importingJobId);

  // Import jobs aren't guest-scoped (see providers/disks.ts) — this tab
  // just starts one with its destination set to this VM's own directory,
  // then watches the shared job list for it to finish and attaches the
  // resulting file as a new disk automatically, so "import" reads as one
  // action here rather than two. attachedImportJobIds guards against
  // calling attach twice for the same job if this effect re-runs before
  // the mutation's onSuccess clears importingJobId.
  useEffect(() => {
    if (!vm || !importingJob || importingJob.status !== "done") return;
    if (attachedImportJobIds.current.has(importingJob.id)) return;
    attachedImportJobIds.current.add(importingJob.id);
    attachExistingDisk.mutate(
      { name: vm.name, path: importingJob.destination_path, isCdrom: false },
      {
        onSuccess: () => {
          setAddDiskModalOpen(false);
          setImportingJobId(undefined);
          importDiskForm.resetFields();
        },
      },
    );
  }, [vm, importingJob, attachExistingDisk, importDiskForm]);

  return (
    <Edit
      title="Edit VM"
      saveButtonProps={saveButtonProps}
      headerButtons={({ listButtonProps, refreshButtonProps }) => (
        <>
          {listButtonProps && <ListButton {...listButtonProps}>VMs</ListButton>}
          <RefreshButton {...refreshButtonProps} />
          {!running && vm && (
            <Button danger icon={<DeleteOutlined />} onClick={openDeleteModal}>
              Delete
            </Button>
          )}
        </>
      )}
    >
      {vm && (
        <Space align="center" style={{ marginBottom: 16 }}>
          <Tag color={running ? "green" : "default"}>{vm.status}</Tag>
          {!running && (
            <Button
              size="small"
              icon={<PlayCircleOutlined />}
              loading={start.isPending}
              onClick={() => start.mutate(vm.name)}
            >
              Start
            </Button>
          )}
          {running && (
            <Button
              size="small"
              danger
              icon={<StopOutlined />}
              loading={stop.isPending}
              onClick={() => stop.mutate(vm.name)}
            >
              Stop
            </Button>
          )}
          {running && (
            <Button
              size="small"
              icon={<ReloadOutlined />}
              loading={restart.isPending}
              onClick={() => restart.mutate(vm.name)}
            >
              Restart
            </Button>
          )}
          {running && (
            <Popconfirm
              title={`Hard power off ${vm.name}?`}
              description="Bypasses the guest entirely — use only if Stop doesn't work."
              onConfirm={() => poweroff.mutate(vm.name)}
            >
              <Button size="small" danger icon={<PoweroffOutlined />} loading={poweroff.isPending}>
                Power off
              </Button>
            </Popconfirm>
          )}
        </Space>
      )}
      {running && (
        <Alert
          style={{ marginBottom: 16 }}
          type="warning"
          showIcon
          message="This VM is running — hardware changes only take effect after it's restarted."
        />
      )}
      <Form {...formProps} layout="vertical">
        <Form.Item
          label="CPU"
          name="cpu"
          rules={[{ pattern: /^[1-9]\d*$/, message: "whole number of vCPUs" }]}
        >
          <AutoComplete options={cpuOptions} placeholder="2" style={{ width: 120 }} />
        </Form.Item>
        <Form.Item
          label="Memory"
          name="memory"
          tooltip={`Available for this VM: ${formatBytes(availableMemoryBytes)}`}
          rules={[
            { pattern: /^[1-9]\d*[KMGTkmgt]$/, message: "e.g. 2G or 512M" },
            {
              validator: (_, value: string) =>
                !value || parseMemoryBytes(value) <= availableMemoryBytes
                  ? Promise.resolve()
                  : Promise.reject(new Error(`Exceeds available memory (${formatBytes(availableMemoryBytes)})`)),
            },
          ]}
        >
          <MemorySizeInput />
        </Form.Item>
        <Form.Item name="autostart" valuePropName="checked">
          <Checkbox>Start at boot</Checkbox>
        </Form.Item>
        {vm?.graphics && (
          <Form.Item label="Resolution" name="graphics_res">
            <Select options={GRAPHICS_RESOLUTIONS.map((res) => ({ value: res, label: res }))} />
          </Form.Item>
        )}
      </Form>

      <Space align="center" style={{ marginTop: 24, marginBottom: 8 }}>
        <Typography.Title level={5} style={{ margin: 0 }}>
          Disks
        </Typography.Title>
        {vm && (
          <>
            <Button size="small" icon={<PlusOutlined />} onClick={() => setAddDiskModalOpen(true)}>
              Add disk
            </Button>
            <Button size="small" icon={<PlusOutlined />} onClick={() => setIsoModalOpen(true)}>
              Attach ISO
            </Button>
          </>
        )}
      </Space>
      <Table dataSource={disks} rowKey="index" pagination={false} size="small">
        <Table.Column dataIndex="index" title="#" width={40} />
        <Table.Column
          dataIndex="type"
          title={
            <Tooltip title="virtio-blk: lower overhead, needs a virtio driver. ahci-hd: fully emulated SATA, works with any guest. Changing this takes effect on the next start.">
              Type
            </Tooltip>
          }
          width={130}
          render={(type: string, disk: VmDetail["disks"][number]) =>
            type === "ahci-cd" ? (
              type
            ) : (
              <Select
                size="small"
                value={type}
                style={{ width: "100%" }}
                options={DISK_TYPES}
                loading={updateDiskType.isPending && updateDiskType.variables?.index === disk.index}
                onChange={(value) =>
                  vm && updateDiskType.mutate({ name: vm.name, index: disk.index, type: value })
                }
              />
            )
          }
        />
        <Table.Column dataIndex="dev" title="Dev" width={70} ellipsis />
        <Table.Column dataIndex="name" title="Path" ellipsis />
        <Table.Column
          dataIndex="size_bytes"
          title="Size"
          width={96}
          render={(v: number | null) => (v ? formatBytes(v) : "-")}
        />
        <Table.Column
          title="Actions"
          width={90}
          render={(_, disk: VmDetail["disks"][number]) => {
            const canDetach = disk.index === lastDiskIndex || !running;
            const blockedTitle = canDetach
              ? undefined
              : `detach disk${lastDiskIndex}+ first, or stop the VM — any disk can be detached once it's stopped`;
            const items: MenuProps["items"] = [
              ...(disk.type !== "ahci-cd"
                ? [
                    {
                      key: "copy",
                      label: "Copy",
                      disabled: running,
                      title: running
                        ? "Stop the VM first — a live copy wouldn't be consistent"
                        : undefined,
                    },
                  ]
                : []),
              {
                key: "detach",
                label: "Detach",
                disabled: !canDetach,
                title: blockedTitle,
              },
              ...(disk.type !== "ahci-cd"
                ? [{ key: "delete", label: "Delete", danger: true, disabled: !canDetach, title: blockedTitle }]
                : []),
            ];
            return (
              <Dropdown
                menu={{
                  items,
                  onClick: ({ key }) => {
                    if (key === "copy") setCopyModalDiskIndex(disk.index);
                    else if (key === "detach") vm && detachDisk.mutate({ name: vm.name, index: disk.index });
                    else if (key === "delete") setDeleteDiskConfirmIndex(disk.index);
                  },
                }}
              >
                <Button
                  size="small"
                  icon={<MoreOutlined />}
                  loading={detachDisk.isPending && detachDisk.variables?.index === disk.index}
                />
              </Dropdown>
            );
          }}
        />
      </Table>

      {guestCopyJobs.length > 0 && (
        <>
          <Typography.Title level={5} style={{ marginTop: 16 }}>
            Disk copies
          </Typography.Title>
          <Table dataSource={guestCopyJobs} rowKey="id" pagination={false} size="small">
            <Table.Column dataIndex="disk_index" title="Disk" render={(i: number) => `disk${i}`} />
            <Table.Column dataIndex="destination_path" title="Destination" ellipsis />
            <Table.Column dataIndex="status" title="Status" />
            <Table.Column
              title="Progress"
              render={(_, job: (typeof guestCopyJobs)[number]) =>
                job.total_bytes ? (
                  <Progress
                    percent={Math.round((job.bytes_copied / job.total_bytes) * 100)}
                    status={job.status === "error" ? "exception" : undefined}
                  />
                ) : (
                  formatBytes(job.bytes_copied)
                )
              }
            />
            <Table.Column dataIndex="error" title="Error" />
          </Table>
        </>
      )}

      <div style={{ marginTop: 24, marginBottom: 24 }}>
        <Typography.Title level={5} style={{ marginTop: 0, marginBottom: 8 }}>
          Snapshots
        </Typography.Title>
        {vm && <Snapshots vmName={vm.name} running={running} />}
      </div>

      <Space align="center" style={{ marginTop: 0, marginBottom: 8 }}>
        <Typography.Title level={5} style={{ margin: 0 }}>
          Networks
        </Typography.Title>
        {vm && (
          <Button size="small" icon={<PlusOutlined />} onClick={() => setNetworkModalOpen(true)}>
            Add interface
          </Button>
        )}
      </Space>
      <Table dataSource={networks} rowKey="index" pagination={false} size="small">
        <Table.Column dataIndex="index" title="#" width={50} />
        <Table.Column dataIndex="type" title="Type" />
        <Table.Column dataIndex="switch" title="Switch" render={(v) => v ?? "-"} />
        <Table.Column
          dataIndex="mac"
          title="MAC"
          render={(v) => (v ? <Typography.Text copyable>{v}</Typography.Text> : "-")}
        />
        <Table.Column
          title="IP"
          render={(_, net: VmDetail["networks"][number]) =>
            vm && net.mac ? (
              <LocateIpButton vmName={vm.name} networkIndex={net.index} reportedIp={net.reported_ip} />
            ) : (
              "-"
            )
          }
        />
        <Table.Column
          title="Actions"
          render={(_, net: VmDetail["networks"][number]) =>
            net.index === lastNetworkIndex ? (
              <Popconfirm
                title={`Remove network${net.index}?`}
                onConfirm={() => vm && removeNetwork.mutate({ name: vm.name, index: net.index })}
              >
                <Button size="small" danger loading={removeNetwork.isPending}>
                  Remove
                </Button>
              </Popconfirm>
            ) : null
          }
        />
      </Table>

      <Modal
        title="Add a disk"
        open={addDiskModalOpen}
        onCancel={() => setAddDiskModalOpen(false)}
        footer={null}
        destroyOnClose
      >
        <Tabs
          items={[
            {
              key: "new",
              label: "New disk",
              children: (
                <ModalActionForm
                  form={diskForm}
                  initialValues={{ size: "20G" }}
                  submitting={addDisk.isPending}
                  submitText="Add disk"
                  footer={
                    <Typography.Text type="secondary">
                      Takes effect on the next start — bhyve reads disk config at boot.
                    </Typography.Text>
                  }
                  onFinish={({ size, diskPath }) => {
                    if (!vm) return;
                    let directory: string | undefined;
                    let filename: string | undefined;
                    if (diskPath) {
                      const { dir, base } = splitPath(diskPath);
                      directory = dir === vmConfigDir ? undefined : dir;
                      filename = base;
                    }
                    addDisk.mutate(
                      { name: vm.name, size, directory, filename },
                      {
                        onSuccess: () => {
                          setAddDiskModalOpen(false);
                          diskForm.resetFields();
                        },
                      },
                    );
                  }}
                >
                  <Form.Item
                    label="Size"
                    name="size"
                    rules={[{ required: true, pattern: /^[1-9]\d*[KMGTkmgt]$/, message: "e.g. 20G or 512M" }]}
                  >
                    <DiskSizeInput />
                  </Form.Item>
                  <Form.Item label="Location" name="diskPath">
                    <DirectoryPicker
                      saveFile
                      placeholder={
                        vmConfigDir ? `auto-named in ${vmConfigDir} if left blank` : "auto-named if left blank"
                      }
                      defaultPath={vmConfigDir}
                    />
                  </Form.Item>
                </ModalActionForm>
              ),
            },
            {
              key: "physical",
              label: "Physical disk",
              children: (
                <ModalActionForm
                  form={physicalDiskForm}
                  submitting={attachPhysicalDisk.isPending}
                  submitText="Attach"
                  footer={
                    <Typography.Text type="secondary">
                      Raw passthrough — bhyve gets exclusive access to the whole disk, the same
                      way immich&apos;s storage disk is attached. Only disks this host isn&apos;t
                      already using (as a guest disk or a member of one of its own ZFS pools) are
                      listed, but that check can&apos;t see every possible use (e.g. a manually
                      mounted filesystem) — double-check before attaching. Takes effect on the
                      next start.
                    </Typography.Text>
                  }
                  onFinish={({ device }) => {
                    if (!vm) return;
                    attachPhysicalDisk.mutate(
                      { name: vm.name, device },
                      {
                        onSuccess: () => {
                          setAddDiskModalOpen(false);
                          physicalDiskForm.resetFields();
                        },
                      },
                    );
                  }}
                >
                  <Form.Item label="Disk" name="device" rules={[{ required: true }]}>
                    <Select
                      placeholder={
                        availablePhysicalDisks.length
                          ? "Select a disk"
                          : "No unused disks found on this host"
                      }
                      options={availablePhysicalDisks.map((d) => ({
                        value: d.device,
                        label: `${d.device} — ${d.model} (${formatBytes(d.size_bytes)})`,
                      }))}
                    />
                  </Form.Item>
                </ModalActionForm>
              ),
            },
            {
              key: "existing",
              label: "Existing disk",
              children: (
                <ModalActionForm
                  form={existingDiskForm}
                  submitting={attachExistingDisk.isPending}
                  submitText="Attach"
                  footer={
                    <Typography.Text type="secondary">
                      Attached as-is, wherever it already lives — e.g. a disk detached from
                      another VM, or a destination from a disk Copy above. Doesn&apos;t move or
                      copy the file; detaching it later leaves it alone too, same as a physical
                      disk or an attached ISO. Takes effect on the next start.
                    </Typography.Text>
                  }
                  onFinish={({ path, is_cdrom }) => {
                    if (!vm) return;
                    attachExistingDisk.mutate(
                      { name: vm.name, path, isCdrom: is_cdrom },
                      {
                        onSuccess: () => {
                          setAddDiskModalOpen(false);
                          existingDiskForm.resetFields();
                        },
                      },
                    );
                  }}
                >
                  <Form.Item label="Disk image" name="path" rules={[{ required: true }]}>
                    <DirectoryPicker pickFiles placeholder="Pick an existing disk image" defaultPath={vmConfigDir} />
                  </Form.Item>
                  <Form.Item
                    name="is_cdrom"
                    valuePropName="checked"
                    tooltip="E.g. re-attaching a detached cloud-init seed ISO. Protects the file from delete_file (never deleted, same as an installer ISO attach)."
                  >
                    <Checkbox>This is a CD-ROM/ISO, not a regular disk</Checkbox>
                  </Form.Item>
                </ModalActionForm>
              ),
            },
            {
              key: "import",
              label: "Import disk",
              children:
                importingJob && importingJob.status !== "error" ? (
                  <Space direction="vertical" style={{ width: "100%" }}>
                    <Typography.Text>
                      {importingJob.status === "extracting"
                        ? "Extracting disk from OVA…"
                        : importingJob.status === "converting"
                          ? "Converting to raw…"
                          : "Attaching…"}
                    </Typography.Text>
                    <Button loading>Importing</Button>
                  </Space>
                ) : (
                  <ModalActionForm
                    form={importDiskForm}
                    submitting={importDisk.isPending}
                    submitText="Import"
                    footer={
                      <>
                        {importingJob?.status === "error" && (
                          <Alert
                            type="error"
                            showIcon
                            style={{ marginBottom: 12 }}
                            message="Import failed"
                            description={importingJob.error}
                          />
                        )}
                        <Typography.Text type="secondary">
                          Converts a VMDK, VDI, or OVA (e.g. from ESXi or VirtualBox) to the raw
                          format bhyve needs, saved into this VM&apos;s own directory
                          ({vmConfigDir}), then attaches it as a new disk automatically — no
                          separate attach step. Migrating a Linux guest this way still needs
                          fixing up on boot (device names change) — attach a rescue ISO with
                          &quot;Boot from this ISO first&quot; under Attach ISO. Windows guests
                          aren&apos;t supported. An OVA with more than one disk isn&apos;t
                          supported either — extract and import the one you want directly instead.
                        </Typography.Text>
                      </>
                    }
                    onFinish={({ source_path, filename }) => {
                      if (!vm || !vmConfigDir) return;
                      importDisk.mutate(
                        { source_path, destination_directory: vmConfigDir, filename },
                        { onSuccess: (job) => setImportingJobId(job.id) },
                      );
                    }}
                  >
                    <Form.Item
                      label="Source file"
                      name="source_path"
                      rules={[{ required: true, message: "pick a .vmdk, .vdi, or .ova file" }]}
                    >
                      <DirectoryPicker pickFiles placeholder="Pick a .vmdk, .vdi, or .ova file" />
                    </Form.Item>
                    <Form.Item
                      label="Filename"
                      name="filename"
                      tooltip="Defaults to the source file's own name, with a .raw extension."
                    >
                      <Input placeholder="disk1.raw" />
                    </Form.Item>
                  </ModalActionForm>
                ),
            },
          ]}
        />
      </Modal>

      <Modal
        title="Attach an ISO"
        open={isoModalOpen}
        onCancel={() => setIsoModalOpen(false)}
        footer={null}
        destroyOnClose
      >
        <Tabs
          items={[
            {
              key: "attach",
              label: "Attach ISO",
              children: (
                <ModalActionForm
                  form={isoForm}
                  initialValues={{ boot_first: false }}
                  submitting={attachCdrom.isPending}
                  submitText="Attach"
                  footer={
                    <Typography.Text type="secondary">
                      Attached as a new disk — takes effect on the next start. &quot;Boot from
                      this ISO first&quot; forces it ahead of existing disks (e.g. a netboot/PXE
                      ISO used to re-image a master disk), without removing them — this also
                      clears the VM's saved UEFI boot settings (NVRAM), since a VM that's already
                      booted once otherwise keeps ignoring the new boot order.
                    </Typography.Text>
                  }
                  onFinish={({ iso_path, boot_first }) => {
                    if (!vm) return;
                    attachCdrom.mutate(
                      { name: vm.name, iso_path, boot_first },
                      {
                        onSuccess: () => {
                          setIsoModalOpen(false);
                          isoForm.resetFields();
                        },
                      },
                    );
                  }}
                >
                  <Form.Item label="ISO" name="iso_path" rules={[{ required: true }]}>
                    <Select
                      placeholder={isoFiles?.length ? "Select an ISO" : "No ISOs found — add a directory in Storage"}
                      options={isoFiles?.map((iso) => ({
                        value: iso.path,
                        label: `${iso.name} (${iso.directory})`,
                      }))}
                    />
                  </Form.Item>
                  <Form.Item name="boot_first" valuePropName="checked">
                    <Checkbox>Boot from this ISO first</Checkbox>
                  </Form.Item>
                </ModalActionForm>
              ),
            },
            {
              key: "reattach-seed",
              label: "Re-attach seed ISO",
              children: (
                <Space direction="vertical" style={{ width: "100%" }}>
                  <Typography.Paragraph type="secondary">
                    Recovers a guest whose seed.iso (the cloud-init datasource a preset deploy
                    generates) was detached before cloud-init ever read it. Only works if the
                    file is still sitting in the guest&apos;s own directory.
                  </Typography.Paragraph>
                  {seedIsoAttached ? (
                    <Typography.Text type="secondary">
                      seed.iso is already attached to this VM.
                    </Typography.Text>
                  ) : (
                    <Button
                      type="primary"
                      loading={reattachSeedIso.isPending}
                      onClick={() =>
                        vm &&
                        reattachSeedIso.mutate(vm.name, { onSuccess: () => setIsoModalOpen(false) })
                      }
                    >
                      Re-attach seed ISO
                    </Button>
                  )}
                </Space>
              ),
            },
          ]}
        />
      </Modal>

      <Modal
        title="Add a network interface"
        open={networkModalOpen}
        onCancel={() => setNetworkModalOpen(false)}
        okText="Add"
        okButtonProps={{ loading: addNetwork.isPending }}
        onOk={async () => {
          const { switch: sw } = await networkForm.validateFields();
          if (!vm) return;
          addNetwork.mutate(
            { name: vm.name, switch: sw },
            {
              onSuccess: () => {
                setNetworkModalOpen(false);
                networkForm.resetFields();
              },
            },
          );
        }}
      >
        <Form form={networkForm} layout="vertical">
          <Form.Item
            label="Switch"
            name="switch"
            tooltip="Expand a switch to see which host interface(s) it's bridged to — leave blank for an unattached interface."
          >
            <TreeSelect
              allowClear
              showSearch
              treeDefaultExpandAll
              placeholder={
                switchTreeData.length ? "Pick a switch" : "No switches found — create one under Switches"
              }
              treeData={switchTreeData}
              filterTreeNode={(input, node) =>
                (node.value as string).toLowerCase().includes(input.toLowerCase())
              }
            />
          </Form.Item>
        </Form>
        <Typography.Text type="secondary">
          A MAC address is generated automatically on first start.
        </Typography.Text>
      </Modal>

      <Modal
        title={`Copy disk${copyModalDiskIndex ?? ""}`}
        open={copyModalDiskIndex !== undefined}
        onCancel={() => setCopyModalDiskIndex(undefined)}
        okText="Start copy"
        okButtonProps={{ loading: copyDisk.isPending }}
        onOk={async () => {
          const { destination_directory, filename } = await copyForm.validateFields();
          if (!vm || copyModalDiskIndex === undefined) return;
          copyDisk.mutate(
            { name: vm.name, index: copyModalDiskIndex, destination_directory, filename },
            {
              onSuccess: () => {
                setCopyModalDiskIndex(undefined);
                copyForm.resetFields();
              },
            },
          );
        }}
      >
        <Form form={copyForm} layout="vertical">
          <Form.Item
            label="Destination"
            name="destination_directory"
            rules={[{ required: true }]}
            tooltip="Any existing directory on the host."
          >
            <DirectoryPicker placeholder="Where to copy it" />
          </Form.Item>
          <Form.Item
            label="Filename"
            name="filename"
            tooltip="Defaults to the source file's own name."
          >
            <Input placeholder="disk0.img" />
          </Form.Item>
        </Form>
        <Typography.Text type="secondary">
          Runs as a background job — large disks can take a while; progress shows up in the Disk
          copies table below the VM's disks.
        </Typography.Text>
      </Modal>

      <Modal
        title={`Delete disk${deleteDiskConfirmIndex ?? ""}?`}
        open={deleteDiskConfirmIndex !== undefined}
        onCancel={() => setDeleteDiskConfirmIndex(undefined)}
        okText="Delete"
        okButtonProps={{
          danger: true,
          loading: detachDisk.isPending && detachDisk.variables?.deleteFile,
        }}
        onOk={() => {
          if (!vm || deleteDiskConfirmIndex === undefined) return;
          detachDisk.mutate(
            { name: vm.name, index: deleteDiskConfirmIndex, deleteFile: true },
            { onSuccess: () => setDeleteDiskConfirmIndex(undefined) },
          );
        }}
      >
        <Typography.Paragraph>
          Deletes {disks.find((d) => d.index === deleteDiskConfirmIndex)?.name} — this can&apos;t
          be undone. (A raw passthrough device is left alone regardless.)
        </Typography.Paragraph>
      </Modal>

      <Modal
        title={`Delete ${vm?.name}?`}
        open={deleteModalOpen}
        onCancel={() => setDeleteModalOpen(false)}
        okText="Delete VM"
        okButtonProps={{ danger: true, loading: deleteVm.isPending }}
        onOk={() => {
          if (!vm) return;
          deleteVm.mutate(
            { name: vm.name, deleteDiskIndexes: Array.from(deleteDiskIndexes) },
            { onSuccess: () => go({ to: "/vms" }) },
          );
        }}
      >
        <Typography.Paragraph>This can't be undone.</Typography.Paragraph>
        {disks.length > 0 && (
          <Space direction="vertical" style={{ width: "100%" }}>
            {disks.map((disk) =>
              disk.type === "ahci-cd" ? (
                <Typography.Text key={disk.index} type="secondary">
                  disk{disk.index} ({disk.name}) — never deleted, just detached (attached ISO)
                </Typography.Text>
              ) : (
                <Checkbox
                  key={disk.index}
                  checked={deleteDiskIndexes.has(disk.index)}
                  onChange={(e) =>
                    setDeleteDiskIndexes((prev) => {
                      const next = new Set(prev);
                      if (e.target.checked) next.add(disk.index);
                      else next.delete(disk.index);
                      return next;
                    })
                  }
                >
                  Delete disk{disk.index} ({disk.name})
                </Checkbox>
              ),
            )}
          </Space>
        )}
      </Modal>
    </Edit>
  );
}
