import { useState } from "react";
import { Alert, Button, Input, Popconfirm, Space, Table, Typography } from "antd";
import { useSnapshots } from "../providers/snapshots";
import { formatBytes } from "../utils/format";

const defaultName = () => new Date().toISOString().slice(0, 19).replace("T", "_");

export function Snapshots({ vmName, running }: { vmName: string; running: boolean }) {
  const { query, create, rollback, remove, convertToDataset } = useSnapshots(vmName);
  const [name, setName] = useState("");
  const info = query.data;

  if (query.isError) {
    return <Alert type="error" message="Couldn't load snapshots" />;
  }
  if (info && !info.supported) {
    return (
      <Space direction="vertical" style={{ width: "100%", display: "flex" }}>
        <Typography.Text type="secondary">
          Snapshots are unavailable: this VM's directory is not its own ZFS dataset.
        </Typography.Text>
        <Popconfirm
          title={`Convert ${vmName} to its own ZFS dataset?`}
          description="Moves its files aside and back while converting -- needs it stopped."
          onConfirm={() => convertToDataset.mutate()}
          disabled={running}
        >
          <Button size="small" disabled={running} loading={convertToDataset.isPending}>
            Convert to dataset
          </Button>
        </Popconfirm>
        {running && (
          <Typography.Text type="secondary">Stop the VM first to convert it.</Typography.Text>
        )}
      </Space>
    );
  }

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {!!info?.uncovered_disks.length && (
        <Alert
          type="warning"
          showIcon
          message={`Not included in snapshots: ${info.uncovered_disks.join(", ")}`}
        />
      )}
      <Space.Compact>
        <Input
          placeholder="Snapshot name (optional)"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <Button
          type="primary"
          loading={create.isPending}
          onClick={() => create.mutate(name.trim() || defaultName(), { onSuccess: () => setName("") })}
        >
          Take snapshot
        </Button>
      </Space.Compact>
      {running && (
        <Typography.Text type="secondary">
          A snapshot of a running VM is like pulling its power cord. Stop it first if that matters.
          Rollback needs the VM stopped.
        </Typography.Text>
      )}
      <Table
        dataSource={info?.snapshots}
        loading={query.isLoading}
        rowKey="name"
        pagination={false}
        size="small"
      >
        <Table.Column dataIndex="name" title="Name" />
        <Table.Column
          dataIndex="created"
          title="Created"
          render={(v: number) => new Date(v * 1000).toLocaleString()}
        />
        <Table.Column dataIndex="used_bytes" title="Used" render={(v: number) => formatBytes(v)} />
        <Table.Column
          title="Actions"
          render={(_, snapshot: { name: string }, index) => (
            <Space>
              <Popconfirm
                title={`Roll ${vmName} back to ${snapshot.name}?`}
                description={
                  <div style={{ maxWidth: 320 }}>
                    Changes to its disks since then are lost.
                    {index > 0 && ` This also deletes ${index} newer snapshot(s).`} CPU, memory and
                    device settings are not rolled back.
                  </div>
                }
                onConfirm={() => rollback.mutate({ snapshot: snapshot.name, destroyNewer: index > 0 })}
                disabled={running}
              >
                <Button size="small" disabled={running} loading={rollback.isPending}>
                  Roll back
                </Button>
              </Popconfirm>
              <Popconfirm
                title={`Delete snapshot ${snapshot.name}?`}
                onConfirm={() => remove.mutate(snapshot.name)}
              >
                <Button size="small" danger loading={remove.isPending}>
                  Delete
                </Button>
              </Popconfirm>
            </Space>
          )}
        />
      </Table>
    </Space>
  );
}
