/**
 * bhyve's fbuf device listens on 0.0.0.0 (or whatever `graphics_listen` is
 * set to), which isn't a connectable address — the actual host to connect
 * to is wherever this UI is being served from, since VNC runs on the same
 * machine as the API, just a different (unproxied, raw TCP) port.
 */
export function vncUri(port: number): string {
  return `vnc://${window.location.hostname}:${port}`;
}
