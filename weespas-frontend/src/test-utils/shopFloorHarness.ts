// Test doubles for the digital shop floor (WP-C12): a fetch router keyed by "METHOD /path" under
// /api/v1/shopfloor, and fakes of the browser APIs the UI touches only after consent
// (geolocation, getUserMedia, MediaRecorder, RTCPeerConnection).
import { vi } from 'vitest';
import type { SfCall, SfConversation, SfCustomerSync, SfMessage, SfSettings, SfShopSync } from '../api/shopfloor';

export interface SfRecorded {
  method: string;
  path: string;                       // relative to /shopfloor, without the query
  query: URLSearchParams;
  body: any;                          // parsed JSON, a FormData, or undefined
  headers: Record<string, string>;
}

export interface SfReply {
  status?: number;
  body?: unknown;
  blob?: Blob;
}

type Handler = SfReply | ((call: SfRecorded) => SfReply | Promise<SfReply>);

function response(reply: SfReply) {
  const status = reply.status ?? 200;
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: String(status),
    json: async () => reply.body,
    text: async () => JSON.stringify(reply.body ?? ''),
    blob: async () => reply.blob ?? new Blob(['x']),
  };
}

/** Replace global fetch. Unlisted routes answer 404 `not-found`. Returns the recorded calls. */
export function mockShopFloorApi(handlers: Record<string, Handler>) {
  const calls: SfRecorded[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    const rest = url.replace(/^.*?\/shopfloor/, '');
    const [path, qs = ''] = rest.split('?');
    const method = (init?.method ?? 'GET').toUpperCase();
    let body: any;
    if (init?.body instanceof FormData) body = init.body;
    else if (typeof init?.body === 'string') body = JSON.parse(init.body);
    const call: SfRecorded = { method, path, query: new URLSearchParams(qs), body, headers: (init?.headers ?? {}) as Record<string, string> };
    calls.push(call);
    const handler = handlers[`${method} ${path}`];
    if (handler === undefined) return response({ status: 404, body: { detail: { code: 'not-found' } } });
    return response(typeof handler === 'function' ? await handler(call) : handler);
  });
  vi.stubGlobal('fetch', fetchMock);
  const of = (method: string, path: string) => calls.filter((c) => c.method === method && c.path === path);
  return { calls, fetchMock, of };
}

export const problem = (status: number, code: string, extra: Record<string, unknown> = {}): SfReply => ({
  status,
  body: { detail: { code, ...extra } },
});

// ----------------------------- documents -----------------------------

export const SHOP = { shop_id: 'shop-1', name: 'Mama Mboga', avatar_url: null, development_data: true as boolean | null };

export const settings = (over: Partial<SfSettings> = {}): SfSettings => ({
  presence_visibility: 'pseudonymous',
  share_phone_with_shops: false,
  defaults: { presence_visibility: 'pseudonymous', share_phone_with_shops: false },
  status: 'interim defaults',
  ...over,
});

export const conversation = (over: Partial<SfConversation> = {}): SfConversation => ({
  id: 'conv-1',
  shop_id: SHOP.shop_id,
  state: 'open',
  ended_by: null,
  side: 'customer',
  last_seq: 0,
  last_message_at: null,
  unread: 0,
  blocked: false,
  shop: { ...SHOP },
  read_seq: 0,
  muted: false,
  blocked_by_me: false,
  ...over,
});

export const shopConversation = (over: Partial<SfConversation> = {}): SfConversation => ({
  ...conversation({ side: 'shop' }),
  muted: undefined,
  blocked_by_me: undefined,
  customer: { presence_ref: 'ref-aaaaaaaa', label: 'Visitor 4F2A', avatar: null, named: false, present: true },
  blocked_by_shop: false,
  ...over,
});

let seq = 0;
export const message = (over: Partial<SfMessage> = {}): SfMessage => {
  seq += 1;
  return {
    id: `m-${seq}`,
    seq,
    kind: 'text',
    from: 'customer',
    mine: true,
    created_at: '2026-12-17T10:00:00+00:00',
    body: `message ${seq}`,
    client_id: null,
    status: 'sent',
    ...over,
  };
};

export const shopMessage = (over: Partial<SfMessage> = {}): SfMessage =>
  message({
    from: 'shop',
    mine: false,
    status: null,
    sender: { name: 'Wanjiru K.', role_title: 'Shop assistant', avatar: null, shop_name: SHOP.name, shop_avatar: null },
    ...over,
  });

export const customerSync = (over: Partial<SfCustomerSync> = {}): SfCustomerSync => ({
  server_time: '2026-12-17T10:00:00+00:00',
  server_time_ms: 1797501600000,
  prompts: [],
  conversations: [],
  calls: [],
  settings: settings(),
  ...over,
});

export const shopSync = (over: Partial<SfShopSync> = {}): SfShopSync => ({
  server_time: '2026-12-17T10:00:00+00:00',
  shop: { ...SHOP },
  role_title: 'Shop assistant',
  capabilities: { presence: true, conversations: true, profile: true },
  presence: [],
  conversations: [],
  calls: [],
  prompts: [],
  interim: { staff_initiated_calls: 'gated (OD-37 open)', offline_prompts: 'not queued (OD-35 open)' },
  ...over,
});

export const callDoc = (over: Partial<SfCall> = {}): SfCall => ({
  id: 'call-1',
  conversation_id: 'conv-1',
  shop_id: SHOP.shop_id,
  state: 'ringing',
  created_at: '2026-12-17T10:00:00+00:00',
  ring_expires_at: '2026-12-17T10:00:30+00:00',
  accepted_at: null,
  connected_at: null,
  ended_at: null,
  ended_by: null,
  end_reason: null,
  initiated_by: 'customer',
  recording: false,
  answered_by: null,
  ...over,
});

// ----------------------------- browser fakes -----------------------------

export class FakeTrack {
  kind = 'audio';
  enabled = true;
  readyState: 'live' | 'ended' = 'live';
  stop = vi.fn(() => {
    this.readyState = 'ended';
  });
}

export class FakeStream {
  tracks = [new FakeTrack()];
  getTracks() {
    return this.tracks;
  }
  getAudioTracks() {
    return this.tracks;
  }
}

/** navigator.mediaDevices.getUserMedia → a FakeStream. Returns the spy and the streams it handed out. */
export function mockMicrophone() {
  const streams: FakeStream[] = [];
  const getUserMedia = vi.fn(async () => {
    const stream = new FakeStream();
    streams.push(stream);
    return stream as unknown as MediaStream;
  });
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia } });
  return { getUserMedia, streams };
}

/** navigator.geolocation with a getCurrentPosition the test resolves by hand. */
export function mockGeolocation() {
  const pending: Array<{ ok: PositionCallback; fail: PositionErrorCallback | null | undefined }> = [];
  const getCurrentPosition = vi.fn((ok: PositionCallback, fail?: PositionErrorCallback | null) => {
    pending.push({ ok, fail });
  });
  Object.defineProperty(navigator, 'geolocation', { configurable: true, value: { getCurrentPosition } });
  const resolve = (lat = -1.2921, lng = 36.8219, accuracy = 12) => {
    const next = pending.shift();
    next?.ok({ coords: { latitude: lat, longitude: lng, accuracy }, timestamp: 0 } as unknown as GeolocationPosition);
  };
  const reject = () => {
    const next = pending.shift();
    next?.fail?.({ code: 1, message: 'denied' } as GeolocationPositionError);
  };
  return { getCurrentPosition, resolve, reject };
}

export class FakeMediaRecorder {
  static instances: FakeMediaRecorder[] = [];
  static isTypeSupported = vi.fn((type: string) => type === 'audio/webm;codecs=opus' || type === 'audio/webm');
  state: 'inactive' | 'recording' = 'inactive';
  mimeType: string;
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  constructor(public stream: MediaStream, options?: { mimeType?: string }) {
    this.mimeType = options?.mimeType ?? 'audio/webm';
    FakeMediaRecorder.instances.push(this);
  }
  start() {
    this.state = 'recording';
  }
  stop() {
    this.state = 'inactive';
    this.ondataavailable?.({ data: new Blob(['voice'], { type: 'audio/webm' }) });
    this.onstop?.();
  }
}

export function mockMediaRecorder() {
  FakeMediaRecorder.instances = [];
  vi.stubGlobal('MediaRecorder', FakeMediaRecorder);
  return FakeMediaRecorder;
}

export class FakePeerConnection {
  static instances: FakePeerConnection[] = [];
  connectionState = 'new';
  onicecandidate: ((e: { candidate: { toJSON(): unknown } | null }) => void) | null = null;
  ontrack: ((e: unknown) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  addTrack = vi.fn();
  createOffer = vi.fn(async () => ({ type: 'offer', sdp: 'offer-sdp' }));
  createAnswer = vi.fn(async () => ({ type: 'answer', sdp: 'answer-sdp' }));
  setLocalDescription = vi.fn(async () => undefined);
  setRemoteDescription = vi.fn(async () => undefined);
  addIceCandidate = vi.fn(async () => undefined);
  close = vi.fn(() => {
    this.connectionState = 'closed';
  });
  constructor(public config?: RTCConfiguration) {
    FakePeerConnection.instances.push(this);
  }
  /** The browser reports a connection state. */
  become(state: string) {
    this.connectionState = state;
    this.onconnectionstatechange?.();
  }
  emitCandidate(candidate: Record<string, unknown>) {
    this.onicecandidate?.({ candidate: { toJSON: () => candidate } });
  }
}

export function mockPeerConnection() {
  FakePeerConnection.instances = [];
  vi.stubGlobal('RTCPeerConnection', FakePeerConnection);
  return FakePeerConnection;
}
