/** SYNTHETIC fixtures of the city workspace's unit tests: a hand-built InSAR bundle and study-area registry.
 *  Every number is invented; nothing here describes a real building. */
import type { Bundle, BundleHeader } from "../lib/bundle";
import type { AoiSummary } from "../lib/useAois";
import type { BasemapInfo } from "../lib/workspace/basemap";

export const AOI_HURUMA: AoiSummary = {
  aoi_code: "huruma", name: "Huruma, Nairobi", center_lon: 36.874, center_lat: -1.251, side_m: 2000, phenomenon: "informal_settlement_subsidence",
  footprint_source: "google_open_buildings", narrative: "A dense settlement.", bbox: [36.865, -1.26, 36.883, -1.242],
};
export const AOI_KILIMANI: AoiSummary = { ...AOI_HURUMA, aoi_code: "kilimani", name: "Kilimani, Nairobi", center_lon: 36.787, center_lat: -1.29, bbox: [36.778, -1.299, 36.796, -1.281] };
export const AOI_MOMBASA: AoiSummary = { ...AOI_HURUMA, aoi_code: "mombasa", name: "Mombasa Old Town / Kilindini", center_lon: 39.668, center_lat: -4.061, phenomenon: "coastal_subsidence",
  bbox: [39.659, -4.07, 39.677, -4.052] };
export const AOIS: AoiSummary[] = [AOI_HURUMA, AOI_KILIMANI, AOI_MOMBASA];

const N_MONTHS = 3;
/** Two square buildings, three months: 0 measured and sinking, 1 not measured. */
export function bundle(over: Partial<BundleHeader> = {}, aoi: AoiSummary = AOI_HURUMA): Bundle {
  const nan = Number.NaN;
  const sq = (lon: number, lat: number) => [lon, lat, lon + 0.0001, lat, lon + 0.0001, lat + 0.0001, lon, lat + 0.0001, lon, lat];
  const ringCoords = Float32Array.from([...sq(36.874, -1.251), ...sq(36.875, -1.252)]);
  const header = {
    aoi: { code: aoi.aoi_code, name: aoi.name, center_lon: aoi.center_lon, center_lat: aoi.center_lat, side_m: aoi.side_m, phenomenon: aoi.phenomenon,
           footprint_source: aoi.footprint_source, narrative: aoi.narrative, bbox: aoi.bbox, reference: { lon: 36.87, lat: -1.25, note: "stable ground" } },
    n_buildings: 2, n_months: N_MONTHS, sigma_max: 2, r2_min: 0.7, n_coh_epochs: 0, dates: ["2025-01-01", "2025-02-01", "2025-03-01"], soil_classes: ["clay"],
    block_grid: { nx: 1, ny: 1, n_blocks: 1, minlon: 36.865, minlat: -1.26, cell_lon_deg: 0.018, cell_lat_deg: 0.018 },
    data_provenance: "insar",
    dataset: { generation_id: "gen-test", layers: {}, processing_mode: "single_look",
               quality: { deformation_origin: "satellite_derived", stacks: [], min_epochs: 24, meets_min_epochs: true, max_gap_days: 36, temporal_gaps_flagged: [],
                          freshness: { last_acquisition: "2025-03-01", limit_days: 90, limit_status: "provisional", applies: true },
                          external_validation: "NOT VALIDATED", horizontal_drift: { reportable: false, classification: "unavailable", processed_mode: "single_look" } } },
    identity: { wsp_ids: [], linked: 0, unresolved: 2, shared: 0, lifecycle_checked: false, note: null },
    arrays: [], ...over,
  } as unknown as BundleHeader;
  return {
    header,
    byBuildingId: new Map([[101, 0], [102, 1]]),
    buildingId: Int32Array.from([101, 102]),
    heightM: Float32Array.from([6, 9]), insarHeightM: Float32Array.from([6.5, nan]), insarHeightSigmaM: Float32Array.from([1, nan]),
    fusedHeightM: Float32Array.from([6.2, 9]), heightImputed: Uint8Array.from([0, 0]), insarPixelShare: Uint16Array.from([1, 1]), nFloors: Int16Array.from([2, 3]),
    riparianDistM: Float32Array.from([52, -1]), shorelineDistM: Float32Array.from([-1, -1]), reclaimedLand: Uint8Array.from([0, 0]),
    classification: Uint8Array.from([4, 5]), structuralFlagState: Uint8Array.from([0, 0]),
    velocityAccelMmYr2: Float32Array.from([-1, nan]), trendSlopeMmYr: Float32Array.from([-4, nan]), seasonalAmplitudeMm: Float32Array.from([1, nan]),
    trendR2: Float32Array.from([0.9, nan]), failureMode: Uint8Array.from([0, 0]), dangerLevel: Uint8Array.from([2, 0]),
    velocitySigmaMmYr: Float32Array.from([0.8, nan]), velocityEwSigmaMmYr: Float32Array.from([nan, nan]), insarMeasured: Uint8Array.from([1, 0]),
    wspIndex: Int32Array.from([-1, -1]), cohortCompositePct: Uint8Array.from([70, 50]), cohortShearPct: Uint8Array.from([50, 50]), cohortSize: Uint16Array.from([2, 2]),
    blockId: Uint16Array.from([0, 0]), cohortBlockPct: Uint8Array.from([60, 50]),
    ringCoords, ringOffsets: Int32Array.from([0, 10, 20]),
    displacementMm: Float32Array.from([0, -0.5, -1, nan, nan, nan]), trendDisplacementMm: Float32Array.from([0, -0.5, -1, nan, nan, nan]),
    velocityMmYr: Float32Array.from([0, -5, -6, nan, nan, nan]), velocityHorizontalEw: Float32Array.from([nan, nan, nan, nan, nan, nan]),
    coherence: Float32Array.from([0.8, 0.8, 0.8, nan, nan, nan]), cohSeries: new Float32Array(0),
    compositeRisk: Float32Array.from([0.4, nan]),
    blockCount: Int32Array.from([2]), blockWorstVelocity: Float32Array.from([-6]), blockMeanRisk: Float32Array.from([0.4]), blockMaxRisk: Float32Array.from([0.4]),
    blockConfirmed: Int32Array.from([0]),
  } as unknown as Bundle;
}

/** A basemap archive as the installed one describes itself: it reaches Nairobi and Mombasa, not Nakuru. */
export function basemap(over: Partial<BasemapInfo> = {}): BasemapInfo {
  return { available: true, url: "/tiles/nairobi.pmtiles", bounds: [36.6, -4.3, 39.9, -1.05], maxZoom: 15,
           layers: new Set(["boundaries", "buildings", "earth", "landcover", "landuse", "places", "pois", "roads", "water"]),
           name: "Protomaps Basemap 4.15.2", osmDate: "2026-12-09", reason: null, ...over };
}
