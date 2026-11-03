import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  isVideoUrl,
  resolveMediaUrl,
  trustedMediaOrigins,
  trustedMediaUrl,
  trustedMediaUrlFor,
  type MediaTrustConfig,
} from './media';
import { API_BASE_URL } from '../api/config';
import { UNSAFE_URLS } from '../test-utils/xssPayloads';

describe('isVideoUrl', () => {
  it('detects videos by the trade pipeline path segment', () => {
    expect(isVideoUrl('/uploads/trade/videos/clip.mp4')).toBe(true);
    expect(isVideoUrl('/uploads/trade/images/photo.png')).toBe(false);
  });

  it('falls back to the file extension for external/legacy urls', () => {
    expect(isVideoUrl('https://cdn.example.com/a.webm')).toBe(true);
    expect(isVideoUrl('https://cdn.example.com/a.mov')).toBe(true);
    expect(isVideoUrl('https://cdn.example.com/a.jpg')).toBe(false);
  });

  it('ignores query/hash when checking the extension', () => {
    expect(isVideoUrl('/x/clip.mp4?token=abc#t=1')).toBe(true);
    expect(isVideoUrl('/x/photo.png?v=2')).toBe(false);
  });

  it('is false for null/blank', () => {
    expect(isVideoUrl(null)).toBe(false);
    expect(isVideoUrl(undefined)).toBe(false);
    expect(isVideoUrl('')).toBe(false);
  });

  it('prefers the path segment over a misleading extension', () => {
    // A video path wins even if the URL ends oddly; an image path is never a video.
    expect(isVideoUrl('/uploads/trade/images/weird.mp4-thumb.png')).toBe(false);
  });
});

// ── Trusted media origins ───────────────────────────────────────────────────────────────────
// An image URL taken from listing data must not be able to make a viewer's browser call a
// host the lister chose. These run against explicit configurations (the three ways the app
// is deployed), so they do not depend on this checkout's .env.

/** Local development: Vite on one port, the API on another. */
const DEV: MediaTrustConfig = { pageUrl: 'http://localhost:5174/', apiBaseUrl: 'http://127.0.0.1:8000/api/v1' };
/** Production, split hosts: the app on one origin, the API (and its /uploads) on another. */
const SPLIT: MediaTrustConfig = {
  pageUrl: 'https://app.weespas.example/properties/42?view=map',
  apiBaseUrl: 'https://api.weespas.example/api/v1',
};
/** Production behind one reverse proxy: the API base is origin-relative. */
const PROXIED: MediaTrustConfig = { pageUrl: 'https://weespas.example/map', apiBaseUrl: '/api/v1' };
/** Split hosts plus a configured media host. */
const WITH_CDN: MediaTrustConfig = {
  ...SPLIT,
  mediaOrigins: 'https://cdn.weespas.example, https://media.weespas.example:8443',
};
const EVERY_CONFIG: ReadonlyArray<readonly [string, MediaTrustConfig]> = [
  ['dev', DEV],
  ['split hosts', SPLIT],
  ['one proxy', PROXIED],
  ['with a media host', WITH_CDN],
];

describe('trustedMediaOrigins', () => {
  it('is the page origin and the backend origin, and nothing else, by default', () => {
    expect([...trustedMediaOrigins(DEV)].sort()).toEqual(['http://127.0.0.1:8000', 'http://localhost:5174']);
    expect([...trustedMediaOrigins(SPLIT)].sort()).toEqual(['https://api.weespas.example', 'https://app.weespas.example']);
    expect([...trustedMediaOrigins(PROXIED)]).toEqual(['https://weespas.example']);
  });

  it('adds the exact origins named in the allow-list', () => {
    expect([...trustedMediaOrigins(WITH_CDN)].sort()).toEqual([
      'https://api.weespas.example',
      'https://app.weespas.example',
      'https://cdn.weespas.example',
      'https://media.weespas.example:8443',
    ]);
  });

  it.each([
    ['a wildcard', '*'],
    ['a wildcard subdomain', '*.weespas.example'],
    ['a bare host name', 'cdn.weespas.example'],
    ['an origin with a path', 'https://cdn.weespas.example/images'],
    ['an origin with a query', 'https://cdn.weespas.example/?x=1'],
    ['an origin with credentials', 'https://user:pw@cdn.weespas.example'],
    ['a non-http scheme', 'ftp://cdn.weespas.example'],
    ['a data: URL', 'data:image/png;base64,AAAA'],
    ['garbage', 'https://'],
    ['empty entries', ' , ,, '],
  ])('ignores %s in the allow-list instead of guessing what was meant', (_label, mediaOrigins) => {
    const config = { ...SPLIT, mediaOrigins };
    expect([...trustedMediaOrigins(config)].sort()).toEqual(['https://api.weespas.example', 'https://app.weespas.example']);
    expect(trustedMediaUrlFor('https://cdn.weespas.example/images/a.png', config)).toBeUndefined();
    expect(trustedMediaUrlFor('https://evil.example/a.png', config)).toBeUndefined();
  });

  it('a literal "*" host in the allow-list matches nothing real', () => {
    const config = { ...SPLIT, mediaOrigins: 'https://*.weespas.example' };
    expect(trustedMediaUrlFor('https://cdn.weespas.example/a.png', config)).toBeUndefined();
    expect(trustedMediaUrlFor('https://evil.example/a.png', config)).toBeUndefined();
  });

  it('trusts only the page when the API base is unusable', () => {
    expect([...trustedMediaOrigins({ pageUrl: 'https://weespas.example/', apiBaseUrl: 'javascript:alert(1)' })]).toEqual([
      'https://weespas.example',
    ]);
    expect([...trustedMediaOrigins({ pageUrl: 'about:blank', apiBaseUrl: '/api/v1' })]).toEqual([]);
  });
});

describe('trustedMediaUrlFor — what is loaded', () => {
  it('resolves a relative upload path against the backend, with or without a leading slash', () => {
    expect(trustedMediaUrlFor('/uploads/images/a.webp', DEV)).toBe('http://127.0.0.1:8000/uploads/images/a.webp');
    expect(trustedMediaUrlFor('uploads/images/a.webp', DEV)).toBe('http://127.0.0.1:8000/uploads/images/a.webp');
    expect(trustedMediaUrlFor('/uploads/images/a.webp', SPLIT)).toBe('https://api.weespas.example/uploads/images/a.webp');
    expect(trustedMediaUrlFor('uploads/images/a.webp', SPLIT)).toBe('https://api.weespas.example/uploads/images/a.webp');
  });

  it('resolves a relative upload path against the page when the API is behind the same origin', () => {
    expect(trustedMediaUrlFor('/uploads/images/a.webp', PROXIED)).toBe('https://weespas.example/uploads/images/a.webp');
    expect(trustedMediaUrlFor('uploads/images/a.webp', PROXIED)).toBe('https://weespas.example/uploads/images/a.webp');
  });

  it('resolves exactly as resolveMediaUrl does for the paths the backend writes', () => {
    // Same URL the listing cards load, so a popup never shows a different file.
    for (const path of ['/uploads/images/a.webp', '/uploads/avatars/b.webp', '/uploads/trade/images/c.png']) {
      const config = { pageUrl: window.location.href, apiBaseUrl: API_BASE_URL };
      expect(trustedMediaUrlFor(path, config)).toBe(new URL(resolveMediaUrl(path)!, window.location.href).href);
    }
  });

  it('keeps the query string and surrounding whitespace out of the way', () => {
    expect(trustedMediaUrlFor('  /uploads/images/a.webp?v=2  ', SPLIT)).toBe(
      'https://api.weespas.example/uploads/images/a.webp?v=2',
    );
  });

  it('accepts an absolute URL on the backend origin', () => {
    expect(trustedMediaUrlFor('http://127.0.0.1:8000/uploads/images/a.webp', DEV)).toBe(
      'http://127.0.0.1:8000/uploads/images/a.webp',
    );
    expect(trustedMediaUrlFor('https://api.weespas.example/uploads/images/a.webp', SPLIT)).toBe(
      'https://api.weespas.example/uploads/images/a.webp',
    );
  });

  it('accepts an absolute URL on the page origin (same-origin)', () => {
    expect(trustedMediaUrlFor('https://app.weespas.example/assets/hero.png', SPLIT)).toBe(
      'https://app.weespas.example/assets/hero.png',
    );
    expect(trustedMediaUrlFor('https://weespas.example/uploads/images/a.webp', PROXIED)).toBe(
      'https://weespas.example/uploads/images/a.webp',
    );
  });

  it('accepts a configured media origin, and only where it is configured', () => {
    expect(trustedMediaUrlFor('https://cdn.weespas.example/p/a.webp', WITH_CDN)).toBe('https://cdn.weespas.example/p/a.webp');
    expect(trustedMediaUrlFor('https://media.weespas.example:8443/a.webp', WITH_CDN)).toBe(
      'https://media.weespas.example:8443/a.webp',
    );
    expect(trustedMediaUrlFor('https://cdn.weespas.example/p/a.webp', SPLIT)).toBeUndefined();
    expect(trustedMediaUrlFor('https://media.weespas.example/a.webp', WITH_CDN)).toBeUndefined(); // other port
  });

  it('compares the normalised origin: case and a default port do not matter', () => {
    expect(trustedMediaUrlFor('HTTPS://API.WEESPAS.EXAMPLE:443/uploads/a.webp', SPLIT)).toBe(
      'https://api.weespas.example/uploads/a.webp',
    );
  });

  it('accepts a protocol-relative URL only when it names a trusted host', () => {
    expect(trustedMediaUrlFor('//api.weespas.example/uploads/a.webp', SPLIT)).toBe(
      'https://api.weespas.example/uploads/a.webp',
    );
    expect(trustedMediaUrlFor('//evil.example/a.webp', SPLIT)).toBeUndefined();
  });

  it('returns a percent-encoded URL: nothing in it can close an attribute', () => {
    const result = trustedMediaUrlFor('x" onerror="window.__xss=1', DEV)!;
    expect(new URL(result).origin).toBe('http://127.0.0.1:8000');
    expect(result).not.toMatch(/["<> ]/);
  });
});

describe('trustedMediaUrlFor — what is refused', () => {
  describe.each(EVERY_CONFIG)('%s', (_name, config) => {
    it.each([
      ['an arbitrary external host', 'https://evil.example/pixel.png'],
      ['an arbitrary external host over http', 'http://evil.example/pixel.png'],
      ['an external IP address', 'http://203.0.113.7/pixel.png'],
      ['an external host with a port', 'https://evil.example:8000/uploads/images/a.webp'],
      ['a well-known image host that is not configured', 'https://images.unsplash.com/photo-1?w=500'],
      // Lookalikes: each CONTAINS a trusted host name, none IS a trusted origin.
      ['a trusted host as a subdomain label of another host', 'https://api.weespas.example.evil.example/a.png'],
      ['a trusted host as a path segment', 'https://evil.example/api.weespas.example/a.png'],
      ['a trusted origin in the query', 'https://evil.example/a.png?u=https://api.weespas.example/'],
      ['a trusted host in the fragment', 'https://evil.example/a.png#@api.weespas.example'],
      ['a trusted host with a different prefix', 'https://xapi.weespas.example/a.png'],
      ['a trusted host with a hyphen for a dot', 'https://api-weespas.example/a.png'],
      ['a subdomain of a trusted host', 'https://img.api.weespas.example/a.png'],
      ['a trusted host on another port', 'https://api.weespas.example:8443/uploads/a.webp'],
      ['a trusted host with a trailing dot', 'https://api.weespas.example./uploads/a.webp'],
      ['a different TLD', 'https://api.weespas.example.co/a.png'],
      ['the dev backend host as a subdomain label', 'http://127.0.0.1.evil.example:8000/uploads/a.webp'],
      ['a homograph (Cyrillic "а")', 'https://\u0430pi.weespas.example/a.png'],
      // Protocol-relative: takes the page's scheme, names its own host.
      ['a protocol-relative external URL', '//evil.example/pixel.png'],
      ['a protocol-relative URL written with backslashes', '\\\\evil.example\\pixel.png'],
      ['a protocol-relative URL with a mixed slash', '/\\evil.example/pixel.png'],
      ['a protocol-relative URL split by a tab', '/\t/evil.example/pixel.png'],
      ['a protocol-relative lookalike', '//api.weespas.example.evil.example/a.png'],
      // Credentials.
      ['credentials on a trusted host', 'https://user:pw@api.weespas.example/uploads/a.webp'],
      ['a user name on a trusted host', 'https://user@api.weespas.example/uploads/a.webp'],
      ['a trusted host used as the user name', 'https://api.weespas.example@evil.example/a.png'],
      ['a trusted host:port used as credentials', 'https://api.weespas.example:443@evil.example/a.png'],
      ['credentials in a protocol-relative URL', '//user:pw@api.weespas.example/uploads/a.webp'],
      // Malformed.
      ['a scheme with no host', 'https://'],
      ['an unclosed IPv6 literal', 'http://[::1/a.png'],
      ['a space in the host', 'https://evil example/a.png'],
      ['a bad percent-escape in the host', 'http://%zz/a.png'],
      ['an out-of-range port', 'https://api.weespas.example:99999/a.png'],
      ['a scheme hidden behind a newline', 'ht\ntps://evil.example/a.png'],
      ['a host hidden behind a tab', 'https://evil.exa\tmple/a.png'],
      ['a single-slash absolute URL', 'https:/evil.example/a.png'],
      ['a no-slash absolute URL', 'https:evil.example/a.png'],
      // Schemes that are not http(s).
      ['javascript:', 'javascript:alert(1)'],
      ['data: (an image)', 'data:image/png;base64,iVBORw0KGgo='],
      ['data: (markup)', 'data:text/html,<script>alert(1)</script>'],
      ['vbscript:', 'vbscript:msgbox(1)'],
      ['blob:', 'blob:https://api.weespas.example/1234-5678'],
      ['file:', 'file:///etc/passwd'],
      ['ftp:', 'ftp://api.weespas.example/a.png'],
      ['ws:', 'ws://api.weespas.example/a.png'],
      ['wss:', 'wss://api.weespas.example/a.png'],
      ['about:', 'about:blank'],
      ['filesystem:', 'filesystem:https://api.weespas.example/temporary/a.png'],
      ['view-source:', 'view-source:https://api.weespas.example/a.png'],
      ['mailto:', 'mailto:a@b.co'],
      ['a custom scheme', 'weespas://uploads/a.png'],
      ['a Windows path', 'C:\\uploads\\a.png'],
    ])('refuses %s', (_label, value) => {
      expect(trustedMediaUrlFor(value, config)).toBeUndefined();
    });

    it.each([null, undefined, '', '   ', '\n\t', 0, 42, true, {}, [], { toString: () => '/uploads/a.webp' }])(
      'refuses the non-URL value %j',
      (value) => {
        expect(trustedMediaUrlFor(value, config)).toBeUndefined();
      },
    );

    it.each(UNSAFE_URLS)('never returns anything off the trusted origins for %j', (value) => {
      const result = trustedMediaUrlFor(value, config);
      if (result !== undefined) {
        const parsed = new URL(result);
        expect(['http:', 'https:']).toContain(parsed.protocol);
        expect(trustedMediaOrigins(config).has(parsed.origin)).toBe(true);
        expect(parsed.username + parsed.password).toBe('');
        expect(result).not.toMatch(/["<>]/);
      }
    });
  });

  it('refuses the insecure form of a trusted https origin (the scheme is part of the origin)', () => {
    expect(trustedMediaUrlFor('http://api.weespas.example/uploads/a.webp', SPLIT)).toBeUndefined();
    expect(trustedMediaUrlFor('http://cdn.weespas.example/a.webp', WITH_CDN)).toBeUndefined();
  });

  it('refuses another name for the same machine (origins are compared, not resolved)', () => {
    expect(trustedMediaUrlFor('http://localhost:8000/uploads/a.webp', DEV)).toBeUndefined();
  });

  it('refuses a value that only names another host once it is joined to an origin-relative base', () => {
    // "\evil.example/x" is a path on its own; prefixed with "/" it reads as "//evil.example/x".
    expect(trustedMediaUrlFor('\\evil.example/pixel.png', PROXIED)).toBeUndefined();
    // With an absolute backend it stays a (harmless, nonexistent) path on the backend itself.
    expect(new URL(trustedMediaUrlFor('\\evil.example/pixel.png', SPLIT)!).origin).toBe('https://api.weespas.example');
  });

  it('does not let a parent directory reference leave the trusted origin', () => {
    const result = trustedMediaUrlFor('/uploads/../../../../evil.example/a.png', SPLIT)!;
    expect(new URL(result).origin).toBe('https://api.weespas.example');
  });
});

describe('trustedMediaUrl — this build and this page', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('trusts the page and the configured backend, and no other host', () => {
    const backend = new URL(API_BASE_URL, window.location.href).origin;
    expect(trustedMediaUrl('/uploads/images/a.webp')).toBe(new URL(resolveMediaUrl('/uploads/images/a.webp')!, window.location.href).href);
    expect(trustedMediaUrl(`${backend}/uploads/images/a.webp`)).toBe(`${backend}/uploads/images/a.webp`);
    expect(trustedMediaUrl(`${window.location.origin}/logo.png`)).toBe(`${window.location.origin}/logo.png`);
    expect(trustedMediaUrl('https://evil.example/pixel.png')).toBeUndefined();
    expect(trustedMediaUrl('https://cdn.weespas.example/a.webp')).toBeUndefined();
  });

  it('reads the API base and the media allow-list from the build environment', async () => {
    vi.stubEnv('VITE_API_BASE_URL', 'https://api.weespas.example/api/v1');
    vi.stubEnv('VITE_MEDIA_ORIGINS', 'https://cdn.weespas.example');
    vi.resetModules();
    const configured = await import('./media');
    expect(configured.trustedMediaUrl('/uploads/images/a.webp')).toBe('https://api.weespas.example/uploads/images/a.webp');
    expect(configured.trustedMediaUrl('https://cdn.weespas.example/a.webp')).toBe('https://cdn.weespas.example/a.webp');
    expect(configured.trustedMediaUrl('https://cdn.weespas.example.evil.example/a.webp')).toBeUndefined();
    expect(configured.trustedMediaUrl('https://evil.example/a.webp')).toBeUndefined();
  });
});
