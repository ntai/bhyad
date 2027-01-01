import { useEffect, useRef, useState } from "react";
import { List } from "@refinedev/antd";
import {
  App as AntdApp,
  AutoComplete,
  Button,
  Collapse,
  Dropdown,
  Form,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import {
  DeleteOutlined,
  DownloadOutlined,
  ImportOutlined,
  MoreOutlined,
  PlusOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import {
  isoDownloadUrl,
  useIsoDirectories,
  useIsoFiles,
  useDownloadJobs,
  useIsoMutations,
  usePxeIsos,
} from "../../providers/isos";
import { useDiskImportJobs, useDiskImportMutation } from "../../providers/disks";
import { useSettings, useSettingsMutations } from "../../providers/settings";
import { useHostInfo, useZfsDatasets } from "../../providers/host";
import { formatBytes } from "../../utils/format";
import { DirectoryPicker } from "../../components/directory-picker";

const BUS_COLORS: Record<string, string> = {
  nvme: "purple",
  sata: "blue",
  scsi: "orange",
  other: "default",
};

export function IsoLibrary() {
  const { modal } = AntdApp.useApp();
  const { data: settings } = useSettings();
  const { addVmDir, removeVmDir } = useSettingsMutations();
  const [newVmDir, setNewVmDir] = useState("");
  const { data: host } = useHostInfo();
  const disks = host?.disks ?? [];
  const { data: zfsDatasets } = useZfsDatasets();
  const datastoreOptions = (zfsDatasets ?? []).map((d) => ({
    value: `zfs:${d.name}`,
    label: `zfs:${d.name} (${d.mountpoint})`,
  }));
  const busCounts = disks.reduce<Record<string, number>>((acc, d) => {
    acc[d.bus] = (acc[d.bus] ?? 0) + 1;
    return acc;
  }, {});
  const { data: directories } = useIsoDirectories();
  // Suggest a default location the first time there's nothing configured
  // yet, rather than leaving a brand-new deployment's picker blank with
  // no hint of what to type — mirrors the convention bhyad's own
  // .config/.cloud-images directories already use inside a datastore.
  // Skipped for a zfs: datastore spec, which isn't a literal filesystem
  // path this can just append ".iso" to.
  const firstVmDir = settings?.vm_dirs?.[0];
  const suggestedIsoDir =
    firstVmDir && !firstVmDir.startsWith("zfs:") ? `${firstVmDir}/.iso` : undefined;
  const { data: isoFiles } = useIsoFiles();
  const hasActiveJob = (jobs?: { status: string }[]) =>
    jobs?.some((j) => j.status === "pending" || j.status === "downloading") ?? false;
  const { data: jobs } = useDownloadJobs();
  const { addDirectory, removeDirectory, upload, startDownload, deleteIso, renameIso } = useIsoMutations();
  const { data: pxeIsos } = usePxeIsos();
  const pxeIsoFilenames = new Set((pxeIsos ?? []).map((p) => p.filename));
  const { data: importJobs } = useDiskImportJobs();
  const importDisk = useDiskImportMutation();

  const [newDirectory, setNewDirectory] = useState("");
  useEffect(() => {
    if (!newDirectory && directories?.length === 0 && suggestedIsoDir) {
      setNewDirectory(suggestedIsoDir);
    }
    // Only ever auto-fills an empty field — never overwrites something
    // the user already typed or picked.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [directories, suggestedIsoDir]);
  const [uploadDirectory, setUploadDirectory] = useState<string>();
  const [uploadProgress, setUploadProgress] = useState<number>();
  const [downloadModalOpen, setDownloadModalOpen] = useState(false);
  const [downloadForm] = Form.useForm<{ url: string; directory: string; filename: string }>();
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [importForm] = Form.useForm<{
    source_path: string;
    destination_directory: string;
    filename?: string;
  }>();
  const [renameModalOpen, setRenameModalOpen] = useState(false);
  const [renameForm] = Form.useForm<{ path: string; new_name: string }>();
  const fileInputRef = useRef<HTMLInputElement>(null);

  return (
    <List title="Storage">
      <Typography.Title level={5}>Datastores (vm_dir)</Typography.Title>
      <Typography.Paragraph type="secondary">
        Where guests themselves live — a new VM picks one of these (defaulting to the first) to hold
        its own <code>.conf</code>, default disk, and console/pid files. A guest's name must be
        unique across all of them. A VM's individual disks can live anywhere else on the host too,
        picked via a file-chooser dialog when creating or adding one.
      </Typography.Paragraph>
      <Table
        dataSource={(settings?.vm_dirs ?? []).map((spec) => ({ spec }))}
        rowKey="spec"
        pagination={false}
        size="small"
      >
        <Table.Column dataIndex="spec" title="Path" />
        <Table.Column
          width={80}
          render={(_, row: { spec: string }) => (
            <Popconfirm
              title={`Remove ${row.spec}?`}
              description="Existing guests already in it keep working — this only affects where new ones can go."
              onConfirm={() => removeVmDir.mutate(row.spec)}
            >
              <Button
                size="small"
                danger
                icon={<DeleteOutlined />}
                loading={removeVmDir.isPending && removeVmDir.variables === row.spec}
              />
            </Popconfirm>
          )}
        />
      </Table>
      <Space style={{ marginTop: 8 }}>
        <AutoComplete
          placeholder="zfs:zfssd1/vms or /mnt/other/vms"
          value={newVmDir}
          onChange={setNewVmDir}
          options={datastoreOptions}
          filterOption={(input, option) =>
            (option?.value ?? "").toLowerCase().includes(input.toLowerCase())
          }
          style={{ width: 320 }}
        />
        <Button
          icon={<PlusOutlined />}
          loading={addVmDir.isPending}
          onClick={() => {
            if (!newVmDir) return;
            addVmDir.mutate(newVmDir, { onSuccess: () => setNewVmDir("") });
          }}
        >
          Add datastore
        </Button>
      </Space>

      <Collapse
        style={{ marginTop: 32 }}
        items={[
          {
            key: "physical-disks",
            label: "Physical disks",
            children: (
              <>
                <Typography.Paragraph type="secondary">
                  {disks.length} disk{disks.length === 1 ? "" : "s"} on this host —{" "}
                  {Object.entries(busCounts)
                    .map(([bus, count]) => `${count} ${bus}`)
                    .join(", ") || "none detected"}
                  .
                </Typography.Paragraph>
                <Table dataSource={disks} rowKey="device" pagination={false} size="small">
                  <Table.Column dataIndex="device" title="Device" />
                  <Table.Column dataIndex="model" title="Model" />
                  <Table.Column
                    dataIndex="bus"
                    title="Bus"
                    render={(bus: string) => (
                      <Tag color={BUS_COLORS[bus] ?? "default"}>{bus.toUpperCase()}</Tag>
                    )}
                  />
                  <Table.Column
                    dataIndex="size_bytes"
                    title="Size"
                    render={(v: number) => formatBytes(v)}
                  />
                  <Table.Column
                    dataIndex="rotational"
                    title="Type"
                    render={(v: boolean | null) => (v === null ? "-" : v ? "HDD" : "SSD")}
                  />
                  <Table.Column
                    dataIndex="used_by"
                    title="Used by"
                    render={(usedBy: string[]) =>
                      usedBy.length ? usedBy.map((name) => <Tag key={name}>{name}</Tag>) : "-"
                    }
                  />
                </Table>
              </>
            ),
          },
          {
            key: "isos",
            label: "ISOs",
            children: (
              <>
                <Typography.Title level={5}>ISO directories</Typography.Title>
                <Table
                  dataSource={directories?.map((path) => ({ path }))}
                  rowKey="path"
                  pagination={false}
                  size="small"
                >
                  <Table.Column dataIndex="path" title="Path" />
                  <Table.Column
                    width={80}
                    render={(_, row: { path: string }) => (
                      <Popconfirm
                        title={`Stop looking in ${row.path}?`}
                        onConfirm={() => removeDirectory.mutate(row.path)}
                      >
                        <Button size="small" danger icon={<DeleteOutlined />} />
                      </Popconfirm>
                    )}
                  />
                </Table>
                <Space style={{ marginTop: 8 }}>
                  <DirectoryPicker
                    placeholder="/path/to/isos"
                    value={newDirectory}
                    onChange={(value) => setNewDirectory(value ?? "")}
                    defaultPath={suggestedIsoDir}
                    style={{ width: 320 }}
                  />
                  <Button
                    icon={<PlusOutlined />}
                    loading={addDirectory.isPending}
                    onClick={() => {
                      if (!newDirectory) return;
                      addDirectory.mutate(newDirectory, { onSuccess: () => setNewDirectory("") });
                    }}
                  >
                    Add directory
                  </Button>
                </Space>

                <Typography.Title level={5} style={{ marginTop: 32 }}>
                  ISO files
                </Typography.Title>
                <Table dataSource={isoFiles} rowKey="path" pagination={false} size="small">
                  <Table.Column dataIndex="name" title="Name" />
                  <Table.Column dataIndex="directory" title="Directory" />
                  <Table.Column dataIndex="size" title="Size" render={(size: number) => formatBytes(size)} />
                  <Table.Column
                    title="Actions"
                    width={70}
                    render={(_, iso: { name: string; path: string }) => {
                      // Renaming one of these out from under the PXE ISOs
                      // table's exact-filename "already downloaded" check
                      // would make a real file look missing — blocked
                      // here too (app.storage.isos.rename_iso), not just
                      // in this menu.
                      const isPxeIso = pxeIsoFilenames.has(iso.name);
                      return (
                        <Dropdown
                          menu={{
                            items: [
                              { key: "download", label: "Download" },
                              {
                                key: "rename",
                                label: "Rename",
                                disabled: isPxeIso,
                                title: isPxeIso ? "Delete and re-download instead of renaming a PXE ISO" : undefined,
                              },
                              { key: "delete", label: "Delete", danger: true },
                            ],
                            onClick: ({ key }) => {
                              if (key === "download") {
                                window.open(isoDownloadUrl(iso.path), "_blank");
                              } else if (key === "rename") {
                                renameForm.setFieldsValue({ path: iso.path, new_name: iso.name });
                                setRenameModalOpen(true);
                              } else if (key === "delete") {
                                modal.confirm({
                                  title: `Delete ${iso.name}?`,
                                  content: "This removes the file from disk — not just bhyad's listing.",
                                  okButtonProps: { danger: true },
                                  okText: "Delete",
                                  onOk: () => deleteIso.mutate(iso.path),
                                });
                              }
                            },
                          }}
                        >
                          <Button size="small" icon={<MoreOutlined />} />
                        </Dropdown>
                      );
                    }}
                  />
                </Table>
                <Space style={{ marginTop: 8 }}>
                  <Select
                    placeholder="Directory to upload into"
                    style={{ width: 280 }}
                    value={uploadDirectory}
                    onChange={setUploadDirectory}
                    options={directories?.map((path) => ({ value: path, label: path }))}
                  />
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".iso"
                    style={{ display: "none" }}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file && uploadDirectory) {
                        setUploadProgress(0);
                        upload.mutate(
                          { directory: uploadDirectory, file, onProgress: setUploadProgress },
                          { onSettled: () => setUploadProgress(undefined) },
                        );
                      }
                      e.target.value = "";
                    }}
                  />
                  <Button
                    icon={<UploadOutlined />}
                    disabled={!uploadDirectory}
                    loading={upload.isPending && uploadProgress === undefined}
                    onClick={() => fileInputRef.current?.click()}
                  >
                    Upload ISO
                  </Button>
                  {upload.isPending && uploadProgress !== undefined && (
                    <Progress percent={uploadProgress} style={{ width: 160 }} size="small" />
                  )}
                  <Button icon={<DownloadOutlined />} onClick={() => setDownloadModalOpen(true)}>
                    Download from URL
                  </Button>
                </Space>

                {(jobs?.length ?? 0) > 0 && (
                  <>
                    <Typography.Title level={5} style={{ marginTop: 32 }}>
                      Downloads
                    </Typography.Title>
                    <Table dataSource={jobs} rowKey="id" pagination={false} size="small">
                      <Table.Column dataIndex="filename" title="File" />
                      <Table.Column dataIndex="directory" title="Directory" />
                      <Table.Column dataIndex="status" title="Status" />
                      <Table.Column
                        title="Progress"
                        render={(
                          _,
                          job: { bytes_downloaded: number; total_bytes: number | null; status: string },
                        ) =>
                          job.total_bytes ? (
                            <Progress
                              percent={Math.round((job.bytes_downloaded / job.total_bytes) * 100)}
                              status={job.status === "error" ? "exception" : undefined}
                            />
                          ) : (
                            formatBytes(job.bytes_downloaded)
                          )
                        }
                      />
                      <Table.Column dataIndex="error" title="Error" />
                    </Table>
                  </>
                )}

                <Typography.Title level={5} style={{ marginTop: 32 }}>
                  PXE ISOs
                </Typography.Title>
                <Typography.Paragraph type="secondary">
                  Known-working netboot ISOs for PXE-via-CD-ROM boot-priority (see &quot;Attach
                  ISO&quot; &gt; &quot;Boot from this ISO first&quot; on a VM).
                </Typography.Paragraph>
                <Table dataSource={pxeIsos} rowKey="filename" pagination={false} size="small">
                  <Table.Column dataIndex="label" title="Label" />
                  <Table.Column dataIndex="filename" title="Filename" />
                  <Table.Column
                    title="Action"
                    width={160}
                    render={(_, p: { label: string; url: string; filename: string }) => {
                      const present = isoFiles?.some((iso) => iso.name === p.filename) ?? false;
                      const canDownload = !present && (directories?.length ?? 0) > 0;
                      return present ? (
                        <Tag color="green">Downloaded</Tag>
                      ) : (
                        <Button
                          size="small"
                          icon={<DownloadOutlined />}
                          disabled={!canDownload}
                          loading={
                            startDownload.isPending && startDownload.variables?.filename === p.filename
                          }
                          onClick={() => {
                            if (!directories?.length) return;
                            startDownload.mutate({
                              url: p.url,
                              directory: directories[0],
                              filename: p.filename,
                            });
                          }}
                        >
                          Download
                        </Button>
                      );
                    }}
                  />
                </Table>
              </>
            ),
          },
          {
            key: "disk-import",
            label: "Import VM disk",
            children: (
              <>
                <Typography.Paragraph type="secondary">
                  Migrating a Linux VM off ESXi or VirtualBox is more of a migration than a
                  straight import. On the origin VM, first switch <code>/etc/fstab</code> to
                  UUID/LABEL-based mounts and make sure virtio kernel modules are in its
                  initramfs — device names (e.g. <code>/dev/sda</code>) won&apos;t carry over.
                  Then import its disk below (VMDK, VDI, or an OVA — converted to the raw format
                  bhyve needs), create a new VM here with it as an existing disk, attach a
                  rescue ISO with &quot;Boot from this ISO first&quot; on the VM&apos;s Edit
                  page to fix up anything that still refers to the old device names, then detach
                  the rescue ISO and boot normally. Windows guests aren&apos;t supported.
                </Typography.Paragraph>
                <Button icon={<ImportOutlined />} onClick={() => setImportModalOpen(true)}>
                  Import disk
                </Button>
                {(importJobs?.length ?? 0) > 0 && (
                  <>
                    <Typography.Title level={5} style={{ marginTop: 32 }}>
                      Imports
                    </Typography.Title>
                    <Table dataSource={importJobs} rowKey="id" pagination={false} size="small">
                      <Table.Column dataIndex="source_path" title="Source" ellipsis />
                      <Table.Column dataIndex="destination_path" title="Destination" ellipsis />
                      <Table.Column dataIndex="status" title="Status" />
                      <Table.Column dataIndex="error" title="Error" ellipsis />
                    </Table>
                  </>
                )}
              </>
            ),
          },
        ]}
      />

      <Modal
        title="Download an ISO from a URL"
        open={downloadModalOpen}
        onCancel={() => setDownloadModalOpen(false)}
        okText="Start download"
        okButtonProps={{ loading: startDownload.isPending }}
        onOk={async () => {
          const values = await downloadForm.validateFields();
          startDownload.mutate(values, {
            onSuccess: () => {
              setDownloadModalOpen(false);
              downloadForm.resetFields();
            },
          });
        }}
      >
        <Form form={downloadForm} layout="vertical">
          <Form.Item label="URL" name="url" rules={[{ required: true, type: "url" }]}>
            <Input placeholder="https://..." />
          </Form.Item>
          <Form.Item label="Directory" name="directory" rules={[{ required: true }]}>
            <Select options={directories?.map((path) => ({ value: path, label: path }))} />
          </Form.Item>
          <Form.Item label="Filename" name="filename" rules={[{ required: true, pattern: /^[^/]+$/ }]}>
            <Input placeholder="ubuntu-24.04.iso" />
          </Form.Item>
        </Form>
        <Typography.Text type="secondary">
          Runs as a background job on the server — large ISOs can take a while; progress shows up in
          the Downloads table{hasActiveJob(jobs) ? " (polling every 3s)" : ""}.
        </Typography.Text>
      </Modal>

      <Modal
        title="Rename ISO"
        open={renameModalOpen}
        onCancel={() => setRenameModalOpen(false)}
        okText="Rename"
        okButtonProps={{ loading: renameIso.isPending }}
        onOk={async () => {
          const values = await renameForm.validateFields();
          renameIso.mutate(values, {
            onSuccess: () => {
              setRenameModalOpen(false);
              renameForm.resetFields();
            },
          });
        }}
      >
        <Form form={renameForm} layout="vertical">
          <Form.Item name="path" hidden>
            <Input />
          </Form.Item>
          <Form.Item
            label="New name"
            name="new_name"
            rules={[{ required: true, pattern: /^[^/]+\.iso$/i, message: "must end with .iso, no slashes" }]}
          >
            <Input placeholder="ubuntu-24.04.iso" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="Import a VM disk"
        open={importModalOpen}
        onCancel={() => setImportModalOpen(false)}
        okText="Start import"
        okButtonProps={{ loading: importDisk.isPending }}
        onOk={async () => {
          const values = await importForm.validateFields();
          importDisk.mutate(values, {
            onSuccess: () => {
              setImportModalOpen(false);
              importForm.resetFields();
            },
          });
        }}
      >
        <Form form={importForm} layout="vertical">
          <Form.Item
            label="Source file"
            name="source_path"
            rules={[{ required: true, message: "pick a .vmdk, .vdi, or .ova file" }]}
          >
            <DirectoryPicker pickFiles placeholder="Pick a .vmdk, .vdi, or .ova file" />
          </Form.Item>
          <Form.Item
            label="Destination directory"
            name="destination_directory"
            rules={[{ required: true }]}
            tooltip="Any existing directory on the host — e.g. where you'll create the new VM."
          >
            <DirectoryPicker placeholder="Where to put the converted disk" />
          </Form.Item>
          <Form.Item label="Filename" name="filename" tooltip="Defaults to the source file's own name, with a .raw extension.">
            <Input placeholder="imported.raw" />
          </Form.Item>
        </Form>
        <Typography.Text type="secondary">
          Runs as a background job — large disks can take a while; progress shows up in the
          Imports table above. An OVA with more than one disk isn&apos;t supported — extract and
          import the one you want directly instead.
        </Typography.Text>
      </Modal>
    </List>
  );
}
