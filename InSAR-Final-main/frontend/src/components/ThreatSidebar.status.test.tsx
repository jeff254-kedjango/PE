// M7 hardening (2026-12-05) — what the sidebar SAYS about one building and about the dataset's freshness.
// A building without a defensible result is never worded as stable, moving or steady; a dataset that does not
// disclose its newest acquisition is never "live". Components rendered with hand-built SYNTHETIC values.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BundleHeader, Classification, DangerLevel, FailureMode } from "../lib/bundle";
import { ClassificationBadge, DataProvenanceNote, FailureModeLine, TrendMetric } from "./ThreatSidebar";

const NAN = Number.NaN;
const TODAY = new Date("2026-12-04T12:00:00Z");

function badge(over: Partial<Parameters<typeof ClassificationBadge>[0]>) {
  return render(<ClassificationBadge dangerLevel={DangerLevel.STABLE} failureMode={FailureMode.ELASTIC} vEwEnd={0.2}
    accel={0.1} vSigma={0.5} sigmaMax={1} unmeasured={false} classification={Classification.STABLE_ANCHOR} {...over} />);
}

describe("the status badge of one building", () => {
  it("says ground stable only for a measured building with a defensible result", () => {
    badge({});
    expect(screen.getByText("Ground stable · no movement detected")).toBeInTheDocument();
  });

  it("words a measured building without a defensible trend as insufficient evidence, never as stable", () => {
    // backend: INSUFFICIENT_EVIDENCE only caps the tier, so a slow one arrives with danger_level STABLE
    const { container } = badge({ classification: Classification.INSUFFICIENT_EVIDENCE, vSigma: 3 });
    expect(screen.getByText("Insufficient evidence · no defensible trend")).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/ground stable/i);
    expect(screen.getByTestId("insufficient-evidence-note")).toHaveTextContent("not a finding that the ground is stable");
    expect(container.querySelector(".text-green-300")).toBeNull();          // not the green badge
  });

  it("does not call an indefensible signal 'movement detected'", () => {
    const { container } = badge({ classification: Classification.INSUFFICIENT_EVIDENCE, dangerLevel: DangerLevel.ELEVATED });
    expect(screen.getByText("Watch · movement signal, trend not defensible")).toBeInTheDocument();
    expect(container).not.toHaveTextContent("movement detected");
  });

  it("words an unmeasured building as no data", () => {
    const { container } = badge({ unmeasured: true, classification: Classification.INDETERMINATE, vSigma: NAN, accel: NAN, vEwEnd: NAN });
    expect(screen.getByText("No data · ground movement not measured")).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/ground stable/i);
  });

  it("never names a movement for an unmeasured building that a structural flag put in a higher tier", () => {
    for (const level of [DangerLevel.LOW, DangerLevel.ELEVATED, DangerLevel.HIGH, DangerLevel.CRITICAL]) {
      const { container, unmount } = badge({ unmeasured: true, dangerLevel: level, classification: Classification.INDETERMINATE,
        failureMode: FailureMode.PLASTIC, vSigma: NAN, accel: NAN, vEwEnd: 9 });
      expect(container).toHaveTextContent("structural flag (on-the-ground assessment) · ground movement not measured");
      expect(container).not.toHaveTextContent(/confirmed movement|movement detected|slight movement|shear|subsidence/);
      unmount();
    }
    badge({ dangerLevel: DangerLevel.HIGH });                              // a measured one keeps its wording
    expect(screen.getByText("Act soon · confirmed movement")).toBeInTheDocument();
  });
});

describe("trend and failure mode of a building without a series", () => {
  it("shows no trend for an unmeasured building — not 'steady', not NaN, not 0.0", () => {
    for (const accel of [NAN, 0]) {                                        // NaN from the bundle, or a 0-filled NULL
      const { container, unmount } = render(<TrendMetric accel={accel} unmeasured />);
      expect(screen.getByTestId("trend-no-data")).toHaveTextContent("No data");
      expect(container).not.toHaveTextContent(/steady|NaN|0\.0|accelerating|decelerating/);
      unmount();
    }
    const { container } = render(<TrendMetric accel={NAN} />);            // measured but no acceleration estimate
    expect(container).not.toHaveTextContent(/steady|NaN/);
  });

  it("keeps the measured wording", () => {
    render(<TrendMetric accel={0.4} />);
    expect(screen.getByText(/→ steady/)).toBeInTheDocument();
    expect(screen.getByText("+0.4 mm/yr²")).toBeInTheDocument();
  });

  it("names no failure mode without a measurement", () => {
    // the stored default of a building without a series is ELASTIC with NaN (or 0-filled) statistics
    for (const stats of [{ trendSlope: NAN, seasonalAmp: NAN, r2: NAN }, { trendSlope: 0, seasonalAmp: 0, r2: 0 }]) {
      const { container, unmount } = render(<FailureModeLine mode={FailureMode.ELASTIC} {...stats} unmeasured nMonths={24} />);
      expect(screen.getByTestId("failure-mode-not-assessed")).toHaveTextContent("Not assessed");
      expect(container).not.toHaveTextContent(/ELASTIC|PLASTIC|seasonal soil response|NaN/);
      unmount();
    }
    const { container } = render(<FailureModeLine mode={FailureMode.ELASTIC} trendSlope={NAN} seasonalAmp={NAN} r2={NAN} />);
    expect(container).not.toHaveTextContent(/ELASTIC|NaN/);               // measured flag missing, numbers absent
  });

  it("states the measured failure mode with the bundle's own series length", () => {
    const { container } = render(<FailureModeLine mode={FailureMode.PLASTIC} trendSlope={-6.2} seasonalAmp={3} r2={0.81} nMonths={30} />);
    expect(container).toHaveTextContent("Failure mode (STL · 30 mo)");
    expect(container).toHaveTextContent("PLASTIC · progressive foundation failure");
    expect(container).toHaveTextContent("trend -6.2 mm/yr");
  });
});

function header(freshness: unknown, extra: Record<string, unknown> = {}): BundleHeader {
  return { data_provenance: "insar", dataset: { generation_id: "gen-20261204T101500Z-ab12cd", layers: {}, processing_mode: "single_look",
    quality: { deformation_origin: "satellite_derived",
      stacks: [{ stack: "huruma_ASCENDING_57", orbit_direction: "ASCENDING", n_epochs: 26, meets_min_epochs: true,
                 first: "2025-01-01", last: "2026-11-20", gaps_over_limit: [] }],
      min_epochs: 24, meets_min_epochs: true, max_gap_days: 36, temporal_gaps_flagged: [], freshness,
      external_validation: "NOT VALIDATED",
      horizontal_drift: { reportable: false, classification: "unavailable", processed_mode: "single_look" }, ...extra } } } as unknown as BundleHeader;
}

describe("the dataset badge", () => {
  it("is 'live' only when the newest acquisition is known and within the limit", () => {
    render(<DataProvenanceNote provenance="insar" today={TODAY}
      header={header({ last_acquisition: "2026-11-20", limit_days: 90, limit_status: "provisional", applies: true })} />);
    expect(screen.getByText("live · Sentinel-1 InSAR")).toBeInTheDocument();
    expect(screen.getByTestId("dataset-generation")).toHaveTextContent("Dataset generation: gen-20261204T101500Z-ab12cd");
  });

  it.each([
    ["no newest acquisition", header({ last_acquisition: null, limit_days: 90, limit_status: "provisional", applies: true })],
    ["freshness does not apply", header({ last_acquisition: null, limit_days: 90, limit_status: "provisional", applies: false })],
    ["an unusable date", header({ last_acquisition: "soon", limit_days: 90, limit_status: "provisional", applies: true })],
    ["a date in the future", header({ last_acquisition: "2027-03-01", limit_days: 90, limit_status: "provisional", applies: true })],
    ["no quality facts", { data_provenance: "insar", dataset: { generation_id: null, layers: {}, processing_mode: null, quality: null } } as unknown as BundleHeader],
    ["no dataset block", { data_provenance: "insar" } as unknown as BundleHeader],
  ])("is 'freshness unknown', never live, with %s", (_name, h) => {
    render(<DataProvenanceNote provenance="insar" header={h} today={TODAY} />);
    expect(screen.queryByText(/live/)).toBeNull();
    expect(screen.getByText("Sentinel-1 InSAR · freshness unknown")).toBeInTheDocument();
  });

  it("is never live without a header at all", () => {
    render(<DataProvenanceNote provenance="insar" today={TODAY} />);
    expect(screen.queryByText(/live/)).toBeNull();
    expect(screen.getByText("Sentinel-1 InSAR · freshness unknown")).toBeInTheDocument();
  });

  it("says when the generation is not disclosed, and does not claim satellite processing for generated values", () => {
    const { container } = render(<DataProvenanceNote provenance="synthetic" today={TODAY}
      header={{ data_provenance: "synthetic" } as unknown as BundleHeader} />);
    expect(screen.getByTestId("dataset-generation")).toHaveTextContent("Dataset generation: not disclosed (unversioned dataset)");
    expect(container).not.toHaveTextContent("Source: Sentinel-1 SLC");
    expect(container).toHaveTextContent("Deformation values are generated, not processed from satellite data.");
  });

  it("renders a quality object with missing parts instead of crashing, and says it is incomplete", () => {
    const partial = { data_provenance: "insar", dataset: { generation_id: "gen-x", layers: {}, processing_mode: null,
      quality: { deformation_origin: "satellite_derived" } } } as unknown as BundleHeader;
    render(<DataProvenanceNote provenance="insar" header={partial} today={TODAY} />);
    const list = screen.getByTestId("quality-disclosure");
    expect(list).toHaveTextContent("Quality facts incomplete: treat as not validated.");
    expect(list).toHaveTextContent("Epoch count per stack: not disclosed.");
    expect(list).toHaveTextContent("Newest acquisition not disclosed: freshness unknown — do not treat as current.");
    expect(list).toHaveTextContent("External validation (GNSS / levelling): NOT VALIDATED.");
    expect(screen.getByText("Sentinel-1 InSAR · freshness unknown")).toBeInTheDocument();
  });
});
