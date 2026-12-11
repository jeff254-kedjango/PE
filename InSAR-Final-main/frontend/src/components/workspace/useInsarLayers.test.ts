// The InSAR study area as layers of the city scene: the footprints stand on the ground heights they are given, the
// layers follow the workspace's switches, and a pick selects by row. SYNTHETIC fixture (test-utils).
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import * as contact from "../../lib/contact";
import type { GroundHeights } from "../../lib/workspace/dem";
import { bundle } from "../../test-utils/workspaceFixtures";
import { insarDeckLayers } from "./insarDeckLayers";
import { useInsarLayers, type InsarLayersInput } from "./useInsarLayers";

type DeckLayer = { id: string; props: Record<string, any> };
const flat: GroundHeights = { vertex: new Float32Array(10), base: new Float32Array(2), mean: new Float32Array(2), fromTerrain: false };
/** Building 0 on a slope (ground 1650 … 1654 m under it), building 1 on level ground at 1700 m. */
const sloped: GroundHeights = { vertex: Float32Array.from([1650, 1652, 1654, 1652, 1650, 1700, 1700, 1700, 1700, 1700]), base: Float32Array.from([1650, 1700]),
  mean: Float32Array.from([1651.6, 1700]), fromTerrain: true };

function setup(over: Partial<InsarLayersInput> = {}) {
  const b = bundle();
  const onSelect = vi.fn(), flyTo = vi.fn();
  const input: InsarLayersInput = {
    bundle: b, activeCode: "huruma", metric: "rank", monthIdx: 0, selectedRow: null, onSelect,
    show: { buildings: true, blocks: false, watch: false, reference: true, shops: true }, ground: flat, groundAt: () => 0, flyTo,
    deepLinkBuilding: null, onDeepLinkFocus: () => undefined, ...over,
  };
  const hook = renderHook((p: InsarLayersInput) => useInsarLayers(p), { initialProps: input });
  const layers = () => insarDeckLayers(hook.result.current.overlay) as DeckLayer[];
  const ids = () => layers().map((l) => l.id);
  const buildings = () => layers().find((l) => l.id === "buildings-3d") as DeckLayer;
  return { b, input, hook, layers, ids, buildings, onSelect, flyTo };
}

describe("the InSAR study area as layers of the scene", () => {
  it("draws nothing until the ground heights are known, and nothing without a bundle", () => {
    expect(setup({ ground: null }).layers()).toEqual([]);
    expect(setup({ ground: null }).hook.result.current.overlay).toBeNull();
    expect(setup({ bundle: null }).layers()).toEqual([]);
  });

  it("keeps the map libraries out of the workspace's first chunk: the hook hands over plain data, not deck.gl layers", () => {
    const o = setup().hook.result.current.overlay;
    expect(o).not.toBeNull();
    expect(o?.positions).toBeInstanceOf(Float32Array);
    expect(Object.values(o ?? {}).some((v) => typeof v === "object" && v !== null && "props" in (v as object))).toBe(false);
    // (the hook's module does not import deck.gl at all: see chunks.test.ts for the build, and this for the source)
    const source = readFileSync(resolve(__dirname, "useInsarLayers.ts"), "utf8") + readFileSync(resolve(__dirname, "CityWorkspace.tsx"), "utf8")
      + readFileSync(resolve(__dirname, "../../lib/workspace/basemap.ts"), "utf8");
    expect(source).not.toMatch(/from "@deck\.gl|from "maplibre-gl"|^import \{[^}]*\} from "pmtiles"/m);
  });

  it("stands every footprint on the ground under it: from the lowest ground up to its height above the mean ground", () => {
    const { buildings, b } = setup({ ground: sloped });
    const attrs = buildings().props.data.attributes;
    expect(attrs.getPolygon.size).toBe(3);
    const pos = attrs.getPolygon.value as Float32Array, rise = attrs.getElevation.value as Float32Array;
    // lon and lat are the bundle's own; the third component is the lowest ground under the footprint
    expect(pos[0]).toBe(b.ringCoords[0]); expect(pos[1]).toBe(b.ringCoords[1]);
    expect([pos[2], pos[5], pos[14]]).toEqual([1650, 1650, 1650]);
    expect(pos[17]).toBe(1700);
    // roof = mean ground + the building's height (6.2 m fused; 9 m): the prism is base → roof
    expect(rise[0]).toBeCloseTo(1651.6 - 1650 + 6.2, 3);
    expect(rise[5]).toBeCloseTo(9, 3);
    expect(buildings().props.extruded).toBe(true);
    expect(buildings().props.positionFormat).toBe("XYZ");
  });

  it("is the flat scene it was when there is no terrain", () => {
    const { buildings } = setup();
    const pos = buildings().props.data.attributes.getPolygon.value as Float32Array;
    expect([pos[2], pos[17]]).toEqual([0, 0]);
    expect((buildings().props.data.attributes.getElevation.value as Float32Array)[0]).toBeCloseTo(6.2, 3);
  });

  it("follows the workspace's switches", () => {
    const all = setup({ show: { buildings: true, blocks: true, watch: true, reference: true, shops: true } });
    expect(all.ids()).toEqual(["block-overlay", "buildings-3d", "watch-overlay", "reference-ring", "reference-label", "shop-pins", "shop-confirmed-shield"]);
    expect((all.layers().find((l) => l.id === "reference-ring") as DeckLayer).props.data).toHaveLength(1);
    const none = setup({ show: { buildings: false, blocks: false, watch: false, reference: false, shops: false } });
    expect(none.ids()).toEqual([]);                                  // off is off: no (empty) layer is left on the map
    const onlyReference = setup({ show: { buildings: false, blocks: false, watch: false, reference: true, shops: false } });
    expect(onlyReference.ids()).toEqual(["reference-ring", "reference-label"]);
  });

  it("puts the watch cohort's outline at roof level and lists it worst first", () => {
    const { layers, hook } = setup({ ground: sloped, show: { buildings: true, blocks: false, watch: true, reference: false, shops: false } });
    expect(hook.result.current.watchOrder).toEqual([0]);                           // building 0 is MIXED_SIGNAL
    const outline = (layers().find((l) => l.id === "watch-overlay") as DeckLayer).props.data[0].polygon as number[][];
    expect(outline[0][2]).toBeCloseTo(1651.6 + 6.2 + 0.3, 2);
  });

  it("colours by the chosen reading; an unmeasured building is never on the ramp", () => {
    const rank = setup();
    const colour = (s: ReturnType<typeof setup>, building: number) => Array.from((s.buildings().props.data.attributes.getFillColor.value as Uint8Array).slice(building * 5 * 4, building * 5 * 4 + 4));
    expect(colour(rank, 1)).toEqual([71, 85, 105, 90]);                             // no data: flat slate, in every reading
    const velocity = setup({ metric: "subsidence", monthIdx: 2 });
    expect(colour(velocity, 1)).toEqual([71, 85, 105, 90]);
    const moving = colour(velocity, 0);                                             // −6 mm/yr: on the red–amber side of the ramp
    expect(moving[0]).toBeGreaterThan(200);
    expect(moving[2]).toBeLessThan(80);
    const drift = setup({ metric: "drift", monthIdx: 2 });
    expect(colour(drift, 0)).toEqual([71, 85, 105, 90]);                            // drift not measured (single look): no data, not "no drift"
  });

  it("marks the selected building in the selection colour, and a pick selects by row", () => {
    const s = setup({ selectedRow: 0 });
    const c = Array.from((s.buildings().props.data.attributes.getFillColor.value as Uint8Array).slice(0, 4));
    expect(c[3]).toBe(255);
    expect(c[2]).toBeGreaterThan(230);                                              // white ↔ cyan: never a colour of the data ramp
    expect(s.buildings().props.onClick({ index: 1 })).toBe(true);                   // handled: the scene's own click does not clear it
    expect(s.onSelect).toHaveBeenCalledWith(1);
    expect(s.buildings().props.onClick({ index: -1 })).toBe(false);
  });

  it("focuses a building: selects it and moves the camera to it", () => {
    const s = setup();
    s.hook.result.current.focusBuilding(1);
    expect(s.onSelect).toHaveBeenCalledWith(1);
    expect(s.flyTo).toHaveBeenCalledWith([expect.closeTo(36.87504, 4), expect.closeTo(-1.25196, 4)], 17);
  });

  it("selects the deep-linked building once its study area is loaded", () => {
    const onDeepLinkFocus = vi.fn();
    const s = setup({ deepLinkBuilding: 102, onDeepLinkFocus });
    expect(s.onSelect).toHaveBeenCalledWith(1);
    expect(onDeepLinkFocus).toHaveBeenCalledTimes(1);
    expect(setup({ deepLinkBuilding: 999 }).onSelect).not.toHaveBeenCalled();       // not in this study area: nothing is selected
  });

  it("opens the contact stream only while there is a study area a pulse could land on", () => {
    const subscribe = vi.spyOn(contact, "subscribeContact").mockReturnValue(() => undefined);
    try {
      setup({ bundle: null, activeCode: null });                                  // a city without a study area: no connection
      expect(subscribe).not.toHaveBeenCalled();
      const s = setup();
      expect(subscribe).toHaveBeenCalledTimes(1);
      s.hook.rerender({ ...s.input, activeCode: "kilimani" });                     // another study area: the same stream
      expect(subscribe).toHaveBeenCalledTimes(1);
    } finally {
      subscribe.mockRestore();
    }
  });

  it("describes what is under the pointer, and keeps a block's score apart from a building's reading", () => {
    const s = setup();
    expect(s.hook.result.current.getTooltip({ layer: { id: "buildings-3d" }, index: 1 })?.text).toContain("no data — not measured by InSAR");
    const block = s.hook.result.current.getTooltip({ layer: { id: "block-overlay" }, object: { count: 2, worstVelocity: -6, meanRisk: 0.4, maxRisk: 0.4, confirmed: 0 } });
    expect(block?.text).toContain("worst velocity: -6.0 mm/yr");
    expect(s.hook.result.current.getTooltip({ layer: { id: "reference-ring" }, object: { note: "stable ground" } })?.text).toBe("⚓ reference\nstable ground");
    expect(s.hook.result.current.getTooltip({ layer: null })).toBeNull();
  });
});
