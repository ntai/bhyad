import type { AuthProvider } from "@refinedev/core";
import { AUTH_BACKEND } from "./constants";
import { authProvider as keycloakAuthProvider } from "./auth-keycloak";
import { authProvider as localAuthProvider } from "./auth-local";

export const authProvider: AuthProvider =
  AUTH_BACKEND === "local" ? localAuthProvider : keycloakAuthProvider;
