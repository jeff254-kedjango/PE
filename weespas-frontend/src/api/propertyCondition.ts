// Building condition and BIM of a property, for its OWNER (M12) — the client of
// weespas/routers/property_condition.py.
//
// The backend is the only authority: it decides who the owner is, which building the listing is linked to,
// what an assertion may say and whether an IFC file is inside the supported profile. This module only
// carries requests and answers. Two things differ from the plain `fetchJson` of ./config:
//   * errors keep their HTTP status and the backend's `{code, message}` (ConditionApiError), because the
//     screens show the server's own words (409 not linked, 422 the reason, 503 not configured …);
//   * the IFC upload answers 422 WITH a meaningful body (rejected / quarantined + reasons): that is an
//     outcome to display, so `uploadBim` returns `{status, body}` for it instead of throwing.
// A 401 still goes through the one session-expired path of ./config.
import { API_BASE_URL, handleSessionExpired } from './config';

// ── shapes ───────────────────────────────────────────────────────────────────────────────────────────

export interface Provenance {
  state: string;                 // 'present' | 'PROVENANCE MISSING'
  present: boolean;
  source_id?: string | null;
  source_name?: string | null;
  source_version?: string | null;
  method?: string | null;
  review_state?: string | null;
  access_class?: string | null;
  recorded_at?: string | null;
  limitations?: string[];
}

export interface AssertionSubmissionRef {
  submission_uid: string;
  submitted_by_caller: boolean;
  basis: string;
  evidence_items: number;
  submitted_at: string | null;
  development_data?: boolean;
}

export type ConditionValue = string | number | boolean | null;

export interface Assertion {
  assertion_uid: string;
  attribute: string;
  value: ConditionValue;
  unit: string | null;
  confidence: number | null;
  /** 'unknown' when confidence is null — never a number the source did not state. */
  confidence_label: string;
  evidence_state: string;
  evidence_state_label: string;
  verified: boolean;
  source_category: string;
  source_category_label: string;
  origin_class: string | null;
  precedence_tier: number | null;
  valid_from: string | null;
  valid_to: string | null;
  recorded_at: string | null;
  superseded_at: string | null;
  live?: boolean;
  provenance: Provenance;
  provenance_state: string;
  limitations: string[];
  submission: AssertionSubmissionRef | null;
}

export type ValueKind = 'integer' | 'number' | 'category' | 'date';

export interface AttributeView {
  attribute: string;
  label: string;
  unit: string | null;
  value_kind: ValueKind;
  allowed_values: string[] | null;
  data_class: string;
  owner_submittable: boolean;
  note: string | null;
  state: 'recorded' | 'not_recorded';
  current: Assertion | null;
  has_conflict: boolean;
  conflicts: Assertion[];
  history?: Assertion[];
}

export interface EvidenceItem {
  ref?: string;
  sha256: string;
  bytes: number;
  media_type: string;
  kind?: string;
}

export interface ConditionSubmission {
  submission_uid: string;
  submitted_by_caller: boolean;
  basis: string;
  statement: string | null;
  evidence: EvidenceItem[];
  submitted_at: string | null;
  development_data?: boolean;
}

export interface BuildingRef {
  eligible?: boolean;
  environment?: string;
  development_data?: boolean;
  origin_class?: string | null;
  reasons?: string[];
}

export interface NotLinked {
  code: string;
  message: string;
}

export interface ConditionNotLinked {
  property_id: string;
  linked: false;
  link_status: string;
  not_linked: NotLinked;
  configured: boolean;
}

export interface InsarNotice {
  state: 'no_linked_measurement' | 'synthetic_only' | 'measured' | string;
  detail?: string | null;
  dependency?: string | null;
  rule?: string | null;
}

export interface ConditionLinked {
  property_id: string;
  linked: true;
  link_status: string;
  contract?: string;
  wsp_id: string;
  scope?: string;
  building?: BuildingRef;
  development_data: boolean;
  development_label: string | null;
  development_note: string | null;
  disclaimer: string;
  precedence?: { tier: number; name: string; rule: string }[];
  recency_rule?: string;
  professional_verification?: { available: boolean; reason?: string };
  unknown_confidence?: string;
  provenance_missing_label?: string;
  remote_sensing?: { insar?: InsarNotice };
  attributes: AttributeView[];
  submissions: ConditionSubmission[];
  audited?: boolean;
  note?: string | null;
}

export type ConditionResponse = ConditionNotLinked | ConditionLinked;

export const BASES = ['owner_knowledge', 'document', 'photograph', 'professional_report_unverified'] as const;
export type Basis = (typeof BASES)[number];

export interface AssertionInput {
  attribute: string;
  value: string | number;
  unit: string | null;
  confidence?: number;
  valid_from?: string;
  valid_to?: string;
  supersedes?: string;
}

export interface SubmissionPayload {
  basis: Basis;
  statement?: string;
  assertions: AssertionInput[];
}

export interface SubmissionResult {
  property_id: string;
  wsp_id?: string;
  submission: { submission_uid: string; replay: boolean; assertions: { assertion_uid: string; attribute: string }[] };
  evidence_state: string;
  evidence_state_label: string;
  verified: boolean;
  development_data?: boolean;
  development_label?: string | null;
  disclaimer?: string;
  evidence?: EvidenceItem[];
}

export interface BimReason {
  code: string;
  message: string;
}

export type BimStatus = 'accepted' | 'rejected' | 'quarantined' | 'withdrawn';

export interface BimFacts {
  schema?: string;
  storeys?: number | unknown[];
  element_counts?: Record<string, number>;
  exterior_elements?: number;
  interior_elements?: number;
  triangle_count?: number;
  [key: string]: unknown;
}

export interface BimProvenance {
  state?: string;
  source_id?: string | null;
  source_name?: string | null;
  method?: string | null;
  limitations?: string[];
  processing_run?: {
    tool?: string;
    tool_version?: string;
    config_id?: string;
    inputs?: { role: string; sha256: string; bytes: number }[];
  } | null;
}

export interface BimProduct {
  product_uid: string;
  status: BimStatus | string;
  reasons: BimReason[];
  ifc_sha256: string | null;
  ifc_bytes: number | null;
  profile?: string | null;
  converter?: string | null;
  converter_version?: string | null;
  facts?: BimFacts | null;
  recorded_at: string | null;
  submitted_by_caller?: boolean;
  current: boolean;
  published: boolean;
  original_retained?: boolean;
  development_data?: boolean;
  provenance?: BimProvenance | null;
}

export interface BimNotLinked extends Omit<ConditionNotLinked, 'configured'> {
  configured?: boolean;
  max_bytes: number;
}

export interface BimLinked {
  property_id: string;
  linked: true;
  max_bytes: number;
  building?: BuildingRef;
  development_data?: boolean;
  development_label?: string | null;
  disclaimer?: string;
  contract?: string;
  current_product_uid: string | null;
  current: BimProduct | null;
  products: BimProduct[];
  access?: string;
  note?: string | null;
  configured?: boolean;
}

export type BimResponse = BimNotLinked | BimLinked;

export interface BimProfileResponse {
  profile: Record<string, unknown>;
  max_bytes?: number;
  configured?: boolean;
  note?: string | null;
}

/** The answer to an IFC upload: accepted (201 / 200 replay) or — with HTTP 422 — rejected / quarantined. */
export interface BimUploadBody {
  property_id?: string;
  product_uid?: string | null;
  status: BimStatus | string;
  replay?: boolean;
  reasons: BimReason[];
  facts?: BimFacts | null;
  published: boolean;
  original_retained?: boolean;
  development_data?: boolean;
  development_label?: string | null;
  limitations?: string[];
  disclaimer?: string;
}

export interface BimUploadOutcome {
  /** 201 accepted · 200 the same file was already the current model · 422 rejected / quarantined */
  status: number;
  body: BimUploadBody;
}

export interface BimWithdrawal {
  property_id?: string;
  status: string;
  withdrawn_product_uid: string;
  note?: string | null;
}

// ── errors ───────────────────────────────────────────────────────────────────────────────────────────

/** A refusal or failure of a condition / BIM request: the HTTP status (0 = the server was not reached),
 *  the backend's code when it gave one, and its message. */
export class ConditionApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | null,
    message: string,
    readonly details?: unknown,
  ) {
    super(message);
    this.name = 'ConditionApiError';
  }
}

const FALLBACK: Record<number, string> = {
  0: "We couldn't reach Weespas. Check your connection and try again.",
  403: 'Only the owner of this listing can see or change its building condition records.',
  404: 'This listing was not found.',
  409: 'This cannot be done in the current state of the listing.',
  413: 'The file is too large.',
  415: 'This file type is not supported.',
  422: 'The server did not accept this input.',
  429: 'Too many requests. Please wait a moment and try again.',
  503: 'Building condition records are not available right now.',
};

/** FastAPI `{detail}`: a string, `{code, message, details?}`, or the validation list `[{msg, loc}]`. */
export function errorFromBody(status: number, body: unknown): ConditionApiError {
  const fallback = FALLBACK[status] ?? `The request failed (${status}).`;
  const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
  if (typeof detail === 'string' && detail.trim()) return new ConditionApiError(status, null, detail);
  if (Array.isArray(detail)) {
    const text = detail
      .map((d) => (d && typeof d === 'object' && typeof (d as { msg?: unknown }).msg === 'string' ? (d as { msg: string }).msg : ''))
      .filter(Boolean)
      .join('; ');
    return new ConditionApiError(status, 'invalid_input', text || fallback, detail);
  }
  if (detail && typeof detail === 'object') {
    const d = detail as { code?: unknown; message?: unknown; details?: unknown };
    return new ConditionApiError(
      status,
      typeof d.code === 'string' ? d.code : null,
      typeof d.message === 'string' && d.message.trim() ? d.message : fallback,
      d.details,
    );
  }
  return new ConditionApiError(status, null, fallback);
}

const isBimOutcome = (body: unknown): body is BimUploadBody =>
  !!body && typeof body === 'object'
  && typeof (body as { status?: unknown }).status === 'string'
  && Array.isArray((body as { reasons?: unknown }).reasons);

// ── transport ────────────────────────────────────────────────────────────────────────────────────────

async function send(token: string, path: string, init: RequestInit = {}): Promise<{ status: number; body: unknown }> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      credentials: 'include',
      ...init,
      headers: { Authorization: `Bearer ${token}` },   // never a Content-Type: the browser sets the multipart boundary
    });
  } catch {
    throw new ConditionApiError(0, 'network', FALLBACK[0]);
  }
  if (response.status === 401) handleSessionExpired(token);
  const body: unknown = await response.json().catch(() => null);
  return { status: response.status, body };
}

async function request<T>(token: string, path: string, init?: RequestInit): Promise<T> {
  const { status, body } = await send(token, path, init);
  if (status < 200 || status >= 300) throw errorFromBody(status, body);
  return body as T;
}

const base = (propertyId: string) => `/properties/${encodeURIComponent(propertyId)}`;

// ── routes ───────────────────────────────────────────────────────────────────────────────────────────

export const getCondition = (token: string, propertyId: string) =>
  request<ConditionResponse>(token, `${base(propertyId)}/condition`);

/** multipart: `payload` (the JSON document) + one `files` part per evidence file. */
export function buildSubmissionForm(payload: SubmissionPayload, files: File[]): FormData {
  const form = new FormData();
  form.append('payload', JSON.stringify(payload));
  for (const file of files) form.append('files', file, file.name);
  return form;
}

export const submitAssertions = (token: string, propertyId: string, payload: SubmissionPayload, files: File[]) =>
  request<SubmissionResult>(token, `${base(propertyId)}/condition/assertions`, {
    method: 'POST',
    body: buildSubmissionForm(payload, files),
  });

export const getBim = (token: string, propertyId: string) =>
  request<BimResponse>(token, `${base(propertyId)}/bim`);

export const getBimProfile = (token: string, propertyId: string) =>
  request<BimProfileResponse>(token, `${base(propertyId)}/bim/profile`);

/** Upload an IFC file. Resolves for 201 / 200 and for a 422 that carries the rejected / quarantined
 *  outcome; every other answer (and a 422 without that body) throws ConditionApiError. */
export async function uploadBim(token: string, propertyId: string, file: File): Promise<BimUploadOutcome> {
  const form = new FormData();
  form.append('file', file, file.name);
  const { status, body } = await send(token, `${base(propertyId)}/bim`, { method: 'POST', body: form });
  if ((status >= 200 && status < 300) || (status === 422 && isBimOutcome(body))) {
    if (!isBimOutcome(body)) throw new ConditionApiError(status, null, 'The server answered without an outcome for this file.');
    return { status, body };
  }
  throw errorFromBody(status, body);
}

export function withdrawBim(token: string, propertyId: string, productUid: string, reason: string) {
  const form = new FormData();
  if (reason.trim()) form.append('reason', reason.trim());
  return request<BimWithdrawal>(token, `${base(propertyId)}/bim/${encodeURIComponent(productUid)}/withdrawal`, {
    method: 'POST',
    body: form,
  });
}
