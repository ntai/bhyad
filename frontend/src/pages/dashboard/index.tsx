import { useList } from "@refinedev/core";
import { Card, Col, Progress, Row, Statistic, Typography } from "antd";
import { ClusterOutlined, DatabaseOutlined, DesktopOutlined, PlayCircleOutlined } from "@ant-design/icons";
import { useHostInfo } from "../../providers/host";
import { useSwitches } from "../../providers/switches";
import { formatBytes, formatUptime, parseMemoryBytes } from "../../utils/format";
import type { components } from "../../types/openapi";

type VmSummary = components["schemas"]["VmSummary"];

function usagePercent(used: number, total: number): number {
  return total > 0 ? Math.round((used / total) * 100) : 0;
}

// A usage bar turning amber/red as a resource fills up is a legitimate use
// of status color (signaling "running low"), not a decorative choice.
function usageColor(percent: number): string {
  if (percent >= 90) return "#dc4446"; // critical
  if (percent >= 75) return "#d8a219"; // warning
  return "#1668dc"; // normal (sequential default)
}

export function Dashboard() {
  const { data: host } = useHostInfo();
  const { result: vmsResult } = useList<VmSummary>({ resource: "vms" });
  const { data: switches } = useSwitches();

  const vms = vmsResult.data;
  const runningVms = vms.filter((vm: VmSummary) => vm.status === "running");
  const running = runningVms.length;

  // FreeBSD happily hands unused RAM to the buffer/disk cache, so
  // "used/total" from the kernel's free-page count looks almost full even
  // when idle — not a useful signal. What's actually interesting for
  // capacity planning is how much RAM isn't yet committed to a running
  // bhyve guest, i.e. how much headroom is left to start another one.
  const memoryTotal = host?.memory_total_bytes ?? null;
  const allocatedToRunningBytes = runningVms.reduce(
    (sum, vm) => sum + (vm.memory ? parseMemoryBytes(vm.memory) : 0),
    0,
  );
  const availableBytes = memoryTotal != null ? Math.max(memoryTotal - allocatedToRunningBytes, 0) : null;
  const allocatedPercent = memoryTotal != null ? usagePercent(allocatedToRunningBytes, memoryTotal) : 0;

  const datastores = host?.datastores ?? [];
  const datastoresUsed = datastores.reduce((sum, d) => sum + d.used_bytes, 0);
  const datastoresTotal = datastores.reduce((sum, d) => sum + d.total_bytes, 0);
  const datastorePercent = usagePercent(datastoresUsed, datastoresTotal);

  // cpu_percent is %-of-one-core (ps -o %cpu summed across a guest's own
  // vCPU threads — can run well past 100 for a busy multi-vCPU guest), so
  // summing it across VMs and dividing by 100 gives host cores currently
  // busy running VM workloads — comparable to host.cpu_count the same way
  // allocatedToRunningBytes above is comparable to memoryTotal.
  const vmCoresUsed = runningVms.reduce((sum, vm) => sum + (vm.cpu_percent ?? 0), 0) / 100;
  const hostCores = host?.cpu_count ?? null;
  const cpuPercent = hostCores != null ? Math.min(100, usagePercent(vmCoresUsed, hostCores)) : 0;

  return (
    <div>
      <Typography.Title level={4}>{host?.hostname ?? "Host"}</Typography.Title>
      <Typography.Text type="secondary">
        {host?.os}
        {host?.uptime_seconds != null ? ` · up ${formatUptime(host.uptime_seconds)}` : ""}
        {host?.load_average
          ? ` · load ${host.load_average.map((n) => n.toFixed(2)).join(", ")}`
          : ""}
      </Typography.Text>

      <Row gutter={16} style={{ marginTop: 24 }}>
        <Col span={8}>
          <Card>
            <Statistic title="vCPUs" value={host?.cpu_count ?? "-"} prefix={<DesktopOutlined />} />
          </Card>
        </Col>
        <Col span={8}>
          <Card>
            <Row gutter={16}>
              <Col span={12}>
                <Statistic title="VMs total" value={vms.length} prefix={<DesktopOutlined />} />
              </Col>
              <Col span={12}>
                <Statistic
                  title="Running"
                  value={running}
                  valueStyle={{ color: "#389e0d" }}
                  prefix={<PlayCircleOutlined />}
                />
              </Col>
            </Row>
          </Card>
        </Col>
        <Col span={8}>
          <Card>
            <Statistic title="Switches" value={switches?.length ?? "-"} prefix={<ClusterOutlined />} />
          </Card>
        </Col>
      </Row>

      <Row gutter={16} style={{ marginTop: 16 }}>
        <Col span={8}>
          <Card title="CPU">
            <Progress percent={cpuPercent} strokeColor={usageColor(cpuPercent)} />
            <Typography.Text type="secondary">
              {hostCores != null
                ? `${vmCoresUsed.toFixed(1)} of ${hostCores} cores busy running VMs`
                : "-"}
            </Typography.Text>
          </Card>
        </Col>
        <Col span={8}>
          <Card title="Memory">
            <Progress percent={allocatedPercent} strokeColor={usageColor(allocatedPercent)} />
            <Typography.Text type="secondary">
              {availableBytes != null
                ? `${formatBytes(availableBytes)} available for more VMs (${formatBytes(allocatedToRunningBytes)} allocated to running VMs / ${formatBytes(memoryTotal!)} total)`
                : "-"}
            </Typography.Text>
          </Card>
        </Col>
        <Col span={8}>
          <Card title={<Typography.Text><DatabaseOutlined /> Datastores</Typography.Text>}>
            <Progress percent={datastorePercent} strokeColor={usageColor(datastorePercent)} />
            <Typography.Text type="secondary">
              {datastores.length
                ? `${formatBytes(datastoresUsed)} / ${formatBytes(datastoresTotal)}`
                : "-"}
            </Typography.Text>
            {datastores.length > 1 && (
              <div style={{ marginTop: 8 }}>
                {datastores.map((d) => (
                  <div key={d.path} style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }} ellipsis>
                      {d.path}
                    </Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12, whiteSpace: "nowrap" }}>
                      {formatBytes(d.used_bytes)} / {formatBytes(d.total_bytes)}
                    </Typography.Text>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </Col>
      </Row>
    </div>
  );
}
