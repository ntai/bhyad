import { CreateButton, DeleteButton, EditButton, List, ShowButton, useTable } from "@refinedev/antd";
import { useUpdate } from "@refinedev/core";
import { Button, Popconfirm, Space, Switch, Table, Tag, Tooltip } from "antd";
import {
  DesktopOutlined,
  PlayCircleOutlined,
  PoweroffOutlined,
  ReloadOutlined,
  StopOutlined,
} from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { useVmAction } from "../../providers/actions";
import { canOperate } from "../../providers/auth";
import { useSettings } from "../../providers/settings";
import { vncUri } from "../../utils/vnc";
import { formatBytes } from "../../utils/format";
import { describeDeleteImpact } from "../../utils/deleteVm";

type VmSummary = components["schemas"]["VmSummary"];

export function VmList() {
  const { tableProps } = useTable<VmSummary>({
    resource: "vms",
    queryOptions: { refetchInterval: 5000 },
  });
  const { start, stop, poweroff, restart } = useVmAction();
  const { mutate: updateVm, mutation: updateVmMutation } = useUpdate();
  const operator = canOperate();
  const { data: settings } = useSettings();
  const multipleDatastores = (settings?.vm_dirs.length ?? 0) > 1;

  return (
    <List
      title="VMs"
      headerButtons={({ createButtonProps }) =>
        operator && createButtonProps ? <CreateButton {...createButtonProps} /> : null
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
                disabled={!operator}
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
              {operator && (
                <EditButton hideText size="small" recordItemId={vm.name} resource="vms" />
              )}
              <Button
                size="small"
                icon={<DesktopOutlined />}
                href={vm.vnc ? vncUri(vm.vnc.port) : undefined}
                disabled={!vm.vnc}
                title="Open VNC"
              />
              {operator && (
                <Popconfirm
                  title={`Start ${vm.name}?`}
                  onConfirm={() => start.mutate(vm.name)}
                  disabled={vm.status !== "stopped"}
                >
                  <Button
                    size="small"
                    icon={<PlayCircleOutlined />}
                    loading={start.isPending && start.variables === vm.name}
                    disabled={vm.status !== "stopped"}
                  />
                </Popconfirm>
              )}
              {operator && (
                <Popconfirm
                  title={`Stop ${vm.name}?`}
                  onConfirm={() => stop.mutate(vm.name)}
                  disabled={vm.status !== "running"}
                >
                  <Button
                    size="small"
                    danger
                    icon={<StopOutlined />}
                    loading={stop.isPending && stop.variables === vm.name}
                    disabled={vm.status !== "running"}
                    title="Stop (graceful)"
                  />
                </Popconfirm>
              )}
              {operator && (
                <Popconfirm
                  title={`Restart ${vm.name}?`}
                  description="Graceful ACPI shutdown, then starts back up."
                  onConfirm={() => restart.mutate(vm.name)}
                  disabled={vm.status !== "running"}
                >
                  <Button
                    size="small"
                    icon={<ReloadOutlined />}
                    loading={restart.isPending && restart.variables === vm.name}
                    disabled={vm.status !== "running"}
                    title="Restart (soft)"
                  />
                </Popconfirm>
              )}
              {operator && (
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
              )}
              {operator && (
                <DeleteButton
                  hideText
                  size="small"
                  resource="vms"
                  recordItemId={vm.name}
                  disabled={vm.status === "running"}
                  confirmTitle={
                    vm.status === "running"
                      ? "Stop the VM first — can't delete a running VM"
                      : describeDeleteImpact(vm.disks)
                  }
                />
              )}
            </Space>
          )}
        />
      </Table>
    </List>
  );
}
