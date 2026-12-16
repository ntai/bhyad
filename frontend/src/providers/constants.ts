export const API_URL = import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8000";

export const KEYCLOAK_URL =
  import.meta.env.VITE_KEYCLOAK_URL ?? "https://auth.home.cleanwinner.com";
export const KEYCLOAK_REALM = import.meta.env.VITE_KEYCLOAK_REALM ?? "bhyad";
export const KEYCLOAK_CLIENT_ID =
  import.meta.env.VITE_KEYCLOAK_CLIENT_ID ?? "bhyad-frontend";

export const ROLE_VIEWER = "vm-viewer";
export const ROLE_OPERATOR = "vm-operator";

// Self-service account changes (your own password/email) still link out
// to Keycloak's own account console. Admin user management, by contrast,
// is bhyad's own "Users" page (src/pages/users) — see providers/users.ts.
export const KEYCLOAK_ACCOUNT_URL = `${KEYCLOAK_URL}/realms/${KEYCLOAK_REALM}/account/`;
