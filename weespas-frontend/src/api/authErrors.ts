// Turning an auth API failure into something safe to show a person.
//
// The auth endpoints answer errors as `{ detail: { code, message, ... } }`; older ones answer
// `{ detail: "text" }`; validation failures (422) answer `{ detail: [{ msg, loc, ... }] }`. The
// previous code did `new Error(err.detail)` on all three, which rendered "[object Object]" for
// the last two. Everything that reaches the screen goes through `parseAuthError` instead, so a
// raw response body, a stack trace or a JSON blob can never be displayed.

export type AuthErrorCode =
  | 'invalid_code'
  | 'rate_limited'
  | 'verification_unavailable'
  | 'registration_unavailable'
  | 'registration_expired'
  | 'phone_verification_required'
  | 'account_deactivated'
  | 'invalid_credentials'
  | 'revocation_not_recorded'
  | 'revocation_outcome_unknown'
  | 'authorization_unavailable'
  | 'validation'
  | 'network'
  | 'unknown';

export class AuthError extends Error {
  readonly status: number;
  readonly code: AuthErrorCode;
  /** Why a 429 was returned: 'locked' | 'cooldown' | 'send_limit' | 'ip_limit' | 'password'. */
  readonly reason?: string;
  /** Seconds until the caller may try again (429). */
  readonly retryAfter?: number;
  readonly remainingAttempts?: number;
  /** Masked phone, only ever sent after a correct password (e.g. "+254•••••678"). */
  readonly phoneHint?: string;

  constructor(
    message: string,
    init: {
      status: number;
      code: AuthErrorCode;
      reason?: string;
      retryAfter?: number;
      remainingAttempts?: number;
      phoneHint?: string;
    },
  ) {
    super(message);
    this.name = 'AuthError';
    this.status = init.status;
    this.code = init.code;
    this.reason = init.reason;
    this.retryAfter = init.retryAfter;
    this.remainingAttempts = init.remainingAttempts;
    this.phoneHint = init.phoneHint;
  }
}

const KNOWN_CODES = new Set<string>([
  'revocation_not_recorded',
  'revocation_outcome_unknown',
  'authorization_unavailable',
  'invalid_code',
  'rate_limited',
  'verification_unavailable',
  'registration_unavailable',
  'registration_expired',
  'phone_verification_required',
  'account_deactivated',
  'invalid_credentials',
]);

const SERVER_FAULT = 'Something went wrong on our side. Please try again in a moment.';
export const NETWORK_FAULT = "We couldn't reach Weespas. Check your connection and try again.";

function positiveInt(value: unknown): number | undefined {
  const n = typeof value === 'string' ? Number.parseInt(value, 10) : value;
  return typeof n === 'number' && Number.isFinite(n) && n > 0 ? Math.ceil(n) : undefined;
}

/** A short human sentence only: no braces, no markup, bounded length. */
function safeText(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const text = value.trim();
  if (!text || text.length > 300 || /[{}<>]/.test(text)) return undefined;
  return text;
}

function validationMessage(detail: unknown[]): string | undefined {
  for (const item of detail) {
    if (item && typeof item === 'object') {
      const msg = safeText((item as { msg?: unknown }).msg);
      // Pydantic prefixes custom validator messages with "Value error, ".
      if (msg) return msg.replace(/^Value error,\s*/i, '');
    }
  }
  return undefined;
}

/** Build an AuthError from a non-OK response. `fallback` is the copy used when the server gave
 *  nothing displayable. Never throws; never returns raw body text. */
export async function parseAuthError(res: Response, fallback: string): Promise<AuthError> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
  const headerRetry = positiveInt(res.headers?.get?.('Retry-After'));

  if (res.status >= 500 && !(detail && typeof detail === 'object' && !Array.isArray(detail))) {
    return new AuthError(SERVER_FAULT, { status: res.status, code: 'unknown' });
  }

  if (Array.isArray(detail)) {
    return new AuthError(validationMessage(detail) ?? 'Please check the details you entered.', {
      status: res.status,
      code: 'validation',
    });
  }

  if (detail && typeof detail === 'object') {
    const d = detail as Record<string, unknown>;
    const code = typeof d.code === 'string' && KNOWN_CODES.has(d.code) ? (d.code as AuthErrorCode) : 'unknown';
    return new AuthError(safeText(d.message) ?? fallback, {
      status: res.status,
      code,
      reason: typeof d.reason === 'string' ? d.reason : undefined,
      retryAfter: positiveInt(d.retry_after) ?? headerRetry,
      remainingAttempts: typeof d.remaining_attempts === 'number' ? d.remaining_attempts : undefined,
      phoneHint: safeText(d.phone_hint),
    });
  }

  return new AuthError(safeText(detail) ?? fallback, {
    status: res.status,
    code: res.status === 429 ? 'rate_limited' : 'unknown',
    retryAfter: headerRetry,
  });
}

/** fetch() rejected (offline, DNS, CORS, server down) — never surface "Failed to fetch". */
export function networkError(): AuthError {
  return new AuthError(NETWORK_FAULT, { status: 0, code: 'network' });
}

/** The message to show for anything thrown by an auth call. */
export function authErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof AuthError) return err.message;
  return fallback;
}
