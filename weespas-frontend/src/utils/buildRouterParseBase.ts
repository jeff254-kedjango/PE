// The router's URL-parsing placeholder in a production artifact.
//
// Build-time only: vite.config.ts calls this (it is never imported by application code).
//
// react-router 7 parses relative hrefs with `new URL(href, base)` and, where no window is
// available, falls back to the literal base "http://localhost" (createBrowserURLImpl's default
// and DEFAULT_NAVIGATION_URL in lib/router). Nothing is ever fetched from it — in a browser the
// base is always `window.location` — but the literal is shipped, and a deployable artifact must
// not carry a loopback URL anywhere (scripts/image-csp.test.mjs: "carries no loopback URL
// anywhere in the artifact"): that rule is what proves the application was built for the
// configured API and not for a developer's machine, and it is only checkable if it has no
// exceptions.
//
// So the build rewrites that one literal, inside react-router's own modules only, to a base on
// the reserved `.invalid` top-level domain (RFC 6761: guaranteed never to resolve). The value is
// equally inert: an origin the page is never served from, exactly as "http://localhost" is for a
// deployed build.
//
// If a later react-router spells the placeholder differently this stops matching, and the
// artifact test above fails — the rewrite cannot silently stop working.

/** What the router's "http://localhost" parsing base becomes in a build. Never resolves (RFC 6761). */
export const ROUTER_PARSE_BASE = 'http://router.invalid';

// Exactly the quoted literal — not a URL that merely starts with it (e.g. "http://localhost:8000/x").
const LOOPBACK_PARSE_BASE = /(["'`])http:\/\/localhost\1/g;

/** Whether a Vite module id is one of react-router's own files (query suffixes ignored). */
export function isReactRouterModule(id: string): boolean {
  return /[\\/]node_modules[\\/]react-router[\\/]/.test(id.split('?')[0]);
}

/**
 * `code` with every quoted "http://localhost" literal replaced by ROUTER_PARSE_BASE (the quote
 * style is kept), or null when there is nothing to replace.
 */
export function replaceRouterParseBase(code: string): string | null {
  if (!code.includes('http://localhost')) return null;
  const replaced = code.replace(LOOPBACK_PARSE_BASE, (_match, quote: string) => `${quote}${ROUTER_PARSE_BASE}${quote}`);
  return replaced === code ? null : replaced;
}
