import { useState } from "react";
import { List } from "@refinedev/antd";
import { Link } from "react-router";
import {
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
  Tooltip,
  TreeSelect,
  Typography,
} from "antd";
import {
  CloudDownloadOutlined,
  CodeOutlined,
  DeleteOutlined,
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

export function JailsPage() {
  const { data: jails } = useJails();
  const { data: releases } = useJailReleases();
  const { data: jobs } = useJailReleaseDownloadJobs();
  const { data: switchList } = useSwitches();
  const { create, start, stop, destroy, downloadRelease } = useJailMutations();
  const [createOpen, setCreateOpen] = useState(false);
  const [form] = Form.useForm<JailCreate>();

  const switchTreeData = (switchList ?? []).map((sw) => ({
    title: `${sw.name} (${sw.bridge ?? "no bridge yet"})`,
    value: sw.name,
    key: sw.name,
  }));

  const jobForRelease = (release: string) =>
    jobs?.find((j) => j.release === release && (j.status === "pending" || j.status === "downloading"));

  const closeModal = () => {
    setCreateOpen(false);
    form.resetFields();
  };

  const handleCreate = async (values: JailCreate) => {
    await create.mutateAsync(values);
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
        Native FreeBSD jails — a plain (non-VNET) jail sharing the host's network stack via a
        static IP alias on the chosen switch's bridge. Separate from bhyve VMs and from any
        Bastille-managed jails on this host; bhyad never touches a jail it didn't create itself.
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
        <Table.Column dataIndex="ip4_addr" title="IP" />
        <Table.Column dataIndex="switch" title="Switch" />
        <Table.Column
          title="Actions"
          render={(_, jail: JailSummary) => (
            <Space>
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
        title="New Jail"
        open={createOpen}
        onCancel={closeModal}
        onOk={() => form.submit()}
        confirmLoading={create.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={handleCreate}>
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
            tooltip="Not downloaded yet? Fetch it from the Storage page first, or use the download button below."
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
          <Form.Item
            label="IP address"
            name="ip4_addr"
            tooltip="A static address this host owns, as address/prefix — e.g. 192.168.10.50/24. A non-VNET jail shares the host's network stack, so it can't DHCP."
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
          <Form.Item label="Switch" name="switch" rules={[{ required: true, message: "pick a switch" }]}>
            <TreeSelect
              showSearch
              treeDefaultExpandAll
              placeholder={switchTreeData.length ? "Pick a switch" : "No switches found"}
              treeData={switchTreeData}
            />
          </Form.Item>
        </Form>
      </Modal>
    </List>
  );
}
