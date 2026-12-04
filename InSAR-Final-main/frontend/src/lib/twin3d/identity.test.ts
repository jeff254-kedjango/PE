import { describe, expect, it } from "vitest";
import { asElevation, classifyRef, describeElevation, describeHeight, evidenceLabel, readBuilding, sourceLabel, indexOfRef, refOf } from "./identity";
import { parseTile } from "./glb";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";

const WSP = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC";
const CAND = "m4cand:0123456789ab:0123456789abcdef0123";

describe("identity of a 3D building", () => {
  it("tells a permanent identity from a candidate reference and accepts nothing else", () => {
    expect(classifyRef(WSP)).toEqual({ kind: "wsp", wspId: WSP });
    expect(classifyRef(CAND)).toEqual({ kind: "candidate", candidateId: CAND });
    for (const bad of [null, undefined, "", "17", "wsp:building:short", "wsp:Building:01M8HR6FWM27TH6T93MWHCHKDC", "wsp:building:81M8HR6FWM27TH6T93MWHCHKDC",
      "m4cand:0123456789ab:xyz", "m4cand:0123456789ab:0123456789abcdef01234", `${WSP} `, `x${CAND}`]) {
      expect(classifyRef(bad as string | null)).toBeNull();
    }
  });

  it("reads a building's row from the tile metadata", () => {
    const t = parseTile(tileBytes());
    const admitted = readBuilding("tile-a", t.columns, 0);
    expect(admitted?.ref).toEqual({ kind: "wsp", wspId: TILE_INFO.wsp_id });
    expect(admitted?.properties).toMatchObject({ buildingRef: TILE_INFO.wsp_id, identityKind: "wsp_id", candidateId: TILE_INFO.candidates[0], sources: 3,
      evidenceStatus: "matched_across_sources", canonicalSource: "google", heightKind: "nominal_height_unknown", heightM: 3, levels: null, baseElevationM: 1600, drawnBaseM: 1600 });
    const candidate = readBuilding("tile-a", t.columns, 1);
    expect(candidate?.ref).toEqual({ kind: "candidate", candidateId: TILE_INFO.candidates[1] });
    expect(candidate?.properties).toMatchObject({ wspId: "", identityKind: "candidate", heightKind: "source_reported", heightM: 12, levels: 4, sources: 1 });
    expect(candidate?.index).toBe(1);
    expect(candidate?.tileId).toBe("tile-a");
  });

  // format /3: a tile of candidates only stores neither building_ref nor wsp_id — the reference IS the candidate_id
  it("reads the candidate reference of a tile that stores no building_ref, and never a permanent identity from it", () => {
    const t = parseTile(tileBytes("m6-tile-candidates.glb"));
    expect(t.columns.building_ref).toBeUndefined();
    for (let k = 0; k < 3; k++) {
      const b = readBuilding("tile-c", t.columns, k);
      expect(b?.ref).toEqual({ kind: "candidate", candidateId: TILE_INFO.candidates[k] });
      expect(b?.properties).toMatchObject({ buildingRef: TILE_INFO.candidates[k], identityKind: "candidate", wspId: "", candidateId: TILE_INFO.candidates[k] });
      expect(refOf(t.columns, k)).toBe(TILE_INFO.candidates[k]);
      expect(indexOfRef(t.columns, TILE_INFO.candidates[k])).toBe(k);
    }
    expect(indexOfRef(t.columns, TILE_INFO.wsp_id)).toBe(-1);
    // where building_ref is stored it is what selection resolves, and a candidate_id that has a wsp_id is not a reference
    const w = parseTile(tileBytes());
    expect(indexOfRef(w.columns, TILE_INFO.wsp_id)).toBe(0);
    expect(indexOfRef(w.columns, TILE_INFO.candidates[0])).toBe(-1);
    expect(indexOfRef(w.columns, TILE_INFO.candidates[2])).toBe(2);
    expect(indexOfRef({}, TILE_INFO.wsp_id)).toBe(-1);
  });

  // M6-E03: missing and zero stay apart all the way to what the panel is given
  it("reads an unknown surface elevation as unknown and a genuine 0 m as 0", () => {
    const t = parseTile(tileBytes());
    expect(readBuilding("t", t.columns, 0)?.properties).toMatchObject({ baseElevationM: 1600, drawnBaseM: 1600, geoidUndulationM: TILE_INFO.undulation[0] });
    expect(readBuilding("t", t.columns, 1)?.properties).toMatchObject({ baseElevationM: 0, drawnBaseM: 0 });
    expect(readBuilding("t", t.columns, 2)?.properties).toMatchObject({ baseElevationM: null, drawnBaseM: 1600 });
    expect([asElevation(0), asElevation(-0), asElevation(12.5), asElevation(-415)]).toEqual([0, -0, 12.5, -415]);
    for (const none of [-9999, "-9999", null, undefined, NaN, Infinity, "x"]) expect(asElevation(none)).toBeNull();
    // a tile without the column at all: unknown, not 0
    const { base_elevation_m: _gone, ...rest } = t.columns;
    expect(readBuilding("t", rest, 0)?.properties.baseElevationM).toBeNull();
  });

  it("words an unknown elevation as unknown, a zero as 0 m, and never shows the drawing level as an elevation", () => {
    expect(describeElevation({ baseElevationM: null })).toMatchObject({ unknown: true, label: "Unknown" });
    expect(describeElevation({ baseElevationM: null }).detail).toContain("that is not its elevation");
    expect(describeElevation({ baseElevationM: 0 })).toMatchObject({ unknown: false, label: "0 m" });
    expect(describeElevation({ baseElevationM: 1657.4 })).toMatchObject({ unknown: false, label: "1657 m" });
    expect(describeElevation({ baseElevationM: 1657.4 }).detail).toContain("not bare earth");
  });

  it("never makes an identity out of a row that contradicts itself", () => {
    const row = (over: Record<string, unknown>) => {
      const base: Record<string, unknown> = { building_ref: CAND, identity_kind: "candidate", wsp_id: "", candidate_id: CAND, evidence_status: "under_review",
        canonical_source: "osm", canonical_footprint_id: "osm:way/1", n_sources: 1, height_m: 3, height_kind: "nominal_height_unknown", levels: -1, base_elevation_m: 10, drawn_base_m: 10, ...over };
      return Object.fromEntries(Object.entries(base).map(([k, v]) => [k, [v]])) as never;
    };
    expect(readBuilding("t", row({}), 0)?.ref.kind).toBe("candidate");
    expect(readBuilding("t", row({ building_ref: WSP, identity_kind: "wsp_id", wsp_id: WSP }), 0)?.ref).toEqual({ kind: "wsp", wspId: WSP });
    // a candidate reference dressed as an identity, an identity without its wsp_id, a candidate that carries one, garbage
    expect(readBuilding("t", row({ identity_kind: "wsp_id" }), 0)).toBeNull();
    expect(readBuilding("t", row({ building_ref: WSP, identity_kind: "wsp_id", wsp_id: "" }), 0)).toBeNull();
    expect(readBuilding("t", row({ building_ref: WSP, identity_kind: "candidate", wsp_id: WSP }), 0)).toBeNull();
    expect(readBuilding("t", row({ wsp_id: WSP }), 0)).toBeNull();
    expect(readBuilding("t", row({ building_ref: "17" }), 0)).toBeNull();
    expect(readBuilding("t", row({ candidate_id: "m4cand:0123456789ab:ffffffffffffffffffff" }), 0)).toBeNull();
  });

  it("words a nominal drawing height as unknown and a source statement as unverified", () => {
    const unknown = describeHeight({ heightKind: "nominal_height_unknown", heightM: 3 });
    expect(unknown).toMatchObject({ unknown: true, label: "Height unknown" });
    expect(unknown.detail).toContain("nominal 3 m");
    expect(unknown.detail).toContain("not its height");
    const stated = describeHeight({ heightKind: "source_reported", heightM: 12.04 });
    expect(stated).toMatchObject({ unknown: false, label: "12 m" });
    expect(stated.detail).toContain("unverified");
    // anything the client does not know is not presented as a height
    expect(describeHeight({ heightKind: "measured_lidar", heightM: 9 }).unknown).toBe(true);
    expect(describeHeight({ heightKind: "source_reported", heightM: NaN }).unknown).toBe(true);
  });

  it("labels evidence states and sources in words", () => {
    expect(evidenceLabel("single_source_record")).toBe("Single-source record");
    expect(evidenceLabel("ambiguous_location_awaiting_verification")).toContain("awaiting verification");
    expect(evidenceLabel("something_new")).toBe("something new");
    expect(sourceLabel("google")).toBe("Google Open Buildings");
    expect(sourceLabel("other")).toBe("other");
  });
});
