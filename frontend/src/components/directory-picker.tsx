import { useEffect, useState } from "react";
import { Button, Input, List, Modal, Space, Typography } from "antd";
import {
  FileOutlined,
  FolderAddOutlined,
  FolderOpenOutlined,
  FolderOutlined,
} from "@ant-design/icons";
import { useBrowseDirectory, useCreateDirectory } from "../providers/host";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Can't read this directory";
}

export function splitPath(path: string): { dir: string; base: string } {
  const idx = path.lastIndexOf("/");
  return idx > 0 ? { dir: path.slice(0, idx), base: path.slice(idx + 1) } : { dir: "/", base: path.slice(1) };
}

function joinPath(dir: string, base: string): string {
  return dir.endsWith("/") ? `${dir}${base}` : `${dir}/${base}`;
}

export function DirectoryPicker(props: {
  value?: string;
  onChange?: (value: string | undefined) => void;
  placeholder?: string;
  // Where "Browse" opens to when the field is empty — e.g. the VM's own
  // config directory, so picking a disk location starts from the place
  // disks already default to rather than the filesystem root.
  defaultPath?: string;
  // Picks an existing file (e.g. a disk image to attach) instead of a
  // directory — the listing also shows files, clicking one selects it
  // immediately rather than navigating into it.
  pickFiles?: boolean;
  // "Save As"-style: pick a file's full path — a folder browser plus a
  // separate "File name" field at the bottom, combined into one path on
  // Save, same layout a native save dialog uses. The file doesn't need to
  // exist yet. Mutually exclusive with pickFiles.
  saveFile?: boolean;
  style?: React.CSSProperties;
}) {
  const { value, onChange, placeholder, defaultPath, pickFiles, saveFile, style } = props;
  const [open, setOpen] = useState(false);
  const [browsePath, setBrowsePath] = useState("/");
  const [pathInput, setPathInput] = useState("/");
  const [filenameInput, setFilenameInput] = useState("");
  const [newFolderOpen, setNewFolderOpen] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const { data, isLoading, error } = useBrowseDirectory(
    open ? browsePath : undefined,
    pickFiles || saveFile,
  );
  const createDirectory = useCreateDirectory();

  // Keep the editable path field in sync with where clicking through
  // folders (or Up) actually lands — but only on success, so a typo typed
  // into the field stays visible (with its error) instead of snapping back.
  useEffect(() => {
    if (data?.path) setPathInput(data.path);
  }, [data?.path]);

  const goToTypedPath = () => {
    if (pathInput) setBrowsePath(pathInput);
  };

  const selectPath = (path: string) => {
    onChange?.(path);
    setOpen(false);
  };

  const confirmSave = () => {
    if (!filenameInput) return;
    selectPath(joinPath(pathInput || browsePath, filenameInput));
  };

  const submitNewFolder = () => {
    if (!data?.path || !newFolderName) return;
    createDirectory.mutate(
      { parent: data.path, name: newFolderName },
      {
        onSuccess: (entry) => {
          setBrowsePath(entry.path);
          setNewFolderOpen(false);
          setNewFolderName("");
        },
      },
    );
  };

  return (
    <>
      <Space.Compact style={style}>
        <Input
          value={value}
          onChange={(e) => onChange?.(e.target.value || undefined)}
          placeholder={placeholder}
        />
        <Button
          icon={<FolderOpenOutlined />}
          onClick={() => {
            const hasValue = value?.startsWith("/");
            // saveFile always browses a directory — split an existing
            // value into the folder to open and the name to prefill.
            const { dir, base } = hasValue ? splitPath(value!) : { dir: defaultPath ?? "/", base: "" };
            const start = saveFile || !hasValue ? dir : value!;
            setBrowsePath(start);
            setPathInput(start);
            setFilenameInput(saveFile ? base : "");
            setNewFolderOpen(false);
            setOpen(true);
          }}
        />
      </Space.Compact>
      <Modal
        title={saveFile ? "Choose a location" : pickFiles ? "Choose a disk image" : "Choose a directory"}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={saveFile ? confirmSave : () => selectPath(pathInput || browsePath)}
        okText={saveFile ? "Save" : pickFiles ? "Use this path" : "Select this folder"}
        okButtonProps={saveFile ? { disabled: !filenameInput } : undefined}
        // Fixed-size dialog with a native-style resize handle (bottom-right
        // corner) — a real file chooser doesn't grow/shrink with its
        // contents, and the browser's own `resize` CSS gives drag-to-resize
        // for free, no extra library needed. The body below fills whatever
        // height the user leaves it at, scrolling its own contents rather
        // than letting the dialog itself grow.
        styles={{
          content: {
            display: "flex",
            flexDirection: "column",
            width: 640,
            height: 480,
            minWidth: 420,
            minHeight: 320,
            resize: "both",
            overflow: "hidden",
          },
          body: {
            flex: 1,
            minHeight: 0,
            display: "flex",
            flexDirection: "column",
          },
        }}
      >
        <div style={{ display: "flex", gap: 8, marginBottom: 8, flexShrink: 0 }}>
          <Button disabled={!data?.parent} onClick={() => data?.parent && setBrowsePath(data.parent)}>
            Up
          </Button>
          <Input
            value={pathInput}
            onChange={(e) => setPathInput(e.target.value)}
            onPressEnter={goToTypedPath}
            style={{ flex: 1 }}
          />
          <Button onClick={goToTypedPath}>Go</Button>
          <Button icon={<FolderAddOutlined />} onClick={() => setNewFolderOpen(true)}>
            New folder
          </Button>
        </div>
        {newFolderOpen && (
          <Space.Compact style={{ display: "flex", marginBottom: 8, flexShrink: 0 }}>
            <Input
              autoFocus
              placeholder="Folder name"
              value={newFolderName}
              onChange={(e) => setNewFolderName(e.target.value)}
              onPressEnter={submitNewFolder}
            />
            <Button
              type="primary"
              loading={createDirectory.isPending}
              disabled={!newFolderName || !data?.path}
              onClick={submitNewFolder}
            >
              Create
            </Button>
            <Button onClick={() => setNewFolderOpen(false)}>Cancel</Button>
          </Space.Compact>
        )}
        <div style={{ flex: 1, minHeight: 0, overflow: "auto" }}>
          {error ? (
            <Typography.Text type="danger">{errorDetail(error)}</Typography.Text>
          ) : (
            <List
              size="small"
              loading={isLoading}
              dataSource={data?.entries}
              renderItem={(entry) => (
                <List.Item
                  style={{ cursor: "pointer" }}
                  onClick={() => {
                    if (entry.is_dir) setBrowsePath(entry.path);
                    else if (saveFile) setFilenameInput(entry.name);
                    else selectPath(entry.path);
                  }}
                >
                  {entry.is_dir ? (
                    <FolderOutlined style={{ marginRight: 8 }} />
                  ) : (
                    <FileOutlined style={{ marginRight: 8 }} />
                  )}
                  {entry.name}
                </List.Item>
              )}
            />
          )}
        </div>
        {saveFile && (
          <div style={{ display: "flex", gap: 8, marginTop: 8, flexShrink: 0, alignItems: "center" }}>
            <Typography.Text style={{ flexShrink: 0 }}>File name:</Typography.Text>
            <Input
              autoFocus
              value={filenameInput}
              onChange={(e) => setFilenameInput(e.target.value)}
              onPressEnter={confirmSave}
              style={{ flex: 1 }}
            />
          </div>
        )}
      </Modal>
    </>
  );
}
