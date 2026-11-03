import { API_BASE_URL } from '../api/config';
import {
  backendBase,
  onBackend,
  trustedMediaOrigins,
  trustedMediaUrlFor,
  type MediaTrustConfig,
} from './mediaPolicy';

export { trustedMediaOrigins, trustedMediaUrlFor, type MediaTrustConfig };

const BACKEND_ORIGIN = backendBase(API_BASE_URL);

/**
 * A media URL made absolute against the backend — with NO origin check. Any absolute http(s)
 * URL passes straight through, so this must not feed an image: use `trustedMediaUrl` (or the
 * `TrustedImage` component) for anything that ends up in an <img>, a srcset, a poster or a CSS
 * image. It remains for VIDEO sources, whose behaviour is deliberately unchanged
 * (`imageSinks.test.ts` lists the files that may still import it).
 */
export function resolveMediaUrl(url: string | undefined | null): string | undefined {
  if (!url) return undefined;
  if (url.startsWith('http://') || url.startsWith('https://')) return url;
  return onBackend(BACKEND_ORIGIN, url);
}

// ── Trusted media origins ───────────────────────────────────────────────────────────────────
//
// An image URL taken from API data (a listing photo, an avatar, a shop banner, trade media)
// is loaded without the viewer choosing to, so whoever supplies the URL chooses which server
// learns the viewer's IP address, user agent and the time they looked. HTTPS does not prevent
// that, and neither does a referrer policy. `trustedMediaUrl` is therefore the ONLY resolver
// for images: the result is on an origin this application itself serves media from, or there
// is no result and the caller shows its placeholder. The policy itself — which origins, how
// they are compared — is defined once, in mediaPolicy.ts.

const MEDIA_ORIGINS = import.meta.env.VITE_MEDIA_ORIGINS || '';

// The trusted set depends only on the page's origin and on build-time configuration, so it is
// computed once per origin rather than once per image.
let cachedFor: string | undefined;
let cachedConfig: MediaTrustConfig | undefined;
let cachedOrigins: ReadonlySet<string> | undefined;

/** `trustedMediaUrlFor` under this build's configuration and the current page. */
export function trustedMediaUrl(raw: unknown): string | undefined {
  // Only the page's ORIGIN matters: upload paths are made root-relative before they are
  // resolved, and a protocol-relative value takes nothing from the page but its scheme.
  const pageUrl = window.location.href;
  const pageOrigin = window.location.origin;
  if (cachedFor !== pageOrigin || !cachedConfig || !cachedOrigins) {
    cachedFor = pageOrigin;
    cachedConfig = { pageUrl, apiBaseUrl: API_BASE_URL, mediaOrigins: MEDIA_ORIGINS };
    cachedOrigins = trustedMediaOrigins(cachedConfig);
  }
  return trustedMediaUrlFor(raw, cachedConfig, cachedOrigins);
}

/**
 * A preview of a file the user has just picked: a `blob:` URL made by URL.createObjectURL in
 * this page, or `undefined`. A blob: URL names an object in this browser's memory — it cannot
 * make a network request — which is why this one scheme is allowed for local previews. It is
 * never accepted for a value that came from the API (`trustedMediaUrl` refuses it).
 */
export function localPreviewUrl(raw: unknown): string | undefined {
  if (typeof raw !== 'string') return undefined;
  try {
    return new URL(raw).protocol === 'blob:' ? raw : undefined;
  } catch {
    return undefined;
  }
}

// Video file extensions the trade media pipeline accepts (mirrors TradeMediaUploader's VIDEO_ACCEPT).
const VIDEO_EXTENSIONS = ['.mp4', '.webm', '.mov', '.qt', '.m4v', '.ogv'];

/** Whether a media URL points at a video rather than an image. The trade upload pipeline stores
 *  videos under `/uploads/trade/videos/` and images under `/uploads/trade/images/`, so the path
 *  segment is the primary, reliable signal; the extension check is a fallback for external/legacy
 *  URLs. Pure — drives whether the carousel renders a <video> or an <img> for a given slide. */
export function isVideoUrl(url: string | undefined | null): boolean {
  if (!url) return false;
  const lower = url.toLowerCase().split('?')[0].split('#')[0];
  if (lower.includes('/trade/videos/')) return true;
  if (lower.includes('/trade/images/')) return false;
  return VIDEO_EXTENSIONS.some((ext) => lower.endsWith(ext));
}
