import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EvidencePanel } from "./EvidencePanel";
import { FINGERPRINT, WSP_A, WSP_B, proposal } from "../../test-utils/identityFixtures";

describe("EvidencePanel", () => {
  it("never lets an open proposal pass for an approved identity", () => {
    render(<EvidencePanel proposal={proposal()} />);
    const banner = screen.getByTestId("decision-status");
    expect(banner).toHaveAttribute("data-state", "open");
    expect(banner).toHaveTextContent("PROPOSAL — not an identity decision");
    expect(banner).toHaveTextContent("Nothing has been changed and no identity has been approved");
    expect(screen.queryByText(/DECIDED/)).toBeNull();
    // the candidate is shown as what it is: no permanent identity; the asset shows its wsp_id and status
    const a = screen.getByTestId("subject-A");
    expect(within(a).getByText("No permanent identity")).toBeInTheDocument();
    expect(within(a).queryByTestId("subject-A-wsp")).toBeNull();
    expect(screen.getByTestId("subject-B-wsp")).toHaveTextContent(WSP_A);
    expect(within(screen.getByTestId("subject-B")).getByText("active")).toBeInTheDocument();
  });

  it("shows the source records with their source and release on both sides", () => {
    render(<EvidencePanel proposal={proposal()} />);
    const a = screen.getByTestId("subject-A"), b = screen.getByTestId("subject-B");
    expect(a).toHaveTextContent("footprints.microsoft_global_ml_buildings");
    expect(a).toHaveTextContent("release 2026-11-12");
    expect(b).toHaveTextContent("footprints.google_open_buildings");
    expect(b).toHaveTextContent("release v3");
    expect(b).toHaveTextContent("6GCRPR00+W004");
  });

  it("shows every metric behind the score and says what the score is", () => {
    render(<EvidencePanel proposal={proposal()} />);
    const m = screen.getByTestId("metrics");
    const cell = (k: string) => m.querySelector(`[data-metric="${k}"]`)!.textContent;
    expect(cell("iou")).toBe("0.667");
    expect(cell("overlap_of_smaller")).toBe("0.800");
    expect(cell("centroid_distance_m")).toBe("4 m");
    expect(cell("hausdorff_m")).toBe("4 m");
    expect(cell("area_ratio")).toBe("1");
    expect(cell("a_source_confidence")).toBe("not available");       // missing evidence is shown as missing, not as zero
    expect(cell("height_agreement")).toBe("not available");
    expect(screen.getByTestId("score")).toHaveTextContent("0.70");
    expect(screen.getByTestId("score-meaning")).toHaveTextContent("uncalibrated rule-baseline rank, not a probability");
    expect(screen.getByText("Review band")).toBeInTheDocument();
    expect(m).toHaveTextContent("R2_iou_only");
  });

  it("shows the method, the configuration and the versions the evidence is bound to", () => {
    render(<EvidencePanel proposal={proposal()} />);
    const p = screen.getByTestId("provenance");
    expect(p).toHaveTextContent("m5.2-identity-matcher/1");
    expect(p).toHaveTextContent(FINGERPRINT.slice(0, 12));
    expect(p).toHaveTextContent("current");
    expect(screen.getByTestId("subject-B")).toHaveTextContent("geometry version 1");
  });

  it("names the decision once there is one", () => {
    render(<EvidencePanel proposal={proposal({ state: "adjudicated", adjudicated_outcome: "same", decided_at: "2026-11-28T10:05:00Z", allowed_outcomes: [] })} />);
    const banner = screen.getByTestId("decision-status");
    expect(banner).toHaveAttribute("data-state", "adjudicated");
    expect(banner).toHaveTextContent("DECIDED — Same building");
    expect(banner).not.toHaveTextContent("PROPOSAL");
  });

  it("flags changed evidence and shows the earlier decision without applying it", () => {
    const p = proposal({
      supersedes_proposal_uid: "33333333-2222-4333-8444-555555555555",
      version_binding: { evidence_fingerprint: FINGERPRINT, bound_to: "x", evidence_is_current: false },
      decisions: [{ request_uid: "r-old", proposal_uid: "33333333-2222-4333-8444-555555555555", outcome: "different", merge_kind: null,
        reason: "two houses", reviewer_subject: "weespas-user-0042", reviewer_role: "staff", submitted_at: "2026-11-20T10:00:00Z", status: "applied",
        refusal: null, decided_at: "2026-11-20T10:00:01Z", adjudication_uid: "a-old", evidence_fingerprint: "ff".repeat(32), effects: {} }],
    });
    render(<EvidencePanel proposal={p} />);
    expect(screen.getByTestId("supersedes")).toHaveTextContent("the evidence changed");
    expect(screen.getByTestId("prior-decision")).toHaveTextContent("Different buildings");
    expect(screen.getByTestId("prior-decision")).toHaveTextContent("not applied to this evidence");
    expect(screen.getByTestId("decision-status")).toHaveTextContent("PROPOSAL — not an identity decision");   // still open
    expect(screen.getByTestId("provenance")).toHaveTextContent("a newer geometry version exists");
  });

  it("shows two permanent identities for an identity–identity proposal and says when a pair cannot be compared", () => {
    const base = proposal();
    const p = proposal({
      proposal_kind: "asset_asset", a_wsp_id: WSP_B, candidate_id: null, band: "not_comparable", score: null,
      a: { kind: "asset", identity: "permanent identity", wsp_id: WSP_B, status: "retired", geometry_version: 2, current_geometry_version: 2,
        geometry: null, geometry_sha256: "aa".repeat(32), source_records: [] },
      evidence: { ...base.evidence, features: { comparable: false, not_comparable_reason: "a:empty_geometry" }, m4_pairs: [] },
    });
    render(<EvidencePanel proposal={p} />);
    expect(screen.getByTestId("subject-A-wsp")).toHaveTextContent(WSP_B);
    expect(within(screen.getByTestId("subject-A")).getByText("retired")).toBeInTheDocument();
    expect(screen.getByText(/could not be compared \(a:empty_geometry\)/)).toBeInTheDocument();
    expect(screen.getByTestId("score")).toHaveTextContent("not available");
  });
});
