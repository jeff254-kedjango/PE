import { DEFAULT_API_BASE_URL } from '../utils/mediaPolicy';

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || DEFAULT_API_BASE_URL;

// NOTE: InSAR is now free-but-login-required, so there is no anonymous "public map" URL
// to open from the frontend any more. Authed users get the InSAR deep-link from the
// backend (settings.insar_public_url, returned by /insar/session-token — see api/insar.ts);
// anonymous clicks route to /login?next=insar and resume the map after sign-in.

let redirectingToLogin = false;

/** The bearer token a request was sent with, if any. */
export function bearerOf(init?: RequestInit): string | null {
  const h = init?.headers;
  if (!h) return null;
  const value =
    h instanceof Headers ? h.get('Authorization')
    : Array.isArray(h) ? (h.find(([k]) => k.toLowerCase() === 'authorization')?.[1] ?? null)
    : ((h as Record<string, string>).Authorization ?? (h as Record<string, string>).authorization ?? null);
  return value && value.startsWith('Bearer ') ? value.slice(7) : null;
}

/**
 * The WEESPAS session itself was refused (401 from the Weespas API: expired, invalid, or
 * `session_revoked` after a phone / password change or "sign out other devices" elsewhere).
 * Clear the stored session and go to sign-in — ONCE: several requests in flight usually fail
 * together, and on the sign-in page itself a redirect would only reload it. Always throws.
 *
 * Only for Weespas responses. A downstream service (commerce, InSAR) refusing ITS token says
 * nothing about the Weespas session — see DownstreamAuthError.
 */
export function handleSessionExpired(usedToken?: string | null): never {
  // A request sent with a token this device has since REPLACED (phone / password change or
  // "sign out other devices" hand back a fresh one) was answered 401 because that old token
  // is revoked — the session in storage is fine. Fail the request, keep the session.
  if (usedToken) {
    let stored: string | null = null;
    try {
      stored = localStorage.getItem('weespas_token');
    } catch {
      /* storage unavailable */
    }
    if (stored && stored !== usedToken) {
      throw new Error('This request used credentials that have since been replaced. Please try again.');
    }
  }
  try {
    localStorage.removeItem('weespas_token');
    localStorage.removeItem('weespas_user');
  } catch {
    /* storage unavailable */
  }
  if (!redirectingToLogin && typeof window !== 'undefined' && window.location.pathname !== '/login') {
    redirectingToLogin = true;
    window.location.href = '/login';
  }
  throw new Error('Session expired. Please log in again.');
}

/** A downstream service (commerce) refused the short-lived token Weespas minted for it —
 *  typically because the account's credentials changed since it was minted. The Weespas
 *  session may be perfectly valid: the remedy is a fresh downstream token, not a sign-out. */
export class DownstreamAuthError extends Error {
  readonly status = 401;
  /** `token` is the downstream token that was refused (never shown; compared only). */
  constructor(readonly service: 'commerce', readonly token: string | null = null) {
    super('Your session with this service needs to be renewed.');
    this.name = 'DownstreamAuthError';
  }
}

type DownstreamRenewer = (service: 'commerce', rejectedToken: string | null) => Promise<string | null>;
let downstreamRenewer: DownstreamRenewer | null = null;

/** AuthContext registers how a refused downstream token is renewed (re-minted from the current
 *  Weespas token). Returns an unregister function. */
export function setDownstreamRenewer(fn: DownstreamRenewer): () => void {
  downstreamRenewer = fn;
  return () => {
    if (downstreamRenewer === fn) downstreamRenewer = null;
  };
}

/** A downstream service refused `rejectedToken`: the token to retry with, or null when there is
 *  none (no renewer, renewal refused or failed, or a renewal just happened — no loop). */
export async function renewDownstreamToken(
  service: 'commerce',
  rejectedToken: string | null,
): Promise<string | null> {
  if (!downstreamRenewer) return null;
  try {
    return await downstreamRenewer(service, rejectedToken);
  } catch {
    return null;
  }
}

// Default `credentials: 'include'` so the `weespas_session` cookie survives
// across every API call. Without this, calls that omit `credentials` (the
// browser default is `same-origin`, which drops cookies on cross-origin
// requests) cause the backend SessionMiddleware to mint a fresh session row
// for each request — breaking /analytics/engagement (return_interval ≈ 0,
// avg_usage_minutes = 0). Caller-provided `credentials` still wins.
export async function fetchJson<T>(input: RequestInfo, init?: RequestInit): Promise<T> {
  const response = await fetch(input, { credentials: 'include', ...init });

  if (response.status === 401) {
    // Token expired, invalid or revoked (`session_revoked`) — the Weespas session is dead.
    handleSessionExpired(bearerOf(init));
  }

  if (!response.ok) {
    const errorText = await response.text().catch(() => response.statusText);
    throw new Error(`Request failed: ${response.status} ${response.statusText} - ${errorText}`);
  }

  return response.json() as Promise<T>;
}
