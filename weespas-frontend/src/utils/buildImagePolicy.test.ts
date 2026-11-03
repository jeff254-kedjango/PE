// Which image policy a Vite run ships, and which builds are refused (buildImagePolicy.ts).
// The real `vite build` is exercised end to end by scripts/image-csp.test.mjs.
import { describe, it, expect } from 'vitest';
import {
  ALLOW_LOOPBACK_BUILD_ENV,
  ImagePolicyConfigError,
  isLoopbackHostname,
  isLoopbackOrigin,
  resolveImagePolicy,
} from './buildImagePolicy';
import { DEFAULT_API_BASE_URL, contentSecurityPolicy } from './mediaPolicy';

const TILES = 'https://a.tile.openstreetmap.org https://b.tile.openstreetmap.org https://c.tile.openstreetmap.org';
// Clearly fictitious hosts (RFC 2606): no real deployment is assumed anywhere in these tests.
const API = 'https://api.weespas-fixture.example/api/v1';
const MEDIA = 'https://cdn.weespas-fixture.example, https://media.weespas-fixture.example:8443';

const build = (apiBaseUrl: string | undefined, mediaOrigins?: string, allowLoopback = false) =>
  resolveImagePolicy({ command: 'build', apiBaseUrl, mediaOrigins, allowLoopback });

describe('development (`vite`, vitest, `vite preview`): the local default is kept', () => {
  it('uses the local backend when nothing is configured', () => {
    const resolved = resolveImagePolicy({ command: 'serve', apiBaseUrl: undefined, mediaOrigins: undefined });
    expect(resolved.apiBaseUrl).toBe(DEFAULT_API_BASE_URL);
    expect(resolved.usedDevelopmentDefault).toBe(true);
    expect(resolved.policy).toBe(`img-src 'self' http://127.0.0.1:8000 ${TILES} data: blob:`);
  });

  it('uses a configured API (including a local one) without complaint', () => {
    for (const apiBaseUrl of ['http://localhost:8000/api/v1', 'http://127.0.0.1:18010/api/v1', API, '/api/v1']) {
      const resolved = resolveImagePolicy({ command: 'serve', apiBaseUrl, mediaOrigins: 'http://127.0.0.1:9000' });
      expect(resolved.usedDevelopmentDefault).toBe(false);
      expect(resolved.policy).toBe(contentSecurityPolicy({ apiBaseUrl, mediaOrigins: 'http://127.0.0.1:9000' }));
    }
  });

  it('never throws, whatever the configuration', () => {
    for (const apiBaseUrl of [undefined, '', '   ', 'not a url', 'javascript:alert(1)', 'http://localhost']) {
      expect(() => resolveImagePolicy({ command: 'serve', apiBaseUrl, mediaOrigins: '*, nonsense' })).not.toThrow();
    }
  });
});

describe('`vite build`: an explicit, deployable configuration is required', () => {
  it('builds the policy from exactly the configured API and media origins', () => {
    const resolved = build(API, MEDIA);
    expect(resolved.usedDevelopmentDefault).toBe(false);
    expect(resolved.apiBaseUrl).toBe(API);
    // The text comes from the central implementation, for the configuration that was given.
    expect(resolved.policy).toBe(contentSecurityPolicy({ apiBaseUrl: API, mediaOrigins: MEDIA }));
    expect(resolved.policy).toBe(
      `img-src 'self' https://api.weespas-fixture.example https://cdn.weespas-fixture.example https://media.weespas-fixture.example:8443 ${TILES} data: blob:`,
    );
  });

  it('accepts an API on the frontend\'s own origin: no API origin is needed in the policy', () => {
    for (const apiBaseUrl of ['/api/v1', '/api/v1/', '/backend/api/v1']) {
      expect(build(apiBaseUrl).policy).toBe(`img-src 'self' ${TILES} data: blob:`);
    }
  });

  it.each([undefined, '', '   '])('refuses a build with no VITE_API_BASE_URL (%j) — there is no default', (apiBaseUrl) => {
    expect(() => build(apiBaseUrl)).toThrow(ImagePolicyConfigError);
    expect(() => build(apiBaseUrl)).toThrow(/VITE_API_BASE_URL is not set/);
    // …and permission to use loopback origins is not permission to guess.
    expect(() => build(apiBaseUrl, undefined, true)).toThrow(/VITE_API_BASE_URL is not set/);
  });

  it.each([
    'http://127.0.0.1:8000/api/v1', // the development default itself
    'http://localhost:8000/api/v1', // what .env.example sets
    'https://localhost/api/v1',
    'http://app.localhost:8000/api/v1',
    'http://127.1.2.3/api/v1',
    'http://[::1]:8000/api/v1',
    'http://0.0.0.0:8000/api/v1',
    'http://2130706433:8000/api/v1', // 127.0.0.1 as one number
    'http://0x7f.0.0.1:8000/api/v1', // …and in hex
    'HTTP://LOCALHOST:8000/api/v1',
  ])('refuses a build whose API is on this machine: %s', (apiBaseUrl) => {
    expect(() => build(apiBaseUrl)).toThrow(ImagePolicyConfigError);
    expect(() => build(apiBaseUrl)).toThrow(/loopback origin/);
    expect(() => build(apiBaseUrl)).toThrow(new RegExp(ALLOW_LOOPBACK_BUILD_ENV));
  });

  it('refuses a build with a loopback media origin, naming it', () => {
    expect(() => build(API, 'https://cdn.weespas-fixture.example, http://127.0.0.1:9000')).toThrow(
      /loopback origin: VITE_MEDIA_ORIGINS entry http:\/\/127\.0\.0\.1:9000/,
    );
    expect(() => build('/api/v1', 'http://localhost:9000')).toThrow(/loopback origin/);
  });

  it('builds a loopback configuration only when that is asked for explicitly', () => {
    const apiBaseUrl = 'http://127.0.0.1:18010/api/v1';
    const mediaOrigins = 'http://127.0.0.1:15190';
    expect(() => build(apiBaseUrl, mediaOrigins)).toThrow(/loopback origin/);
    expect(build(apiBaseUrl, mediaOrigins, true).policy).toBe(
      `img-src 'self' http://127.0.0.1:18010 http://127.0.0.1:15190 ${TILES} data: blob:`,
    );
  });

  it.each([
    'api.weespas-fixture.example/api/v1', // no scheme
    '//api.weespas-fixture.example/api/v1', // protocol-relative
    'api/v1', // relative, not root-relative
    '/\\api.weespas-fixture.example/api/v1',
    'ftp://api.weespas-fixture.example/api/v1',
    'javascript:alert(1)',
    'https://user:pw@api.weespas-fixture.example/api/v1',
    'https://',
  ])('refuses an API base that would silently drop out of the policy: %s', (apiBaseUrl) => {
    expect(() => build(apiBaseUrl)).toThrow(ImagePolicyConfigError);
    expect(() => build(apiBaseUrl)).toThrow(/neither an absolute http\(s\) URL nor a path/);
  });

  it.each([
    '*',
    'https://*.weespas-fixture.example',
    'cdn.weespas-fixture.example',
    'https://cdn.weespas-fixture.example/images',
    'https://user:pw@cdn.weespas-fixture.example',
    'https://cdn.weespas-fixture.example, *.unsplash.com',
  ])('refuses a media-origin list with an entry that would be ignored: %s', (mediaOrigins) => {
    expect(() => build(API, mediaOrigins)).toThrow(ImagePolicyConfigError);
    expect(() => build(API, mediaOrigins)).toThrow(/not a bare origin/);
  });

  it('never yields a wildcard, a guessed host or a development origin for a deployable build', () => {
    for (const [apiBaseUrl, mediaOrigins] of [[API, MEDIA], [API, undefined], ['/api/v1', MEDIA], ['/api/v1', '']] as const) {
      const { policy } = build(apiBaseUrl, mediaOrigins);
      expect(policy).not.toContain('*');
      expect(policy).not.toMatch(/localhost|127\.0\.0\.1|\[::1\]/);
      expect(policy).not.toContain('weespas.example'); // the documentation's example host is not a default
      expect(policy).not.toContain('unsplash');
    }
  });
});

describe('isLoopbackHostname / isLoopbackOrigin', () => {
  it.each(['localhost', 'LOCALHOST', 'localhost.', 'app.localhost', '127.0.0.1', '127.255.255.254', '0.0.0.0', '[::1]', '[::]', '[::ffff:7f00:1]'])(
    'loopback: %s',
    (hostname) => {
      expect(isLoopbackHostname(hostname)).toBe(true);
    },
  );

  it.each([
    'api.weespas-fixture.example',
    'localhost.weespas-fixture.example', // "localhost" as a label of a real name
    'notlocalhost',
    '128.0.0.1',
    '10.0.0.5',
    '192.168.1.10', // a LAN address is a real deployment target, not this machine
    '1127.0.0.1',
    '[2001:db8::1]',
    '',
  ])('not loopback: %s', (hostname) => {
    expect(isLoopbackHostname(hostname)).toBe(false);
  });

  it('reads the host of an origin with the URL parser', () => {
    expect(isLoopbackOrigin('http://127.0.0.1:8000')).toBe(true);
    expect(isLoopbackOrigin('http://[::ffff:127.0.0.1]:8000')).toBe(true);
    expect(isLoopbackOrigin('https://api.weespas-fixture.example')).toBe(false);
    expect(isLoopbackOrigin('not a url')).toBe(false);
  });
});
