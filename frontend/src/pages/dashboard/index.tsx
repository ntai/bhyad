import { useList } from "@refinedev/core";
import { Card, Col, Progress, Row, Statistic, Tag, Typography } from "antd";
import {
  ClusterOutlined,
  DatabaseOutlined,
  DesktopOutlined,
  PlayCircleOutlined,
} from "@ant-design/icons";
import { useHostInfo } from "../../providers/host";
import { useSwitches } from "../../providers/switches";
import { formatBytes, formatUptime } from "../../utils/format";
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
  const running = vms.filter((vm: VmSummary) => vm.status === "running").length;
  const stopped = vms.length - running;

  const memoryPercent =
    host?.memory_total_bytes && host?.memory_free_bytes !== null
      ? usagePercent(host!.memory_total_bytes - (host?.memory_free_bytes ?? 0), host!.memory_total_bytes)
      : 0;
  const datastores = host?.datastores ?? [];
  const datastoresUsed = datastores.reduce((sum, d) => sum + d.used_bytes, 0);
  const datastoresTotal = datastores.reduce((sum, d) => sum + d.total_bytes, 0);
  const datastorePercent = usagePercent(datastoresUsed, datastoresTotal);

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
        <Col span={6}>
          <Card>
            <Statistic title="vCPUs" value={host?.cpu_count ?? "-"} prefix={<DesktopOutlined />} />
          </Card>
        </Col>
        <Col span={6}>
          <Card>
            <Statistic
              title="VMs running"
              value={running}
              valueStyle={{ color: "#389e0d" }}
              prefix={<PlayCircleOutlined />}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card>
            <Statistic title="VMs stopped" value={stopped} />
          </Card>
        </Col>
        <Col span={6}>
          <Card>
            <Statistic title="Switches" value={switches?.length ?? "-"} prefix={<ClusterOutlined />} />
          </Card>
        </Col>
      </Row>

      <Row gutter={16} style={{ marginTop: 16 }}>
        <Col span={12}>
          <Card title="Memory">
            <Progress percent={memoryPercent} strokeColor={usageColor(memoryPercent)} />
            <Typography.Text type="secondary">
              {host?.memory_total_bytes != null && host?.memory_free_bytes != null
                ? `${formatBytes(host.memory_total_bytes - host.memory_free_bytes)} / ${formatBytes(host.memory_total_bytes)}`
                : "-"}
            </Typography.Text>
          </Card>
        </Col>
        <Col span={12}>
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

      <Typography.Title level={5} style={{ marginTop: 24 }}>
        VMs
      </Typography.Title>
      <Row gutter={[16, 16]}>
        {vms.map((vm: VmSummary) => (
          <Col span={8} key={vm.name}>
            <Card size="small" title={vm.name}>
              <Tag color={vm.status === "running" ? "green" : "default"}>{vm.status}</Tag>
              <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
                {vm.cpu} vCPU, {vm.memory}
                {vm.switches.length ? ` · ${vm.switches.join(", ")}` : ""}
              </Typography.Text>
            </Card>
          </Col>
        ))}
      </Row>
    </div>
  );
}
