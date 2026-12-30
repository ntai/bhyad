import type { AuthProvider } from "@refinedev/core";
import { API_URL } from "./constants";

type Me = { subject: string; username: string | null; roles: string[] };

async function _fetchMe(): Promise<Me | null> {
  const resp = await fetch(`${API_URL}/api/auth/me`, { credentials: "include" }).catch(() => undefined);
  if (!resp?.ok) return null;
  return resp.json();
}

export const authProvider: AuthProvider = {
  login: async ({ username, password }: { username: string; password: string }) => {
    const resp = await fetch(`${API_URL}/api/auth/login`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (!resp.ok) {
      const detail = await resp.json().catch(() => ({}));
      return { success: false, error: { name: "LoginError", message: detail.detail ?? "Login failed" } };
    }
    return { success: true, redirectTo: "/" };
  },
  logout: async () => {
    // GET, not a fetch — app/api/auth.py's /logout is a real page
    // navigation under either backend now (the keycloak one ends in a
    // cross-origin redirect to Keycloak's own end-session endpoint,
    // which a fetch can't do), so both backends use the same mechanism.
    window.location.assign(`${API_URL}/api/auth/logout`);
    return { success: true };
  },
  onError: async (error) => {
    // 401 means the session cookie itself is gone/invalid/expired — there's
    // no client-readable expiry to proactively refresh against any more
    // (the cookie is httpOnly), so this is the one place that notices and
    // sends the user back to log in again.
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
