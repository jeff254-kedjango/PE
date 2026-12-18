/**
 * Client of the twin API (PE/twin/api): permanent identity, spatial lookup, match evidence, reviewer decisions.
 *
 * Same-origin by default (`/twin-api`, proxied by the dev server and by the gateway), or VITE_TWIN_API for an
 * absolute base. Every request carries the Weespas token the client already holds (lib/telemetry.ts); the API
 * verifies it and asks the Weespas session authority on every call. A 401 ends the session for the whole client
 * (lib/access.ts) — nothing keeps showing identity data to a session that has ended.
 *
 * The API's error shape is {error: {code, message, request_id, details?}}; it surfaces here as TwinApiError.
 */
import { reportAccessRevoked } from "./access";
import { authHeaders } from "./telemetry";

export const TWIN_API = (import.meta.env.VITE_TWIN_API || "/twin-api").replace(/\/$/, "");

export class TwinApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId: string | null = null,
    readonly details: unknown = null,
  ) {
    super(message);
    this.name = "TwinApiError";
  }
  /** The session may not do this (a signed-in user who is not a reviewer). */
  get forbidden(): boolean { return this.status === 403; }
  /** The service, its database or the session authority did not answer: worth retrying. */
  get unavailable(): boolean { return this.status === 503 || this.status === 0; }
}

type Query = Record<string, string | number | boolean | null | undefined>;

async function call<T>(method: "GET" | "POST", path: string, opts: { query?: Query; body?: unknown; headers?: Record<string, string> } = {}): Promise<{ status: number; data: T }> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(opts.query ?? {})) if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
  const q = qs.toString();
  const url = `${TWIN_API}${path}${q ? `?${q}` : ""}`;
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      headers: { Accept: "application/json", ...(opts.body !== undefined ? { "Content-Type": "application/json" } : {}), ...authHeaders(), ...opts.headers },
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    throw new TwinApiError(0, "network_error", "The identity service could not be reached");
  }
  let payload: unknown = null;
  try { payload = await res.json(); } catch { /* an empty or non-JSON body: handled below */ }
  if (res.ok) return { status: res.status, data: payload as T };
  const err = (payload as { error?: { code?: string; message?: string; request_id?: string; details?: unknown } } | null)?.error;
  if (res.status === 401) reportAccessRevoked();
  throw new TwinApiError(res.status, err?.code ?? "error", err?.message ?? `The identity service answered ${res.status}`,
    err?.request_id ?? res.headers.get("X-Request-ID"), err?.details ?? null);
}

const get = async <T,>(path: string, query?: Query, headers?: Record<string, string>) => (await call<T>("GET", path, { query, headers })).data;

/** A twin API path as a URL of this client (`/v1/3d/tiles/…` -> `/twin-api/v1/3d/tiles/…`). */
export function twinUrl(path: string): string { return `${TWIN_API}${path}`; }

/**
 * A raw GET for content that is not JSON (3D tiles, terrain tiles are fetched by the map itself): the same session,
 * the same end of it on a 401, the same error type. `url` is a URL made with twinUrl().
 */
export async function twinFetch(url: string, signal?: AbortSignal, headers?: Record<string, string>): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(url, { headers: headers ? { ...headers, ...authHeaders() } : authHeaders(), signal });
  } catch (err) {
    if ((err as { name?: string } | null)?.name === "AbortError") throw err;
    throw new TwinApiError(0, "network_error", "The 3D content could not be reached");
  }
  if (res.ok) return res;
  if (res.status === 401) reportAccessRevoked();
  let payload: { error?: { code?: string; message?: string; request_id?: string } } | null = null;
  try { payload = await res.json(); } catch { /* not JSON */ }
  throw new TwinApiError(res.status, payload?.error?.code ?? "error", payload?.error?.message ?? `The 3D content service answered ${res.status}`,
    payload?.error?.request_id ?? res.headers.get("X-Request-ID"));
}

// ---- shapes (the parts of the contract this client reads; see /twin-api/openapi.json) ------------------------------
export type Geometry = { type: string; coordinates: unknown };
export interface Me { subject: string; role: string; is_reviewer: boolean; permissions: string[]; reviewer_roles: string[] }
export interface Provenance { source_id: string; layer: string; origin_class: string; rests_on_simulation: boolean; review_state: string; method: string }
export interface Feature { wsp_id: string; kind: string; status: string; geometry_version: number; geometry: Geometry; provenance: Provenance | string }
export interface FeaturePage { features: Feature[]; count: number; next_cursor: string | null }

export type Band = "auto_match_band" | "review_band" | "distinct_band" | "not_comparable";
export type ProposalState = "open" | "adjudicated" | "superseded" | "closed_asset_not_active" | "closed_candidate_settled";
export interface ProposalSummary {
  proposal_uid: string; proposal_seq: number; proposal_kind: "candidate_asset" | "asset_asset"; state: ProposalState;
  band: Band; score: number | null; score_kind: string; rule: string; proposed_relation: string; review_required: boolean;
  authority: string; relationship: string; county_key: string | null; processing_run_id: string | null; candidate_id: string | null;
  a_wsp_id: string | null; a_status: string | null; b_wsp_id: string; b_status: string; evidence_fingerprint: string; created_at: string;
  adjudication_uid: string | null; adjudicated_outcome: string | null; decided_at: string | null;
  supersedes_proposal_uid: string | null; prior_adjudication_uid: string | null; centroid: { type: "Point"; coordinates: [number, number] } | null;
}
export interface QueueSummary { open_items: number; in_automatic_band: number; in_review_band: number; not_comparable: number; candidate_groups: number }
export interface QueuePage { items: ProposalSummary[]; count: number; next_cursor: string | null; summary: QueueSummary; operating_mode: { mode: string; meaning: string; policy_status: string } }
export interface SourceRecord {
  source_record_key: string; source_id: string; source_release: string; footprint_id?: string; source_native_id?: string | null;
  source_key?: string; geometry_sha256?: string; source_confidence?: number | null; source_height_m?: number | null;
  match_method?: string; review_state?: string; is_representative?: boolean;
}
export interface Member extends SourceRecord { source_file: string; source_locator: string; geometry: Geometry; referenced_by_wsp_id: string | null; licence_id: string; area_m2: number }
export interface Subject {
  kind: "candidate" | "asset"; identity: string; source_records: SourceRecord[]; geometry: Geometry | null; geometry_sha256: string;
  wsp_id?: string; status?: string; geometry_version?: number; current_geometry_version?: number | null;
  processing_run_id?: string; candidate_id?: string; members?: Member[];
}
// `authorised: false` (twin 0017): the outcome exists but a request for it is refused — a split and a physical merge
// end identities, and who may record one is an open Owner decision (OD-6, OD-16). Absent = authorised (older API).
export interface AllowedOutcome { outcome: Outcome; merge_kind?: MergeKind; meaning: string; authorised?: boolean; not_authorised_reason?: string }
export type Outcome = "same" | "different" | "split" | "merge" | "not_a_building";
export type MergeKind = "duplicate_correction" | "physical_merge";
export interface DecisionHistoryItem {
  request_uid: string; proposal_uid: string; outcome: Outcome; merge_kind: MergeKind | null; reason: string; reviewer_subject: string;
  reviewer_role: string; submitted_at: string; status: "pending" | "applied" | "refused"; refusal: string | null; decided_at: string | null;
  adjudication_uid: string | null; evidence_fingerprint: string; effects: Record<string, unknown> | null;
}
export interface Proposal extends ProposalSummary {
  evidence: {
    features: Record<string, unknown>; m4_pairs: Record<string, unknown>[]; score_meaning: string;
    method: { method_id: string; config_sha256: string; config: Record<string, unknown>; match_run_uid: string; computed_at: string };
  };
  a: Subject; b: Subject;
  version_binding: { evidence_fingerprint: string; bound_to: string; evidence_is_current: boolean };
  allowed_outcomes: AllowedOutcome[]; decision_status: string;
  related_open_candidates: { processing_run_id: string; candidate_id: string; band: Band; score: number | null; proposal_uid: string; b_wsp_id: string }[];
  related_open_assets: { wsp_id: string; band: Band; score: number | null; proposal_uid: string }[];
  decisions: DecisionHistoryItem[];
}
export interface AssetIdentity {
  wsp_id: string; status: string; created_at: string; issued_at: string | null; valid_from: string | null; valid_to: string | null; permanent: boolean;
  successors: { wsp_id: string; status: string; via: string; depth: number }[]; current: string[];
}
export interface Asset {
  wsp_id: string; kind: string; status: string; origin_class: string; created_at: string; geometry_version: number | null; geometry: Geometry | null;
  provenance: Provenance | string | null; open_source_references: number; geometry_versions: number; lineage_events: number; identity: AssetIdentity;
}
export interface Xref { source_id: string; external_id: string; source_version: string; match_method: string; review_state: string; valid_from: string; valid_to: string | null; open: boolean; source_native_id: string | null; source_name: string; licence_verified: boolean }
export interface LineageEvent { event_uid: string; event_type: string; change_class: string; effective_date: string | null; recorded_at: string; actor_subject?: string | null; adjudication_request_uid: string | null; reason: string | null; from: string[]; to: string[] }
export interface GeometryVersion { version: number; geometry_sha256: string; valid_from: string | null; valid_to: string | null; recorded_at: string; superseded_at: string | null; current: boolean; provenance: Provenance | string; area_m2: number }
export interface HierarchyRelation { relation_uid: string; relation: string; access_class: string; parent_wsp_id: string; parent_kind: string; child_wsp_id: string; child_kind: string; child_status: string; valid_from: string | null; valid_to: string | null }
export interface Hierarchy { wsp_id: string; kind: string; parents: HierarchyRelation[]; children: HierarchyRelation[]; restricted_relations: "included" | "withheld" | "none" | "not_disclosed"; note: string }
export interface DecisionResult {
  request_uid: string; status: "pending" | "applied" | "refused"; outcome: Outcome; merge_kind: MergeKind | null; refusal: string | null; replay: boolean;
  adjudication_uid: string | null; decided_at: string | null; affected_wsp_ids: string[]; after_state: Record<string, unknown> | null;
  links: { decision: string; proposal: string };
}
export interface DecisionInput { outcome: Outcome; merge_kind?: MergeKind; reason: string; evidence_fingerprint: string; payload?: Record<string, unknown> }

/** GET /v1/3d — what 3D content the instance serves (PE/twin/api/tiles3d.py). Paths are twin API paths. */
export interface Scene3D {
  buildings: {
    available: boolean; tileset?: string; format?: string; processing_run_id?: string;
    /** The root tileset (the document `tileset` serves), sent with the scene: one round trip less (05 P-07). */
    tileset_document?: unknown;
    identity_scope?: "none" | "test" | "registry"; distribution?: string; buildings?: number;
    counties?: Record<string, { buildings: number; tiles: number }>;
    height?: { nominal_height_m: number; nominal_is: string };
    /** `no_data` is the value of an UNKNOWN surface elevation in the tiles (never 0); heights are orthometric. */
    elevation?: { no_data: number; buildings_without_surface_elevation: number; vertical_reference: string };
  };
  terrain: {
    available: boolean; tiles?: string; tile_size?: number; encoding?: string; min_zoom?: number; max_zoom?: number;
    surface?: string | null; vertical_datum?: string | null; bounds?: [number, number, number, number] | null;
    counties?: Record<string, { extent: [number, number, number, number] }>;
  };
  note: string;
}

/** One InSAR observation of a building, as the twin stores it (GET /v1/assets/{wsp_id}/observations): the value, its
 *  unit, its uncertainty, when it was observed and where it came from — returned exactly as stored. */
export interface Observation {
  observation_uid: string; subject_ref: string; generation_id: string | null; quantity: string; value: number | null; value_text: string | null;
  unit: string | null; uncertainty: number | null; uncertainty_kind: string | null; observed_at: string | null; observed_from: string | null;
  observed_to: string | null; origin_class: string | null; method: string | null; provenance_uid: string | null;
  reference_match_method: string | null; reference_review_state: string | null;
}
export interface ObservationPage { wsp_id: string; observations: Observation[]; count: number; truncated: boolean; note: string }

/** One layer × county entry of a hazard-screening coverage answer (GET /v1/flood/coverage, /v1/landslide/coverage).
 *  The twin returns the coverage STATE and product metadata — never a hazard value, class or raster. */
export interface HazardCoverageEntry {
  layer: string; title: string; kind: string; units: string | null; county: string; county_name: string; state: string; state_source: string;
  products: number; reason?: string | null; acquisition_status?: string | null; external_dependency?: string | null;
  value?: null; value_status?: string; value_reason?: string;
}
export interface HazardCoverageAnswer { statement: string; coverage: HazardCoverageEntry[] }

/** M10 critical infrastructure (PE/twin/api/infrastructure.py). The client reads these answers through
 *  lib/workspace/infrastructure.ts ONLY, which admits public (class C0) records and drops anything else — the shapes
 *  here are what the API documents, not what the client trusts. */
export interface InfraCoverageEntry {
  family: string; layer?: string; title?: string; county: string; county_name?: string; state: string; state_source?: string;
  reason?: string | null; external_dependency?: string | null; acquisition_status?: string | null; catalogue_sources?: string[];
  public_records?: { real?: number; synthetic?: number; note?: string }; positional_accuracy?: string; meaning?: string;
  dimensions?: Record<string, unknown>;
}
export interface InfraCoverageAnswer {
  statement: string; counties?: Record<string, string>; families?: Record<string, string>; dimensions?: string[]; contract?: string;
  classification?: Record<string, { name: string; default_access: string }>; validation?: string; coverage: InfraCoverageEntry[];
}
export interface InfraSource { source_id?: string | null; catalogue_ref?: string | null; source_version?: string | null; source_date?: string | null; licence?: string | null }
export interface InfraAssetRecord {
  wsp_id: string; status?: string; family: string; asset_type: string; sensitivity_class: string; sensitivity?: string;
  attributes?: { asset_class?: string | null; owner_operator?: string | null; source_date?: string | null; missing?: string[]; note?: string };
  county?: string; geometry_type?: string; geometry_version?: number; geometry: Geometry | null; crs?: string; positional_accuracy?: string;
  source?: InfraSource; synthetic?: boolean; synthetic_note?: string;
}
export interface InfraAssetsPage {
  features: InfraAssetRecord[]; count: number; next_cursor: string | null;
  bounds?: { limit: number; page_max: number; max_bbox_km2: number; crs: string; families: string[] };
  restricted?: { class: string; disclosure?: string; cell_size_m?: number; cells?: { family: string; county: string }[]; truncated?: boolean; note?: string };
  note?: string; coverage?: { family: string; county: string; state: string; state_source?: string; reason?: string | null }[];
}
export interface InfraExport {
  type: "FeatureCollection"; features: { type: "Feature"; id: string; geometry: Geometry | null; properties: Record<string, unknown> }[];
  count: number; next_cursor: string | null; crs?: string; restricted?: { class: string; exported: boolean }; note?: string;
}

/** M12 building condition and owner BIM (PE/twin/api/condition.py; texts in PE/twin/condition/vocabulary.py). */
export interface ConditionProvenance {
  state: string; present: boolean; source_id?: string; source_name?: string | null; source_version?: string; method?: string | null;
  review_state?: string | null; access_class?: string | null; rests_on_simulation?: boolean | null; limitations?: string[];
  processing_run?: string | null;
}
export interface ConditionAssertion {
  attribute: string; value: unknown; unit: string | null;
  /** null = UNKNOWN (never a default): `confidence_label` is then "unknown". */
  confidence: number | null; confidence_label: string;
  evidence_state: string | null; evidence_state_label: string | null; verified: boolean;
  source_category: string; source_category_label: string; origin_class: string | null; precedence_tier: number | null;
  valid_from: string | null; valid_to: string | null; recorded_at: string | null; superseded_at: string | null; live?: boolean;
  provenance: ConditionProvenance; provenance_state: string; limitations: string[];
  assertion_uid?: string | null; submission?: unknown;
}
export interface ConditionAttribute {
  attribute: string; label: string; unit: string | null; value_kind: string; allowed_values: unknown; data_class: string;
  owner_submittable: boolean; note: string | null; state: "recorded" | "not_recorded"; current: ConditionAssertion | null;
  has_conflict: boolean; conflicts: ConditionAssertion[]; history?: ConditionAssertion[];
}
export interface ConditionEnvelope {
  contract: string; wsp_id: string; scope: "public" | "owner";
  building: { eligible: boolean; environment: string; development_data: boolean; origin_class: string | null; reasons: unknown[] };
  development_data: boolean; development_label: string | null; development_note: string | null; disclaimer: string;
  precedence: { tier: number; name: string; rule: string }[]; recency_rule: string;
  professional_verification: { available: boolean; reason: string }; unknown_confidence: string; provenance_missing_label: string;
}
export interface ConditionInsar {
  state: "no_linked_measurement" | "synthetic_only" | "measured"; detail: string; measured_observations: number;
  simulated_observations: number; dependency: string; rule: string;
}
export interface ConditionView extends ConditionEnvelope {
  remote_sensing: { insar: ConditionInsar }; attributes: ConditionAttribute[]; note: string;
  /** owner scope only */
  submissions?: unknown[]; audited?: boolean;
}
export interface BimReason { code?: string; message?: string }
export interface BimProduct {
  product_uid: string; status: string; reasons: BimReason[] | null; ifc_sha256: string | null; profile: string | null;
  converter: string | null; converter_version: string | null;
  facts: {
    schema?: string; storeys?: unknown; element_counts?: Record<string, number>; exterior_elements?: number; interior_elements?: number;
    triangle_count?: number; anchor?: unknown; footprint_lonlat_bbox?: number[]; [k: string]: unknown;
  } | null;
  recorded_at: string | null; current: boolean; published: boolean; development_data?: boolean;
  provenance: ConditionProvenance | null;
}
export interface BimView extends ConditionEnvelope {
  current_product_uid: string | null; current: BimProduct | null; products: BimProduct[]; access: string;
  tiles: { tileset: string | null; files: string[] } | null; note: string; configured: boolean; audited?: boolean;
}

// ---- calls ---------------------------------------------------------------------------------------------------------
export const twinApi = {
  me: () => get<Me>("/v1/me"),
  scene3d: () => get<Scene3D>("/v1/3d"),
  assetsInBbox: (bbox: [number, number, number, number], limit = 500) =>
    get<FeaturePage>("/v1/assets", { bbox: bbox.map((v) => v.toFixed(7)).join(","), limit }),
  asset: (wspId: string) => get<Asset>(`/v1/assets/${encodeURIComponent(wspId)}`),
  xrefs: (wspId: string) => get<{ items: Xref[]; next_cursor: string | null }>(`/v1/assets/${encodeURIComponent(wspId)}/xrefs`, { limit: 100 }),
  lineage: (wspId: string) => get<{ events: LineageEvent[]; successors: AssetIdentity["successors"] }>(`/v1/assets/${encodeURIComponent(wspId)}/lineage`),
  geometryVersions: (wspId: string) => get<{ versions: GeometryVersion[] }>(`/v1/assets/${encodeURIComponent(wspId)}/geometry-versions`),
  observations: (wspId: string) => get<ObservationPage>(`/v1/assets/${encodeURIComponent(wspId)}/observations`, { limit: 50 }),
  /** Coverage state of every flood-screening layer for a county (ISO 3166-2, e.g. KE-30). States only, never values. */
  floodCoverage: (county: string) => get<HazardCoverageAnswer>("/v1/flood/coverage", { county }),
  /** Coverage state of every landslide-screening layer for a county. States only, never values. */
  landslideCoverage: (county: string) => get<HazardCoverageAnswer>("/v1/landslide/coverage", { county }),
  /** Coverage state of every infrastructure family in every county (M10). States and counts of PUBLIC records only. */
  infrastructureCoverage: () => get<InfraCoverageAnswer>("/v1/infrastructure/coverage"),
  /** Public (class C0) infrastructure in a bounding box (the API refuses a box larger than its limit: 413). */
  infrastructureAssets: (bbox: [number, number, number, number], limit = 500) =>
    get<InfraAssetsPage>("/v1/infrastructure/assets", { bbox: bbox.map((v) => v.toFixed(7)).join(","), limit }),
  /** One infrastructure asset. No X-Access-Reason is ever sent: this client asks for public records only. */
  infrastructureAsset: (wspId: string) => get<InfraAssetRecord>(`/v1/infrastructure/assets/${encodeURIComponent(wspId)}`),
  /** A GeoJSON page of public infrastructure in a bounding box. `include_restricted` is never asked for. */
  infrastructureExport: (bbox: [number, number, number, number], limit = 500) =>
    get<InfraExport>("/v1/infrastructure/export", { bbox: bbox.map((v) => v.toFixed(7)).join(","), limit }),
  /** [reviewer] The quality report over the public records (the API answers 403 to anyone else). */
  infrastructureQuality: () => get<Record<string, unknown>>("/v1/infrastructure/quality"),
  hierarchy: (wspId: string) => get<Hierarchy>(`/v1/assets/${encodeURIComponent(wspId)}/hierarchy`),
  /** M12 building condition. `public` (default): public-class values only. `owner`: the verified owner's records —
   *  an AUDITED read that answers 403 to anyone else, so it is asked for only on an explicit user action. */
  condition: (wspId: string, scope: "public" | "owner" = "public") =>
    get<ConditionView>(`/v1/assets/${encodeURIComponent(wspId)}/condition`, scope === "owner" ? { scope } : undefined),
  /** [owner link, audited] The building's IFC submissions and its current BIM product. 403 to anyone else. */
  bim: (wspId: string) => get<BimView>(`/v1/assets/${encodeURIComponent(wspId)}/bim`),
  /** [owner link, audited] One file of the current BIM product (tileset.json, shell.glb, interior.glb), as bytes. */
  bimTile: async (wspId: string, name: string, signal?: AbortSignal): Promise<ArrayBuffer> =>
    (await twinFetch(twinUrl(`/v1/assets/${encodeURIComponent(wspId)}/bim/tiles/${encodeURIComponent(name)}`), signal)).arrayBuffer(),
  assetDecisions: (wspId: string) => get<{ decisions: DecisionHistoryItem[] }>(`/v1/assets/${encodeURIComponent(wspId)}/adjudications`),
  queue: (opts: { band?: Band | null; cursor?: string | null; limit?: number } = {}) =>
    get<QueuePage>("/v1/review-queue", { band: opts.band, cursor: opts.cursor, limit: opts.limit ?? 25 }),
  decided: (opts: { cursor?: string | null; limit?: number } = {}) =>
    get<{ items: ProposalSummary[]; next_cursor: string | null }>("/v1/match-proposals", { state: "adjudicated", cursor: opts.cursor, limit: opts.limit ?? 25 }),
  proposal: (uid: string) => get<Proposal>(`/v1/match-proposals/${uid}`),
  decision: (requestUid: string) => get<DecisionResult & { status: DecisionResult["status"] }>(`/v1/adjudications/${requestUid}`),
  /** File a decision. `idempotencyKey` must be the SAME for every retry of one decision (the form owns it). */
  async decide(proposalUid: string, input: DecisionInput, idempotencyKey: string): Promise<DecisionResult> {
    const { data } = await call<DecisionResult>("POST", `/v1/match-proposals/${proposalUid}/adjudications`, {
      body: { ...input, confirm: true }, headers: { "Idempotency-Key": idempotencyKey },
    });
    return data;
  },
};

/** A refused decision arrives as 409 decision_refused with the recorded decision in `details`. */
export function refusedDecision(err: unknown): DecisionResult | null {
  if (err instanceof TwinApiError && err.code === "decision_refused") {
    const d = (err.details as { decision?: DecisionResult } | null)?.decision;
    return d ?? null;
  }
  return null;
}
