import { useEffect, useRef, useState } from "react";
import { Create, useForm } from "@refinedev/antd";
import { useGo, useList } from "@refinedev/core";
import {
  Alert,
  AutoComplete,
  Button,
  Checkbox,
  Form,
  Input,
  Select,
  Space,
  TreeSelect,
  Typography,
} from "antd";
import { MinusCircleOutlined, PlusOutlined } from "@ant-design/icons";
import type { components } from "../../types/openapi";
import { useIsoFiles } from "../../providers/isos";
import { useHostInfo } from "../../providers/host";
import { useSettings } from "../../providers/settings";
import { useSwitches } from "../../providers/switches";
import { useDiskImportJobs, useDiskImportMutation } from "../../providers/disks";
import { computeAvailableMemoryBytes, formatBytes, parseMemoryBytes } from "../../utils/format";
import { MemorySizeInput } from "../../components/memory-size-input";
import { DiskSizeInput } from "../../components/disk-size-input";
import { DirectoryPicker, splitPath } from "../../components/directory-picker";
import { GRAPHICS_RESOLUTIONS } from "../../providers/constants";

type VmCreate = components["schemas"]["VmCreate"];
type VmSummary = components["schemas"]["VmSummary"];
type DiskSpec = components["schemas"]["DiskSpec"];

type DiskRowMode = "new" | "existing" | "import";

export function VmCreatePage() {
  const go = useGo();
  const { formProps, saveButtonProps } = useForm<VmCreate>({ resource: "vms" });
  // Which disk rows (by Form.List field key) create a new disk, attach an
  // existing image as-is, or import+convert a VMDK/VDI/OVA — tracked
  // outside the form since it only changes which fields render, not a
  // value that gets submitted (an "import" row ends up submitting
  // existing_path too, same as "existing", once its job finishes).
  const [diskRowModes, setDiskRowModes] = useState<Record<number, DiskRowMode>>({});
  // Draft source/destination for an in-progress "import" row — plain
  // state rather than the main Form, since these fields never get
  // submitted themselves (only the resulting existing_path does).
  const [importDrafts, setImportDrafts] = useState<
    Record<number, { sourcePath?: string; destinationPath?: string }>
  >({});
  const [importingJobIds, setImportingJobIds] = useState<Record<number, string>>({});
  // Guards the "apply a finished import" step below against double-firing
  // (e.g. React re-rendering before the queued mode switch lands) — same
  // purpose as vms/edit.tsx's attachedImportJobIds.
  const appliedImportJobIds = useRef(new Set<string>());
  const { data: isoFiles } = useIsoFiles();
  const { data: host } = useHostInfo();
  const { data: settings } = useSettings();
  const { data: switchList } = useSwitches();
  const { result: vmsResult } = useList<VmSummary>({ resource: "vms" });
  const { data: importJobs } = useDiskImportJobs();
  const importDisk = useDiskImportMutation();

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

  // A disk still in "import" mode hasn't produced an existing_path yet
  // (it only gets one once its job finishes and the row flips to
  // "existing" — see the Form.List below) — submitting before then would
  // send an incomplete DiskSpec.
  const hasPendingImport = Object.values(diskRowModes).includes("import");

  return (
    <Create
      title="Create VM"
      saveButtonProps={{ ...saveButtonProps, disabled: hasPendingImport }}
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
          {hasPendingImport && (
            <Typography.Paragraph type="secondary" style={{ marginTop: -8 }}>
              Importing converts a VMDK, VDI, or OVA (e.g. from ESXi or VirtualBox) to the raw
              format bhyve needs. Migrating a Linux guest this way still needs fixing up on boot
              (device names change) — attach a rescue ISO with &quot;Boot from this ISO
              first&quot; under Attach ISO once the VM exists. Windows guests aren&apos;t
              supported. An OVA with more than one disk isn&apos;t supported either.
            </Typography.Paragraph>
          )}
          <Form.List name="disks" initialValue={[{ size: "20G" }]}>
            {(fields, { add, remove }) => (
              <>
                {fields.map((field) => {
                  const mode = diskRowModes[field.key] ?? "new";
                  const setMode = (next: DiskRowMode) => {
                    setDiskRowModes((prev) => ({ ...prev, [field.key]: next }));
                    formProps.form?.setFieldValue(["disks", field.name, "existing_path"], undefined);
                    formProps.form?.setFieldValue(["disks", field.name, "size"], "20G");
                    formProps.form?.setFieldValue(["disks", field.name, "diskPath"], undefined);
                    setImportDrafts((prev) => ({ ...prev, [field.key]: {} }));
                    setImportingJobIds((prev) => {
                      const { [field.key]: _removed, ...rest } = prev;
                      return rest;
                    });
                  };

                  const importingJobId = importingJobIds[field.key];
                  const importingJob = importJobs?.find((j) => j.id === importingJobId);
                  // A completed import's result lands here the same way a
                  // directly-picked "existing disk" would — the job is done
                  // its job once existing_path is set, so just flip the row
                  // over to that mode rather than rendering a separate
                  // "done" state. See the analogous effect in vms/edit.tsx.
                  if (mode === "import" && importingJob?.status === "done" && !appliedImportJobIds.current.has(importingJob.id)) {
                    appliedImportJobIds.current.add(importingJob.id);
                    formProps.form?.setFieldValue(
                      ["disks", field.name, "existing_path"],
                      importingJob.destination_path,
                    );
                    queueMicrotask(() => {
                      setDiskRowModes((prev) => ({ ...prev, [field.key]: "existing" }));
                      setImportingJobIds((prev) => {
                        const { [field.key]: _removed, ...rest } = prev;
                        return rest;
                      });
                    });
                  }

                  const draft = importDrafts[field.key] ?? {};
                  const importBusy =
                    importingJob != null &&
                    ["pending", "extracting", "converting"].includes(importingJob.status);

                  return (
                    <Space key={field.key} align="start" style={{ display: "flex", marginBottom: 8 }}>
                      {mode === "existing" && (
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
                      )}
                      {mode === "new" && (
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
                      {mode === "import" && (
                        <Space direction="vertical" style={{ width: 420 }}>
                          {importBusy ? (
                            <Space>
                              <Button loading>
                                {importingJob.status === "extracting"
                                  ? "Extracting from OVA…"
                                  : importingJob.status === "converting"
                                    ? "Converting to raw…"
                                    : "Importing…"}
                              </Button>
                            </Space>
                          ) : (
                            <>
                              {importingJob?.status === "error" && (
                                <Alert type="error" showIcon message="Import failed" description={importingJob.error} />
                              )}
                              <DirectoryPicker
                                pickFiles
                                placeholder="Pick a .vmdk, .vdi, or .ova file"
                                value={draft.sourcePath}
                                onChange={(value) =>
                                  setImportDrafts((prev) => ({ ...prev, [field.key]: { ...prev[field.key], sourcePath: value } }))
                                }
                              />
                              <DirectoryPicker
                                saveFile
                                placeholder="Converted raw disk — where to save it"
                                defaultPath={vmDir}
                                value={draft.destinationPath}
                                onChange={(value) =>
                                  setImportDrafts((prev) => ({
                                    ...prev,
                                    [field.key]: { ...prev[field.key], destinationPath: value },
                                  }))
                                }
                              />
                              <Button
                                size="small"
                                disabled={!draft.sourcePath || !draft.destinationPath}
                                onClick={() => {
                                  if (!draft.sourcePath || !draft.destinationPath) return;
                                  const { dir, base } = splitPath(draft.destinationPath);
                                  importDisk.mutate(
                                    { source_path: draft.sourcePath, destination_directory: dir, filename: base },
                                    { onSuccess: (job) => setImportingJobIds((prev) => ({ ...prev, [field.key]: job.id })) },
                                  );
                                }}
                              >
                                Import
                              </Button>
                            </>
                          )}
                        </Space>
                      )}
                      <Select
                        size="small"
                        value={mode}
                        style={{ width: 150 }}
                        onChange={setMode}
                        options={[
                          { value: "new", label: "New disk" },
                          { value: "existing", label: "Existing disk" },
                          { value: "import", label: "Import image" },
                        ]}
                      />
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
