import { useLogin } from "@refinedev/core";
import { Button, Card, Flex, Typography } from "antd";

export function Login() {
  const { mutate: login, isPending } = useLogin();

  return (
    <Flex justify="center" align="center" style={{ height: "100vh" }}>
      <Card style={{ width: 360, textAlign: "center" }}>
        <Typography.Title level={3}>bhyad</Typography.Title>
        <Typography.Paragraph type="secondary">
          Sign in with your bhyad account.
        </Typography.Paragraph>
        <Button type="primary" block loading={isPending} onClick={() => login({})}>
          Sign in with Keycloak
        </Button>
      </Card>
    </Flex>
  );
}
