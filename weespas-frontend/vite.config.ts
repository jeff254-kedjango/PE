/// <reference types="vitest" />
// vite.config.ts
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { ALLOW_LOOPBACK_BUILD_ENV, resolveImagePolicy } from './src/utils/buildImagePolicy';
import { isReactRouterModule, replaceRouterParseBase } from './src/utils/buildRouterParseBase';

const CSP_HEADER = 'Content-Security-Policy';

/** The policy in a built index.html's <meta http-equiv="Content-Security-Policy">, if any. */
function builtPolicy(indexHtml: string): string | undefined {
  try {
    const html = fs.readFileSync(indexHtml, 'utf8');
    return /<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]*)"/i.exec(html)?.[1];
  } catch {
    return undefined;
  }
}

/**
 * Delivers the image Content-Security-Policy (`img-src …`; see src/utils/mediaPolicy.ts).
 *
 * The policy is computed from the SAME configuration the application is built with
 * (VITE_API_BASE_URL, VITE_MEDIA_ORIGINS — read from Vite's own resolved environment, so it is
 * exactly what `import.meta.env` gives the page), in three places:
 *
 *   1. In index.html, as the first element of <head> — dev and production builds alike. The
 *      built `dist/index.html` therefore carries its own policy wherever it is hosted; no
 *      static host has to be configured for it to take effect.
 *   2. As a response header from `vite` (dev), computed from the same configuration.
 *   3. As a response header from `vite preview`, READ BACK from the built index.html — so the
 *      header can never differ from what the artifact itself declares. (A production host
 *      should send the same header: `scripts/image-csp.mjs render` writes it from the artifact
 *      and `… verify` compares the two; see deploy/weespas-frontend.conf.)
 *
 * When both the header and the <meta> are present the browser enforces both; they are equal.
 *
 * A BUILD has no default configuration (src/utils/buildImagePolicy.ts): `vite build` without
 * VITE_API_BASE_URL, or with a loopback / unusable value, fails here — before anything is
 * written — instead of producing an artifact that points at the developer's own machine. The
 * dev server keeps its local default.
 */
function imageContentSecurityPolicy(): Plugin {
  let outDir = 'dist';
  let policy = '';
  return {
    name: 'weespas-image-csp',
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir);
      // Throws for a build that must not be made. ('serve' — the dev server, vitest and
      // `vite preview`, which takes its header from the artifact below — never throws.)
      policy = resolveImagePolicy({
        command: config.command,
        apiBaseUrl: config.env.VITE_API_BASE_URL,
        mediaOrigins: config.env.VITE_MEDIA_ORIGINS,
        allowLoopback: process.env[ALLOW_LOOPBACK_BUILD_ENV] === '1',
      }).policy;
    },
    transformIndexHtml(html) {
      // Written into the document here, not returned as a tag descriptor: Vite 6 serialises a
      // descriptor's attribute with `'` as `&#39;`, and everything that reads the artifact's policy
      // (builtPolicy above, scripts/image-csp.mjs, a host's config rendered from it) reads the
      // attribute text as it stands. In a double-quoted attribute `'self'` needs no escaping; a
      // policy holding a character that would is not a source list, and is refused.
      if (/["&<>]/.test(policy)) throw new Error(`image policy cannot be written to index.html: ${policy}`);
      const head = /<head(\s[^>]*)?>/i.exec(html);
      if (!head) throw new Error('index.html has no <head> to carry the image Content-Security-Policy');
      const at = head.index + head[0].length;
      return `${html.slice(0, at)}\n    <meta http-equiv="${CSP_HEADER}" content="${policy}">${html.slice(at)}`;
    },
    configureServer(server) {
      server.middlewares.use((_req, res, next) => {
        res.setHeader(CSP_HEADER, policy);
        next();
      });
    },
    configurePreviewServer(server) {
      server.middlewares.use((_req, res, next) => {
        const built = builtPolicy(path.join(outDir, 'index.html'));
        if (built) res.setHeader(CSP_HEADER, built);
        next();
      });
    },
  };
}

/**
 * A build carries no loopback URL — not even react-router's inert URL-parsing placeholder
 * ("http://localhost"; see src/utils/buildRouterParseBase.ts). Builds only, react-router's own
 * modules only; scripts/image-csp.test.mjs checks the artifact.
 */
function routerParseBase(): Plugin {
  return {
    name: 'weespas-router-parse-base',
    apply: 'build',
    transform(code, id) {
      if (!isReactRouterModule(id)) return null;
      const replaced = replaceRouterParseBase(code);
      return replaced === null ? null : { code: replaced, map: null };
    },
  };
}

export default defineConfig({
  plugins: [react(), imageContentSecurityPolicy(), routerParseBase()],
  // Dev server on 5174 so it never collides with the InSAR frontend (5173).
  // The Weespas backend CORS allow-list already includes 5174; the app talks to
  // the backend via VITE_API_BASE_URL (dev default: http://127.0.0.1:8000/api/v1 — a build
  // has no default and must be given one; see the plugin above).
  server: { port: 5174 },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/setupTests.ts',
    css: false,
    // One test worker per PHYSICAL core, not per hardware thread (2026-12-05). Vitest's default for a run is
    // availableParallelism() - 1: seven jsdom workers on this project's 4-core / 8-thread development laptop. The
    // interaction tests (userEvent typing ~70 characters through a controlled React form) are CPU-bound, so seven
    // workers on four cores stretched them from well under a second to 4.5–5 s against their 5 s budget, and a
    // different handful timed out on every full run while each file passed alone. Measured on that machine
    // (fe-flaky evidence in the M7 hardening record): the same file with 2 workers peaked at 2.2 s under load 17.
    // Assertions and timeouts are unchanged; `--maxWorkers` on the command line still overrides this.
    maxWorkers: Math.max(1, Math.floor((os.availableParallelism?.() ?? os.cpus().length) / 2)),
  },
});
