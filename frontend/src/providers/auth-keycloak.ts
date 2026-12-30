import type { AuthProvider } from "@refinedev/core";
import { API_URL } from "./constants";

type Me = { subject: string; username: string | null; roles: string[] };

async function _fetchMe(): Promise<Me | null> {
  const resp = await fetch(`${API_URL}/api/auth/me`, { credentials: "include" }).catch(() => undefined);
  if (!resp?.ok) return null;
  return resp.json();
}

export const authProvider: AuthProvider = {
  login: async () => {
    // Full navigation, not a fetch — this has to end in a redirect to
    // Keycloak's own origin (app/keycloak_oauth.py's GET
    // /api/auth/keycloak/login), which a same-origin fetch can't do.
    // bhyad's own backend now owns the entire Authorization Code+PKCE
    // exchange (a "backend for frontend" pattern) — the browser never
    // talks to Keycloak directly any more, no keycloak-js involved.
    const next = encodeURIComponent(window.location.pathname + window.location.search);
    window.location.assign(`${API_URL}/api/auth/keycloak/login?next=${next}`);
    return { success: true };
  },
  logout: async () => {
    // Also a full navigation — logging out ends in a redirect to
    // Keycloak's end-session endpoint (another external origin) after
    // bhyad's own cookies are cleared, see app/api/auth.py's /logout.
    window.location.assign(`${API_URL}/api/auth/logout`);
    return { success: true };
  },
  onError: async (error) => {
    // 401 means the session cookie itself is gone/invalid/expired —
    // there's no client-readable token to proactively refresh against
    // any more (the cookie is httpOnly), so this just sends the user
    // back to log in again.
    const statusCode = (error as { statusCode?: number })?.statusCode;
    if (statusCode === 401) {
      window.location.assign("/login");
      return { logout: false, error };
    }
    return { error };
  },
  check: async () => {
    if (await _fetchMe()) return { authenticated: true };
    return { authenticated: false, logout: false, redirectTo: "/login" };
  },
  getIdentity: async () => {
    const me = await _fetchMe();
    if (!me) return null;
    return { id: me.subject, name: me.username ?? me.subject, roles: me.roles };
  },
  getPermissions: async () => (await _fetchMe())?.roles ?? [],
};
