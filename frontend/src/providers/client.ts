import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "../types/openapi";
import { API_URL } from "./constants";
import { keycloak } from "./keycloak";

const authMiddleware: Middleware = {
  async onRequest({ request }) {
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
