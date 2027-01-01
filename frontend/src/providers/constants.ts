export const API_URL = import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8000";

type FrontendConfig = {
  auth_backend: "keycloak" | "local";
  keycloak_url: string | null;
  keycloak_realm: string | null;
  vm_poll_interval_ms: number;
};

// Fetched once at module-load (top-level await — every module that
// transitively imports this one, all the way up through index.tsx's own
// render call, waits for it) so the *same* committed JS bundle
// (app/static/, shipped by every install including the FreeBSD port)
// resolves against whichever Keycloak its own backend is actually
// configured for, instead of whatever got baked in via VITE_KEYCLOAK_*
// at build time — a single build could otherwise only ever point at one
// Keycloak origin. The VITE_KEYCLOAK_* env vars (and the hardcoded
// defaults below) are now purely a fallback for a backend that doesn't
// have this endpoint yet or isn't reachable.
const frontendConfig: Partial<FrontendConfig> = await fetch(`${API_URL}/api/frontend-config`)
  .then((r) => (r.ok ? r.json() : {}))
  .catch(() => ({}));

export const KEYCLOAK_URL =
  frontendConfig.keycloak_url ?? import.meta.env.VITE_KEYCLOAK_URL ?? "https://auth.home.cleanwinner.com";
export const KEYCLOAK_REALM =
  frontendConfig.keycloak_realm ?? import.meta.env.VITE_KEYCLOAK_REALM ?? "bhyad";

// Which auth backend bhyad's own API is configured for (app/config.py's
// auth.backend) — selects between providers/auth-keycloak.ts and
// providers/auth-local.ts in providers/auth.ts.
export const AUTH_BACKEND = frontendConfig.auth_backend ?? "keycloak";

// How often the VM list/detail pages re-fetch (status, live %cpu, ...) —
// mirrors app/config.py's server.vm_poll_interval_seconds (default 5s).
export const VM_POLL_INTERVAL_MS = frontendConfig.vm_poll_interval_ms ?? 5000;

// Mirrors app.vmbhyve.actions.GRAPHICS_RESOLUTIONS — bhyve's fbuf VNC
// device accepts other sizes too, but this is the set vm-bhyve itself
// documents/offers, so the UI never lets someone pick something the
// backend will then reject.
export const GRAPHICS_RESOLUTIONS = [
  "1920x1200",
  "1920x1080",
  "1600x1200",
  "1280x1024",
  "1024x768",
  "800x600",
];

// Mirrors app.vmbhyve.actions.DISK_TYPES — the two disk-controller
// emulations a user would actually toggle between for a regular disk.
// virtio-blk: lower host CPU overhead, higher throughput, needs a virtio
// driver (every modern Linux/BSD has one built in). ahci-hd: fully
// emulated SATA, no special guest driver needed, more host CPU per I/O —
// the fallback for a guest OS without virtio support.
export const DISK_TYPES = [
  { value: "virtio-blk", label: "virtio-blk" },
  { value: "ahci-hd", label: "ahci-hd" },
];

// Self-service account changes (your own password/email) still link out
// to Keycloak's own account console. Admin user management, by contrast,
// is bhyad's own "Users" page (src/pages/users) — see providers/users.ts.
export const KEYCLOAK_ACCOUNT_URL = `${KEYCLOAK_URL}/realms/${KEYCLOAK_REALM}/account/`;
