import { useState } from "react";
import { Button, Input, List, Modal, Space, Typography } from "antd";
import { FolderAddOutlined, FolderOpenOutlined, FolderOutlined } from "@ant-design/icons";
import { useBrowseDirectory, useCreateDirectory } from "../providers/host";

function errorDetail(err: unknown): string {
  return (err as { detail?: string })?.detail ?? "Can't read this directory";
}

export function DirectoryPicker(props: {
  value?: string;
  onChange?: (value: string | undefined) => void;
  placeholder?: string;
  // Where "Browse" opens to when the field is empty — e.g. the VM's own
  // config directory, so picking a disk location starts from the place
  // disks already default to rather than the filesystem root.
  defaultPath?: string;
  style?: React.CSSProperties;
}) {
  const { value, onChange, placeholder, defaultPath, style } = props;
  const [open, setOpen] = useState(false);
  const [browsePath, setBrowsePath] = useState("/");
  const [newFolderOpen, setNewFolderOpen] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const { data, isLoading, error } = useBrowseDirectory(open ? browsePath : undefined);
  const createDirectory = useCreateDirectory();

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
            const start = value?.startsWith("/") ? value : defaultPath ?? "/";
            setBrowsePath(start);
            setNewFolderOpen(false);
            setOpen(true);
          }}
        />
      </Space.Compact>
      <Modal
        title="Choose a directory"
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => {
          onChange?.(data?.path ?? browsePath);
          setOpen(false);
        }}
        okText="Select this folder"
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
        <Space style={{ marginBottom: 8, flexShrink: 0 }}>
          <Button disabled={!data?.parent} onClick={() => data?.parent && setBrowsePath(data.parent)}>
            Up
          </Button>
          <Typography.Text code>{data?.path ?? browsePath}</Typography.Text>
          <Button icon={<FolderAddOutlined />} onClick={() => setNewFolderOpen(true)}>
            New folder
          </Button>
        </Space>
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
                <List.Item style={{ cursor: "pointer" }} onClick={() => setBrowsePath(entry.path)}>
                  <FolderOutlined style={{ marginRight: 8 }} />
                  {entry.name}
                </List.Item>
              )}
            />
          )}
        </div>
      </Modal>
    </>
  );
}
