// The InSAR status of the twin's buildings: stated for every building, from a verified identity link or a study
// area's extent — never from position alone. SYNTHETIC fixtures: the fixture tile (three buildings; building 0 has a
// test wsp_id, 1 and 2 are candidates) and an invented study area over part of it.
import { describe, expect, it } from "vitest";
import type { Bundle } from "../bundle";
import { parseTile } from "../twin3d/glb";
import { readBuilding } from "../twin3d/identity";
import { buildTileMesh } from "../twin3d/mesh";
import type { AoiSummary } from "../useAois";
import { AOI_HURUMA, bundle } from "../../test-utils/workspaceFixtures";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";
import {
  SIMULATED_BIT, STATE_OF_CODE, buildInsarIndex, buildingAnchor, centreOf, classifyTwinBuilding, countStates, evaluateTile, identitiesOf, wspAt,
  type InsarSources,
} from "./insarStatus";

const parsed = parseTile(tileBytes());
const tile = { id: "r", mesh: buildTileMesh(parsed, TILE_INFO.transform), columns: parsed.columns };
const candidatesTile = (() => { const p = parseTile(tileBytes("m6-tile-candidates.glb")); return { id: "c", mesh: buildTileMesh(p, TILE_INFO.transform), columns: p.columns }; })();
const WSP = TILE_INFO.wsp_id;
const OTHER_WSP = "wsp:building:01M8HR6FWN0000000000000099";

// a study area over buildings 0 and 1 of the tile; building 2 (east, 36.8009) lies outside it
const AOI_TILE: AoiSummary = { ...AOI_HURUMA, aoi_code: "tile-area", name: "Tile study area", center_lon: 36.8003, center_lat: -1.2997, bbox: [36.799, -1.301, 36.8007, -1.298] };
const AOIS = [AOI_TILE, AOI_HURUMA];

/** A generation of the tile's study area whose record 0 is linked to `linked` (and record 1 to nothing). Record 1's
 *  footprint is put EXACTLY on twin building 1 — a position match that must never make it "analysed". */
function generation({ linked = WSP as string | null, synthetic = false } = {}): Bundle {
  const b = bundle({ ...(synthetic ? { data_provenance: "synthetic" } : {}), identity: { wsp_ids: linked ? [linked] : [], linked: linked ? 1 : 0, unresolved: 1, shared: 0, lifecycle_checked: false, note: null } } as never, AOI_TILE);
  const [lon, lat] = TILE_INFO.centres[1];
  const d = 0.00002;
  return { ...b, wspIndex: Int32Array.from(linked ? [0, -1] : [-1, -1]),
           ringCoords: Float32Array.from([lon - d, lat - d, lon + d, lat - d, lon + d, lat + d, lon - d, lat + d, lon - d, lat - d, ...Array.from(b.ringCoords.slice(10))]) } as Bundle;
}
const sources = (over: Partial<InsarSources> = {}): InsarSources => ({ aois: AOIS, registryError: null, bundles: new Map([["tile-area", generation()]]), ...over });
const ref = (k: number) => readBuilding("r", tile.columns, k)!.ref;
const status = (k: number, s = sources()) => classifyTwinBuilding(buildInsarIndex(s), ref(k), centreOf(tile.mesh, k));

describe("the InSAR status of a twin building", () => {
  it("is ANALYSED only through a verified identity link: the generation links a record to the building's wsp_id", () => {
    const s = status(0);
    expect(s.state).toBe("analysed");
    expect(s.links).toHaveLength(1);
    expect([s.links[0].aoiCode, s.links[0].rows]).toEqual(["tile-area", [0]]);
    expect(s.aoi?.aoi_code).toBe("tile-area");
    expect(s.simulated).toBe(false);
  });

  it("is IN COVERAGE, AWAITING for a building inside a study area without a link — even with a record drawn exactly on it", () => {
    const s = status(1);                                  // a candidate: no permanent identity; record 1 sits on it
    expect(s.state).toBe("awaiting");
    expect(s.links).toEqual([]);
    expect(s.reason).toContain("never by position");
    // a permanent identity the generation links nothing to: awaiting as well, not analysed by location
    const other = classifyTwinBuilding(buildInsarIndex(sources()), { kind: "wsp", wspId: OTHER_WSP }, centreOf(tile.mesh, 1));
    expect(other.state).toBe("awaiting");
    expect(other.reason).toContain("not a reading of low or no movement");
  });

  it("is never analysed by proximity: another identity linked at the same place gives this building nothing", () => {
    const s = status(0, sources({ bundles: new Map([["tile-area", generation({ linked: OTHER_WSP })]]) }));
    expect(s.state).toBe("awaiting");
    expect(s.links).toEqual([]);
  });

  it("is OUTSIDE COVERAGE for a building outside every study area", () => {
    const s = status(2);
    expect(s.state).toBe("outside");
    expect(s.aoi).toBeNull();
    expect(s.reason).toContain("not an observation of no movement");
  });

  it("is UNAVAILABLE when what decides it is not there: no registry, or the study area's data not loaded", () => {
    const down = status(1, sources({ aois: null, registryError: "unreachable", bundles: new Map() }));
    expect([down.state, down.reason]).toEqual(["unavailable", expect.stringContaining("did not answer (unreachable)")]);
    expect(status(1, sources({ aois: null, bundles: new Map() })).state).toBe("unavailable");
    const notLoaded = status(1, sources({ bundles: new Map() }));
    expect([notLoaded.state, notLoaded.aoi?.aoi_code]).toEqual(["unavailable", "tile-area"]);
    const failed = status(1, sources({ bundles: new Map(), bundleErrors: new Map([["tile-area", "HTTP 503"]]) }));
    expect(failed.reason).toContain("HTTP 503");
    // a verified link still holds while the registry is down: the link is the generation's, not the extent's
    expect(status(0, sources({ aois: null, registryError: "unreachable" })).state).toBe("analysed");
  });

  it("flags SIMULATED / not validated whenever the dataset that speaks about it is synthetic", () => {
    const synthetic = sources({ bundles: new Map([["tile-area", generation({ synthetic: true })]]) });
    expect([status(0, synthetic).state, status(0, synthetic).simulated]).toEqual(["analysed", true]);
    expect([status(1, synthetic).state, status(1, synthetic).simulated]).toEqual(["awaiting", true]);
    expect([status(2, synthetic).state, status(2, synthetic).simulated]).toEqual(["outside", false]);
  });
});

describe("every building of a tile, efficiently", () => {
  it("evaluates a tile once per index and counts the states", () => {
    const index = buildInsarIndex(sources({ bundles: new Map([["tile-area", generation({ synthetic: true })]]) }));
    const codes = evaluateTile(index, tile);
    expect(Array.from(codes, (c) => STATE_OF_CODE[c & 0x0f])).toEqual(["analysed", "awaiting", "outside"]);
    expect(Array.from(codes, (c) => !!(c & SIMULATED_BIT))).toEqual([true, true, false]);
    expect(evaluateTile(index, tile)).toBe(codes);                          // kept with the tile: not evaluated again
    // the candidates tile has the same three footprints, none with a permanent identity: two in the study area, one outside
    expect(countStates(index, [tile, candidatesTile])).toEqual({ analysed: 1, awaiting: 3, outside: 2, unavailable: 0, simulated: 4, total: 6 });
    // a new index (another bundle loaded) is a new evaluation
    expect(evaluateTile(buildInsarIndex(sources()), tile)).not.toBe(codes);
  });

  it("decides a tile that meets no study area without reading its buildings' positions", () => {
    const far = buildInsarIndex(sources({ aois: [AOI_HURUMA], bundles: new Map() }));
    expect(Array.from(evaluateTile(far, candidatesTile), (c) => STATE_OF_CODE[c])).toEqual(["outside", "outside", "outside"]);
  });

  it("reads identities from the tile's own rows: candidates have none", () => {
    expect([wspAt(tile.columns, 0), wspAt(tile.columns, 1), wspAt(candidatesTile.columns, 0)]).toEqual([WSP, null, null]);
    expect(identitiesOf(tile)).toEqual([{ k: 0, wsp: WSP }]);
    expect(identitiesOf(candidatesTile)).toEqual([]);
  });

  it("anchors a building at its roof", () => {
    const a = buildingAnchor(tile.mesh, 0)!;
    expect(a.lon).toBeCloseTo(TILE_INFO.centres[0][0], 4);
    expect(a.lat).toBeCloseTo(TILE_INFO.centres[0][1], 4);
    expect(a.top).toBeGreaterThan(TILE_INFO.drawn[0] + TILE_INFO.undulation[0]);   // above the ground it stands on
  });
});
