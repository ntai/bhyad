export const API_URL = import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8000";

type FrontendConfig = {
  keycloak_url: string;
  keycloak_realm: string;
  keycloak_client_id: string;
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
export const KEYCLOAK_CLIENT_ID =
  frontendConfig.keycloak_client_id ?? import.meta.env.VITE_KEYCLOAK_CLIENT_ID ?? "bhyad-frontend";

export const ROLE_VIEWER = "vm-viewer";
export const ROLE_OPERATOR = "vm-operator";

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

// Self-service account changes (your own password/email) still link out
// to Keycloak's own account console. Admin user management, by contrast,
// is bhyad's own "Users" page (src/pages/users) — see providers/users.ts.
export const KEYCLOAK_ACCOUNT_URL = `${KEYCLOAK_URL}/realms/${KEYCLOAK_REALM}/account/`;
