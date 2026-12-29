import { useState } from "react";
import { List } from "@refinedev/antd";
import {
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import { useSwitches, useSwitchMutations } from "../../providers/switches";
import { useHostInfo } from "../../providers/host";
import { canOperate } from "../../providers/auth";
import type { components } from "../../types/openapi";

type Switch = components["schemas"]["SwitchOut"];

export function SwitchList() {
  const operator = canOperate();
  const { data: switches } = useSwitches();
  const { data: host } = useHostInfo();
  const { create, destroy, addPort, removePort } = useSwitchMutations();
  // Only interfaces not already a member of some bridge — FreeBSD only
  // lets an interface belong to one at a time, so an already-used one
  // would just fail (or silently move) if offered here too.
  const availableInterfaces = (host?.network_interfaces ?? []).filter((i) => i.used_by.length === 0);

  const [createOpen, setCreateOpen] = useState(false);
  const [createForm] = Form.useForm<{ name: string; vlan?: number; addr?: string; mtu?: number }>();
  const [newPort, setNewPort] = useState<Record<string, string>>({});

  return (
    <List
      title="Switches"
      headerButtons={
        operator ? (
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            Create switch
          </Button>
        ) : null
      }
    >
      <Table
        dataSource={switches}
        rowKey="name"
        pagination={false}
        expandable={{
          expandedRowRender: (sw: Switch) => (
            <div>
              <Space wrap style={{ marginBottom: 8 }}>
                {sw.ports.map((port) => (
                  <Tag
                    key={port}
                    closable={operator}
                    onClose={(e) => {
                      e.preventDefault();
                      removePort.mutate({ name: sw.name, port });
                    }}
                  >
                    {port}
                  </Tag>
                ))}
                {sw.ports.length === 0 && <Typography.Text type="secondary">No ports</Typography.Text>}
              </Space>
              {operator && (
                <Space>
                  <Select
                    size="small"
                    style={{ width: 220 }}
                    placeholder={
                      availableInterfaces.length ? "Pick an interface" : "No unused interfaces found"
                    }
                    value={newPort[sw.name] || undefined}
                    onChange={(value) => setNewPort({ ...newPort, [sw.name]: value })}
                    options={availableInterfaces.map((i) => ({
                      value: i.name,
                      label: i.mac ? `${i.name} (${i.mac})` : i.name,
                    }))}
                  />
                  <Button
                    size="small"
                    icon={<PlusOutlined />}
                    loading={addPort.isPending && addPort.variables?.name === sw.name}
                    onClick={() => {
                      const port = newPort[sw.name];
                      if (!port) return;
                      addPort.mutate(
                        { name: sw.name, port },
                        { onSuccess: () => setNewPort({ ...newPort, [sw.name]: "" }) },
                      );
                    }}
                  >
                    Add port
                  </Button>
                </Space>
              )}
            </div>
          ),
        }}
      >
        <Table.Column dataIndex="name" title="Name" />
        <Table.Column dataIndex="type" title="Type" />
        <Table.Column dataIndex="bridge" title="Bridge" render={(v) => v ?? "-"} />
        <Table.Column
          dataIndex="ports"
          title="Ports"
          render={(ports: string[]) => ports.join(", ") || "-"}
        />
        <Table.Column dataIndex="vlan" title="VLAN" render={(v) => v ?? "-"} />
        <Table.Column dataIndex="addr" title="Address" render={(v) => v ?? "-"} />
        <Table.Column dataIndex="mtu" title="MTU" render={(v) => v ?? "-"} />
        <Table.Column
          dataIndex="in_use_by"
          title="Used by"
          render={(names: string[]) =>
            names.length ? names.map((name) => <Tag key={name}>{name}</Tag>) : "-"
          }
        />
        {operator && (
          <Table.Column
            title="Actions"
            render={(_, sw: Switch) =>
              sw.in_use_by.length > 0 ? (
                <Tooltip title={`In use by ${sw.in_use_by.join(", ")} — stop or detach first`}>
                  <Button size="small" danger icon={<DeleteOutlined />} disabled />
                </Tooltip>
              ) : (
                <Popconfirm title={`Destroy switch ${sw.name}?`} onConfirm={() => destroy.mutate(sw.name)}>
                  <Button
                    size="small"
                    danger
                    icon={<DeleteOutlined />}
                    loading={destroy.isPending && destroy.variables === sw.name}
                  />
                </Popconfirm>
              )
            }
          />
        )}
      </Table>

      <Modal
        title="Create a switch"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        okText="Create"
        okButtonProps={{ loading: create.isPending }}
        onOk={async () => {
          const values = await createForm.validateFields();
          create.mutate(values, {
            onSuccess: () => {
              setCreateOpen(false);
              createForm.resetFields();
            },
          });
        }}
      >
        <Form form={createForm} layout="vertical">
          <Form.Item
            label="Name"
            name="name"
            rules={[{ required: true, pattern: /^[A-Za-z0-9_.-]+$/, message: "letters, digits, _ . - only" }]}
          >
            <Input placeholder="public" />
          </Form.Item>
          <Form.Item label="VLAN" name="vlan" rules={[{ type: "number", min: 1, max: 4094 }]}>
            <InputNumber style={{ width: "100%" }} placeholder="optional, 1-4094" />
          </Form.Item>
          <Form.Item label="Address" name="addr">
            <Input placeholder="optional, e.g. 10.0.0.1/24" />
          </Form.Item>
          <Form.Item label="MTU" name="mtu" rules={[{ type: "number", min: 1, max: 9000 }]}>
            <InputNumber style={{ width: "100%" }} placeholder="optional" />
          </Form.Item>
        </Form>
      </Modal>
    </List>
  );
}
