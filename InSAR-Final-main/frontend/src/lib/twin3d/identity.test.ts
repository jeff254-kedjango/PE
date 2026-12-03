import { describe, expect, it } from "vitest";
import { classifyRef, describeHeight, evidenceLabel, readBuilding, sourceLabel } from "./identity";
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
      evidenceStatus: "matched_across_sources", canonicalSource: "google", heightKind: "nominal_height_unknown", heightM: 3, levels: null, baseElevationM: 1600 });
    const candidate = readBuilding("tile-a", t.columns, 1);
    expect(candidate?.ref).toEqual({ kind: "candidate", candidateId: TILE_INFO.candidates[1] });
    expect(candidate?.properties).toMatchObject({ wspId: "", identityKind: "candidate", heightKind: "source_reported", heightM: 12, levels: 4, sources: 1 });
    expect(candidate?.index).toBe(1);
    expect(candidate?.tileId).toBe("tile-a");
  });

  it("never makes an identity out of a row that contradicts itself", () => {
    const row = (over: Record<string, unknown>) => {
      const base: Record<string, unknown> = { building_ref: CAND, identity_kind: "candidate", wsp_id: "", candidate_id: CAND, evidence_status: "under_review",
        canonical_source: "osm", canonical_footprint_id: "osm:way/1", n_sources: 1, height_m: 3, height_kind: "nominal_height_unknown", levels: -1, base_elevation_m: 10, ...over };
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
