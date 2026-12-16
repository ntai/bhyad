import { useState } from "react";
import { List } from "@refinedev/antd";
import { Button, Form, Input, Modal, Popconfirm, Select, Table, Tag } from "antd";
import { MailOutlined, DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import { useUsers, useUserMutations } from "../../providers/users";
import type { components } from "../../types/openapi";

type User = components["schemas"]["UserOut"];
type UserCreate = components["schemas"]["UserCreate"];

const ROLE_OPTIONS = [
  { value: "viewer", label: "Viewer" },
  { value: "operator", label: "Operator" },
];

export function UsersPage() {
  const { data: users } = useUsers();
  const { create, setRole, resetPassword, destroy } = useUserMutations();

  const [createOpen, setCreateOpen] = useState(false);
  const [createForm] = Form.useForm<UserCreate>();

  return (
    <List
      title="Users"
      headerButtons={
        <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
          Create user
        </Button>
      }
    >
      <Table dataSource={users} rowKey="id" pagination={false}>
        <Table.Column dataIndex="username" title="Username" />
        <Table.Column dataIndex="email" title="Email" render={(v) => v ?? "-"} />
        <Table.Column
          dataIndex="role"
          title="Role"
          render={(role: User["role"], u: User) => (
            <Select<"viewer" | "operator">
              size="small"
              style={{ width: 120 }}
              value={(role ?? undefined) as "viewer" | "operator" | undefined}
              placeholder="no role"
              options={ROLE_OPTIONS}
              loading={setRole.isPending && setRole.variables?.id === u.id}
              onChange={(value) => setRole.mutate({ id: u.id, role: value })}
            />
          )}
        />
        <Table.Column
          dataIndex="enabled"
          title="Enabled"
          render={(enabled: boolean) => <Tag color={enabled ? "green" : "default"}>{enabled ? "yes" : "no"}</Tag>}
        />
        <Table.Column
          title="Actions"
          render={(_, u: User) => (
            <>
              <Button
                size="small"
                icon={<MailOutlined />}
                loading={resetPassword.isPending && resetPassword.variables === u.id}
                onClick={() => resetPassword.mutate(u.id)}
                style={{ marginRight: 8 }}
              >
                Reset password
              </Button>
              <Popconfirm title={`Delete ${u.username}?`} onConfirm={() => destroy.mutate(u.id)}>
                <Button
                  size="small"
                  danger
                  icon={<DeleteOutlined />}
                  loading={destroy.isPending && destroy.variables === u.id}
                />
              </Popconfirm>
            </>
          )}
        />
      </Table>

      <Modal
        title="Create a user"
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
        <Form form={createForm} layout="vertical" initialValues={{ role: "viewer" }}>
          <Form.Item label="Username" name="username" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item
            label="Email"
            name="email"
            rules={[{ required: true, type: "email" }]}
          >
            <Input />
          </Form.Item>
          <Form.Item label="Role" name="role" rules={[{ required: true }]}>
            <Select options={ROLE_OPTIONS} />
          </Form.Item>
        </Form>
      </Modal>
    </List>
  );
}
