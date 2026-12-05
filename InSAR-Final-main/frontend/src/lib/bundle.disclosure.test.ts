// M7 regression tests: missing / unobserved deformation is never shown as stable or safe, simulated data is
// never described as measured, and the dataset's quality facts (stale, flagged gaps, NOT VALIDATED, single-look
// drift) are disclosed. Pure functions of src/lib/bundle.ts on a hand-built bundle — SYNTHETIC test values.
import { describe, expect, it } from "vitest";
import {
  Bundle, BundleHeader, DangerLevel, DatasetQuality, NO_DATA_LEGEND, buildingTooltipText, bundleToCsv,
  dangerTierLabel, isStale, isUnmeasured, qualityDisclosure, riskRankWithinAoi,
} from "./bundle";

const N_MONTHS = 2;

/** Three buildings: 0 measured and still, 1 unmeasured (STABLE placeholder tier), 2 unmeasured but flagged HIGH. */
function bundle(header: Partial<BundleHeader> = {}): Bundle {
  const nan = Number.NaN;
  return {
    header: { n_buildings: 3, n_months: N_MONTHS, data_provenance: "insar", ...header } as unknown as BundleHeader,
    buildingId: Int32Array.from([10, 11, 12]),
    insarMeasured: Uint8Array.from([1, 0, 0]),
    dangerLevel: Uint8Array.from([DangerLevel.STABLE, DangerLevel.STABLE, DangerLevel.HIGH]),
    compositeRisk: Float32Array.from([0.0, nan, 0.9]),
    velocityMmYr: Float32Array.from([0.4, 0.0, nan, nan, nan, nan]),
    velocityHorizontalEw: Float32Array.from([nan, nan, nan, nan, nan, nan]),
    coherence: Float32Array.from([0.8, 0.8, nan, nan, nan, nan]),
    velocitySigmaMmYr: Float32Array.from([0.6, nan, nan]),
    trendR2: Float32Array.from([0.9, nan, nan]),
    insarPixelShare: Uint16Array.from([1, 3, 3]),
  } as unknown as Bundle;
}

function quality(over: Partial<DatasetQuality> = {}): DatasetQuality {
  return {
    deformation_origin: "satellite_derived",
    stacks: [{ stack: "huruma_ASCENDING_57", orbit_direction: "ASCENDING", n_epochs: 26, meets_min_epochs: true,
               first: "2025-01-01", last: "2026-11-20", gaps_over_limit: [] }],
    min_epochs: 24, meets_min_epochs: true, max_gap_days: 36, temporal_gaps_flagged: [],
    freshness: { last_acquisition: "2026-11-20", limit_days: 90, limit_status: "provisional", applies: true },
    external_validation: "NOT VALIDATED",
    horizontal_drift: { reportable: false, classification: "unavailable", processed_mode: "single_look" },
    ...over,
  };
}

const header = (q: DatasetQuality | null, prov: BundleHeader["data_provenance"] = "insar") =>
  ({ data_provenance: prov, dataset: { generation_id: "gen-x", layers: {}, processing_mode: "single_look", quality: q } }) as unknown as BundleHeader;

describe("an unobserved building is never stable or safe", () => {
  it("is flagged unmeasured, labelled NO_DATA and never given a velocity number", () => {
    const b = bundle();
    expect(isUnmeasured(b, 0)).toBe(false);
    expect(isUnmeasured(b, 1)).toBe(true);
    expect(dangerTierLabel(b, 0)).toBe("STABLE");            // a measured, still building may read stable
    expect(dangerTierLabel(b, 1)).toBe("NO_DATA");           // the same tier code without a measurement may not
    const tip = buildingTooltipText(b, 1);
    expect(tip).toContain("no data — not measured by InSAR");
    expect(tip).toContain("NO DATA (not stable)");
    expect(tip).not.toMatch(/mm\/yr/);
    expect(buildingTooltipText(b, 0)).toContain("0.0 mm/yr (measured)");   // a measured zero stays a number
  });

  it("keeps a structural tier on an unmeasured building, without inventing a reading", () => {
    const b = bundle();
    expect(dangerTierLabel(b, 2)).toBe("HIGH");
    expect(buildingTooltipText(b, 2)).toContain("velocity: no data");
  });

  it("exports NO_DATA and blank values — never STABLE, 0 or NaN — for an unmeasured building", () => {
    const rows = bundleToCsv(bundle(), "huruma").split("\n").filter((l) => /^\d/.test(l)).map((l) => l.split(","));
    const [measured, unmeasured] = rows;
    expect(measured.slice(2, 4)).toEqual(["STABLE", "yes"]);
    expect(unmeasured.slice(2, 4)).toEqual(["NO_DATA", "no"]);
    expect(unmeasured.slice(4, 8)).toEqual(["", "", "", ""]);   // score, velocity, σ, drift: blank
    expect(unmeasured.join(",")).not.toMatch(/NaN|STABLE/);
  });

  it("does not rank an unscored building on the green-to-red ramp", () => {
    const rank = riskRankWithinAoi(bundle());
    expect(Number.isNaN(rank[1])).toBe(true);                 // painted as no data
    expect(rank[0]).toBe(0);
    expect(rank[2]).toBe(1);
  });

  it("names the no-data colour in the legend as neither stable nor safe", () => {
    expect(NO_DATA_LEGEND.label).toBe("No data");
    expect(NO_DATA_LEGEND.detail).toMatch(/not stable and not safe/);
  });
});

describe("dataset quality disclosure", () => {
  const today = new Date("2026-12-04T12:00:00Z");

  it("never describes simulated data as an observation, fresh or stale", () => {
    const h = header(quality({ deformation_origin: "simulated", stacks: [],
      freshness: { last_acquisition: null, limit_days: 90, limit_status: "provisional", applies: false } }), "synthetic");
    const lines = qualityDisclosure(h, today);
    expect(lines[0]).toBe("Simulated data — not a satellite observation of any building.");
    expect(lines.join(" ")).toMatch(/East-west drift: not a validated measurement/);
    expect(lines.join(" ")).toMatch(/NOT VALIDATED/);
    expect(isStale(h, today)).toBe(false);
    expect(qualityDisclosure({ data_provenance: "synthetic" } as unknown as BundleHeader, today)).toEqual(
      ["Simulated data — not a satellite observation of any building."]);
  });

  it("treats a measured dataset without quality facts as not validated", () => {
    expect(qualityDisclosure({ data_provenance: "insar" } as unknown as BundleHeader, today)).toEqual(
      ["Quality facts not disclosed by this dataset: treat as not validated."]);
  });

  it("reports a fresh measured stack with its epochs, single-look drift and NOT VALIDATED", () => {
    const lines = qualityDisclosure(header(quality()), today);
    expect(lines).toContain("huruma_ASCENDING_57: 26 epochs (2025-01-01 – 2026-11-20)");
    expect(lines).toContain("Newest acquisition 2026-11-20 (14 days old; limit 90 days, provisional).");
    expect(lines).toContain("East-west drift: not available (single look direction).");
    expect(lines).toContain("External validation (GNSS / levelling): NOT VALIDATED.");
    expect(isStale(header(quality()), today)).toBe(false);
  });

  it("marks a stack older than the freshness limit as STALE", () => {
    const h = header(quality({ freshness: { last_acquisition: "2026-05-01", limit_days: 90, limit_status: "provisional", applies: true } }));
    expect(isStale(h, today)).toBe(true);
    expect(qualityDisclosure(h, today)).toContain(
      "STALE: newest acquisition 2026-05-01 is 217 days old (limit 90 days, provisional).");
    expect(isStale(h, new Date("2026-07-30T00:00:00Z"))).toBe(false);      // exactly 90 days: within the limit
    expect(isStale(h, new Date("2026-07-31T00:00:00Z"))).toBe(true);
  });

  it("never conceals a flagged temporal gap or a stack below the epoch minimum", () => {
    const gap = { stack: "huruma_ASCENDING_57", from: "2025-06-01", to: "2025-08-01", days: 61 };
    const lines = qualityDisclosure(header(quality({
      temporal_gaps_flagged: [gap],
      stacks: [{ stack: "huruma_ASCENDING_57", orbit_direction: "ASCENDING", n_epochs: 20, meets_min_epochs: false,
                 first: "2025-01-01", last: "2026-11-20", gaps_over_limit: [gap] }] })), today);
    expect(lines).toContain("Flagged: 61-day gap 2025-06-01 → 2025-08-01 in huruma_ASCENDING_57 (limit 36 days, provisional).");
    expect(lines[0]).toMatch(/20 epochs .* below the 24-epoch minimum/);
  });

  it("reports east-west drift only for a validated decomposition", () => {
    const yes = qualityDisclosure(header(quality({
      horizontal_drift: { reportable: true, classification: "measured", processed_mode: "decomposition" } })), today);
    expect(yes).toContain("East-west drift: ascending + descending decomposition.");
    expect(yes).not.toContain("East-west drift: not available (single look direction).");
  });
});
