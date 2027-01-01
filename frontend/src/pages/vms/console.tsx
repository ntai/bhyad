import { useEffect, useRef, useState } from "react";
import { useParams, useNavigate } from "react-router";
import { useShow } from "@refinedev/core";
import { Alert, Button, Card, Input, Space, Spin, Tabs, Typography } from "antd";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import RFB from "@novnc/novnc";
import type { components } from "../../types/openapi";
import { webSocketUrl } from "../../utils/websocket";

type VmDetail = components["schemas"]["VmDetail"];

const consolePath = (name: string, kind: "serial" | "vnc") =>
  webSocketUrl(`/api/vms/${encodeURIComponent(name)}/console/${kind}`);

function Disconnected({ reason, onReconnect }: { reason: string; onReconnect: () => void }) {
  return (
    <Alert
      type="warning"
      showIcon
      message={reason}
      action={
        <Button size="small" onClick={onReconnect}>
          Reconnect
        </Button>
      }
    />
  );
}

function SerialConsole({ name }: { name: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [attempt, setAttempt] = useState(0);
  const [closed, setClosed] = useState<string | null>(null);

  useEffect(() => {
    setClosed(null);
    const terminal = new Terminal({ cursorBlink: true, fontSize: 14 });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(container.current!);

    const socket = new WebSocket(consolePath(name, "serial"));
    socket.binaryType = "arraybuffer";
    const encoder = new TextEncoder();
    terminal.onData((data) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(encoder.encode(data));
    });
    socket.onopen = () => terminal.focus();
    socket.onmessage = (event) => terminal.write(new Uint8Array(event.data));
    socket.onclose = (event) => setClosed(event.reason || "Disconnected");

    // A hidden tab has no size; fitting then would collapse the terminal.
    const observer = new ResizeObserver(() => {
      if (container.current?.offsetParent) fit.fit();
    });
    observer.observe(container.current!);

    return () => {
      observer.disconnect();
      socket.onclose = null;
      socket.close();
      terminal.dispose();
    };
  }, [name, attempt]);

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {closed && <Disconnected reason={closed} onReconnect={() => setAttempt(attempt + 1)} />}
      <div ref={container} style={{ height: "65vh", background: "#000", padding: 4 }} />
    </Space>
  );
}

function DisplayConsole({ name }: { name: string }) {
  const container = useRef<HTMLDivElement>(null);
  const rfb = useRef<RFB | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [closed, setClosed] = useState(false);
  const [needPassword, setNeedPassword] = useState(false);

  useEffect(() => {
    setClosed(false);
    setNeedPassword(false);
    const viewer = new RFB(container.current!, consolePath(name, "vnc"));
    viewer.scaleViewport = true;
    const onDisconnect = () => setClosed(true);
    const onCredentials = () => setNeedPassword(true);
    viewer.addEventListener("disconnect", onDisconnect);
    viewer.addEventListener("credentialsrequired", onCredentials);
    rfb.current = viewer;

    return () => {
      viewer.removeEventListener("disconnect", onDisconnect);
      viewer.removeEventListener("credentialsrequired", onCredentials);
      try {
        viewer.disconnect();
      } catch {
        // already disconnected
      }
      rfb.current = null;
    };
  }, [name, attempt]);

  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {closed && (
        <Disconnected reason="Display disconnected" onReconnect={() => setAttempt(attempt + 1)} />
      )}
      {needPassword && (
        <Input.Search
          type="password"
          placeholder="VNC password"
          enterButton="Send"
          onSearch={(password) => {
            rfb.current?.sendCredentials({ password });
            setNeedPassword(false);
          }}
        />
      )}
      <Button size="small" onClick={() => rfb.current?.sendCtrlAltDel()}>
        Send Ctrl-Alt-Del
      </Button>
      <div ref={container} style={{ height: "65vh", background: "#000" }} />
    </Space>
  );
}

export function VmConsole() {
  const { id: name = "" } = useParams();
  const navigate = useNavigate();
  const { query } = useShow<VmDetail>({ resource: "vms", id: name });
  const vm = query.data?.data;

  return (
    <Card
      title={`Console: ${name}`}
      extra={
        // Pops history instead of pushing a new /vms/show/<name> entry --
        // Console can be reached from either the VM list or Show (see
        // their own Console links), and pushing here meant the browser's
        // own back button, after this, landed back on Console instead of
        // wherever the user actually came from.
        <Typography.Link onClick={() => navigate(-1)}>Back to VM</Typography.Link>
      }
    >
      {!vm ? (
        <Spin />
      ) : vm.status !== "running" ? (
        <Alert type="info" showIcon message="Start the VM to use its console." />
      ) : (
        <Tabs
          defaultActiveKey={vm.vnc ? "display" : "serial"}
          items={[
            ...(vm.vnc
              ? [{ key: "display", label: "Display", children: <DisplayConsole name={name} /> }]
              : []),
            { key: "serial", label: "Serial", children: <SerialConsole name={name} /> },
          ]}
        />
      )}
    </Card>
  );
}
