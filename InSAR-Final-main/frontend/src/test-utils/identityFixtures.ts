/** Hand-written objects in the shape of the twin API's answers, for the unit tests of the identity workbench.
 *  SYNTHETIC: identifiers and numbers are invented; nothing here describes a real building. */
import type { Asset, DecisionResult, Feature, Me, Proposal, ProposalSummary, QueuePage } from "../lib/twinApi";

export const WSP_A = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC";
export const WSP_B = "wsp:building:01M8HR6FWN0000000000000001";
export const WSP_C = "wsp:building:01M8HR6FWN0000000000000002";
export const PROPOSAL_UID = "11111111-2222-4333-8444-555555555555";
export const FINGERPRINT = "ab".repeat(32);
const SQUARE = (x: number) => ({ type: "Polygon", coordinates: [[[36.81 + x, -1.29], [36.8101 + x, -1.29], [36.8101 + x, -1.2899], [36.81 + x, -1.2899], [36.81 + x, -1.29]]] });

export const reviewer: Me = { subject: "weespas-user-0042", role: "staff", is_reviewer: true, reviewer_roles: ["staff", "admin"],
  permissions: ["assets:read", "candidates:read", "proposals:read", "review-queue:read", "adjudications:write", "restricted:read"] };
export const plainUser: Me = { subject: "weespas-user-0007", role: "user", is_reviewer: false, reviewer_roles: ["staff", "admin"], permissions: ["assets:read"] };

export function summary(over: Partial<ProposalSummary> = {}): ProposalSummary {
  return {
    proposal_uid: PROPOSAL_UID, proposal_seq: 7, proposal_kind: "candidate_asset", state: "open", band: "review_band", score: 0.7,
    score_kind: "rule_baseline_uncalibrated", rule: "R2_iou_only", proposed_relation: "match", review_required: true,
    authority: "non_authoritative_proposal", relationship: "one_to_one", county_key: "nairobi", processing_run_id: "m4run-0123456789abcdef",
    candidate_id: "m4cand:0123456789ab:0123456789abcdef0123", a_wsp_id: null, a_status: null, b_wsp_id: WSP_A, b_status: "active",
    evidence_fingerprint: FINGERPRINT, created_at: "2026-11-28T10:00:00Z", adjudication_uid: null, adjudicated_outcome: null, decided_at: null,
    supersedes_proposal_uid: null, prior_adjudication_uid: null, centroid: { type: "Point", coordinates: [36.81, -1.29] }, ...over,
  };
}

export function proposal(over: Partial<Proposal> = {}): Proposal {
  const base = summary(over);
  return {
    ...base,
    evidence: {
      features: { comparable: true, iou: 0.6667, overlap_of_smaller: 0.8, centroid_distance_m: 4.0, hausdorff_m: 4.0, area_ratio: 1.0,
        a_area_m2: 200, b_area_m2: 200, a_source_confidence: null, b_source_confidence: null, height_agreement: "not_available",
        geometry_conflict: true, metric_crs: "EPSG:32737" },
      m4_pairs: [{ pair_id: "m4p:1", rule: "R2_iou_only", match_band: "review" }],
      score_meaning: "an UNCALIBRATED rule-baseline rank",
      method: { method_id: "m5.2-identity-matcher/1", config_sha256: "cd".repeat(32), config: { band_auto: 0.85, band_review: 0.5 },
        match_run_uid: "99999999-0000-4000-8000-000000000000", computed_at: "2026-11-28T10:00:00Z" },
    },
    a: { kind: "candidate", identity: "none — a run-scoped candidate, not a permanent identity", geometry: SQUARE(0.00004), geometry_sha256: "aa".repeat(32),
      processing_run_id: base.processing_run_id!, candidate_id: base.candidate_id!, source_records: [],
      members: [{ source_record_key: "srk1:" + "1".repeat(32), source_id: "footprints.microsoft_global_ml_buildings", source_release: "2026-11-12",
        footprint_id: "ms:abc", source_native_id: null, source_file: "microsoft/quadkey=300110102/part.jsonl.gz", source_locator: "geojsonl_line:17",
        geometry: SQUARE(0.00004), referenced_by_wsp_id: null, licence_id: "ms", area_m2: 200 }] },
    b: { kind: "asset", identity: "permanent identity", wsp_id: WSP_A, status: "active", geometry_version: 1, current_geometry_version: 1,
      geometry: SQUARE(0), geometry_sha256: "bb".repeat(32),
      source_records: [{ source_record_key: "srk1:" + "2".repeat(32), source_id: "footprints.google_open_buildings", source_release: "v3",
        source_native_id: "6GCRPR00+W004", match_method: "m4_candidate_member", review_state: "auto_accepted" }] },
    version_binding: { evidence_fingerprint: FINGERPRINT, bound_to: "records and geometry versions", evidence_is_current: true },
    allowed_outcomes: [
      { outcome: "same", meaning: "the candidate's source records describe this asset's building" },
      { outcome: "different", meaning: "two distinct buildings" },
      { outcome: "split", meaning: "the asset is really several structures" },
      { outcome: "merge", merge_kind: "physical_merge", meaning: "separate structures became one new structure" },
      { outcome: "not_a_building", meaning: "not a building" }],
    decision_status: "PROPOSAL — not an identity decision",
    related_open_candidates: [
      { processing_run_id: base.processing_run_id!, candidate_id: base.candidate_id!, band: "review_band", score: 0.7, proposal_uid: PROPOSAL_UID, b_wsp_id: WSP_A },
      { processing_run_id: base.processing_run_id!, candidate_id: "m4cand:0123456789ab:ffffffffffffffffffff", band: "review_band", score: 0.5,
        proposal_uid: "22222222-2222-4333-8444-555555555555", b_wsp_id: WSP_A }],
    related_open_assets: [{ wsp_id: WSP_A, band: "review_band", score: 0.7, proposal_uid: PROPOSAL_UID }],
    decisions: [],
    ...over,
  };
}

export function queuePage(items: ProposalSummary[] = [summary()], next: string | null = null): QueuePage {
  return { items, count: items.length, next_cursor: next,
    summary: { open_items: items.length, in_automatic_band: 0, in_review_band: items.length, not_comparable: 0, candidate_groups: items.length },
    operating_mode: { mode: "review_every_proposed_match", meaning: "automatic matching is disabled", policy_status: "PROVISIONAL" } };
}

export function feature(wspId: string, x = 0, status = "active"): Feature {
  return { wsp_id: wspId, kind: "building", status, geometry_version: 1, geometry: SQUARE(x),
    provenance: { source_id: "footprints.google_open_buildings", layer: "source_footprints:google", origin_class: "simulated",
      rests_on_simulation: true, review_state: "unreviewed", method: "fixture" } };
}

export function asset(wspId: string, over: Partial<Asset> = {}): Asset {
  return { wsp_id: wspId, kind: "building", status: "active", origin_class: "simulated", created_at: "2026-11-28T09:00:00Z", geometry_version: 1,
    geometry: SQUARE(0), provenance: feature(wspId).provenance, open_source_references: 1, geometry_versions: 1, lineage_events: 0,
    identity: { wsp_id: wspId, status: "active", created_at: "2026-11-28T09:00:00Z", issued_at: "2026-11-28T09:00:00Z", valid_from: null, valid_to: null,
      permanent: true, successors: [], current: [wspId] }, ...over };
}

export function applied(over: Partial<DecisionResult> = {}): DecisionResult {
  return { request_uid: "77777777-0000-4000-8000-000000000000", status: "applied", outcome: "same", merge_kind: null, refusal: null, replay: false,
    adjudication_uid: "88888888-0000-4000-8000-000000000000", decided_at: "2026-11-28T10:05:00Z", affected_wsp_ids: [WSP_A], after_state: {},
    links: { decision: "/v1/adjudications/x", proposal: "/v1/match-proposals/x" }, ...over };
}
