// What each layer of the workspace says about itself HERE: a layer is offered only where its source really has
// something, and a dataset PE does not have can never be switched on. SYNTHETIC fixtures (test-utils).
import { describe, expect, it } from "vitest";
import { AOIS, AOI_HURUMA, basemap, bundle } from "../../test-utils/workspaceFixtures";
import { scene } from "../../test-utils/twin3dFixtures";
import { NO_BASEMAP } from "./basemap";
import { aoisOfCity, cityAt, cityOfAoi } from "./cities";
import {
  BUILDING_REPRESENTATION, DECK_LAYERS, LAYERS, availability, availabilityText, deckLayersAllowed, defaultLayerStates, isSwitchable, switchLayer,
  type AvailabilityContext, type LayerId,
} from "./layers";

const ctx = (over: Partial<AvailabilityContext> = {}): AvailabilityContext => ({
  city: "nairobi", basemap: basemap(), scene: scene({ counties: { nairobi: { buildings: 10, tiles: 1 }, mombasa: { buildings: 5, tiles: 1 }, nakuru: { buildings: 7, tiles: 1 } } },
    { counties: { nairobi: { extent: [36.64, -1.46, 37.13, -1.13] }, mombasa: { extent: [39.54, -4.18, 39.79, -3.89] }, nakuru: { extent: [35.39, -1.17, 36.62, 0.26] } } }),
  sceneState: "ready", aois: AOIS, insarError: null, activeAoi: AOI_HURUMA, bundle: bundle(), shops: { count: 0, partial: false, signedIn: true },
  flood: { state: "loading" }, landslide: { state: "loading" }, viewKm2: 0.5, ...over,
});
const state = (id: LayerId, c: AvailabilityContext) => availability(id, c).state;

describe("cities and study areas", () => {
  it("lists a study area under the city whose county frame its centre lies in", () => {
    expect(AOIS.map(cityOfAoi)).toEqual(["nairobi", "nairobi", "mombasa"]);
    expect(aoisOfCity(AOIS, "nairobi").map((a) => a.aoi_code)).toEqual(["huruma", "kilimani"]);
    expect(aoisOfCity(AOIS, "nakuru")).toEqual([]);                       // no study area was processed for Nakuru
    expect(aoisOfCity(null, "nairobi")).toEqual([]);
    expect(cityAt(36.0722, -0.2876)).toBe("nakuru");
    expect(cityAt(10, 10)).toBeNull();
  });
});

describe("layer availability", () => {
  it("offers every drawn layer where the twin, the basemap and the InSAR service have something", () => {
    const c = ctx();
    for (const id of ["relief", "twinBuildings", "roads", "waterBodies", "waterways", "treeCover", "greenSpace", "mappedTrees", "waterPoints"] as LayerId[]) {
      expect(state(id, c), id).toBe("available");
    }
    // the study areas are 2 km tiles, not the city: available, and said to be limited
    expect(state("insarBuildings", c)).toBe("limited");
    expect(availabilityText(availability("insarBuildings", c))).toContain("2 study areas in Nairobi");
    expect(availabilityText(availability("roads", c))).toBe("OpenStreetMap data as of 2026-12-09");
  });

  it("says that Nakuru has no InSAR study area — and that this is not an observation of no movement", () => {
    const a = availability("insarBuildings", ctx({ city: "nakuru", activeAoi: null, bundle: null }));
    expect(a.state).toBe("unavailable");
    expect(isSwitchable(a)).toBe(false);
    expect(availabilityText(a)).toContain("No InSAR study area has been processed for Nakuru");
    expect(availabilityText(a)).toContain("not an observation of no movement");
  });

  it("reads the basemap's reach from the archive itself: no roads, water or vegetation where it does not reach", () => {
    const c = ctx({ city: "nakuru", activeAoi: null, bundle: null });
    for (const id of ["roads", "waterBodies", "waterways", "wetlands", "treeCover", "greenSpace", "scrubFarm", "mappedTrees", "waterPoints", "footprints", "labels"] as LayerId[]) {
      const a = availability(id, c);
      expect(a.state, id).toBe("unavailable");
      expect(availabilityText(a)).toContain("does not reach Nakuru");
    }
    // the twin's terrain and buildings do not depend on the basemap
    expect(state("relief", c)).toBe("available");
    expect(state("twinBuildings", c)).toBe("available");
  });

  it("offers no basemap layer without an archive, or for a layer the archive does not hold", () => {
    expect(availabilityText(availability("roads", ctx({ basemap: NO_BASEMAP })))).toContain("No basemap archive is installed");
    expect(state("roads", ctx({ basemap: null }))).toBe("loading");
    const noPois = availability("mappedTrees", ctx({ basemap: basemap({ layers: new Set(["roads", "water", "landuse"]) }) }));
    expect(noPois.state).toBe("unavailable");
    expect(availabilityText(noPois)).toContain('no "pois" layer');
  });

  it("says to zoom in where the archive holds a layer only at close zooms — instead of an empty map that looks like 'none here'", () => {
    for (const id of ["mappedTrees", "waterPoints"] as LayerId[]) {
      const far = availability(id, ctx({ zoom: 13.2 }));
      expect(far.state).toBe("limited");
      expect(availabilityText(far)).toMatch(/Zoom in/);
      expect(state(id, ctx({ zoom: 15 }))).toBe("available");
      expect(state(id, ctx({ zoom: 17.4 }))).toBe("available");
      expect(state(id, ctx({ zoom: null }))).toBe("available");       // no camera yet: nothing to say
    }
    // a layer without a zoom floor is not affected by the zoom
    expect(state("roads", ctx({ zoom: 9 }))).toBe("available");
    // and an unavailable layer stays unavailable however close the view is
    expect(state("mappedTrees", ctx({ zoom: 17, basemap: NO_BASEMAP }))).toBe("unavailable");
  });

  it("never offers a dataset PE does not have, and names what is missing", () => {
    for (const id of ["drainageNetwork", "waterDistribution", "groundwater", "canopyRaster"] as LayerId[]) {
      const a = availability(id, ctx());
      expect(a.state, id).toBe("missing");
      expect(isSwitchable(a)).toBe(false);
      expect(a.state === "missing" && a.dependency.length).toBeGreaterThan(10);
    }
    expect(availabilityText(availability("groundwater", ctx()))).toContain("no endpoint returns it");
  });

  it("presents hazard screening as coverage status only — never as a layer with values", () => {
    const ready = ctx({ flood: { state: "ready", statement: "Regional SCREENING information.", layers: [
      { layer: "flood_terrain_hand", title: "Height above nearest drainage", state: "processed_awaiting_qc", products: 1 },
      { layer: "flood_coastal_inundation", title: "Coastal inundation", state: "unavailable", products: 0 }] } });
    const a = availability("floodScreening", ready);
    expect(a.state).toBe("status_only");
    expect(isSwitchable(a)).toBe(false);
    expect(availabilityText(a)).toContain("1 of 2 flood layers have a produced product");
    expect(availabilityText(a)).toContain("nothing is drawn");
    const down = availability("landslideScreening", ctx({ landslide: { state: "error", message: "the twin is not answering" } }));
    expect(down.state).toBe("unavailable");
    expect(availabilityText(down)).toContain("not a statement of low or no hazard");
  });

  it("degrades by source: without the twin there is no terrain or 3D buildings, and the InSAR layers stay", () => {
    const c = ctx({ scene: null, sceneState: "error", sceneError: "The session could not be verified" });
    expect(state("relief", c)).toBe("unavailable");
    expect(availabilityText(availability("twinBuildings", c))).toContain("The session could not be verified");
    expect(state("insarBuildings", c)).toBe("limited");
    expect(state("roads", c)).toBe("available");
    const noInsar = ctx({ aois: null, insarError: "unreachable", activeAoi: null, bundle: null });
    expect(availabilityText(availability("insarBuildings", noInsar))).toContain("The InSAR service did not answer (unreachable)");
    expect(state("twinBuildings", noInsar)).toBe("available");
  });

  it("limits the identity layer to the registry's request size and shops to a signed-in session in a study area", () => {
    expect(state("identities", ctx({ viewKm2: 4 }))).toBe("limited");
    expect(state("identities", ctx({ viewKm2: 0.4 }))).toBe("available");
    expect(state("shops", ctx({ shops: { count: 0, partial: false, signedIn: false } }))).toBe("unavailable");
    expect(state("shops", ctx({ city: "nakuru", activeAoi: null }))).toBe("unavailable");
    expect(state("shops", ctx({ shops: { count: 3, partial: true, signedIn: true } }))).toBe("limited");
  });

  it("starts with the city, its water and its vegetation on; status entries are never on", () => {
    const s = defaultLayerStates();
    for (const id of ["relief", "twinBuildings", "roads", "waterBodies", "waterways", "treeCover", "greenSpace"] as LayerId[]) expect(s[id].on, id).toBe(true);
    expect(s.insarBuildings.on).toBe(false);          // the 3D city is the building layer; the study-area view is chosen
    for (const l of LAYERS.filter((x) => x.kind === "status")) expect(s[l.id].on, l.id).toBe(false);
    // every layer states a source and has a label; every drawn layer but the names has a legend
    for (const l of LAYERS) {
      expect(l.label.length).toBeGreaterThan(2);
      if (l.kind === "map" && l.id !== "labels" && l.id !== "insarBuildings") expect(l.legend("natural").length, l.id).toBeGreaterThan(0);
    }
  });
});

describe("one building layer at a time: the 3D city, or the study-area view", () => {
  it("switching one representation on switches the other off; switching one off leaves the other as it was", () => {
    expect(BUILDING_REPRESENTATION).toEqual(["twinBuildings", "insarBuildings"]);
    const d = defaultLayerStates();
    const studyArea = switchLayer(d, "insarBuildings", true);
    expect([studyArea.insarBuildings.on, studyArea.twinBuildings.on]).toEqual([true, false]);
    const city = switchLayer(studyArea, "twinBuildings", true);
    expect([city.insarBuildings.on, city.twinBuildings.on]).toEqual([false, true]);
    const none = switchLayer(city, "twinBuildings", false);
    expect([none.insarBuildings.on, none.twinBuildings.on]).toEqual([false, false]);
    const roads = switchLayer(d, "roads", false);                            // any other layer: only itself
    expect(LAYERS.filter((l) => roads[l.id].on !== d[l.id].on).map((l) => l.id)).toEqual(["roads"]);
  });

  it("draws no InSAR building layer in the 3D city, and the twin's buildings never in the study-area view", () => {
    const deckIds = (mode: "twin" | "insar") => deckLayersAllowed(mode).flatMap((id) => DECK_LAYERS[id] ?? []);
    expect(deckIds("twin")).not.toContain("buildings-3d");
    expect(deckIds("twin")).not.toContain("watch-overlay");                 // the footprints' outlines are footprints too
    expect(deckIds("twin")).not.toContain("shop-pins");
    expect(deckIds("twin")).toContain("twin3d-buildings:");
    expect(deckIds("insar")).toContain("buildings-3d");
    expect(deckIds("insar")).not.toContain("twin3d-buildings:");
    // every allowed owner is a registered parent of deck layers (the parent → child relationship is unchanged)
    for (const mode of ["twin", "insar"] as const) for (const id of deckLayersAllowed(mode)) expect(DECK_LAYERS[id]?.length, id).toBeGreaterThan(0);
  });

  it("says, in the 3D city, that the study-area footprints are a view of their own and that InSAR is read per building", () => {
    const a = availability("insarBuildings", ctx({ twinBuildingsShown: true }));
    expect(a.state).toBe("limited");
    expect(availabilityText(a)).toContain("select a building for its InSAR status");
    expect(isSwitchable(a)).toBe(true);
    expect(availabilityText(availability("insarWatch", ctx({ twinBuildingsShown: true })))).toContain("study-area view");
  });

  it("offers shops in the 3D city by permanent identity, to a signed-in session, without a study area", () => {
    expect(state("shops", ctx({ twinBuildingsShown: true, city: "nakuru", activeAoi: null, shops: { count: 2, partial: false, signedIn: true } }))).toBe("available");
    expect(availabilityText(availability("shops", ctx({ twinBuildingsShown: true, shops: { count: 2, partial: false, signedIn: true } })))).toContain("2 buildings in view with shops");
    expect(state("shops", ctx({ twinBuildingsShown: true, shops: { count: 0, partial: false, signedIn: false } }))).toBe("unavailable");
    expect(state("shops", ctx({ twinBuildingsShown: true, shops: { count: 0, partial: true, signedIn: true } }))).toBe("limited");
  });
});
