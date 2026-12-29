import type { AuthProvider } from "@refinedev/core";
import { API_URL } from "./constants";

const _STORAGE_KEY = "bhyad_local_token";

type Claims = { sub: string; roles: string[]; exp: number };

function _decode(token: string): Claims | null {
  try {
    const payload = token.split(".")[1];
    // base64url -> base64, then atob -- no extra dependency needed for
    // what's just reading our own self-issued token's claims client-side.
    const base64 = payload.replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(base64));
  } catch {
    return null;
  }
}

export function getToken(): string | null {
  return localStorage.getItem(_STORAGE_KEY);
}

export function setToken(token: string): void {
  localStorage.setItem(_STORAGE_KEY, token);
}

export function clearToken(): void {
  localStorage.removeItem(_STORAGE_KEY);
}

export function getValidClaims(): Claims | null {
  const token = getToken();
  if (!token) return null;
  const claims = _decode(token);
  if (!claims || claims.exp * 1000 <= Date.now()) return null;
  return claims;
}

export const authProvider: AuthProvider = {
  login: async ({ username, password }: { username: string; password: string }) => {
    const resp = await fetch(`${API_URL}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (!resp.ok) {
      const detail = await resp.json().catch(() => ({}));
      return { success: false, error: { name: "LoginError", message: detail.detail ?? "Login failed" } };
    }
    const { access_token } = await resp.json();
    setToken(access_token);
    return { success: true, redirectTo: "/" };
  },
  logout: async () => {
    clearToken();
    return { success: true, redirectTo: "/login" };
  },
  onError: async (error) => {
    const statusCode = (error as { statusCode?: number })?.statusCode;
    if (statusCode === 401) {
      clearToken();
      window.location.assign("/login");
      return { logout: false, error };
    }
    return { error };
  },
  check: async () => {
    if (getValidClaims()) return { authenticated: true };
    return { authenticated: false, logout: false, redirectTo: "/login" };
  },
  getIdentity: async () => {
    const claims = getValidClaims();
    if (!claims) return null;
    return { id: claims.sub, name: claims.sub, roles: claims.roles };
  },
  getPermissions: async () => getValidClaims()?.roles ?? [],
};
