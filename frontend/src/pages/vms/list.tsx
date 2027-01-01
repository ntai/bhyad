import { Link } from "react-router";
import { CreateButton, EditButton, List, ShowButton, useTable } from "@refinedev/antd";
import { useUpdate } from "@refinedev/core";
import { Button, Popconfirm, Space, Switch, Table, Tag, Tooltip } from "antd";
import {
  DesktopOutlined, CodeOutlined,
  PlayCircleOutlined,
  PoweroffOutlined,
  ReloadOutlined,
  StopOutlined,
} from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { useVmAction } from "../../providers/actions";
import { useSettings } from "../../providers/settings";
import { VM_POLL_INTERVAL_MS } from "../../providers/constants";
import { vncUri } from "../../utils/vnc";
import { formatBytes } from "../../utils/format";

type VmSummary = components["schemas"]["VmSummary"];

export function VmList() {
  const { tableProps } = useTable<VmSummary>({
    resource: "vms",
    queryOptions: { refetchInterval: VM_POLL_INTERVAL_MS },
  });
  const { start, stop, poweroff, restart } = useVmAction();
  const { mutate: updateVm, mutation: updateVmMutation } = useUpdate();
  const { data: settings } = useSettings();
  const multipleDatastores = (settings?.vm_dirs.length ?? 0) > 1;

  return (
    <List
      title="VMs"
      headerButtons={({ createButtonProps }) =>
        createButtonProps ? <CreateButton {...createButtonProps} /> : null
      }
    >
      <Table {...tableProps} rowKey="name">
        <Table.Column dataIndex="name" title="Name" />
        <Table.Column
          dataIndex="status"
          title="Status"
          render={(status: VmSummary["status"]) => (
            <Tag color={status === "running" ? "green" : "default"}>{status}</Tag>
          )}
        />
        <Table.Column
          dataIndex="autostart"
          title="Autostart"
          render={(autostart: boolean, vm: VmSummary) => (
            <Tooltip title={autostart ? "Starts at boot" : "Doesn't start at boot"}>
              <Switch
                size="small"
                checked={autostart}
                loading={
                  updateVmMutation.isPending && updateVmMutation.variables?.id === vm.name
                }
                onChange={(checked) =>
                  updateVm({ resource: "vms", id: vm.name, values: { autostart: checked } })
                }
              />
            </Tooltip>
          )}
        />
        <Table.Column dataIndex="cpu" title="CPU" />
        <Table.Column
          dataIndex="cpu_percent"
          title="Load"
          render={(cpuPercent: VmSummary["cpu_percent"], vm: VmSummary) => {
            if (cpuPercent === null) return "-";
            // cpu_percent is %-of-one-core (can run past 100 on a busy
            // multi-vCPU guest) — the bar/color need to show load relative
            // to this guest's OWN allocated capacity (vcpu count * 100),
            // not raw %, or a guest with several idle cores and one busy
            // one looks "fully loaded" when it's mostly idle.
            const vcpuCount = Number(vm.cpu) || 1;
            const capacityPercent = cpuPercent / vcpuCount;
            return (
              <Tooltip title={`${Math.round(cpuPercent)}% of 1 core — ${Math.round(capacityPercent)}% of ${vcpuCount} vCPUs`}>
                <div style={{ width: 48, height: 8, borderRadius: 4, background: "#f0f0f0" }}>
                  <div
                    style={{
                      width: `${Math.min(100, capacityPercent)}%`,
                      height: "100%",
                      borderRadius: 4,
                      background:
                        capacityPercent >= 80 ? "#ff4d4f" : capacityPercent >= 40 ? "#fa8c16" : "#52c41a",
                    }}
                  />
                </div>
              </Tooltip>
            );
          }}
        />
        <Table.Column dataIndex="memory" title="Memory" />
        <Table.Column dataIndex="loader" title="Loader" />
        {multipleDatastores && (
          <Table.Column dataIndex="datastore" title="Datastore" ellipsis />
        )}
        <Table.Column
          dataIndex="switches"
          title="Switch"
          render={(switches: VmSummary["switches"]) =>
            switches.length ? switches.map((name) => <Tag key={name}>{name}</Tag>) : "-"
          }
        />
        <Table.Column
          dataIndex="disks"
          title="Disks"
          render={(disks: VmSummary["disks"]) =>
            disks.length ? (
              <Space wrap size={4}>
                {disks.map((disk) => (
                  <Tag key={disk.index} color={disk.type === "ahci-cd" ? "default" : "blue"}>
                    {disk.type === "ahci-cd" ? "cdrom" : disk.size_bytes ? formatBytes(disk.size_bytes) : "disk"}
                  </Tag>
                ))}
              </Space>
            ) : (
              "-"
            )
          }
        />
        <Table.Column<VmSummary>
          title="Actions"
          render={(_, vm) => (
            <Space>
              <ShowButton hideText size="small" recordItemId={vm.name} resource="vms" />
              <EditButton hideText size="small" recordItemId={vm.name} resource="vms" />
              <Button
                size="small"
                icon={<DesktopOutlined />}
                href={vm.vnc ? vncUri(vm.vnc.port) : undefined}
                disabled={!vm.vnc}
                title="Open VNC"
              />
              <Link to={`/vms/console/${vm.name}`}>
                <Button
                  size="small"
                  icon={<CodeOutlined />}
                  disabled={vm.status !== "running"}
                  title="Console"
                />
              </Link>
              <Button
                size="small"
                icon={<PlayCircleOutlined />}
                loading={start.isPending && start.variables === vm.name}
                disabled={vm.status !== "stopped"}
                onClick={() => start.mutate(vm.name)}
              />
              <Button
                size="small"
                danger
                icon={<StopOutlined />}
                loading={stop.isPending && stop.variables === vm.name}
                disabled={vm.status !== "running"}
                title="Stop (graceful)"
                onClick={() => stop.mutate(vm.name)}
              />
              <Button
                size="small"
                icon={<ReloadOutlined />}
                loading={restart.isPending && restart.variables === vm.name}
                disabled={vm.status !== "running"}
                title="Restart (soft)"
                onClick={() => restart.mutate(vm.name)}
              />
              <Popconfirm
                title={`Hard power off ${vm.name}?`}
                description="Bypasses the guest entirely — use only if Stop doesn't work."
                onConfirm={() => poweroff.mutate(vm.name)}
                disabled={vm.status !== "running"}
              >
                <Button
                  size="small"
                  danger
                  icon={<PoweroffOutlined />}
                  loading={poweroff.isPending && poweroff.variables === vm.name}
                  disabled={vm.status !== "running"}
                  title="Power off (hard)"
                />
              </Popconfirm>
            </Space>
          )}
        />
      </Table>
    </List>
  );
}
