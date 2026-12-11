// The map style is built from what is really there: no source, no layer; a layer's visibility and opacity are its
// workspace layer's; water is one colour family told apart by form.
import { describe, expect, it } from "vitest";
import { basemap } from "../../test-utils/workspaceFixtures";
import { scene } from "../../test-utils/twin3dFixtures";
import { defaultLayerStates, type LayerId } from "./layers";
import { BASEMAP_SOURCE, DEM_SOURCE, IDENTITY_FILL_LAYER, buildStyle, ownerOf } from "./mapStyle";
import { PALETTE } from "./palette";

type L = { id: string; type: string; source?: string; layout?: { visibility?: string }; paint?: Record<string, unknown>; metadata?: unknown; filter?: unknown };
const layersOf = (style: ReturnType<typeof buildStyle>) => style.layers as unknown as L[];
const byOwner = (style: ReturnType<typeof buildStyle>, owner: LayerId) => layersOf(style).filter((l) => ownerOf(l) === owner);
const terrain = scene().terrain;

describe("the workspace's map style", () => {
  it("draws only a ground colour when neither the twin nor a basemap is there", () => {
    const style = buildStyle({ theme: "natural", basemap: null, terrain: null, layers: defaultLayerStates() });
    expect(layersOf(style).map((l) => l.id)).toEqual(["land"]);
    expect(Object.keys(style.sources)).toEqual([]);
    expect(style.terrain).toBeUndefined();
  });

  it("adds terrain, relief and the elevation tint from the twin's elevation tiles — and nothing of the basemap", () => {
    const style = buildStyle({ theme: "natural", basemap: null, terrain, layers: defaultLayerStates() });
    expect(Object.keys(style.sources)).toEqual([DEM_SOURCE]);
    expect((style.sources[DEM_SOURCE] as { encoding: string; maxzoom: number }).encoding).toBe("terrarium");
    expect(style.terrain).toEqual({ source: DEM_SOURCE, exaggeration: 1 });       // true scale: buildings carry absolute heights
    // a change is drawn at once: the terrain's cached textures are not refreshed while a paint property is in transition
    expect(style.transition).toEqual({ duration: 0, delay: 0 });
    expect(byOwner(style, "relief").map((l) => l.type)).toEqual(["hillshade"]);
    expect(byOwner(style, "relief")[0].layout?.visibility).toBe("visible");
    expect(byOwner(style, "elevationTint").map((l) => [l.type, l.layout?.visibility])).toEqual([["color-relief", "none"]]);   // off by default
    expect(layersOf(style).some((l) => l.source === BASEMAP_SOURCE)).toBe(false);
  });

  it("draws roads, water, vegetation, trees and water points from the basemap archive, each under its own layer", () => {
    const style = buildStyle({ theme: "natural", basemap: basemap(), terrain, layers: defaultLayerStates() });
    for (const owner of ["roads", "waterBodies", "waterways", "wetlands", "treeCover", "greenSpace", "scrubFarm", "mappedTrees", "waterPoints", "footprints", "labels"] as LayerId[]) {
      expect(byOwner(style, owner).length, owner).toBeGreaterThan(0);
      for (const l of byOwner(style, owner)) expect(l.source, l.id).toBe(BASEMAP_SOURCE);
    }
    // road hierarchy: highway, main road and street are separate ribbons with casings
    expect(byOwner(style, "roads").map((l) => l.id)).toEqual(expect.arrayContaining(["road-highway", "road-major", "road-minor", "road-highway-casing", "road-path", "road-rail"]));
    // on by default / off by default
    expect(byOwner(style, "roads").every((l) => l.layout?.visibility === "visible")).toBe(true);
    expect(byOwner(style, "waterPoints").every((l) => l.layout?.visibility === "none")).toBe(true);
  });

  it("keeps water in one blue family and tells its kinds apart by form", () => {
    const style = buildStyle({ theme: "natural", basemap: basemap(), terrain, layers: defaultLayerStates() });
    const c = PALETTE.natural;
    const get = (id: string) => layersOf(style).find((l) => l.id === id) as L;
    expect(get("water-fill").paint?.["fill-color"]).toBe(c.water);
    expect(get("waterway-river").paint?.["line-color"]).toBe(c.river);
    expect(get("waterway-river").paint?.["line-dasharray"]).toBeUndefined();          // a river: a solid line
    expect(get("waterway-canal").paint?.["line-dasharray"]).toEqual([4, 2]);           // a canal: dashed
    expect(get("waterway-drain").paint?.["line-dasharray"]).toEqual([1, 2]);           // a drain: dotted
    expect(get("water-points").type).toBe("circle");                                   // a water point: a point
    const blueish = (hex: string) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)); return b > r && g > r; };
    for (const colour of [c.water, c.river, c.stream, c.canal, c.wetland, c.waterPoint]) expect(blueish(colour), colour).toBe(true);
    // vegetation is green, and tree cover is the darkest of it
    const greenish = (hex: string) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)); return g > r && g > b; };
    for (const colour of [c.treeCover, c.greenSpace, c.tree]) expect(greenish(colour), colour).toBe(true);
  });

  it("follows the layer states: a layer switched off is hidden, a faded one is drawn fainter", () => {
    const states = defaultLayerStates();
    states.roads = { on: false, opacity: 1 };
    states.treeCover = { on: true, opacity: 0.5 };
    states.elevationTint = { on: true, opacity: 0.4 };
    const style = buildStyle({ theme: "dark", basemap: basemap(), terrain, layers: states });
    expect(byOwner(style, "roads").every((l) => l.layout?.visibility === "none")).toBe(true);
    expect(byOwner(style, "treeCover").find((l) => l.id === "veg-trees")?.paint?.["fill-opacity"]).toBeCloseTo(0.475);
    expect(byOwner(style, "elevationTint")[0].layout?.visibility).toBe("visible");
    expect(byOwner(style, "elevationTint")[0].paint?.["color-relief-opacity"]).toBeCloseTo(0.3);
    expect((layersOf(style)[0].paint as { "background-color": string })["background-color"]).toBe(PALETTE.dark.land);
  });

  it("leaves out a source layer the archive does not hold", () => {
    const style = buildStyle({ theme: "natural", basemap: basemap({ layers: new Set(["roads"]) }), terrain: null, layers: defaultLayerStates() });
    expect(byOwner(style, "roads").length).toBeGreaterThan(0);
    for (const owner of ["waterBodies", "waterways", "treeCover", "mappedTrees", "waterPoints", "footprints"] as LayerId[]) expect(byOwner(style, owner), owner).toEqual([]);
  });

  it("draws registered identities only when the layer hands them in", () => {
    const base = { theme: "natural" as const, basemap: null, terrain: null, layers: { ...defaultLayerStates(), identities: { on: true, opacity: 1 } } };
    expect(layersOf(buildStyle(base)).some((l) => l.id === IDENTITY_FILL_LAYER)).toBe(false);
    const withData = buildStyle({ ...base, identities: { type: "FeatureCollection", features: [] } });
    expect(byOwner(withData, "identities").map((l) => l.id)).toEqual([IDENTITY_FILL_LAYER, "identities-edge"]);
  });
});
