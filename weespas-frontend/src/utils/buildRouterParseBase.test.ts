// The build-time rewrite of react-router's URL-parsing placeholder (buildRouterParseBase.ts).
// The real `vite build` is exercised end to end by scripts/image-csp.test.mjs ("carries no
// loopback URL anywhere in the artifact").
import { describe, it, expect } from 'vitest';
import { ROUTER_PARSE_BASE, isReactRouterModule, replaceRouterParseBase } from './buildRouterParseBase';
import { isLoopbackHostname } from './buildImagePolicy';

// react-router's production modules as text (the files a build bundles), read through Vite.
const routerModules = import.meta.glob('/node_modules/react-router/dist/production/*.mjs', {
  query: '?raw', import: 'default', eager: true,
}) as Record<string, string>;

describe('the replacement base', () => {
  it('is a valid URL base that is not a loopback host and can never resolve (.invalid, RFC 6761)', () => {
    const url = new URL(ROUTER_PARSE_BASE);
    expect(url.origin).toBe(ROUTER_PARSE_BASE);
    expect(url.hostname.endsWith('.invalid')).toBe(true);
    expect(isLoopbackHostname(url.hostname)).toBe(false);
  });

  it('parses a relative href to the same pathname, search and hash as the loopback base did', () => {
    for (const href of ['/', '/properties/42?confirm=1', '/shop/@a%20b#top', '?q=1', '//evil.example/x', '/a\\b']) {
      const before = new URL(href, 'http://localhost');
      const after = new URL(href, ROUTER_PARSE_BASE);
      expect([after.pathname, after.search, after.hash]).toEqual([before.pathname, before.search, before.hash]);
      // …and an href that leaves the base's origin leaves it under either base.
      expect(after.origin === ROUTER_PARSE_BASE).toBe(before.origin === 'http://localhost');
    }
  });
});

describe('which modules are rewritten', () => {
  it('react-router\'s own files, on either path style and with a query suffix', () => {
    expect(isReactRouterModule('/app/node_modules/react-router/dist/production/chunk-ABC.mjs')).toBe(true);
    expect(isReactRouterModule('C:\\app\\node_modules\\react-router\\dist\\production\\index.mjs')).toBe(true);
    expect(isReactRouterModule('/app/node_modules/react-router/dist/production/index.mjs?v=1')).toBe(true);
  });

  it('nothing else: not the application, not a package whose name merely starts the same', () => {
    expect(isReactRouterModule('/app/src/App.tsx')).toBe(false);
    expect(isReactRouterModule('/app/src/api/client.ts')).toBe(false);
    expect(isReactRouterModule('/app/node_modules/react-router-extra/index.js')).toBe(false);
    expect(isReactRouterModule('/app/node_modules/react/index.js')).toBe(false);
    expect(isReactRouterModule('/app/src/x.ts?from=node_modules/react-router/')).toBe(false);
  });
});

describe('the rewrite', () => {
  it('replaces the quoted placeholder, whatever the quote, keeping the quote', () => {
    expect(replaceRouterParseBase('let base = "http://localhost";')).toBe(`let base = "${ROUTER_PARSE_BASE}";`);
    expect(replaceRouterParseBase("new URL(href, 'http://localhost')")).toBe(`new URL(href, '${ROUTER_PARSE_BASE}')`);
    expect(replaceRouterParseBase('a("http://localhost");b("http://localhost")')).toBe(
      `a("${ROUTER_PARSE_BASE}");b("${ROUTER_PARSE_BASE}")`,
    );
  });

  it('leaves everything that is not exactly that literal alone', () => {
    expect(replaceRouterParseBase('const x = 1;')).toBeNull();
    expect(replaceRouterParseBase('fetch("http://localhost:8000/api/v1")')).toBeNull();
    expect(replaceRouterParseBase('// see http://localhost for details')).toBeNull();
    expect(replaceRouterParseBase('"https://localhost"')).toBeNull();
    expect(replaceRouterParseBase('"http://localhost/"')).toBeNull();
  });

  it('removes every loopback URL from the installed react-router build the application bundles', () => {
    // The files `import … from 'react-router'` resolves to in a production build. If a new
    // router release spells its placeholder differently, this fails here (and in the artifact
    // test) instead of a loopback URL reaching a deployed bundle.
    const modules = Object.entries(routerModules);
    expect(modules.length).toBeGreaterThan(0);
    const loopbackUrl = /(https?:)?\/\/(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)\b/; // scripts/image-csp.test.mjs
    let rewritten = 0;
    for (const [file, code] of modules) {
      const out = replaceRouterParseBase(code);
      if (out !== null) rewritten += 1;
      const lines = (out ?? code).split('\n').filter((line) => loopbackUrl.test(line) && !/^\s*(\/\/|\*|\/\*)/.test(line));
      expect(lines, `${file} still carries a loopback URL in code after the rewrite`).toEqual([]);
    }
    expect(rewritten).toBeGreaterThan(0); // the placeholder is really there: the rewrite is not dead code
  });
});
