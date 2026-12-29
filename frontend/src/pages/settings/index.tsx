import { useRef, useState } from "react";
import { List } from "@refinedev/antd";
import { App as AntdApp, Alert, Button, Input, Space, Switch, Typography } from "antd";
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
import { AUTH_BACKEND, KEYCLOAK_ACCOUNT_URL } from "../../providers/constants";
import {
  DEFAULT_VNC_SCHEME,
  getAutoOpenVnc,
  getVncScheme,
  setAutoOpenVnc,
  setVncScheme,
} from "../../utils/vnc";

export function SettingsPage() {
  const { data: settings } = useSettings();
  const { importSettings, exportSettings, backup, restore } = useSettingsMutations();
  const [restoreWarnings, setRestoreWarnings] = useState<string[]>();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { message } = AntdApp.useApp();
  const [vncScheme, setVncSchemeInput] = useState(() => getVncScheme());
  const [autoOpenVnc, setAutoOpenVncState] = useState(() => getAutoOpenVnc());

  return (
    <List title="Settings">
      <Typography.Title level={5}>Account</Typography.Title>
      {AUTH_BACKEND === "keycloak" && (
        <>
          <Space wrap>
            <Button
              icon={<UserOutlined />}
              href={KEYCLOAK_ACCOUNT_URL}
              target="_blank"
              rel="noopener noreferrer"
            >
              My account (password, email)
            </Button>
            <Link to="/users">
              <Button icon={<TeamOutlined />}>Manage users</Button>
            </Link>
          </Space>
          <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
            "My account" opens Keycloak directly, for changing your own password or email.
            "Manage users" is bhyad's own page for adding/removing other users — no separate
            Keycloak admin login needed.
          </Typography.Paragraph>
        </>
      )}
      {AUTH_BACKEND === "local" && (
        <Typography.Paragraph type="secondary">
          Signed in with your FreeBSD account. Password/account changes are managed on the host
          itself (e.g. <code>passwd</code>), not from here.
        </Typography.Paragraph>
      )}

      <Typography.Paragraph type="secondary" style={{ marginTop: 32 }}>
        vm_dir and the boot-time autostart list — the same two settings vm-bhyve itself keeps in{" "}
        <code>/etc/rc.conf</code> — live in bhyad's own database instead, so it can run as its own
        daemon without editing rc.conf on every change. Manage the datastore list on the{" "}
        <Link to="/storage">Storage</Link> page; toggle autostart per VM right on the{" "}
        <Link to="/vms">VMs</Link> list.
      </Typography.Paragraph>

      <Typography.Title level={5} style={{ marginTop: 32 }}>
        VNC client
      </Typography.Title>
      <Typography.Paragraph type="secondary">
        Both are per-browser preferences, stored only on this device.
      </Typography.Paragraph>
      <Space direction="vertical">
        <Space>
          <Switch
            checked={autoOpenVnc}
            onChange={(checked) => {
              setAutoOpenVnc(checked);
              setAutoOpenVncState(checked);
            }}
          />
          <Typography.Text>Automatically open VNC when starting/restarting a VM</Typography.Text>
        </Space>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
          While on, bhyad also holds the VM's boot until a VNC client actually connects, so you
          never miss the BIOS screen — turn this off if you'd rather start VMs without a VNC
          client popping up, or without the boot waiting on one.
        </Typography.Paragraph>
      </Space>

      <Typography.Paragraph type="secondary" style={{ marginTop: 16, marginBottom: 0 }}>
        The URL scheme used for "Open VNC" links. Defaults to <code>vnc:</code>, which macOS
        hands to Screen Sharing — if that doesn't work well for you, point this at a custom
        scheme registered by a small wrapper app that launches TigerVNC Viewer instead (see{" "}
        <code>deploy/macos/README.md</code> in the bhyad repo).
      </Typography.Paragraph>
      <Space style={{ marginTop: 8 }}>
        <Input
          value={vncScheme}
          onChange={(e) => setVncSchemeInput(e.target.value)}
          placeholder={DEFAULT_VNC_SCHEME}
          style={{ width: 200 }}
        />
        <Button
          onClick={() => {
            setVncScheme(vncScheme.trim());
            message.success("Saved");
          }}
        >
          Save
        </Button>
      </Space>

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
            This is just vm_dir, the autostart list, and the ISO directory list — a human-readable
            snapshot of this page, not a database dump. Per-VM settings (CPU, memory, disks,
            networking) aren't included — those already live in each guest's own `.conf` file on
            disk.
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
    </List>
  );
}
