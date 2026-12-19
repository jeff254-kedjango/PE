// Platform memos API client — short notices Weespas staff send to every signed-in user.
//
// Mirrors src/api/notifications.ts: `fetchJson` + Bearer header. The read and the dismiss are scoped
// server-side to the caller (weespas/routers/memos.py); the admin calls need the staff or admin role
// (403 otherwise).
import { fetchJson, API_BASE_URL, handleSessionExpired } from './config';

const authHeaders = (token: string) => ({ Authorization: `Bearer ${token}` });

export type MemoSeverity = 'info' | 'important' | 'critical';
/** `workspace`: only on the business workspace (POS / operations page). `everywhere`: app-wide. */
export type MemoPlacement = 'workspace' | 'everywhere';

export interface Memo {
  id: string;
  title: string;
  body: string;
  severity: MemoSeverity;
  placement: MemoPlacement;
  link_url: string | null;    // a relative path ("/…") or an https URL
  link_label: string | null;
  starts_at: string;          // ISO timestamp (UTC)
  ends_at: string | null;
}

export type MemoStatus = 'scheduled' | 'active' | 'ended' | 'withdrawn';

/** A memo as staff see it in the admin list. */
export interface AdminMemo extends Memo {
  created_by: string | null;
  created_at: string | null;
  withdrawn_at: string | null;
  status: MemoStatus;
}

export interface MemoCreatePayload {
  title: string;                    // 1–120 characters
  body: string;                     // 1–1000 characters
  severity?: MemoSeverity;          // default 'info'
  placement?: MemoPlacement;        // default 'everywhere'
  link_url?: string | null;
  link_label?: string | null;       // needs link_url
  starts_at?: string | null;        // ISO; default: now
  ends_at?: string | null;          // ISO; must be later than starts_at; default: until withdrawn
}

/** The caller's active memos for one placement (newest first, at most five). */
export async function listMemos(token: string, placement: MemoPlacement): Promise<Memo[]> {
  const qs = new URLSearchParams({ placement });
  return fetchJson<Memo[]>(`${API_BASE_URL}/memos?${qs}`, { headers: authHeaders(token) });
}

/** Close a memo for the caller (204; idempotent). */
export async function dismissMemo(token: string, id: string): Promise<void> {
  const res = await fetch(`${API_BASE_URL}/memos/${encodeURIComponent(id)}/dismiss`, {
    method: 'POST',
    credentials: 'include',
    headers: authHeaders(token),
  });
  if (res.status === 401) handleSessionExpired(token);
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`Request failed: ${res.status} ${res.statusText} - ${text}`);
  }
}

// ---- staff / admin ------------------------------------------------------------------------------

export async function createMemo(token: string, payload: MemoCreatePayload): Promise<AdminMemo> {
  return fetchJson<AdminMemo>(`${API_BASE_URL}/admin/memos`, {
    method: 'POST',
    headers: { ...authHeaders(token), 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

/** Every memo, withdrawn ones included, newest created first. */
export async function listAllMemos(token: string, opts?: { limit?: number }): Promise<AdminMemo[]> {
  const qs = opts?.limit ? `?${new URLSearchParams({ limit: String(opts.limit) })}` : '';
  return fetchJson<AdminMemo[]>(`${API_BASE_URL}/admin/memos${qs}`, { headers: authHeaders(token) });
}

/** Withdraw a memo (idempotent): it stops showing for everyone. */
export async function withdrawMemo(token: string, id: string): Promise<AdminMemo> {
  return fetchJson<AdminMemo>(`${API_BASE_URL}/admin/memos/${encodeURIComponent(id)}/withdraw`, {
    method: 'POST',
    headers: authHeaders(token),
  });
}
