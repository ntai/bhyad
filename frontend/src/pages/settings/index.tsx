import { useRef, useState } from "react";
import { List } from "@refinedev/antd";
import { Alert, Button, Space, Typography } from "antd";
import {
  CloudDownloadOutlined,
  CloudUploadOutlined,
  DownloadOutlined,
  TeamOutlined,
  UploadOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { Link } from "react-router";
import { useSettings, useSettingsMutations } from "../../providers/settings";
import { canOperate } from "../../providers/auth";
import { KEYCLOAK_ACCOUNT_URL, KEYCLOAK_ADMIN_USERS_URL } from "../../providers/constants";

export function SettingsPage() {
  const operator = canOperate();
  const { data: settings } = useSettings();
  const { importSettings, exportSettings, backup, restore } = useSettingsMutations();
  const [restoreWarnings, setRestoreWarnings] = useState<string[]>();
  const fileInputRef = useRef<HTMLInputElement>(null);

  return (
    <List title="Settings">
      <Typography.Title level={5}>Account</Typography.Title>
      <Space wrap>
        <Button
          icon={<UserOutlined />}
          href={KEYCLOAK_ACCOUNT_URL}
          target="_blank"
          rel="noopener noreferrer"
        >
          My account (password, email)
        </Button>
        {operator && (
          <Button
            icon={<TeamOutlined />}
            href={KEYCLOAK_ADMIN_USERS_URL}
            target="_blank"
            rel="noopener noreferrer"
          >
            Manage users (Keycloak admin)
          </Button>
        )}
      </Space>
      <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
        bhyad doesn't reimplement user management — both open Keycloak directly. "My account" lets
        anyone signed in change their own password or email. "Manage users" is the realm admin
        console for adding/removing other users or changing roles — it needs separate Keycloak
        admin credentials, not your bhyad login.
      </Typography.Paragraph>

      <Typography.Paragraph type="secondary" style={{ marginTop: 32 }}>
        vm_dir and the boot-time autostart list — the same two settings vm-bhyve itself keeps in{" "}
        <code>/etc/rc.conf</code> — live in bhyad's own database instead, so it can run as its own
        daemon without editing rc.conf on every change. Manage the datastore list on the{" "}
        <Link to="/isos">Storage</Link> page; toggle autostart per VM right on the{" "}
        <Link to="/vms">VMs</Link> list.
      </Typography.Paragraph>

      {operator && (
        <>
          <Typography.Title level={5} style={{ marginTop: 24 }}>
            Migrate with `vm`
          </Typography.Title>
          <Space>
            <Button
              icon={<CloudDownloadOutlined />}
              loading={importSettings.isPending}
              onClick={() => importSettings.mutate()}
            >
              Import from /etc/rc.conf
            </Button>
            <Button
              icon={<CloudUploadOutlined />}
              loading={exportSettings.isPending}
              onClick={() => exportSettings.mutate()}
            >
              Export to /etc/rc.conf
            </Button>
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
            Import reads the current vm_dir/vm_list vm-bhyve has in /etc/rc.conf into this database —
            the one-time step moving an existing `vm`-managed host onto bhyad. Export writes the
            database's current values back out via sysrc — e.g. to fall back to plain `vm` if bhyad
            is ever removed.
          </Typography.Paragraph>

          <Typography.Title level={5} style={{ marginTop: 24 }}>
            Config backup
          </Typography.Title>
          <Space>
            <Button
              icon={<DownloadOutlined />}
              loading={backup.isPending}
              onClick={() => backup.mutate()}
            >
              Download backup (YAML)
            </Button>
            <Button icon={<UploadOutlined />} onClick={() => fileInputRef.current?.click()}>
              Restore from file
            </Button>
            <input
              ref={fileInputRef}
              type="file"
              accept=".yaml,.yml"
              style={{ display: "none" }}
              onChange={async (e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (!file) return;
                const text = await file.text();
                restore.mutate(text, {
                  onSuccess: (result) => setRestoreWarnings(result.warnings),
                });
              }}
            />
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
            This is just vm_dir, the autostart list, and the ISO/disk directory lists — a
            human-readable snapshot of this page, not a database dump. Per-VM settings (CPU, memory,
            disks, networking) aren't included — those already live in each guest's own `.conf` file
            on disk.
          </Typography.Paragraph>
          {restoreWarnings !== undefined &&
            (restoreWarnings.length > 0 ? (
              <Alert
                type="warning"
                showIcon
                closable
                onClose={() => setRestoreWarnings(undefined)}
                message="Restored with some entries skipped"
                description={
                  <ul style={{ margin: 0, paddingLeft: 20 }}>
                    {restoreWarnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                }
              />
            ) : (
              <Alert
                type="success"
                showIcon
                closable
                onClose={() => setRestoreWarnings(undefined)}
                message="Restored successfully"
              />
            ))}
        </>
      )}
    </List>
  );
}
