import { useEffect, useMemo, useState } from "react";
import { List } from "@refinedev/antd";
import { useGo, useList } from "@refinedev/core";
import {
  Alert,
  AutoComplete,
  Button,
  Form,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Space,
  Table,
  Tag,
  TreeSelect,
  Typography,
} from "antd";
import {
  CloudDownloadOutlined,
  DeleteOutlined,
  RocketOutlined,
  SearchOutlined,
  SyncOutlined,
} from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { usePresets, usePresetDownloadJobs, usePresetMutations } from "../../providers/presets";
import { useHostInfo } from "../../providers/host";
import { useSwitches } from "../../providers/switches";
import { computeAvailableMemoryBytes, formatBytes, parseMemoryBytes } from "../../utils/format";
import { MemorySizeInput } from "../../components/memory-size-input";
import { DiskSizeInput } from "../../components/disk-size-input";
import { GRAPHICS_RESOLUTIONS } from "../../providers/constants";

type PresetDeployRequest = components["schemas"]["PresetDeployRequest"];
type VmSummary = components["schemas"]["VmSummary"];
type CloudImagePresetOut = components["schemas"]["CloudImagePresetOut"];

type DeployFormValues = {
  name: string;
  hostname?: string;
  ssh_authorized_key: string;
  cpu: string;
  memory: string;
  disk_size?: string;
  switch?: string;
  packages?: string;
  runcmd?: string;
};

export function PresetsPage() {
  const go = useGo();
  const { data: presets } = usePresets();
  const { data: jobs } = usePresetDownloadJobs();
  const { startDownload, deploy, sync, purge } = usePresetMutations();
  const [searchText, setSearchText] = useState("");
  const { data: host } = useHostInfo();
  const { data: switchList } = useSwitches();
  const { result: vmsResult } = useList<VmSummary>({ resource: "vms" });
  const availableMemoryBytes = computeAvailableMemoryBytes(host?.memory_total_bytes, vmsResult.data);
  const cpuOptions = Array.from({ length: host?.cpu_count ?? 0 }, (_, i) => {
    const n = String(i + 1);
    return { value: n, label: n };
  });
  const switchTreeData = (switchList ?? []).map((sw) => ({
    title: `${sw.name} (${sw.bridge ?? "no bridge yet"})`,
    value: sw.name,
    key: sw.name,
  }));

  const [deployPresetId, setDeployPresetId] = useState<string>();
  const selectedPreset = presets?.find((p) => p.id === deployPresetId);
  const [form] = Form.useForm<DeployFormValues>();
  const graphicsRes = Form.useWatch("graphics_res", form);

  const jobForPreset = (presetId: string) =>
    jobs?.find((j) => j.preset_id === presetId && (j.status === "pending" || j.status === "downloading" || j.status === "converting"));

  const filteredPresets = useMemo(() => {
    const needle = searchText.trim().toLowerCase();
    if (!needle) return presets ?? [];
    return (presets ?? []).filter((p) =>
      [p.label, p.os_family, p.description].some((field) => field?.toLowerCase().includes(needle)),
    );
  }, [presets, searchText]);

  const closeModal = () => {
    setDeployPresetId(undefined);
    form.resetFields();
  };

  // Runs after the (destroyOnClose) modal/form has actually mounted for
  // this preset, not at click time — a template's packages/runcmd are a
  // prefill the user can still edit, not something merged in later, so
  // this is the only place they ever get applied.
  useEffect(() => {
    if (!deployPresetId) return;
    const preset = presets?.find((p) => p.id === deployPresetId);
    if (!preset) return;
    form.setFieldsValue({
      packages: preset.packages.join(", "),
      runcmd: preset.runcmd.join("\n"),
    });
  }, [deployPresetId, presets, form]);

  const handleDeploy = async (values: DeployFormValues) => {
    if (!deployPresetId) return;
    const payload: PresetDeployRequest = {
      name: values.name,
      hostname: values.hostname || undefined,
      ssh_authorized_key: values.ssh_authorized_key,
      cpu: values.cpu,
      memory: values.memory,
      disk_size: values.disk_size || undefined,
      switch: values.switch,
      graphics: true,
      graphics_res: graphicsRes,
      packages: (values.packages ?? "")
        .split(",")
        .map((p) => p.trim())
        .filter(Boolean),
      runcmd: (values.runcmd ?? "").split("\n").map((l) => l.trim()).filter(Boolean),
    };
    const vm = await deploy.mutateAsync({ presetId: deployPresetId, payload });
    closeModal();
    go({ to: `/vms/edit/${vm.name}` });
  };

  return (
    <List
      title="Templates"
      headerButtons={() => (
        <Button icon={<SyncOutlined />} loading={sync.isPending} onClick={() => sync.mutate()}>
          Sync now
        </Button>
      )}
    >
      <Typography.Paragraph type="secondary">
        One-click VM deploy from cloud-init-enabled distro images — downloads the base image once
        (cached for every future deploy of that preset), then creates and starts a ready-to-use VM
        with no interactive install step. "Sync now" pulls the latest templates from the
        configured git repo, if one's set up.
      </Typography.Paragraph>
      <Input
        allowClear
        placeholder="Search templates by name, OS, or description"
        prefix={<SearchOutlined />}
        value={searchText}
        onChange={(e) => setSearchText(e.target.value)}
        style={{ maxWidth: 420, marginBottom: 16 }}
      />
      <Table
        dataSource={filteredPresets}
        rowKey="id"
        pagination={{ pageSize: 20, hideOnSinglePage: true }}
        size="middle"
      >
        <Table.Column dataIndex="label" title="Template" sorter={(a: CloudImagePresetOut, b: CloudImagePresetOut) => a.label.localeCompare(b.label)} />
        <Table.Column dataIndex="os_family" title="OS" render={(os_family: string) => <Tag>{os_family}</Tag>} />
        <Table.Column
          dataIndex="description"
          title="Description"
          ellipsis
          render={(description: string) => description || <Typography.Text type="secondary">—</Typography.Text>}
        />
        <Table.Column
          title="Image"
          render={(_, preset: CloudImagePresetOut) =>
            preset.cached ? (
              <Space size="small">
                <Tag color="green">Cached</Tag>
                <Typography.Text type="secondary">{formatBytes(preset.size_bytes ?? 0)}</Typography.Text>
              </Space>
            ) : (
              <Tag>Not downloaded</Tag>
            )
          }
        />
        <Table.Column
          title="Actions"
          render={(_, preset: CloudImagePresetOut) => {
            const activeJob = jobForPreset(preset.id);
            return (
              <Space>
                {preset.cached ? (
                  <Button
                    type="primary"
                    icon={<RocketOutlined />}
                    onClick={() => setDeployPresetId(preset.id)}
                  >
                    Deploy
                  </Button>
                ) : (
                  <Button
                    icon={<CloudDownloadOutlined />}
                    loading={!!activeJob || startDownload.isPending}
                    onClick={() => startDownload.mutate(preset.id)}
                  >
                    {activeJob ? `${activeJob.status}…` : "Download"}
                  </Button>
                )}
                {preset.cached && (
                  <Popconfirm
                    title="Delete the cached image?"
                    description="Frees disk space. Existing VMs are unaffected — only re-downloading lets you deploy this template again."
                    onConfirm={() => purge.mutate(preset.id)}
                    okText="Delete"
                    okButtonProps={{ danger: true }}
                  >
                    <Button icon={<DeleteOutlined />} loading={purge.isPending} danger>
                      Purge
                    </Button>
                  </Popconfirm>
                )}
              </Space>
            );
          }}
        />
      </Table>

      {(jobs?.length ?? 0) > 0 && (
        <>
          <Typography.Title level={5} style={{ marginTop: 32 }}>
            Downloads
          </Typography.Title>
          <Table dataSource={jobs} rowKey="id" pagination={false} size="small">
            <Table.Column dataIndex="preset_id" title="Preset" />
            <Table.Column dataIndex="status" title="Status" />
            <Table.Column
              title="Progress"
              render={(_, job: { bytes_downloaded: number; total_bytes: number | null; status: string }) =>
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

      <Modal
        title={`Deploy ${selectedPreset?.label ?? ""}`}
        open={!!deployPresetId}
        onCancel={closeModal}
        onOk={() => form.submit()}
        confirmLoading={deploy.isPending}
        destroyOnClose
      >
        {selectedPreset?.description && (
          <Alert
            type="info"
            showIcon
            message={selectedPreset.description}
            style={{ marginBottom: 16 }}
          />
        )}
        <Form form={form} layout="vertical" onFinish={handleDeploy}>
          <Form.Item
            label="Name"
            name="name"
            rules={[{ required: true, pattern: /^[A-Za-z0-9_.-]+$/, message: "letters, digits, _ . - only" }]}
          >
            <Input placeholder="my-new-vm" />
          </Form.Item>
          <Form.Item label="Hostname" name="hostname" tooltip="Defaults to the VM name if left blank.">
            <Input placeholder="same as name" />
          </Form.Item>
          <Form.Item
            label="SSH public key"
            name="ssh_authorized_key"
            rules={[{ required: true, message: "an SSH public key is required to log in" }]}
          >
            <Input.TextArea rows={2} placeholder="ssh-ed25519 AAAA... me@laptop" />
          </Form.Item>
          <Form.Item
            label="CPU"
            name="cpu"
            initialValue="2"
            rules={[{ required: true, pattern: /^[1-9]\d*$/, message: "whole number of vCPUs" }]}
          >
            <AutoComplete options={cpuOptions} placeholder="2" style={{ width: 120 }} />
          </Form.Item>
          <Form.Item
            label="Memory"
            name="memory"
            initialValue="2G"
            tooltip={`Available for a new VM: ${formatBytes(availableMemoryBytes)}`}
            rules={[
              { required: true, pattern: /^[1-9]\d*[KMGTkmgt]$/, message: "e.g. 2G or 512M" },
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
          <Form.Item
            label="Disk size"
            name="disk_size"
            tooltip="Defaults to the preset's own size; the image's filesystem grows to fill it automatically on first boot."
          >
            <DiskSizeInput />
          </Form.Item>
          <Form.Item label="Network switch" name="switch">
            <TreeSelect
              allowClear
              showSearch
              treeDefaultExpandAll
              placeholder={switchTreeData.length ? "Pick a switch" : "No switches found"}
              treeData={switchTreeData}
            />
          </Form.Item>
          <Form.Item label="Resolution" name="graphics_res" initialValue={GRAPHICS_RESOLUTIONS[0]}>
            <Select options={GRAPHICS_RESOLUTIONS.map((res) => ({ value: res, label: res }))} />
          </Form.Item>
          <Form.Item label="Extra packages" name="packages" tooltip="Comma-separated package names.">
            <Input placeholder="nginx, git" />
          </Form.Item>
          <Form.Item
            label="First-boot commands"
            name="runcmd"
            tooltip="One shell command per line, run once after cloud-init finishes."
          >
            <Input.TextArea rows={3} placeholder={"systemctl enable nginx\n..."} />
          </Form.Item>
        </Form>
      </Modal>
    </List>
  );
}
