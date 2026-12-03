import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Client env (read via import.meta.env, see src/vite-env.d.ts):
//   VITE_WEESPAS_API — base URL of the Weespas API that receives InSAR commercial-usage
//     telemetry (default http://localhost:8000/api/v1 — set in src/lib/telemetry.ts).
//     UNSET ⇒ telemetry is inert and InSAR behaves exactly as standalone. This is a
//     DIRECT cross-origin Bearer call, NOT proxied (Weespas CORS allows :5173–:5176).
//     This dev server is pinned to :5173 below; the Weespas FE owns :5174.
//   VITE_TWIN_API — base URL of the twin API (default: same-origin /twin-api, proxied below).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // Proxy API in dev so the UI can use same-origin fetches and we keep
      // CORS untouched in prod-shaped deployments.
      // Target is the InSAR READ app on :8002 — it was moved off the default
      // :8000 to avoid colliding with the Weespas backend (see PE/work_flow.md §6).
      // Override with VITE_INSAR_API_TARGET if you run the read app elsewhere.
      "/api": {
        target: process.env.VITE_INSAR_API_TARGET || "http://localhost:8002",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, ""),
      },
      // The twin API (PE/twin/api; dev/twin-api.sh on :8005): permanent identity and the identity-review
      // workbench (?view=identity). Same-origin for the same reason as /api. Override with VITE_TWIN_API_TARGET.
      "/twin-api": {
        target: process.env.VITE_TWIN_API_TARGET || "http://localhost:8005",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/twin-api/, ""),
      },
    },
  },
  // `vite preview` (a production build served locally; twin/e2e/stack.py --web-build): the dev proxy above applies to
  // it as well. Cross-origin isolation is what performance.measureUserAgentSpecificMemory() needs (05 P-09).
  preview: {
    headers: { "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Embedder-Policy": "credentialless" },
  },
  // Unit tests (vitest): the identity workbench's components against a mocked twin API.
  test: {
    environment: "jsdom",
    setupFiles: ["./src/setupTests.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    css: false,
  },
});
