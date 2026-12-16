import type { AuthProvider } from "@refinedev/core";
import { initKeycloak, keycloak } from "./keycloak";
import { ROLE_OPERATOR, ROLE_VIEWER } from "./constants";

export const authProvider: AuthProvider = {
  login: async () => {
    await keycloak.login({ redirectUri: window.location.href });
    return { success: true };
  },
  logout: async () => {
    await keycloak.logout({ redirectUri: window.location.origin });
    return { success: true };
  },
  onError: async (error) => {
    const statusCode = (error as { statusCode?: number })?.statusCode;
    if (statusCode === 401 || statusCode === 403) {
      keycloak.clearToken();
      return { logout: true, redirectTo: "/login", error };
    }
    return { error };
  },
  check: async () => {
    const authenticated = await initKeycloak();
    if (authenticated) {
      return { authenticated: true };
    }
    return {
      authenticated: false,
      logout: false,
      redirectTo: undefined,
    };
  },
  getIdentity: async () => {
    if (!keycloak.authenticated) return null;
    const profile = await keycloak.loadUserProfile().catch(() => undefined);
    return {
      id: keycloak.subject,
      name: profile?.username ?? keycloak.tokenParsed?.preferred_username,
      roles: keycloak.realmAccess?.roles ?? [],
    };
  },
  getPermissions: async () => keycloak.realmAccess?.roles ?? [],
};

export function hasRole(role: string): boolean {
  return keycloak.realmAccess?.roles?.includes(role) ?? false;
}

export const canOperate = () => hasRole(ROLE_OPERATOR);
export const canView = () => hasRole(ROLE_VIEWER) || canOperate();
