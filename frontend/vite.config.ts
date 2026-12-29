import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // providers/constants.ts uses a top-level await (fetching Keycloak
  // config from the backend at module-load time) — the default build
  // target, derived from package.json's untouched browserslist
  // boilerplate, predates browser support for that. es2022 is the
  // first target that has it; this homelab admin tool has no need for
  // the older-browser compatibility that default was never actually
  // chosen for in the first place.
  build: { target: "es2022" },
});
