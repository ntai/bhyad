export const API_URL = import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8000";

export const KEYCLOAK_URL =
  import.meta.env.VITE_KEYCLOAK_URL ?? "https://auth.home.cleanwinner.com";
export const KEYCLOAK_REALM = import.meta.env.VITE_KEYCLOAK_REALM ?? "bhyad";
export const KEYCLOAK_CLIENT_ID =
  import.meta.env.VITE_KEYCLOAK_CLIENT_ID ?? "bhyad-frontend";

export const ROLE_VIEWER = "vm-viewer";
export const ROLE_OPERATOR = "vm-operator";

// Account management is deliberately not reimplemented here — Keycloak
// already has a self-service account console and an admin console with
// full user CRUD, so bhyad just links out to them.
export const KEYCLOAK_ACCOUNT_URL = `${KEYCLOAK_URL}/realms/${KEYCLOAK_REALM}/account/`;
export const KEYCLOAK_ADMIN_USERS_URL = `${KEYCLOAK_URL}/admin/${KEYCLOAK_REALM}/console/#/${KEYCLOAK_REALM}/users`;
