import { useEffect, useState } from "react";
import { List } from "@refinedev/antd";
import { Link } from "react-router";
import {
  Alert,
  Button,
  Form,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  TreeSelect,
  Typography,
} from "antd";
import {
  CloudDownloadOutlined,
  CodeOutlined,
  DeleteOutlined,
  EditOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  StopOutlined,
} from "@ant-design/icons";
import type { components } from "../../types/openapi";
import {
  useJailMutations,
  useJailReleaseDownloadJobs,
  useJailReleases,
  useJails,
} from "../../providers/jails";
import { useSwitches } from "../../providers/switches";
import { formatBytes } from "../../utils/format";

type JailSummary = components["schemas"]["JailSummary"];
type JailCreate = components["schemas"]["JailCreate"];
type JailUpdate = components["schemas"]["JailUpdate"];

type NetworkMode = "static" | "dhcp";

type JailFormValues = {
  name?: string;
  release?: string;
  switch: string;
  mode: NetworkMode;
  ip4_addr?: string;
};

export function JailsPage() {
  const { data: jails } = useJails();
  const { data: releases } = useJailReleases();
  const { data: jobs } = useJailReleaseDownloadJobs();
  const { data: switchList } = useSwitches();
  const { create, update, start, stop, destroy, downloadRelease } = useJailMutations();
  const [createOpen, setCreateOpen] = useState(false);
  const [editingJail, setEditingJail] = useState<JailSummary | null>(null);
  const [form] = Form.useForm<JailFormValues>();
  const mode = Form.useWatch("mode", form);

  const switchTreeData = (switchList ?? []).map((sw) => ({
    title: `${sw.name} (${sw.bridge ?? "no bridge yet"})`,
    value: sw.name,
    key: sw.name,
  }));

  const jobForRelease = (release: string) =>
    jobs?.find((j) => j.release === release && (j.status === "pending" || j.status === "downloading"));

  // Runs after the (destroyOnClose) modal/form has actually mounted for
  // this jail, not at click time -- same reasoning as the Presets page's
  // own prefill effect.
  useEffect(() => {
    if (!editingJail) return;
    form.setFieldsValue({
      switch: editingJail.switch,
      mode: editingJail.use_dhcp ? "dhcp" : "static",
      ip4_addr: editingJail.ip4_addr ?? undefined,
    });
  }, [editingJail, form]);

  const closeModal = () => {
    setCreateOpen(false);
    setEditingJail(null);
    form.resetFields();
  };

  const handleSubmit = async (values: JailFormValues) => {
    const networkFields = {
      switch: values.switch,
      use_dhcp: values.mode === "dhcp",
      ip4_addr: values.mode === "static" ? values.ip4_addr : undefined,
    };
    if (editingJail) {
      const payload: JailUpdate = networkFields;
      await update.mutateAsync({ name: editingJail.name, payload });
    } else {
      const payload: JailCreate = { name: values.name!, release: values.release!, ...networkFields };
      await create.mutateAsync(payload);
    }
    closeModal();
  };

  return (
    <List
      title="Jails"
      headerButtons={() => (
        <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
          New Jail
        </Button>
      )}
    >
      <Typography.Paragraph type="secondary">
        Native FreeBSD jails, either with a static IP alias on the chosen switch's bridge (a plain
        non-VNET jail sharing the host's network stack) or DHCP (a VNET jail with its own dedicated
        interface). Separate from bhyve VMs and from any Bastille-managed jails on this host; bhyad
        never touches a jail it didn't create itself.
      </Typography.Paragraph>
      <Table dataSource={jails} rowKey="name" pagination={{ pageSize: 20, hideOnSinglePage: true }}>
        <Table.Column dataIndex="name" title="Name" />
        <Table.Column
          dataIndex="status"
          title="Status"
          render={(status: JailSummary["status"]) => (
            <Tag color={status === "running" ? "green" : "default"}>{status}</Tag>
          )}
        />
        <Table.Column dataIndex="release" title="Release" />
        <Table.Column
          title="IP"
          render={(_, jail: JailSummary) => (
            <Space size="small">
              {jail.use_dhcp ? <Tag>DHCP</Tag> : <Typography.Text>{jail.ip4_addr}</Typography.Text>}
              {jail.status === "running" && jail.live_ip4_addr && (
                <Typography.Text type="secondary">→ {jail.live_ip4_addr}</Typography.Text>
              )}
            </Space>
          )}
        />
        <Table.Column dataIndex="switch" title="Switch" />
        <Table.Column
          title="Actions"
          render={(_, jail: JailSummary) => (
            <Space>
              <Tooltip title="Edit network settings (takes effect on next start)">
                <Button icon={<EditOutlined />} onClick={() => setEditingJail(jail)} />
              </Tooltip>
              {jail.status === "running" ? (
                <>
                  <Tooltip title="Shell console">
                    <Link to={`/jails/console/${jail.name}`}>
                      <Button icon={<CodeOutlined />} />
                    </Link>
                  </Tooltip>
                  <Button
                    icon={<StopOutlined />}
                    loading={stop.isPending && stop.variables === jail.name}
                    onClick={() => stop.mutate(jail.name)}
                  >
                    Stop
                  </Button>
                </>
              ) : (
                <>
                  <Button
                    icon={<PlayCircleOutlined />}
                    loading={start.isPending && start.variables === jail.name}
                    onClick={() => start.mutate(jail.name)}
                  >
                    Start
                  </Button>
                  <Popconfirm
                    title="Destroy this jail?"
                    description="Deletes its root filesystem. This cannot be undone."
                    onConfirm={() => destroy.mutate(jail.name)}
                    okText="Destroy"
                    okButtonProps={{ danger: true }}
                  >
                    <Button icon={<DeleteOutlined />} loading={destroy.isPending} danger />
                  </Popconfirm>
                </>
              )}
            </Space>
          )}
        />
      </Table>

      {(jobs?.length ?? 0) > 0 && (
        <>
          <Typography.Title level={5} style={{ marginTop: 32 }}>
            Release downloads
          </Typography.Title>
          <Table dataSource={jobs} rowKey="id" pagination={false} size="small">
            <Table.Column dataIndex="release" title="Release" />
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
          </Table>
        </>
      )}

      <Modal
        title={editingJail ? `Edit ${editingJail.name}` : "New Jail"}
        open={createOpen || !!editingJail}
        onCancel={closeModal}
        onOk={() => form.submit()}
        confirmLoading={create.isPending || update.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={handleSubmit}>
          {!editingJail && (
            <>
              <Form.Item
                label="Name"
                name="name"
                rules={[{ required: true, pattern: /^[A-Za-z0-9_.-]+$/, message: "letters, digits, _ . - only" }]}
              >
                <Input placeholder="vaultwarden" />
              </Form.Item>
              <Form.Item
                label="Release"
                name="release"
                rules={[{ required: true, message: "pick a release" }]}
                tooltip="Not downloaded yet? Use the download button below."
              >
                <Select
                  placeholder="Pick a release"
                  options={(releases ?? []).map((r) => ({
                    value: r.release,
                    label: r.cached ? r.release : `${r.release} (not downloaded)`,
                    disabled: !r.cached,
                  }))}
                  notFoundContent={
                    <Space direction="vertical" style={{ padding: 8 }}>
                      {(releases ?? [])
                        .filter((r) => !r.cached)
                        .map((r) => (
                          <Button
                            key={r.release}
                            size="small"
                            icon={<CloudDownloadOutlined />}
                            loading={!!jobForRelease(r.release) || downloadRelease.isPending}
                            onClick={() => downloadRelease.mutate(r.release)}
                          >
                            Download {r.release}
                          </Button>
                        ))}
                    </Space>
                  }
                />
              </Form.Item>
            </>
          )}
          <Form.Item label="Switch" name="switch" rules={[{ required: true, message: "pick a switch" }]}>
            <TreeSelect
              showSearch
              treeDefaultExpandAll
              placeholder={switchTreeData.length ? "Pick a switch" : "No switches found"}
              treeData={switchTreeData}
            />
          </Form.Item>
          <Form.Item label="Network" name="mode" initialValue="static">
            <Radio.Group
              options={[
                { label: "Static IP", value: "static" },
                { label: "DHCP", value: "dhcp" },
              ]}
              optionType="button"
            />
          </Form.Item>
          {mode === "dhcp" && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 16 }}
              message="DHCP grants this jail raw packet capture (bpf) on the host's network interface"
              description="Needed for the jail's own DHCP client to negotiate a lease — the host's default jail isolation hides this otherwise. bhyad adds a one-time devfs rule for it automatically the first time a DHCP jail starts."
            />
          )}
          {mode !== "dhcp" && (
            <Form.Item
              label="IP address"
              name="ip4_addr"
              tooltip="A static address this host owns, as address/prefix — e.g. 192.168.10.50/24."
              rules={[
                {
                  required: true,
                  pattern: /^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\/\d{1,2}$/,
                  message: "e.g. 192.168.10.50/24",
                },
              ]}
            >
              <Input placeholder="192.168.10.50/24" />
            </Form.Item>
          )}
        </Form>
      </Modal>
    </List>
  );
}
