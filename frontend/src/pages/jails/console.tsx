import { useEffect, useRef, useState } from "react";
import { useParams, useNavigate } from "react-router";
import { Alert, Button, Card, Space, Spin, Typography } from "antd";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { useJail } from "../../providers/jails";
import { webSocketUrl } from "../../utils/websocket";

const shellPath = (name: string) => webSocketUrl(`/api/jails/${encodeURIComponent(name)}/console/shell`);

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

function ShellConsole({ name }: { name: string }) {
  const container = useRef<HTMLDivElement>(null);
  const [attempt, setAttempt] = useState(0);
  const [closed, setClosed] = useState<string | null>(null);

  useEffect(() => {
    setClosed(null);
    const terminal = new Terminal({ cursorBlink: true, fontSize: 14 });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(container.current!);

    const socket = new WebSocket(shellPath(name));
    socket.binaryType = "arraybuffer";
    const encoder = new TextEncoder();
    terminal.onData((data) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(encoder.encode(data));
    });
    socket.onopen = () => terminal.focus();
    socket.onmessage = (event) => terminal.write(new Uint8Array(event.data));
    socket.onclose = (event) => setClosed(event.reason || "Disconnected");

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

export function JailConsole() {
  const { id: name = "" } = useParams();
  const navigate = useNavigate();
  const { data: jail } = useJail(name);

  return (
    <Card
      title={`Console: ${name}`}
      extra={
        // Pops history instead of pushing a new /jails entry -- see the
        // equivalent VM console fix (pages/vms/console.tsx) for why.
        <Typography.Link onClick={() => navigate(-1)}>Back to Jails</Typography.Link>
      }
    >
      {!jail ? (
        <Spin />
      ) : jail.status !== "running" ? (
        <Alert type="info" showIcon message="Start the jail to use its console." />
      ) : (
        <ShellConsole name={name} />
      )}
    </Card>
  );
}
