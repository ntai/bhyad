import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "../types/openapi";
import { API_URL, AUTH_BACKEND } from "./constants";
import { keycloak } from "./keycloak";
import { getToken, getValidClaims, setToken } from "./auth-local";

async function _attachLocalToken(request: Request): Promise<void> {
  // Mirrors keycloak.updateToken(30) below: proactively renew while the
  // current token is still valid, rather than waiting for a 401 and
  // forcing a full re-login mid-session.
  const claims = getValidClaims();
  if (!claims) return;
  if (claims.exp * 1000 - Date.now() < 5 * 60 * 1000) {
    const resp = await fetch(`${API_URL}/api/auth/refresh`, {
      method: "POST",
      headers: { Authorization: `Bearer ${getToken()}` },
    }).catch(() => undefined);
    if (resp?.ok) {
      const { access_token } = await resp.json();
      setToken(access_token);
    }
  }
  const token = getToken();
  if (token) request.headers.set("Authorization", `Bearer ${token}`);
}

const authMiddleware: Middleware = {
  async onRequest({ request }) {
    if (AUTH_BACKEND === "local") {
      await _attachLocalToken(request);
      return request;
    }
    if (keycloak.authenticated) {
      // Refreshes if the token expires within 30s; throws if the refresh
      // token itself is no longer valid, which we treat as "logged out".
      await keycloak.updateToken(30).catch(() => keycloak.clearToken());
      if (keycloak.token) {
        request.headers.set("Authorization", `Bearer ${keycloak.token}`);
      }
    }
    return request;
  },
};

export const apiClient = createClient<paths>({ baseUrl: API_URL });
apiClient.use(authMiddleware);

/**
 * openapi-fetch never throws on an HTTP error response — it resolves with
 * `{ error }` instead — so every call needs this (or equivalent) or a
 * failed request silently looks like a success to callers (react-query's
 * onSuccess fires, mutate()'s promise resolves, etc).
 *
 * The thrown error carries `statusCode` (Refine's `HttpError` convention)
 * so authProvider.onError can tell a 401 (expired session) apart from any
 * other failure and redirect to login instead of leaving stale data on screen.
 */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined) {
    throw { ...(result.error as object), statusCode: result.response.status };
  }
  return result.data as T;
}
