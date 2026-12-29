import { useState } from "react";
import { List } from "@refinedev/antd";
import { Button, Form, Input, Modal, Popconfirm, Switch, Table, Tag } from "antd";
import { MailOutlined, DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import { useUsers, useUserMutations } from "../../providers/users";
import type { components } from "../../types/openapi";

type User = components["schemas"]["UserOut"];
type UserCreate = components["schemas"]["UserCreate"];

export function UsersPage() {
  const { data: users } = useUsers();
  const { create, setAccess, resetPassword, destroy } = useUserMutations();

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
          dataIndex="has_access"
          title="Access"
          render={(hasAccess: boolean, u: User) => (
            <Switch
              size="small"
              checked={hasAccess}
              loading={setAccess.isPending && setAccess.variables?.id === u.id}
              onChange={(checked) => setAccess.mutate({ id: u.id, hasAccess: checked })}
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
        <Form form={createForm} layout="vertical">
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
        </Form>
      </Modal>
    </List>
  );
}
