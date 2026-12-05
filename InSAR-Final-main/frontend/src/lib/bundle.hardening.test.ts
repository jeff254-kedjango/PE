// M7 hardening (2026-12-05): freshness is three-valued, generated values are never worded "measured", the CSV
// carries its generation and the bundle's own AOI, and the 3D height colour follows the wording rule.
import { describe, expect, it } from "vitest";
import {
  Bundle, BundleHeader, DangerLevel, buildingTooltipText, bundleToCsv, deformationWord, freshnessState, generationLabel,
  qualityDisclosure,
} from "./bundle";
import { describeHeight, heightColourKind } from "./twin3d/identity";

const TODAY = new Date("2026-12-04T12:00:00Z");

function header(over: Record<string, unknown> = {}, quality: Record<string, unknown> | null = {}): BundleHeader {
  return { n_buildings: 1, n_months: 2, data_provenance: "insar", aoi: { code: "huruma" },
    dataset: { generation_id: "gen-x", layers: {}, processing_mode: "single_look", quality: quality === null ? null : {
      deformation_origin: "satellite_derived", stacks: [], min_epochs: 24, meets_min_epochs: true, max_gap_days: 36,
      temporal_gaps_flagged: [], external_validation: "NOT VALIDATED",
      freshness: { last_acquisition: "2026-11-20", limit_days: 90, limit_status: "provisional", applies: true },
      horizontal_drift: { reportable: false, classification: "unavailable", processed_mode: "single_look" }, ...quality } },
    ...over } as unknown as BundleHeader;
}

function bundle(h: BundleHeader): Bundle {
  return { header: h, buildingId: Int32Array.from([10]), insarMeasured: Uint8Array.from([1]),
    dangerLevel: Uint8Array.from([DangerLevel.LOW]), compositeRisk: Float32Array.from([0.2]),
    velocityMmYr: Float32Array.from([-3.2, -3.2]), velocityHorizontalEw: Float32Array.from([NaN, NaN]),
    coherence: Float32Array.from([0.8, 0.8]), velocitySigmaMmYr: Float32Array.from([0.6]),
    trendR2: Float32Array.from([0.9]), insarPixelShare: Uint16Array.from([1]) } as unknown as Bundle;
}

describe("freshness is fresh, stale, unknown or not applicable — never 'not stale, therefore live'", () => {
  it("classifies each case", () => {
    expect(freshnessState(header(), TODAY)).toBe("fresh");
    const f = (v: Record<string, unknown>) => header({}, { freshness: { last_acquisition: "2026-11-20", limit_days: 90, limit_status: "provisional", applies: true, ...v } });
    expect(freshnessState(f({ last_acquisition: "2026-05-01" }), TODAY)).toBe("stale");
    expect(freshnessState(f({ last_acquisition: null }), TODAY)).toBe("unknown");
    expect(freshnessState(f({ applies: false }), TODAY)).toBe("unknown");          // measured, yet freshness "does not apply"
    expect(freshnessState(f({ last_acquisition: "garbage" }), TODAY)).toBe("unknown");
    expect(freshnessState(f({ limit_days: undefined }), TODAY)).toBe("unknown");
    expect(freshnessState(header({}, null), TODAY)).toBe("unknown");
    expect(freshnessState(header({}, { freshness: undefined }), TODAY)).toBe("unknown");
    expect(freshnessState(header({ data_provenance: "synthetic" }, { deformation_origin: "simulated" }), TODAY)).toBe("not_applicable");
    expect(freshnessState({ data_provenance: "synthetic" } as unknown as BundleHeader, TODAY)).toBe("not_applicable");
  });

  it("discloses an undisclosed newest acquisition instead of saying nothing", () => {
    const lines = qualityDisclosure(header({}, { freshness: { last_acquisition: null, limit_days: 90, limit_status: "provisional", applies: false } }), TODAY);
    expect(lines).toContain("Newest acquisition not disclosed: freshness unknown — do not treat as current.");
    expect(lines).toContain("Epoch count per stack: not disclosed.");
    expect(lines).not.toContain("Quality facts incomplete: treat as not validated.");   // every part is present here
  });

  it("does not throw on a quality object with missing parts", () => {
    const partial = header({}, { stacks: undefined, temporal_gaps_flagged: undefined, freshness: undefined,
      horizontal_drift: undefined, external_validation: undefined });
    expect(() => qualityDisclosure(partial, TODAY)).not.toThrow();
    expect(qualityDisclosure(partial, TODAY)).toContain("Quality facts incomplete: treat as not validated.");
  });
});

describe("generated values are never worded as measured", () => {
  it("words the hover text by the deformation's origin", () => {
    expect(buildingTooltipText(bundle(header()), 0)).toContain("-3.2 mm/yr (measured)");
    const simulated = header({ data_provenance: "synthetic" }, { deformation_origin: "simulated" });
    expect(buildingTooltipText(bundle(simulated), 0)).toContain("-3.2 mm/yr (simulated)");
    expect(buildingTooltipText(bundle(simulated), 0)).not.toMatch(/\(measured\)/);
    // real footprints with generated velocity ("partial"), and a header without quality facts
    expect(deformationWord({ data_provenance: "partial" } as unknown as BundleHeader)).toBe("simulated");
    expect(deformationWord({ data_provenance: "insar" } as unknown as BundleHeader)).toBe("measured");
    expect(deformationWord(header({ data_provenance: "insar" }, { deformation_origin: "unavailable" }))).toBe("simulated");
  });
});

describe("the CSV export names what it is an export of", () => {
  it("carries the generation, the origin, the freshness and the validation state", () => {
    const lines = bundleToCsv(bundle(header()), "huruma").split("\n");
    expect(lines[1]).toBe("# dataset generation: gen-x; deformation: measured; freshness: " + freshnessState(header())
      + "; newest acquisition: 2026-11-20; external validation: NOT VALIDATED");
    expect(lines[2].startsWith("building_id,aoi,danger_tier")).toBe(true);
    const old = bundleToCsv(bundle({ n_months: 2, data_provenance: "synthetic" } as unknown as BundleHeader), "huruma").split("\n");
    expect(old[1]).toContain("dataset generation: not disclosed (unversioned dataset); deformation: simulated; freshness: not_applicable");
    expect(generationLabel({ dataset: { generation_id: "" } } as unknown as BundleHeader)).toBe("not disclosed (unversioned dataset)");
  });

  it("exports the bundle's own AOI code, whatever name the caller passes", () => {
    const row = bundleToCsv(bundle(header()), "mombasa").split("\n").find((l) => /^\d/.test(l))!;
    expect(row.split(",")[1]).toBe("huruma");
  });
});

describe("3D height colour", () => {
  it("is 'stated' only for a source-reported height — the rule the panel's wording uses", () => {
    expect(heightColourKind("source_reported")).toBe("stated");
    for (const kind of ["nominal_height_unknown", "", "measured", undefined, null]) {
      expect(heightColourKind(kind as string | undefined)).toBe("unknown");
      expect(describeHeight({ heightKind: (kind ?? "") as string, heightM: 12 }).unknown).toBe(true);
    }
    expect(describeHeight({ heightKind: "source_reported", heightM: 12 }).unknown).toBe(false);
  });
});
