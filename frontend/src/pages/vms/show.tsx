import { EditButton, ListButton, RefreshButton, Show, TextField } from "@refinedev/antd";
import { useShow } from "@refinedev/core";
import { Link } from "react-router";
import { Button, Descriptions, Popconfirm, Space, Table, Tag, Typography } from "antd";
import { CodeOutlined, PlayCircleOutlined, PoweroffOutlined, ReloadOutlined, StopOutlined } from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { vncUri } from "../../utils/vnc";
import { formatBytes } from "../../utils/format";
import { useVmAction } from "../../providers/actions";
import { LocateIpButton } from "../../components/locate-ip-button";
import { Snapshots } from "../../components/snapshots";
import { VM_POLL_INTERVAL_MS } from "../../providers/constants";

type VmDetail = components["schemas"]["VmDetail"];

const { Title } = Typography;

export function VmShow() {
  const { query } = useShow<VmDetail>({
    resource: "vms",
    queryOptions: { refetchInterval: VM_POLL_INTERVAL_MS },
  });
  const vm = query.data?.data;
  const { start, stop, poweroff, restart } = useVmAction();

  const otherConfig = Object.fromEntries(
    Object.entries(vm?.config ?? {}).filter(([key]) => !/^(disk|network)\d+_/.test(key)),
  );

  return (
    <Show
      title="Show VM"
      isLoading={query.isLoading}
      headerButtons={({ listButtonProps, refreshButtonProps, editButtonProps }) => (
        <>
          {listButtonProps && <ListButton {...listButtonProps}>VMs</ListButton>}
          {refreshButtonProps && <RefreshButton {...refreshButtonProps} />}
          {editButtonProps && <EditButton {...editButtonProps} />}
        </>
      )}
    >
      <Descriptions column={2} bordered size="small">
        <Descriptions.Item label="Name">
          <TextField value={vm?.name} />
        </Descriptions.Item>
        <Descriptions.Item label="Status">
          <Space>
            <Tag color={vm?.status === "running" ? "green" : "default"}>{vm?.status}</Tag>
            {vm?.status === "stopped" && (
              <Popconfirm title={`Start ${vm.name}?`} onConfirm={() => start.mutate(vm.name)}>
                <Button size="small" icon={<PlayCircleOutlined />} loading={start.isPending}>
                  Start
                </Button>
              </Popconfirm>
            )}
            {vm?.status === "running" && (
              <Link to={`/vms/console/${vm.name}`}>
                <Button size="small" type="primary" icon={<CodeOutlined />}>
                  Console
                </Button>
              </Link>
            )}
            {vm?.status === "running" && (
              <Popconfirm title={`Stop ${vm.name}?`} onConfirm={() => stop.mutate(vm.name)}>
                <Button size="small" danger icon={<StopOutlined />} loading={stop.isPending}>
                  Stop
                </Button>
              </Popconfirm>
            )}
            {vm?.status === "running" && (
              <Popconfirm
                title={`Restart ${vm.name}?`}
                description="Graceful ACPI shutdown, then starts back up."
                onConfirm={() => restart.mutate(vm.name)}
              >
                <Button size="small" icon={<ReloadOutlined />} loading={restart.isPending}>
                  Restart
                </Button>
              </Popconfirm>
            )}
            {vm?.status === "running" && (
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
        </Descriptions.Item>
        <Descriptions.Item label="CPU">
          <TextField value={vm?.cpu ?? "-"} />
        </Descriptions.Item>
        <Descriptions.Item label="Load">
          <TextField
            value={
              vm?.cpu_percent === null || vm?.cpu_percent === undefined
                ? "-"
                : `${Math.round(vm.cpu_percent)}% of 1 core (${Math.round(vm.cpu_percent / (Number(vm.cpu) || 1))}% of ${vm.cpu} vCPUs)`
            }
          />
        </Descriptions.Item>
        <Descriptions.Item label="Memory">
          <TextField value={vm?.memory ?? "-"} />
        </Descriptions.Item>
        <Descriptions.Item label="Loader">
          <TextField value={vm?.loader ?? "-"} />
        </Descriptions.Item>
        <Descriptions.Item label="UUID">
          <TextField value={vm?.uuid ?? "-"} />
        </Descriptions.Item>
        <Descriptions.Item label="Datastore" span={2}>
          <TextField value={vm?.datastore ?? "-"} />
        </Descriptions.Item>
        {vm?.vnc && (
          <Descriptions.Item label="VNC" span={2}>
            <a href={vncUri(vm.vnc.port)}>
              Open VNC ({vncUri(vm.vnc.port)}
              {vm.vnc.resolution ? `, ${vm.vnc.resolution}` : ""})
            </a>
          </Descriptions.Item>
        )}
      </Descriptions>

      <Title level={5} style={{ marginTop: 24, marginBottom: 8 }}>
        Disks
      </Title>
      <Table dataSource={vm?.disks} rowKey="index" pagination={false} size="small">
        <Table.Column dataIndex="index" title="#" width={50} />
        <Table.Column dataIndex="type" title="Type" />
        <Table.Column dataIndex="dev" title="Dev" />
        <Table.Column dataIndex="name" title="Path" ellipsis />
        <Table.Column
          dataIndex="size_bytes"
          title="Size"
          render={(v: number | null) => (v ? formatBytes(v) : "-")}
        />
      </Table>
      <Typography.Text type="secondary">
        Add/remove disks from the Edit page.
      </Typography.Text>

      <Title level={5} style={{ marginTop: 24, marginBottom: 8 }}>
        Networks
      </Title>
      <Table dataSource={vm?.networks} rowKey="index" pagination={false} size="small">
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
          render={(_, net: { index: number; mac: string | null; reported_ip: string | null }) =>
            vm && net.mac ? (
              <LocateIpButton vmName={vm.name} networkIndex={net.index} reportedIp={net.reported_ip} />
            ) : (
              "-"
            )
          }
        />
      </Table>

      <Title level={5} style={{ marginTop: 24, marginBottom: 8 }}>
        Snapshots
      </Title>
      {vm && <Snapshots vmName={vm.name} running={vm.status === "running"} />}

      <Title level={5} style={{ marginTop: 24 }}>
        Guest config
      </Title>
      <Descriptions column={2} bordered size="small">
        {Object.entries(otherConfig).map(([key, value]) => (
          <Descriptions.Item label={key} key={key}>
            {value}
          </Descriptions.Item>
        ))}
      </Descriptions>
    </Show>
  );
}
