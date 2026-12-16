import { Create, useForm } from "@refinedev/antd";
import { Button, Checkbox, Form, Input, Select, Space, Typography } from "antd";
import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { useDiskDirectories } from "../../providers/disks";
import { useIsoFiles } from "../../providers/isos";
import { useHostInfo } from "../../providers/host";
import { useSettings } from "../../providers/settings";

type VmCreate = components["schemas"]["VmCreate"];

export function VmCreatePage() {
  const { formProps, saveButtonProps } = useForm<VmCreate>({ resource: "vms" });
  const { data: diskDirectories } = useDiskDirectories();
  const { data: isoFiles } = useIsoFiles();
  const { data: host } = useHostInfo();
  const { data: settings } = useSettings();

  const vmDirs = settings?.vm_dirs ?? [];
  const directoryOptions = diskDirectories?.map((path) => ({ value: path, label: path })) ?? [];
  const directoryPlaceholder = host?.datastores.length
    ? `in VM directory (${host.datastores[0].path})`
    : "in VM directory";

  return (
    <Create title="Create VM" saveButtonProps={saveButtonProps}>
      <Form {...formProps} layout="vertical">
        <Form.Item
          label="Name"
          name="name"
          rules={[{ required: true, pattern: /^[A-Za-z0-9_.-]+$/, message: "letters, digits, _ . - only" }]}
        >
          <Input placeholder="my-new-vm" />
        </Form.Item>
        <Form.Item label="CPU" name="cpu" initialValue="2">
          <Input placeholder="2" />
        </Form.Item>
        <Form.Item label="Memory" name="memory" initialValue="2G">
          <Input placeholder="2G" />
        </Form.Item>
        {vmDirs.length > 1 && (
          <Form.Item
            label="Datastore"
            name="datastore"
            tooltip="Where this guest itself lives — manage the list under Settings."
          >
            <Select placeholder={`default (${vmDirs[0]})`} options={vmDirs.map((d) => ({ value: d, label: d }))} />
          </Form.Item>
        )}

        <Form.Item label="Disks" required>
          <Form.List name="disks" initialValue={[{ size: "20G" }]}>
            {(fields, { add, remove }) => (
              <>
                {fields.map((field) => (
                  <Space key={field.key} align="baseline" style={{ display: "flex", marginBottom: 8 }}>
                    <Form.Item
                      name={[field.name, "size"]}
                      rules={[
                        { required: true, pattern: /^[1-9]\d*[KMGTkmgt]$/, message: "e.g. 20G or 512M" },
                      ]}
                      noStyle
                    >
                      <Input placeholder="20G" style={{ width: 120 }} />
                    </Form.Item>
                    <Form.Item name={[field.name, "directory"]} noStyle>
                      <Select
                        allowClear
                        placeholder={directoryPlaceholder}
                        options={directoryOptions}
                        style={{ width: 320 }}
                      />
                    </Form.Item>
                    {fields.length > 1 && (
                      <MinusCircleOutlined onClick={() => remove(field.name)} />
                    )}
                  </Space>
                ))}
                <Button type="dashed" icon={<PlusOutlined />} onClick={() => add({ size: "20G" })}>
                  Add disk
                </Button>
              </>
            )}
          </Form.List>
        </Form.Item>

        <Form.Item
          label="Install ISO"
          name="iso_path"
          tooltip="Attached as a bootable CD-ROM device — manage available ISOs under Storage."
        >
          <Select
            allowClear
            placeholder={isoFiles?.length ? "None" : "No ISOs found — add a directory in Storage"}
            options={isoFiles?.map((iso) => ({ value: iso.path, label: `${iso.name} (${iso.directory})` }))}
          />
        </Form.Item>

        <Form.Item
          label="Network switch"
          name="switch"
          tooltip="Must already exist (create it under Switches) — bhyad doesn't create switches here."
        >
          <Input placeholder="public" />
        </Form.Item>
        <Form.Item label="Enable graphics/VNC" name="graphics" valuePropName="checked" initialValue={true}>
          <Checkbox />
        </Form.Item>
      </Form>
    </Create>
  );
}
