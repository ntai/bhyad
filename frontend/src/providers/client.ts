import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "../types/openapi";
import { API_URL } from "./constants";
import { getCsrfToken } from "./csrf";

const _MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

// Identical for both backends now — the session itself is an httpOnly
// cookie the browser attaches automatically (credentials: "include"
// below); the only thing this middleware does is echo the one
// deliberately-readable cookie back as a header, which the CSRF
// middleware in app/main.py requires for any mutating request
// authenticated via cookie (see app/api/auth.py, csrf.ts).
const authMiddleware: Middleware = {
  async onRequest({ request }) {
    if (_MUTATING_METHODS.has(request.method)) {
      const csrf = getCsrfToken();
      if (csrf) request.headers.set("X-CSRF-Token", csrf);
    }
    return request;
  },
};

export const apiClient = createClient<paths>({ baseUrl: API_URL, credentials: "include" });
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
