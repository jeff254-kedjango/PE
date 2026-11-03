// URL checks for values that come from an API response or from user-entered data and are
// about to be loaded or navigated to. The rule: only absolute http(s) URLs are ever used;
// `javascript:`, `data:`, `vbscript:`, `blob:`, `file:` and anything unparsable are refused.

/**
 * `url` as a normalised absolute http(s) URL, or `undefined` if it is anything else.
 *
 * Parsing is done by the platform's URL parser — the same one the browser uses when it
 * navigates — so tricks that fool string checks (mixed case, leading whitespace or control
 * characters, tabs/newlines inside the scheme) are resolved the way the browser would resolve
 * them before the scheme is compared. URLs that embed credentials (`https://name@host/`) are
 * refused too: nothing here legitimately uses them, and they are the classic way to make a
 * link look like it points somewhere else.
 *
 * Without `base`, only absolute URLs are accepted (a relative value is not "a URL to open").
 * Pass `base` to resolve a relative reference first; the RESULT must still be http(s).
 */
export function safeHttpUrl(url: unknown, base?: string): string | undefined {
  if (typeof url !== 'string' || url.trim() === '') return undefined;
  let parsed: URL;
  try {
    parsed = new URL(url, base);
  } catch {
    return undefined;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return undefined;
  if (parsed.username !== '' || parsed.password !== '') return undefined;
  return parsed.href;
}

/** What a location reveal returns (see api/billing.ts `RevealSuccess`), as far as we need it. */
export interface DirectionsTarget {
  directions_url?: unknown;
  latitude?: unknown;
  longitude?: unknown;
}

const MAPS_DIRECTIONS_URL = 'https://www.google.com/maps/dir/?api=1&destination=';

/**
 * The link to open for "Get directions".
 *
 * Normally the server's `directions_url`, but only if it is http(s). If it is missing or is
 * anything else, the link is rebuilt from the numeric coordinates in the same response (the
 * same universal maps deep-link the server uses), so the user still gets the directions they
 * unlocked and nothing shaped by the response text is ever navigated to.
 */
export function directionsUrl(target: DirectionsTarget): string | undefined {
  const fromServer = safeHttpUrl(target.directions_url);
  if (fromServer) return fromServer;

  const { latitude, longitude } = target;
  if (
    typeof latitude === 'number' && Number.isFinite(latitude) && Math.abs(latitude) <= 90 &&
    typeof longitude === 'number' && Number.isFinite(longitude) && Math.abs(longitude) <= 180
  ) {
    return `${MAPS_DIRECTIONS_URL}${plainDecimal(latitude)},${plainDecimal(longitude)}`;
  }
  return undefined;
}

/** A coordinate as plain decimal digits — never exponent notation ("1e-7"). */
function plainDecimal(value: number): string {
  return value.toFixed(7).replace(/\.?0+$/, '');
}

/** Open directions in a new tab. Returns false (and opens nothing) if no safe link exists. */
export function openDirections(target: DirectionsTarget): boolean {
  const url = directionsUrl(target);
  if (!url) return false;
  window.open(url, '_blank', 'noopener,noreferrer');
  return true;
}
