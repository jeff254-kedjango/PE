// The relationship the layer panel relies on: every style layer the map generates is controlled by exactly one
// workspace layer (its parent), a parent's switch reaches ALL of its generated children and nothing else, and its
// opacity control reaches every child it should. Checked on the style as it is really built — not on a list of ids
// kept by hand — so a style layer added without a parent, or a child the switch misses, fails here.
import { describe, expect, it } from "vitest";
import { basemap } from "../../test-utils/workspaceFixtures";
import { scene } from "../../test-utils/twin3dFixtures";
import { DECK_LAYERS, LAYER, LAYERS, defaultLayerStates, type LayerId, type LayerStates } from "./layers";
import type { InfraCollection } from "./infrastructure";
import {
  BASEMAP_SOURCE, CANVAS_LAYER, GREEN_SPACE_KINDS, POINT_MIN_ZOOM, TREE_COVER_KINDS, TREE_POINT_KINDS, WATER_POINT_KINDS, buildStyle, describeStyle,
  type IdentityCollection,
} from "./mapStyle";

const terrain = scene().terrain;
const identities: IdentityCollection = { type: "FeatureCollection", features: [] };
const allOn = (): LayerStates => Object.fromEntries(LAYERS.map((l) => [l.id, { on: l.kind === "map", opacity: 1 }])) as LayerStates;
/** The style with every source present (archive with all its layers, terrain, registry footprints, infrastructure records). */
const infrastructure: InfraCollection = { type: "FeatureCollection", features: [] };
const build = (layers: LayerStates, theme: "natural" | "dark" = "natural") => buildStyle({ theme, basemap: basemap(), terrain, layers, identities, infrastructure });
const full = () => describeStyle(build(allOn()));
const childrenOf = (owner: LayerId) => full().filter((l) => l.owner === owner).map((l) => l.id);
const styleOwners = () => [...new Set(full().map((l) => l.owner).filter((o): o is LayerId => o !== null))];
type Raw = { id: string; type: string; "source-layer"?: string; filter?: unknown; minzoom?: number; paint?: Record<string, unknown> };
const raw = (id: string) => (build(allOn()).layers as unknown as Raw[]).find((l) => l.id === id) as Raw;

describe("every generated style layer has a parent control", () => {
  it("leaves only the ground colour without a parent", () => {
    expect(full().filter((l) => l.owner === null).map((l) => l.id)).toEqual([CANVAS_LAYER]);
  });

  it("generates these children per parent (the full list, so a change is a decision)", () => {
    expect(Object.fromEntries(styleOwners().sort().map((o) => [o, childrenOf(o)]))).toEqual({
      boundaries: ["boundaries"],
      elevationTint: ["elevation-tint"],
      footprints: ["footprints-fill", "footprints-edge"],
      greenSpace: ["veg-green", "veg-protected"],
      identities: ["identities-fill", "identities-edge"],
      infraBridges: ["infra-bridges-fill", "infra-bridges-line", "infra-bridges-point"],
      infraDams: ["infra-dams-fill", "infra-dams-line"],
      infraFacilities: ["infra-facilities-fill", "infra-facilities-point"],
      infraRoads: ["infra-roads"],
      labels: ["water-labels", "road-labels", "place-labels"],
      landUse: ["landuse-residential", "landuse-developed", "landuse-institutional", "landuse-sand"],
      mappedTrees: ["trees"],
      relief: ["relief"],
      roads: ["road-path", "road-minor-casing", "road-major-casing", "road-highway-casing", "road-minor", "road-major", "road-highway", "road-rail"],
      scrubFarm: ["veg-scrub", "veg-farmland"],
      treeCover: ["veg-trees", "veg-trees-edge"],
      waterBodies: ["water-fill", "water-edge"],
      waterPoints: ["water-points"],
      waterways: ["waterway-river", "waterway-stream", "waterway-canal", "waterway-drain"],
      wetlands: ["wetland-fill", "wetland-edge"],
    });
  });

  it("accounts for every drawable layer of the registry: drawn by the style, or by deck.gl — never by neither or both", () => {
    const byStyle = new Set(styleOwners());
    for (const l of LAYERS) {
      const inStyle = byStyle.has(l.id), inDeck = (DECK_LAYERS[l.id]?.length ?? 0) > 0;
      if (l.kind === "status") expect([l.id, inStyle, inDeck]).toEqual([l.id, false, false]);       // nothing is ever drawn for a status entry
      else expect([l.id, inStyle !== inDeck]).toEqual([l.id, true]);
    }
    for (const owner of byStyle) expect(LAYER[owner].kind, owner).toBe("map");
  });

  it("is the same set of layers and parents in the dark base map", () => {
    const dark = describeStyle(build(allOn(), "dark")).map((l) => [l.id, l.owner, l.requires.join()]);
    expect(dark).toEqual(full().map((l) => [l.id, l.owner, l.requires.join()]));
  });
});

describe("a parent's switch reaches every child, and only its children", () => {
  it.each(LAYERS.filter((l) => l.kind === "map").map((l) => l.id))("%s", (owner) => {
    const states = allOn();
    states[owner] = { on: false, opacity: 1 };
    const after = describeStyle(build(states));
    const before = full();
    for (const l of after) {
      const wasVisible = before.find((b) => b.id === l.id)?.visible;
      const shouldHide = l.owner === owner || l.requires.includes(owner);
      expect([l.id, l.visible]).toEqual([l.id, shouldHide ? false : wasVisible]);
    }
    // … and switching it back on restores exactly what there was
    expect(describeStyle(build(allOn()))).toEqual(before);
  });

  it("draws nothing but the ground when every layer is off", () => {
    const off = Object.fromEntries(LAYERS.map((l) => [l.id, { on: false, opacity: 1 }])) as LayerStates;
    expect(describeStyle(build(off)).filter((l) => l.visible).map((l) => l.id)).toEqual([CANVAS_LAYER]);
  });

  it("does not name a street or a river whose own layer is off, and names it again when it is back", () => {
    const visible = (states: LayerStates) => new Set(describeStyle(build(states)).filter((l) => l.visible).map((l) => l.id));
    const noRoads = allOn(); noRoads.roads = { on: false, opacity: 1 };
    expect(visible(noRoads).has("road-labels")).toBe(false);
    expect(visible(noRoads).has("place-labels")).toBe(true);                     // place names do not depend on the roads
    expect(visible(noRoads).has("water-labels")).toBe(true);
    const noRivers = allOn(); noRivers.waterways = { on: false, opacity: 1 };
    expect(visible(noRivers).has("water-labels")).toBe(false);
    expect(visible(noRivers).has("road-labels")).toBe(true);
    const noNames = allOn(); noNames.labels = { on: false, opacity: 1 };
    for (const id of ["road-labels", "water-labels", "place-labels"]) expect(visible(noNames).has(id), id).toBe(false);
    expect(visible(allOn()).has("road-labels")).toBe(true);
  });
});

describe("a parent's opacity control reaches every child it should", () => {
  const scaled = (base: unknown, now: unknown, k: number) =>
    typeof base === "number" ? Math.abs((now as number) - base * k) < 1e-9 : JSON.stringify(now) === JSON.stringify(["*", base, k]);

  it("offers an opacity control exactly for the parents whose children can all be faded", () => {
    for (const owner of styleOwners()) {
      const fadeable = full().filter((l) => l.owner === owner).every((l) => l.opacity.length > 0);
      expect([owner, LAYER[owner].fade === true]).toEqual([owner, fadeable]);
    }
  });

  it.each(LAYERS.filter((l) => l.fade).map((l) => l.id))("%s: every child's opacity follows the control", (owner) => {
    const at = (opacity: number) => { const s = allOn(); s[owner] = { on: true, opacity }; return build(s).layers as unknown as Raw[]; };
    const fullStrength = at(1), half = at(0.5);
    const kids = full().filter((l) => l.owner === owner);
    expect(kids.length).toBeGreaterThan(0);
    for (const kid of kids) {
      const a = fullStrength.find((l) => l.id === kid.id) as Raw, b = half.find((l) => l.id === kid.id) as Raw;
      expect(kid.opacity.length, kid.id).toBeGreaterThan(0);
      for (const prop of kid.opacity) expect([kid.id, prop, scaled(a.paint?.[prop], b.paint?.[prop], 0.5)]).toEqual([kid.id, prop, true]);
    }
    // nothing that belongs to another parent changed
    for (const l of half) if (!kids.some((k) => k.id === l.id)) expect(l.paint, l.id).toEqual((fullStrength.find((x) => x.id === l.id) as Raw).paint);
  });

  it("fades a point's outline with the point (a faded tree is not left as a ring)", () => {
    expect(full().find((l) => l.id === "trees")?.opacity).toEqual(["circle-opacity", "circle-stroke-opacity"]);
    expect(full().find((l) => l.id === "water-points")?.opacity).toEqual(["circle-opacity", "circle-stroke-opacity"]);
  });
});

describe("individual mapped trees are not woodland, and woodland is not canopy", () => {
  it("draws single trees from the archive's POINT features and woodland from its POLYGONS — two layers, two parents", () => {
    const trees = raw("trees"), wood = raw("veg-trees");
    expect([trees.type, trees["source-layer"], JSON.stringify(trees.filter)]).toEqual(["circle", "pois", JSON.stringify(["in", ["get", "kind"], ["literal", TREE_POINT_KINDS]])]);
    expect([wood.type, wood["source-layer"], JSON.stringify(wood.filter)]).toEqual(["fill", "landuse", JSON.stringify(["in", ["get", "kind"], ["literal", TREE_COVER_KINDS]])]);
    expect(TREE_POINT_KINDS).toEqual(["tree"]);
    expect(TREE_COVER_KINDS).toEqual(["wood", "forest"]);
    expect(GREEN_SPACE_KINDS.some((k) => TREE_COVER_KINDS.includes(k) || TREE_POINT_KINDS.includes(k))).toBe(false);
    expect(full().find((l) => l.id === "trees")?.owner).toBe("mappedTrees");
    expect(full().find((l) => l.id === "veg-trees")?.owner).toBe("treeCover");
  });

  it("switching the single trees off leaves the woodland, and the reverse", () => {
    const visible = (off: LayerId) => { const s = allOn(); s[off] = { on: false, opacity: 1 }; return new Set(describeStyle(build(s)).filter((l) => l.visible).map((l) => l.id)); };
    expect([visible("mappedTrees").has("trees"), visible("mappedTrees").has("veg-trees"), visible("mappedTrees").has("veg-trees-edge")]).toEqual([false, true, true]);
    expect([visible("treeCover").has("trees"), visible("treeCover").has("veg-trees")]).toEqual([true, false]);
  });

  it("asks for point features only from the zoom the archive carries them at", () => {
    expect(POINT_MIN_ZOOM).toBe(basemap().maxZoom);
    expect(raw("trees").minzoom).toBe(POINT_MIN_ZOOM);
    expect(raw("water-points").minzoom).toBe(POINT_MIN_ZOOM);
    expect(LAYER.mappedTrees.minZoom).toBe(POINT_MIN_ZOOM);
    expect(LAYER.waterPoints.minZoom).toBe(POINT_MIN_ZOOM);
  });

  it("says what each one is not", () => {
    expect(LAYER.treeCover.label).toBe("Woodland & forest (mapped)");
    expect(LAYER.treeCover.summary).toContain("not measured canopy");
    expect(LAYER.treeCover.limitation).toContain("not a canopy measurement");
    expect(LAYER.mappedTrees.summary).toContain("not a street-tree inventory");
    expect(LAYER.mappedTrees.limitation).toContain("An empty street is not a treeless street");
    expect(LAYER.waterways.limitation).toContain("not an engineered drainage network");
    expect(LAYER.waterPoints.limitation).toContain("not the water-distribution network");
    expect(LAYER.elevationTint.limitation).toContain("not land cover or vegetation");
    // the water-point filter claims only the kinds the installed archive holds (no wells, tanks or works)
    expect(WATER_POINT_KINDS).toEqual(["drinking_water", "water_point", "fountain"]);
    expect(LAYER.waterPoints.summary).not.toMatch(/well|kiosk|tank/i);
  });
});

describe("only what the sources hold is generated", () => {
  it("generates no child for a parent whose source is absent — there is nothing a stale switch could leave behind", () => {
    const noBasemap = describeStyle(buildStyle({ theme: "natural", basemap: null, terrain, layers: allOn(), identities: null }));
    expect(noBasemap.map((l) => l.id)).toEqual([CANVAS_LAYER, "elevation-tint", "relief"]);
    const noTerrain = describeStyle(buildStyle({ theme: "natural", basemap: basemap(), terrain: null, layers: allOn(), identities: null }));
    expect(noTerrain.some((l) => l.owner === "relief" || l.owner === "elevationTint" || l.owner === "identities")).toBe(false);
    expect(noTerrain.every((l) => l.id === CANVAS_LAYER || (build(allOn()).layers as unknown as { id: string; source?: string }[]).find((x) => x.id === l.id)?.source === BASEMAP_SOURCE)).toBe(true);
  });

  it("starts with the defaults the registry states", () => {
    const d = defaultLayerStates();
    expect([d.landUse.on, d.boundaries.on, d.waterPoints.on, d.identities.on]).toEqual([true, true, false, false]);
  });
});
