// M7 regression tests of what the sidebar RENDERS: the legend names the no-data colour (never "stable"), a stale
// measured dataset is not labelled live, and simulated data is named as simulated. SYNTHETIC test values.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BundleHeader } from "../lib/bundle";
import { DataProvenanceNote, NoDataLegend } from "./ThreatSidebar";

const TODAY = new Date("2026-12-04T12:00:00Z");

function header(last: string | null, origin: "satellite_derived" | "simulated"): BundleHeader {
  return {
    data_provenance: origin === "simulated" ? "synthetic" : "insar",
    dataset: { generation_id: "gen-x", layers: {}, processing_mode: "single_look", quality: {
      deformation_origin: origin,
      stacks: origin === "simulated" ? [] : [{ stack: "huruma_ASCENDING_57", orbit_direction: "ASCENDING", n_epochs: 26,
        meets_min_epochs: true, first: "2025-01-01", last, gaps_over_limit: [] }],
      min_epochs: 24, meets_min_epochs: origin === "simulated" ? null : true, max_gap_days: 36, temporal_gaps_flagged: [],
      freshness: { last_acquisition: last, limit_days: 90, limit_status: "provisional", applies: origin !== "simulated" },
      external_validation: "NOT VALIDATED",
      horizontal_drift: { reportable: false, classification: "unavailable", processed_mode: "single_look" },
    } },
  } as unknown as BundleHeader;
}

describe("legend", () => {
  it("explains the no-data colour as unobserved, not stable and not safe", () => {
    render(<NoDataLegend />);
    const row = screen.getByTestId("legend-no-data");
    expect(row).toHaveTextContent("No data");
    expect(row).toHaveTextContent("not measured by InSAR — unobserved, not stable and not safe");
  });

  it("also covers unmeasured drift in drift mode", () => {
    render(<NoDataLegend drift />);
    expect(screen.getByTestId("legend-no-data")).toHaveTextContent("east-west drift was not measured");
  });
});

describe("data-provenance note", () => {
  it("labels a fresh measured dataset live and discloses NOT VALIDATED and single-look drift", () => {
    render(<DataProvenanceNote provenance="insar" header={header("2026-11-20", "satellite_derived")} today={TODAY} />);
    expect(screen.getByText("live · Sentinel-1 InSAR")).toBeInTheDocument();
    const list = screen.getByTestId("quality-disclosure");
    expect(list).toHaveTextContent("External validation (GNSS / levelling): NOT VALIDATED.");
    expect(list).toHaveTextContent("East-west drift: not available (single look direction).");
  });

  it("does not label a stale measured dataset live", () => {
    render(<DataProvenanceNote provenance="insar" header={header("2026-05-01", "satellite_derived")} today={TODAY} />);
    expect(screen.queryByText("live · Sentinel-1 InSAR")).toBeNull();
    expect(screen.getByText("Sentinel-1 InSAR · stale")).toBeInTheDocument();
    expect(screen.getByTestId("quality-disclosure")).toHaveTextContent("STALE: newest acquisition 2026-05-01 is 217 days old");
  });

  it("names simulated data as simulated and never as live InSAR", () => {
    render(<DataProvenanceNote provenance="synthetic" header={header(null, "simulated")} today={TODAY} />);
    expect(screen.getByText("synthetic preview")).toBeInTheDocument();
    expect(screen.queryByText(/live · Sentinel-1 InSAR/)).toBeNull();
    expect(screen.getByTestId("quality-disclosure")).toHaveTextContent("Simulated data — not a satellite observation of any building.");
  });
});
