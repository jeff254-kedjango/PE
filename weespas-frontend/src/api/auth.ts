// Auth API helpers — `GET /auth/me` and the partial-update PATCH for Phase 0
// of the Profile Architecture. AuthContext owns the bearer token and the
// localStorage cache; React Query (`useMe`) owns the in-memory cache key
// `['auth', 'me']` so every screen that needs fresh user data subscribes to
// the same source of truth without a network round-trip per consumer.
import { API_BASE_URL, fetchJson, handleSessionExpired } from './config';
import { AuthError, networkError, parseAuthError } from './authErrors';
import type { User } from '../types/auth';

export interface UserUpdateRequest {
  name?: string;
  avatar?: string;
  is_public_profile?: boolean;
  // Phase 6 — notification prefs (forward-compatible: backend ignores fields it doesn't know yet).
  notify_inquiries_sms?: boolean;
  notify_inquiries_email?: boolean;
  notify_digest_email?: boolean;
  notify_push?: boolean;
  // Phase 8 — search defaults
  default_radius_km?: number | null;
  preferred_listing_type?: 'rent' | 'sale' | null;
  preferred_categories?: string[] | null;
  language?: 'en' | 'sw' | null;
}

export interface AvatarUploadResponse {
  url: string;
  thumbnail_url: string;
}

const authHeaders = (token: string) => ({
  Authorization: `Bearer ${token}`,
});

export async function fetchMe(token: string): Promise<User> {
  return fetchJson<User>(`${API_BASE_URL}/auth/me`, {
    headers: authHeaders(token),
  });
}

export async function updateMe(
  token: string,
  patch: UserUpdateRequest,
): Promise<User> {
  return fetchJson<User>(`${API_BASE_URL}/auth/me`, {
    method: 'PATCH',
    headers: {
      ...authHeaders(token),
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(patch),
  });
}

/** Update the authenticated agent's bio. Writes to agents.bio on the
 *  backend (not users — that's a different table). Backend rejects with
 *  403 when the caller has no agent_id. Empty string clears the bio. */
export async function updateBio(token: string, bio: string): Promise<{ bio: string }> {
  return fetchJson<{ bio: string }>(`${API_BASE_URL}/me/bio`, {
    method: 'PATCH',
    headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ bio }),
  });
}

/** Upload a new avatar. Returns the URL to PATCH onto /auth/me. The
 *  backend writes the URL to users.avatar synchronously and serves the
 *  file under /uploads/avatars/. */
export async function uploadAvatar(
  token: string,
  file: File,
): Promise<AvatarUploadResponse> {
  const form = new FormData();
  form.append('file', file);
  // Note: do NOT set Content-Type — the browser appends the multipart
  // boundary automatically. Setting it manually corrupts the request body.
  return fetchJson<AvatarUploadResponse>(`${API_BASE_URL}/me/avatar`, {
    method: 'POST',
    headers: authHeaders(token),
    body: form,
  });
}

// ────────────────────────────────────────────────────────────────────
// Phase 4 — hidden listings
// ────────────────────────────────────────────────────────────────────
export interface HiddenListingItem {
  property_id: string;
  title?: string | null;
  price?: number | null;
  city?: string | null;
  main_image_url?: string | null;
  listing_type?: string | null;
  dismissed_at?: string | null;
}

export async function fetchHiddenListings(token: string): Promise<HiddenListingItem[]> {
  return fetchJson<HiddenListingItem[]>(`${API_BASE_URL}/me/dismissals`, {
    headers: authHeaders(token),
  });
}

export async function unhideAllDismissals(token: string): Promise<void> {
  const res = await fetch(`${API_BASE_URL}/me/dismissals`, {
    method: 'DELETE',
    headers: authHeaders(token),
    credentials: 'include',
  });
  if (res.status === 401) handleSessionExpired(token);
  if (!res.ok) throw new Error(`unhide-all failed: ${res.status}`);
}

// ────────────────────────────────────────────────────────────────────
// Phase 5 — active sessions
// ────────────────────────────────────────────────────────────────────
export interface ActiveSessionItem {
  id: string;
  user_agent?: string | null;
  ip_address?: string | null;
  geo_city?: string | null;
  geo_county?: string | null;
  last_seen_at?: string | null;
  created_at?: string | null;
  is_current: boolean;
  /** Always "active": a signed-out device is refused everywhere at once and leaves the list. */
  state?: 'active';
}

/** Where a device sign-out stands (DELETE / GET /me/sessions/{id}[/revocation]). "revoked" is
 *  only ever reported once the revocation has COMMITTED — from that instant Weespas, Trade
 *  (commerce) and the risk map (InSAR) all refuse the device; there is no "in progress" state.
 *  `propagation` is "complete" for a revoked device (kept for compatibility). */
export interface SessionRevocation {
  status: 'revoked' | 'active';
  propagation?: 'complete' | null;
  message: string;
}

export async function fetchSessions(token: string): Promise<ActiveSessionItem[]> {
  return fetchJson<ActiveSessionItem[]>(`${API_BASE_URL}/me/sessions`, {
    headers: authHeaders(token),
  });
}

/** Signs ONE device out, server-side: that device's tokens — and the commerce / InSAR
 *  tokens minted from them — stop working everywhere. Resolves ONLY when the server reports
 *  the device revoked (200: committed, refused by every service). Rejects with a readable
 *  AuthError otherwise: 503 revocation_not_recorded (nothing changed), 503
 *  authorization_unavailable (could not be checked), a network error, or 404 (not yours).
 *  When the server could not tell whether its commit landed (503 revocation_outcome_unknown)
 *  the state is re-read once and reported as it is — revoked or not, never guessed. Safe to
 *  repeat. */
export async function revokeSession(token: string, id: string): Promise<SessionRevocation> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}/me/sessions/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      headers: authHeaders(token),
      credentials: 'include',
    });
  } catch {
    throw networkError();
  }
  if (res.status === 401) handleSessionExpired(token);
  if (res.status === 404) {
    throw new AuthError('That device is no longer signed in.', { status: 404, code: 'unknown' });
  }
  if (!res.ok) {
    const err = await parseAuthError(res, "Couldn't sign out that device. Please try again.");
    if (err.code === 'revocation_outcome_unknown') {
      // The server may have committed it: ask what the database says now.
      try {
        const now = await getSessionRevocation(token, id);
        if (now.status === 'revoked') return now;
      } catch {
        /* still unknown: report the original error */
      }
    }
    throw err;
  }
  const body = (await res.json()) as SessionRevocation;
  if (body.status !== 'revoked') {
    throw new AuthError("Couldn't confirm that device was signed out. Please try again.",
      { status: res.status, code: 'unknown' });
  }
  return body;
}

/** Re-read a sign-out's state (read-only). */
export async function getSessionRevocation(token: string, id: string): Promise<SessionRevocation> {
  return fetchJson<SessionRevocation>(
    `${API_BASE_URL}/me/sessions/${encodeURIComponent(id)}/revocation`,
    { headers: authHeaders(token) },
  );
}

/** The device session (`sid` claim) a token belongs to — read, not verified (the server
 *  verifies every use); only used to address this device's own session. */
export function sessionIdOf(token: string | null): string | null {
  try {
    const part = (token ?? '').split('.')[1];
    if (!part) return null;
    const json = JSON.parse(atob(part.replace(/-/g, '+').replace(/_/g, '/')));
    return typeof json.sid === 'string' ? json.sid : null;
  } catch {
    return null;
  }
}

/** Signs out every other device. The server revokes ALL earlier tokens — this one
 *  included — and returns a fresh token for this device, which the caller must adopt. */
export async function revokeAllOtherSessions(
  token: string,
): Promise<{ ok: true; token: string }> {
  const res = await fetch(`${API_BASE_URL}/me/sessions`, {
    method: 'DELETE',
    headers: authHeaders(token),
    credentials: 'include',
  });
  if (res.status === 401) handleSessionExpired(token);
  if (!res.ok) throw await parseAuthError(res, 'Could not sign out your other devices. Please try again.');
  return res.json() as Promise<{ ok: true; token: string }>;
}

// ────────────────────────────────────────────────────────────────────
// Phase 7 — change password + delete account
// ────────────────────────────────────────────────────────────────────
export async function changePassword(
  token: string,
  oldPassword: string,
  newPassword: string,
): Promise<{ ok: true; token: string }> {
  // The change revokes every earlier token (this one too); adopt the returned one.
  //
  // Not fetchJson: the backend answers a WRONG OLD PASSWORD with 401 too, and treating that
  // as a dead session would sign the user out for a typo. On a 401 we ask /auth/me whether
  // this session is still good: if it is, the password was wrong and nothing was revoked.
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}/auth/change-password`, {
      method: 'POST',
      credentials: 'include',
      headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    });
  } catch {
    throw networkError();
  }
  if (res.status === 401) {
    let sessionOk = false;
    try {
      const me = await fetch(`${API_BASE_URL}/auth/me`, {
        headers: authHeaders(token),
        credentials: 'include',
      });
      sessionOk = me.ok;
    } catch {
      throw networkError();
    }
    if (!sessionOk) handleSessionExpired(token);
    throw new AuthError('Your current password is incorrect.', { status: 401, code: 'invalid_credentials' });
  }
  if (!res.ok) {
    throw await parseAuthError(res, 'Could not change password. Please try again.');
  }
  return res.json() as Promise<{ ok: true; token: string }>;
}

export async function requestSelfDeletion(
  token: string,
  reason: string,
): Promise<{ id: string; status: string; created_at: string }> {
  return fetchJson(`${API_BASE_URL}/me/deletion-request`, {
    method: 'POST',
    headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason }),
  });
}

// ────────────────────────────────────────────────────────────────────
// Phase 9 — phone / email change (OTP-gated)
//
// These four go through `codeRequest` rather than `fetchJson`: the endpoints answer rate
// limits (429), wrong codes (400) and "temporarily unavailable" (503) with a structured
// {code, message}, and `fetchJson` would surface that as "Request failed: 429 … {raw JSON}".
// `parseAuthError` turns it into the sentence the server wrote for the user.
// ────────────────────────────────────────────────────────────────────
async function codeRequest<T>(url: string, token: string, body: unknown, fallback: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } catch {
    throw networkError();
  }
  if (response.status === 401) {
    // Same contract as fetchJson: the session itself is no longer valid.
    handleSessionExpired(token);
  }
  if (!response.ok) {
    throw await parseAuthError(response, fallback);
  }
  return response.json() as Promise<T>;
}

/** Re-authenticates with the current password (required when the account has one). When
 *  the account has no password the server texts a code to the CURRENT phone instead and
 *  says so with `current_phone_code_sent` — pass that code to `confirmPhoneChange`. */
export async function startPhoneChange(token: string, newPhone: string, currentPassword?: string) {
  return codeRequest<{ ok: true; expires_in: number; current_phone_code_sent: boolean }>(
    `${API_BASE_URL}/me/phone/start-change`,
    token,
    { new_phone: newPhone, ...(currentPassword ? { current_password: currentPassword } : {}) },
    'Could not start the phone change. Please try again.',
  );
}

/** On success every earlier token is revoked; the response carries this device's fresh one. */
export async function confirmPhoneChange(token: string, otp: string, currentOtp?: string) {
  return codeRequest<User & { token: string }>(
    `${API_BASE_URL}/me/phone/confirm`,
    token,
    { otp, ...(currentOtp ? { current_otp: currentOtp } : {}) },
    "We couldn't verify that code. Please try again.",
  );
}

export async function startEmailChange(token: string, newEmail: string) {
  return codeRequest<{ ok: true; expires_in: number }>(
    `${API_BASE_URL}/me/email/start-change`,
    token,
    { new_email: newEmail },
    'Could not start the email change. Please try again.',
  );
}

export async function confirmEmailChange(token: string, otp: string) {
  return codeRequest<User>(
    `${API_BASE_URL}/me/email/confirm`,
    token,
    { otp },
    "We couldn't verify that code. Please try again.",
  );
}
