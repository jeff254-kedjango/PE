// The trusted-media-origin policy, as pure functions of an explicit configuration.
//
// ONE definition serves three enforcement points, so they cannot drift apart:
//   * `trustedMediaUrl` in utils/media.ts — decides, in the page, whether an image URL taken
//     from API data may be given to an <img> at all;
//   * the `img-src` Content-Security-Policy — built from the same configuration by
//     vite.config.ts and shipped inside index.html (and as a response header by the Vite
//     servers), so the BROWSER refuses anything that slips past the first check, including an
//     allowed URL that redirects somewhere else;
//   * utils/trustedMedia.vectors.json — the accept/refuse cases this module must satisfy, which
//     the weespas and commerce backends' write-time validators (core/media_policy.py) are
//     tested against too.
//
// Nothing here reads `import.meta.env`, `window` or the DOM: vite.config.ts imports this file
// under Node. The runtime binding (this build's environment, the current page) is in media.ts.
//
// What is trusted, and nothing else:
//   * the page's own origin;
//   * the backend origin — the API writes every image URL itself as `/uploads/...` and serves
//     it from its own `/uploads` mount (weespas/routers/media.py, weespas/main.py), so this is
//     the origin of VITE_API_BASE_URL;
//   * the exact origins listed in VITE_MEDIA_ORIGINS (comma-separated; EMPTY by default — the
//     project configures no CDN or object store, so none is assumed. The dev seed data's
//     Unsplash photos are NOT trusted unless a developer lists that origin locally).
//
// Origins are compared whole — scheme, host and port as normalised by the platform URL parser —
// never by substring or suffix, so "api.weespas.example.evil.example" and
// "evil.example/api.weespas.example" are simply other origins.
import { safeHttpUrl } from './safeUrl';

/** The API base used when VITE_API_BASE_URL is not set (local development). */
export const DEFAULT_API_BASE_URL = 'http://127.0.0.1:8000/api/v1';

export interface MediaTrustConfig {
  /** The page's own URL: its origin is trusted, and origin-relative values resolve against it. */
  pageUrl: string;
  /** The API base URL (VITE_API_BASE_URL); may be origin-relative, e.g. "/api/v1". */
  apiBaseUrl: string;
  /** Extra trusted origins, comma-separated (VITE_MEDIA_ORIGINS). */
  mediaOrigins?: string;
}

/** Where uploads are served from: the API base without its "/api/v1" suffix. */
export const backendBase = (apiBaseUrl: string): string => apiBaseUrl.replace(/\/api\/v1\/?$/, '');

/** `url` (a path) placed on the backend base. */
export const onBackend = (base: string, url: string): string => `${base}${url.startsWith('/') ? '' : '/'}${url}`;

function parseUrl(value: string, base?: string): URL | undefined {
  try {
    return new URL(value, base);
  } catch {
    return undefined;
  }
}

/** The origin of an http(s) URL without credentials, or `undefined`. */
function httpOrigin(value: string, base?: string): string | undefined {
  const href = safeHttpUrl(value, base);
  return href === undefined ? undefined : new URL(href).origin;
}

/**
 * An allow-list entry must be a bare origin ("https://cdn.example.com"). Anything else — a
 * path, a wildcard, a bare host name, another scheme — is ignored rather than guessed at: a
 * path would suggest a restriction that is not enforced, and there is no wildcard matching.
 */
function allowListedOrigin(entry: string): string | undefined {
  const href = safeHttpUrl(entry);
  if (href === undefined) return undefined;
  const parsed = new URL(href);
  if (parsed.pathname !== '/' || parsed.search !== '' || parsed.hash !== '') return undefined;
  // "https://*.example.com" parses, but as a literal host that matches nothing and would be
  // read by a CSP as a wildcard: refuse it here so the two can never disagree.
  if (!/^[a-z0-9.-]+(:\d+)?$/.test(parsed.host)) return undefined;
  return parsed.origin;
}

/** The valid, de-duplicated origins named in a VITE_MEDIA_ORIGINS value, in order. */
export function configuredMediaOrigins(mediaOrigins: string | undefined): string[] {
  const origins = (mediaOrigins ?? '')
    .split(',')
    .map((entry) => allowListedOrigin(entry.trim()))
    .filter((origin): origin is string => origin !== undefined);
  return [...new Set(origins)];
}

/** The exact origins media may be loaded from under `config`. */
export function trustedMediaOrigins(config: MediaTrustConfig): ReadonlySet<string> {
  const candidates = [
    httpOrigin(config.pageUrl),
    httpOrigin(config.apiBaseUrl, config.pageUrl),
    ...configuredMediaOrigins(config.mediaOrigins),
  ];
  return new Set(candidates.filter((origin): origin is string => origin !== undefined));
}

// Only used to tell "names its own host" from "is a path": never requested, never returned.
const PROBE_BASE = 'http://relative.invalid/';
const PROBE_HOST = 'relative.invalid';

/**
 * `raw` as an absolute http(s) URL on a trusted media origin, or `undefined`.
 *
 * The value is read the way a browser would read it — an absolute URL stands for itself, a
 * protocol-relative one ("//host/…") takes the page's scheme, and a path is an upload on the
 * backend (as in `resolveMediaUrl`) — and the RESULT is what gets checked: http(s), no
 * embedded credentials, origin in the trusted set. The normalised absolute URL is returned,
 * so the string that was checked is the string that is loaded. `javascript:`, `data:`,
 * `blob:`, `file:`, `vbscript:` and every other scheme are refused, as is anything unparsable.
 *
 * Pass `origins` (from `trustedMediaOrigins(config)`) to avoid recomputing the set per call.
 */
export function trustedMediaUrlFor(
  raw: unknown,
  config: MediaTrustConfig,
  origins: ReadonlySet<string> = trustedMediaOrigins(config),
): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const value = raw.trim();
  if (value === '') return undefined;

  let candidate: string | undefined;
  if (parseUrl(value)) {
    candidate = safeHttpUrl(value);
  } else {
    const probe = parseUrl(value, PROBE_BASE);
    if (!probe) return undefined;
    candidate =
      probe.host === PROBE_HOST
        ? safeHttpUrl(onBackend(backendBase(config.apiBaseUrl), value), config.pageUrl)
        : safeHttpUrl(value, config.pageUrl);
  }
  if (candidate === undefined) return undefined;
  return origins.has(new URL(candidate).origin) ? candidate : undefined;
}

// ── Content-Security-Policy: img-src ────────────────────────────────────────────────────────

/**
 * The map tile servers Leaflet loads from: "https://{s}.tile.openstreetmap.org/…" with
 * Leaflet's default subdomains a, b, c (components/map/*.tsx). Chosen by the application, not
 * by any listing. `mediaPolicy.test.ts` fails if a map component uses a tile URL whose origins
 * are not listed here.
 */
export const MAP_TILE_ORIGINS: readonly string[] = [
  'https://a.tile.openstreetmap.org',
  'https://b.tile.openstreetmap.org',
  'https://c.tile.openstreetmap.org',
];

/**
 * Schemes allowed as image sources because the application itself needs them. Neither can make
 * a network request, so neither can disclose anything about the viewer:
 *   * `data:`  — Leaflet's bundled marker/layer icons (Vite inlines assets under 4 kB as data:
 *                URIs) and Leaflet's 1×1 placeholder used when a tile load is abandoned;
 *   * `blob:`  — previews of files the user has just picked to upload (URL.createObjectURL in
 *                the add/edit-listing, avatar, shop-image and trade-media pickers).
 * They are allowed to the browser, NOT to API data: `trustedMediaUrlFor` refuses both.
 */
export const LOCAL_IMAGE_SCHEMES: readonly string[] = ['data:', 'blob:'];

export interface ImagePolicyConfig {
  /** VITE_API_BASE_URL; when origin-relative the API is same-origin and `'self'` covers it. */
  apiBaseUrl: string;
  /** VITE_MEDIA_ORIGINS. */
  mediaOrigins?: string;
}

/** The `img-src` source list for a build with this configuration. */
export function imgSrcSources(config: ImagePolicyConfig): string[] {
  const apiOrigin = httpOrigin(config.apiBaseUrl);
  const sources = [
    "'self'",
    ...(apiOrigin ? [apiOrigin] : []),
    ...configuredMediaOrigins(config.mediaOrigins),
    ...MAP_TILE_ORIGINS,
    ...LOCAL_IMAGE_SCHEMES,
  ];
  return [...new Set(sources)];
}

/**
 * The Content-Security-Policy this application ships. It restricts image loading ONLY
 * (`img-src`: <img>, srcset, <video poster>, CSS images, favicons); no other directive is
 * declared, so scripts, styles, fonts, connections and frames behave exactly as before. The
 * browser applies it to every hop of a redirect, which no check in the page can do.
 */
export function contentSecurityPolicy(config: ImagePolicyConfig): string {
  return `img-src ${imgSrcSources(config).join(' ')}`;
}
