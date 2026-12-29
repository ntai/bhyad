import { useLogin } from "@refinedev/core";
import { Button, Card, Flex, Form, Input, Typography } from "antd";
import { LockOutlined, UserOutlined } from "@ant-design/icons";
import { AUTH_BACKEND } from "../providers/constants";

export function Login() {
  const { mutate: login, isPending } = useLogin();

  if (AUTH_BACKEND === "local") {
    return (
      <Flex justify="center" align="center" style={{ height: "100vh" }}>
        <Card style={{ width: 360 }}>
          <Typography.Title level={3} style={{ textAlign: "center" }}>
            bhyad
          </Typography.Title>
          <Typography.Paragraph type="secondary" style={{ textAlign: "center" }}>
            Sign in with your FreeBSD account.
          </Typography.Paragraph>
          <Form layout="vertical" onFinish={(values) => login(values)}>
            <Form.Item label="Username" name="username" rules={[{ required: true }]}>
              <Input prefix={<UserOutlined />} autoFocus />
            </Form.Item>
            <Form.Item label="Password" name="password" rules={[{ required: true }]}>
              <Input.Password prefix={<LockOutlined />} />
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={isPending}>
              Sign in
            </Button>
          </Form>
        </Card>
      </Flex>
    );
  }

  return (
    <Flex justify="center" align="center" style={{ height: "100vh" }}>
      <Card style={{ width: 360, textAlign: "center" }}>
        <Typography.Title level={3}>bhyad</Typography.Title>
        <Typography.Paragraph type="secondary">
          Sign in with your bhyad account.
        </Typography.Paragraph>
        <Button type="primary" block loading={isPending} onClick={() => login({})}>
          Sign in
        </Button>
      </Card>
    </Flex>
  );
}
