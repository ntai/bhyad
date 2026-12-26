import { useEffect, useState } from "react";
import { Create, useForm } from "@refinedev/antd";
import { useGo, useList } from "@refinedev/core";
import { AutoComplete, Button, Checkbox, Form, Input, Select, Space, TreeSelect, Typography } from "antd";
import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { useIsoFiles } from "../../providers/isos";
import { useHostInfo } from "../../providers/host";
import { useSettings } from "../../providers/settings";
import { useSwitches } from "../../providers/switches";
import { computeAvailableMemoryBytes, formatBytes, parseMemoryBytes } from "../../utils/format";
import { MemorySizeInput } from "../../components/memory-size-input";
import { DiskSizeInput } from "../../components/disk-size-input";
import { DirectoryPicker, splitPath } from "../../components/directory-picker";
import { GRAPHICS_RESOLUTIONS } from "../../providers/constants";

type VmCreate = components["schemas"]["VmCreate"];
type VmSummary = components["schemas"]["VmSummary"];
type DiskSpec = components["schemas"]["DiskSpec"];

export function VmCreatePage() {
  const go = useGo();
  const { formProps, saveButtonProps } = useForm<VmCreate>({ resource: "vms" });
  // Which disk rows (by Form.List field key) attach an existing disk image
  // instead of allocating a new one — tracked outside the form since it
  // only changes which fields render, not a value that gets submitted.
  const [existingDiskRows, setExistingDiskRows] = useState<Set<number>>(new Set());
  const { data: isoFiles } = useIsoFiles();
  const { data: host } = useHostInfo();
  const { data: settings } = useSettings();
  const { data: switchList } = useSwitches();
  const { result: vmsResult } = useList<VmSummary>({ resource: "vms" });

  const vmDirs = settings?.vm_dirs ?? [];
  // settings.vm_dirs are vm-bhyve datastore specs (e.g. "zfs:zfssd1/vms"),
  // not filesystem paths — the directory-picker and "VM directory" display
  // need the actual mounted path instead, which /api/host's datastores
  // reports in this same order (both read the same underlying spec list
  // server-side; see app/config.py's get_settings).
  const vmDirPaths = vmDirs.map((spec, i) => host?.datastores[i]?.path ?? spec);
  const nameValue = Form.useWatch("name", formProps.form);
  const datastoreValue = Form.useWatch("datastore", formProps.form);
  const graphicsValue = Form.useWatch("graphics", formProps.form);
  // The Select's value is already a resolved path (see its options below).
  const vmDir = datastoreValue ?? vmDirPaths[0];
  const vmConfigDir = vmDir ? `${vmDir}/${nameValue || "<name>"}` : undefined;
  const diskPathPlaceholder = vmDir ? `auto-named in ${vmDir} if left blank` : "auto-named if left blank";

  // The disk-path picker returns one combined path; VmCreate's DiskSpec
  // still wants it split into directory + filename. Loosely typed since
  // the raw form values carry the picker's transient "diskPath" field,
  // which isn't part of VmCreate itself.
  const handleFinish = (values: Record<string, unknown>) => {
    const disks = (values.disks as Array<DiskSpec & { diskPath?: string }> | undefined) ?? [];
    const vmCreate: VmCreate = {
      ...values,
      disks: disks.map(({ diskPath, ...disk }) => {
        if (disk.existing_path || !diskPath) return disk;
        const { dir, base } = splitPath(diskPath);
        return { ...disk, directory: dir, filename: base };
      }),
    } as VmCreate;
    formProps.onFinish?.(vmCreate);
  };
  const cpuOptions = Array.from({ length: host?.cpu_count ?? 0 }, (_, i) => {
    const n = String(i + 1);
    return { value: n, label: n };
  });
  const availableMemoryBytes = computeAvailableMemoryBytes(host?.memory_total_bytes, vmsResult.data);
  const switchTreeData = (switchList ?? []).map((sw) => ({
    title: `${sw.name} (${sw.bridge ?? "no bridge yet"})`,
    value: sw.name,
    key: sw.name,
    children: sw.ports.map((port) => ({
      title: port,
      value: `${sw.name}/${port}`,
      key: `${sw.name}/${port}`,
      selectable: false,
    })),
  }));

  const hasPublicSwitch = (switchList ?? []).some((sw) => sw.name === "public");
  useEffect(() => {
    if (hasPublicSwitch && !formProps.form?.isFieldTouched("switch")) {
      formProps.form?.setFieldValue("switch", "public");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasPublicSwitch]);

  return (
    <Create
      title="Create VM"
      saveButtonProps={saveButtonProps}
      footerButtons={({ defaultButtons }) => (
        <>
          <Button onClick={() => go({ to: "/vms" })}>Cancel</Button>
          {defaultButtons}
        </>
      )}
    >
      <Form {...formProps} onFinish={handleFinish} layout="vertical">
        <Form.Item
          label="Name"
          name="name"
          rules={[{ required: true, pattern: /^[A-Za-z0-9_.-]+$/, message: "letters, digits, _ . - only" }]}
        >
          <Input placeholder="my-new-vm" />
        </Form.Item>
        <Form.Item
          label="CPU"
          name="cpu"
          initialValue="2"
          rules={[{ required: true, pattern: /^[1-9]\d*$/, message: "whole number of vCPUs" }]}
        >
          <AutoComplete options={cpuOptions} placeholder="2" style={{ width: 120 }} />
        </Form.Item>
        <Form.Item
          label="Memory"
          name="memory"
          initialValue="2G"
          tooltip={`Available for a new VM: ${formatBytes(availableMemoryBytes)}`}
          rules={[
            { required: true, pattern: /^[1-9]\d*[KMGTkmgt]$/, message: "e.g. 2G or 512M" },
            {
              validator: (_, value: string) =>
                !value || parseMemoryBytes(value) <= availableMemoryBytes
                  ? Promise.resolve()
                  : Promise.reject(new Error(`Exceeds available memory (${formatBytes(availableMemoryBytes)})`)),
            },
          ]}
        >
          <MemorySizeInput />
        </Form.Item>
        {vmDirs.length > 1 && (
          <Form.Item
            label="Datastore"
            name="datastore"
            tooltip="Where this guest itself lives — manage the list under Settings."
          >
            <Select
              placeholder={`default (${vmDirs[0]})`}
              options={vmDirs.map((spec, i) => ({ value: vmDirPaths[i], label: spec }))}
            />
          </Form.Item>
        )}

        <Form.Item label="Disks" required>
          {vmConfigDir && (
            <Typography.Paragraph type="secondary" style={{ marginTop: -8 }}>
              VM directory: <Typography.Text code>{vmConfigDir}</Typography.Text>
            </Typography.Paragraph>
          )}
          <Form.List name="disks" initialValue={[{ size: "20G" }]}>
            {(fields, { add, remove }) => (
              <>
                {fields.map((field) => {
                  const isExisting = existingDiskRows.has(field.key);
                  const toggleExisting = () => {
                    setExistingDiskRows((prev) => {
                      const next = new Set(prev);
                      if (next.has(field.key)) next.delete(field.key);
                      else next.add(field.key);
                      return next;
                    });
                    formProps.form?.setFieldValue(["disks", field.name, "existing_path"], undefined);
                    formProps.form?.setFieldValue(["disks", field.name, "size"], "20G");
                    formProps.form?.setFieldValue(["disks", field.name, "diskPath"], undefined);
                  };
                  return (
                    <Space key={field.key} align="baseline" style={{ display: "flex", marginBottom: 8 }}>
                      {isExisting ? (
                        <Form.Item
                          name={[field.name, "existing_path"]}
                          rules={[{ required: true, message: "pick an existing disk image" }]}
                          noStyle
                        >
                          <DirectoryPicker
                            pickFiles
                            placeholder="Existing disk image"
                            defaultPath={vmDir}
                            style={{ width: 420 }}
                          />
                        </Form.Item>
                      ) : (
                        <>
                          <Form.Item
                            name={[field.name, "size"]}
                            rules={[
                              { required: true, pattern: /^[1-9]\d*[KMGTkmgt]$/, message: "e.g. 20G or 512M" },
                            ]}
                            noStyle
                          >
                            <DiskSizeInput />
                          </Form.Item>
                          <Form.Item name={[field.name, "diskPath"]} noStyle>
                            <DirectoryPicker
                              saveFile
                              placeholder={diskPathPlaceholder}
                              defaultPath={vmDir}
                              style={{ width: 420 }}
                            />
                          </Form.Item>
                        </>
                      )}
                      <Button type="link" size="small" onClick={toggleExisting}>
                        {isExisting ? "Create new instead" : "Use existing disk"}
                      </Button>
                      {fields.length > 1 && (
                        <MinusCircleOutlined onClick={() => remove(field.name)} />
                      )}
                    </Space>
                  );
                })}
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
          <TreeSelect
            allowClear
            showSearch
            treeDefaultExpandAll
            placeholder={
              switchTreeData.length ? "Pick a switch" : "No switches found — create one under Switches"
            }
            treeData={switchTreeData}
            filterTreeNode={(input, node) =>
              (node.value as string).toLowerCase().includes(input.toLowerCase())
            }
          />
        </Form.Item>
        <Form.Item label="Enable graphics/VNC" name="graphics" valuePropName="checked" initialValue={true}>
          <Checkbox />
        </Form.Item>
        {graphicsValue !== false && (
          <Form.Item label="Resolution" name="graphics_res" initialValue={GRAPHICS_RESOLUTIONS[0]}>
            <Select options={GRAPHICS_RESOLUTIONS.map((res) => ({ value: res, label: res }))} />
          </Form.Item>
        )}
      </Form>
    </Create>
  );
}
