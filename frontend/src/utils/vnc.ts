const VNC_SCHEME_KEY = "vncScheme";
export const DEFAULT_VNC_SCHEME = "vnc";

const AUTO_OPEN_VNC_KEY = "autoOpenVnc";

/**
 * Whether starting/restarting a VM should automatically open a VNC
 * connection (and hold the guest's vCPUs until one connects — see
 * bhyve.build_plan's wait_for_vnc) — also a per-browser preference, since
 * whether that's wanted/works well depends on this machine's VNC client,
 * not on bhyad itself. Defaults on, matching the behavior before this
 * was made configurable.
 */
export function getAutoOpenVnc(): boolean {
  return localStorage.getItem(AUTO_OPEN_VNC_KEY) !== "false";
}

export function setAutoOpenVnc(enabled: boolean): void {
  if (enabled) {
    localStorage.removeItem(AUTO_OPEN_VNC_KEY);
  } else {
    localStorage.setItem(AUTO_OPEN_VNC_KEY, "false");
  }
}

/**
 * A per-browser preference, not a server setting — which VNC client ends
 * up opening depends entirely on this machine/OS, not on bhyad itself.
 * Defaults to the standard "vnc:" scheme, which macOS hands to Screen
 * Sharing; pointing it at a custom scheme (e.g. "bhyad-vnc") only does
 * anything once something on this machine has actually registered that
 * scheme — see deploy/macos/README.md for a TigerVNC-launching wrapper.
 */
export function getVncScheme(): string {
  return localStorage.getItem(VNC_SCHEME_KEY) || DEFAULT_VNC_SCHEME;
}

export function setVncScheme(scheme: string): void {
  if (scheme && scheme !== DEFAULT_VNC_SCHEME) {
    localStorage.setItem(VNC_SCHEME_KEY, scheme);
  } else {
    localStorage.removeItem(VNC_SCHEME_KEY);
  }
}

/**
 * bhyve's fbuf device listens on 0.0.0.0 (or whatever `graphics_listen` is
 * set to), which isn't a connectable address — the actual host to connect
 * to is wherever this UI is being served from, since VNC runs on the same
 * machine as the API, just a different (unproxied, raw TCP) port.
 */
export function vncUri(port: number): string {
  return `${getVncScheme()}://${window.location.hostname}:${port}`;
}
