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
    // 401 means the token itself is gone/invalid (see client.ts's
    // authMiddleware — it only happens after a refresh attempt already
    // failed and cleared the token); 403 means a valid, still-logged-in
    // user just lacks the role for this action, which isn't a session
    // problem and shouldn't force any kind of logout/redirect.
    if (statusCode === 401) {
      keycloak.clearToken();
      // `logout: true` would make Refine call authProvider.logout(), which
      // redirects through Keycloak's own /logout endpoint — pointless here
      // (the token's already gone) and actively broken: Keycloak only skips
      // its "do you want to log out?" confirmation when given an
      // id_token_hint, which clearToken() above just erased, so it shows
      // the confirmation instead. A hard reload straight to /login sidesteps
      // Keycloak's logout endpoint entirely and also resets keycloak.ts's
      // module-level init promise and Refine's cached identity/check
      // queries in one shot, rather than needing each unwound by hand.
      window.location.assign("/login");
      return { logout: false, error };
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
