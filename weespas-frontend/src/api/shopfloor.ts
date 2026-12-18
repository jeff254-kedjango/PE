// The digital shop floor (WP-C12) — client of the Weespas HTTP contract `pe-shop-floor/1`
// (weespas/routers/shopfloor.py). Every call carries the Weespas bearer; a 401 ends the session
// (handleSessionExpired), any other failure is a ShopFloorError carrying the server's `detail.code`.
//
// Nothing here caches: a sync document may carry the body of a 10-second prompt, so responses are
// handed straight to the caller and never put in a query cache, storage or a log line.
import { API_BASE_URL, handleSessionExpired } from './config';

export type SfSide = 'customer' | 'shop';
export type SfVisibility = 'hidden' | 'pseudonymous' | 'named';
export type SfCallState = 'ringing' | 'accepted' | 'connected' | 'ended' | 'missed' | 'declined' | 'failed';
export type SfMessageStatus = 'sent' | 'delivered' | 'read' | 'failed';
export const SF_REPORT_REASONS = ['spam', 'harassment', 'scam', 'inappropriate', 'other'] as const;
export type SfReportReason = (typeof SF_REPORT_REASONS)[number];
export const SF_LIVE_CALL_STATES: readonly SfCallState[] = ['ringing', 'accepted', 'connected'];

export interface SfShop {
  shop_id: string;
  name: string;
  avatar_url: string | null;
  /** true: development / seed data; false: real; null: provenance unknown. */
  development_data: boolean | null;
}

export interface SfSettings {
  presence_visibility: SfVisibility;
  share_phone_with_shops: boolean;
  defaults?: { presence_visibility: SfVisibility; share_phone_with_shops: boolean };
  status?: string;
}

export interface SfCustomerView {
  presence_ref: string;
  label: string;
  avatar: string | null;
  named: boolean;
  present?: boolean;
}

export interface SfConversation {
  id: string;
  shop_id: string;
  state: string;                 // "open" | "ended"
  ended_by: string | null;
  side: SfSide;
  last_seq: number;
  last_message_at: string | null;
  unread: number;
  blocked: boolean;
  shop: SfShop;
  read_seq: number;
  // customer side
  muted?: boolean;
  blocked_by_me?: boolean;
  // shop side
  customer?: SfCustomerView;
  blocked_by_shop?: boolean;
}

export interface SfSender {
  name: string | null;
  role_title: string | null;
  avatar: string | null;
  shop_name?: string | null;
  shop_avatar?: string | null;
}

export interface SfAttachment {
  id: string;
  kind: 'image' | 'audio' | null;
  content_type: string | null;
  size_bytes: number | null;
  duration_ms: number | null;
  available: boolean;
  scan: string;
}

export interface SfMessage {
  id: string;
  seq: number;
  kind: string;                  // text | location | reference | image | audio | call | …
  from: 'customer' | 'shop' | 'system';
  mine: boolean;
  created_at: string | null;
  body: string | null;
  client_id: string | null;
  sender?: SfSender;
  location?: { lat: number; lng: number; accuracy_m: number | null };
  reference?: { kind: string; id: string };
  call_id?: string | null;
  attachment?: SfAttachment;
  failure?: string;
  status: SfMessageStatus | null;
}

export interface SfPrompt {
  id: string;
  shop_id: string;
  state: string;                 // pending | opened | expired | dismissed
  created_at: string | null;
  expires_at: string | null;
  conversation_id: string | null;
  // customer side
  shop?: SfShop;
  sender?: SfSender;
  body?: string | null;
  remaining_ms?: number;
  // member side
  presence_ref?: string;
  customer_label?: string;
}

export interface SfCall {
  id: string;
  conversation_id: string;
  shop_id: string;
  state: SfCallState;
  created_at: string | null;
  ring_expires_at: string | null;
  accepted_at: string | null;
  connected_at: string | null;
  ended_at: string | null;
  ended_by: string | null;
  end_reason: string | null;
  initiated_by: string;
  recording: false;
  answered_by: { name: string | null; role_title: string | null } | null;
  mine?: boolean;
  customer_label?: string;
}

export interface SfCustomerSync {
  server_time: string;
  server_time_ms: number;
  prompts: SfPrompt[];
  conversations: SfConversation[];
  calls: SfCall[];
  settings: SfSettings;
}

export interface SfPresenceEntry extends SfCustomerView {
  conversation_id: string | null;
}

export interface SfShopSync {
  server_time: string;
  shop: SfShop;
  role_title: string | null;
  capabilities: { presence: boolean; conversations: boolean; profile: boolean };
  presence: SfPresenceEntry[];
  conversations: SfConversation[];
  calls: SfCall[];
  prompts: SfPrompt[];
  interim: Record<string, string>;
}

export interface SfCustomerProfile extends SfCustomerView {
  phone_shared: boolean;
  phone: string | null;
  note: string | null;
}

export interface SfHeartbeat {
  shop: SfShop;
  visible_to_shop: boolean;
  presence_visibility: SfVisibility;
  heartbeat_every_s: number;
  expires_in_s: number;
}

export interface SfIceConfig {
  ice_servers: RTCIceServer[];
  relay_configured: boolean;
  recording: false;
  ring_timeout_s: number;
  note: string | null;
}

export interface SfSignal {
  type: 'offer' | 'answer' | 'candidate';
  payload: Record<string, unknown>;
}

export interface SfSignalRead {
  call: SfCall;
  signals: SfSignal[];
  next: number;
}

/** A refusal of the shop-floor API: the HTTP status and the server's `detail.code`. */
export class ShopFloorError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly detail: Record<string, unknown> = {},
  ) {
    super(sfErrorMessage(code, detail));
    this.name = 'ShopFloorError';
  }

  get retryAfter(): number | null {
    const v = this.detail.retry_after;
    return typeof v === 'number' ? v : null;
  }
}

const MESSAGES: Record<string, string> = {
  'rate-limited': 'You are doing that too often.',
  blocked: 'This conversation is blocked.',
  'conversation-ended': 'This conversation has ended. Only the customer can reopen it.',
  'customer-not-present': 'This customer is no longer in the shop.',
  'customer-not-accepting-prompts': 'This customer is not accepting prompts from this shop.',
  'prompt-expired': 'This prompt has expired',
  'location-consent-required': 'Your consent is needed to share a location.',
  'location-invalid': 'That location could not be read.',
  'microphone-consent-required': 'Your consent is needed to use the microphone.',
  'voice-note-too-long': 'That voice note is too long.',
  'call-initiation-gated': 'Calls are started by the customer (staff-initiated calls are not enabled).',
  'call-in-progress': 'You already have a call in progress.',
  'call-not-ringing': 'This call is no longer ringing.',
  'call-not-active': 'This call is no longer active.',
  'not-your-call': 'Another member of staff answered this call.',
  'permission-denied': 'You do not have permission to do that.',
  'customer-only': 'Only the customer can do that.',
  'not-found': 'That could not be found.',
  'not-in-shop': 'Open the shop to start a chat with it.',
  'attachment-unavailable': 'This attachment is not available.',
  'attachment-kind-unknown': 'That kind of file cannot be sent.',
  'attachment-type-not-allowed': 'That kind of file cannot be sent.',
  'attachment-too-large': 'That file is too large.',
  'attachment-empty': 'That file is empty.',
  'attachment-not-an-image': 'That file is not an image.',
  'attachment-not-audio': 'That recording could not be read.',
  'shop-floor-unavailable': 'The shop floor is temporarily unavailable. Please try again.',
  'prompts-unavailable': 'Prompts are temporarily unavailable. Please try again.',
  'shop-authority-unavailable': 'The shop could not be checked right now. Please try again.',
  network: 'Could not reach the server. Check your connection.',
};

/** A short human sentence for a server error code. Never includes message or prompt text. */
export function sfErrorMessage(code: string, detail: Record<string, unknown> = {}): string {
  const base = MESSAGES[code] ?? 'Something went wrong. Please try again.';
  if (code === 'rate-limited' && typeof detail.retry_after === 'number') {
    return `${base} Try again in ${Math.max(1, Math.ceil(detail.retry_after))} s.`;
  }
  return base;
}

/** The sentence to show for anything thrown by this module. */
export function sfMessageOf(err: unknown): string {
  if (err instanceof ShopFloorError) return err.message;
  return sfErrorMessage('network');
}

const enc = encodeURIComponent;

async function failure(response: Response): Promise<ShopFloorError> {
  let detail: Record<string, unknown> = {};
  try {
    const body = await response.json();
    const d = body?.detail;
    if (d && typeof d === 'object' && !Array.isArray(d)) detail = d as Record<string, unknown>;
    else if (typeof d === 'string') detail = { code: d };
  } catch {
    /* no JSON body */
  }
  const code = typeof detail.code === 'string' ? detail.code : `http-${response.status}`;
  return new ShopFloorError(response.status, code, detail);
}

async function send(token: string, path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}/shopfloor${path}`, {
      credentials: 'include',
      cache: 'no-store',
      ...init,
      headers: { Authorization: `Bearer ${token}`, ...(init.headers as Record<string, string> | undefined) },
    });
  } catch {
    throw new ShopFloorError(0, 'network');
  }
  if (response.status === 401) handleSessionExpired(token);
  if (!response.ok) throw await failure(response);
  return response;
}

async function json<T>(token: string, path: string, init?: RequestInit): Promise<T> {
  const response = await send(token, path, init);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const post = <T>(token: string, path: string, body?: unknown): Promise<T> =>
  json<T>(token, path, {
    method: 'POST',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

// ----------------------------- paths -----------------------------

/** The conversation prefix of one side. */
export function conversationBase(side: SfSide, conversationId: string, shopId?: string): string {
  return side === 'customer'
    ? `/me/conversations/${enc(conversationId)}`
    : `/shops/${enc(shopId ?? '')}/conversations/${enc(conversationId)}`;
}

/** The call prefix of one side. */
export function callBase(side: SfSide, callId: string, shopId?: string): string {
  return side === 'customer' ? `/me/calls/${enc(callId)}` : `/shops/${enc(shopId ?? '')}/calls/${enc(callId)}`;
}

// ----------------------------- the customer -----------------------------

export const fetchCustomerSync = (token: string) => json<SfCustomerSync>(token, '/me/sync');

export const fetchSettings = (token: string) => json<SfSettings>(token, '/me/settings');

export const updateSettings = (
  token: string,
  patch: { presence_visibility?: SfVisibility; share_phone_with_shops?: boolean },
) =>
  json<SfSettings>(token, '/me/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });

export const presenceHeartbeat = (token: string, shopId: string) =>
  post<SfHeartbeat>(token, `/shops/${enc(shopId)}/presence/heartbeat`);

/** "I left" — `keepalive` so it survives the page being torn down. Never throws. */
export function presenceLeave(token: string, shopId: string): void {
  try {
    void fetch(`${API_BASE_URL}/shopfloor/shops/${enc(shopId)}/presence/me`, {
      method: 'DELETE',
      credentials: 'include',
      keepalive: true,
      headers: { Authorization: `Bearer ${token}` },
    }).catch(() => undefined);
  } catch {
    /* nothing to do: presence lapses by itself */
  }
}

export const startConversation = (token: string, shopId: string) =>
  post<SfConversation>(token, `/shops/${enc(shopId)}/conversation`);

export const openPrompt = (token: string, promptId: string) =>
  post<{ conversation_id: string; state: string }>(token, `/prompts/${enc(promptId)}/open`);

export const dismissPrompt = (token: string, promptId: string) =>
  post<{ state: string }>(token, `/prompts/${enc(promptId)}/dismiss`);

export const reportPrompt = (token: string, promptId: string, reason: SfReportReason, alsoBlock = true) =>
  post<{ report_id: string; state: string; blocked: boolean }>(token, `/prompts/${enc(promptId)}/report`, {
    reason,
    also_block: alsoBlock,
  });

// ----------------------------- a shop member -----------------------------

export const fetchShopSync = (token: string, shopId: string) =>
  json<SfShopSync>(token, `/shops/${enc(shopId)}/sync`);

export const sendPrompt = (token: string, shopId: string, presenceRef: string, body: string) =>
  post<SfPrompt>(token, `/shops/${enc(shopId)}/prompts`, { presence_ref: presenceRef, body });

export const fetchConversationCustomer = (token: string, shopId: string, conversationId: string) =>
  json<SfCustomerProfile>(token, `${conversationBase('shop', conversationId, shopId)}/customer`);

export const acceptCall = (token: string, shopId: string, callId: string) =>
  post<SfCall>(token, `/shops/${enc(shopId)}/calls/${enc(callId)}/accept`);

export const declineCall = (token: string, shopId: string, callId: string) =>
  post<SfCall>(token, `/shops/${enc(shopId)}/calls/${enc(callId)}/decline`);

// ----------------------------- conversations: both sides (`base` = conversationBase(...)) -----------------------------

export interface SfMessagesPage {
  conversation: SfConversation;
  messages: SfMessage[];
}

export function fetchMessages(token: string, base: string, afterSeq = 0): Promise<SfMessagesPage> {
  return json<SfMessagesPage>(token, `${base}/messages${afterSeq > 0 ? `?after_seq=${afterSeq}` : ''}`);
}

export const sendTextMessage = (token: string, base: string, body: string, clientId: string) =>
  post<SfMessage>(token, `${base}/messages`, { kind: 'text', body, client_id: clientId });

/** `consent: true` is sent only by a caller that has just been given it for THIS message. */
export const sendLocationMessage = (
  token: string,
  base: string,
  position: { lat: number; lng: number; accuracy_m: number | null },
  clientId: string,
) => post<SfMessage>(token, `${base}/messages`, { kind: 'location', ...position, consent: true, client_id: clientId });

export function sendAttachment(
  token: string,
  base: string,
  args: { file: Blob; filename: string; kind: 'image' | 'audio'; durationMs?: number; micConsent?: boolean; clientId: string },
): Promise<SfMessage> {
  const form = new FormData();
  form.append('file', args.file, args.filename);
  form.append('kind', args.kind);
  if (args.durationMs !== undefined) form.append('duration_ms', String(Math.round(args.durationMs)));
  if (args.micConsent) form.append('mic_consent', 'true');
  form.append('client_id', args.clientId);
  return json<SfMessage>(token, `${base}/attachments`, { method: 'POST', body: form });
}

/** The attachment's bytes, fetched WITH the bearer — there is no public URL for one. */
export async function fetchAttachmentBlob(token: string, base: string, attachmentId: string): Promise<Blob> {
  const response = await send(token, `${base}/attachments/${enc(attachmentId)}`);
  return response.blob();
}

export const markRead = (token: string, base: string, seq: number) =>
  post<SfConversation>(token, `${base}/read`, { seq });

export const endConversation = (token: string, base: string) => post<SfConversation>(token, `${base}/end`);
export const blockConversation = (token: string, base: string) => post<SfConversation>(token, `${base}/block`);
export const unblockConversation = (token: string, base: string) => post<SfConversation>(token, `${base}/unblock`);
export const muteConversation = (token: string, base: string) => post<SfConversation>(token, `${base}/mute`);
export const unmuteConversation = (token: string, base: string) => post<SfConversation>(token, `${base}/unmute`);

export const reportConversation = (
  token: string,
  base: string,
  args: { reason: SfReportReason; note?: string; alsoBlock: boolean },
) =>
  post<{ report_id: string; state: string; conversation: SfConversation }>(token, `${base}/report`, {
    reason: args.reason,
    note: args.note?.trim() ? args.note.trim() : null,
    also_block: args.alsoBlock,
  });

// ----------------------------- calls -----------------------------

export const fetchIceConfig = (token: string) => json<SfIceConfig>(token, '/ice-config');

/** Only the customer starts a call. */
export const startCall = (token: string, conversationId: string) =>
  post<SfCall>(token, `${conversationBase('customer', conversationId)}/calls`);

export const callConnected = (token: string, base: string) => post<SfCall>(token, `${base}/connected`);
export const callEnd = (token: string, base: string) => post<SfCall>(token, `${base}/end`);
export const callFailed = (token: string, base: string) => post<SfCall>(token, `${base}/failed`);

export const sendSignal = (token: string, base: string, signal: SfSignal) =>
  post<{ queued: number }>(token, `${base}/signal`, signal);

export const readSignals = (token: string, base: string, after: number) =>
  json<SfSignalRead>(token, `${base}/signal?after=${after}`);

/** A client id the server accepts (`^[A-Za-z0-9_-]+$`, ≤ 64) — makes a retried send idempotent. */
export function newClientId(): string {
  const buf = new Uint8Array(12);
  if (typeof crypto !== 'undefined' && crypto.getRandomValues) crypto.getRandomValues(buf);
  else for (let i = 0; i < buf.length; i++) buf[i] = Math.floor(Math.random() * 256);
  return `c_${Array.from(buf, (b) => b.toString(16).padStart(2, '0')).join('')}`;
}
