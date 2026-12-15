// M9 landslide screening in the workspace layer panel: the row is a STATUS of the twin's landslide coverage — never a
// drawable layer, never a value, and a missing answer is never "low" or "no" hazard. The entries below have the shape of
// GET /v1/landslide/coverage (twin/api/landslide.py) and are SYNTHETIC: a test of the software only (mocked frontend),
// not real-data evidence and not validation of any landslide product.
import { describe, expect, it } from "vitest";
import { AOIS, AOI_HURUMA, basemap, bundle } from "../../test-utils/workspaceFixtures";
import { scene } from "../../test-utils/twin3dFixtures";
import {
  LAYERS, availability, availabilityText, defaultLayerStates, isSwitchable, type AvailabilityContext, type HazardCoverage,
} from "./layers";

const STATEMENT = "REGIONAL, PROVISIONAL, UNVALIDATED terrain screening information derived from a Digital SURFACE Model.";
const PRODUCED = ["landslide_factor_aspect", "landslide_factor_local_relief", "landslide_factor_plan_curvature",
  "landslide_factor_profile_curvature", "landslide_screening_index"];
const NOT_PRODUCED: [string, string][] = [["landslide_susceptibility_model", "unavailable"], ["landslide_inventory_national", "unavailable"],
  ["landslide_inventory_global_coolr", "not_acquired"], ["landslide_susceptibility_global_lhasa", "not_acquired"],
  ["landslide_rainfall_trigger", "unavailable"]];

/** The ten landslide layers of one county as the twin answers them; `produced` is the state of the five screening layers. */
const answer = (produced: string, products: number): HazardCoverage => ({
  state: "ready", statement: STATEMENT,
  layers: [...PRODUCED.map((layer) => ({ layer, title: layer, state: produced, products })),
           ...NOT_PRODUCED.map(([layer, state]) => ({ layer, title: layer, state, products: 0 }))],
});

const ctx = (landslide: HazardCoverage): AvailabilityContext => ({
  city: "nakuru", basemap: basemap(), scene: scene(), sceneState: "ready", aois: AOIS, insarError: null, activeAoi: AOI_HURUMA,
  bundle: bundle(), shops: { count: 0, partial: false, signedIn: true }, flood: { state: "loading" }, landslide, viewKm2: 0.5,
});
const row = (landslide: HazardCoverage) => availability("landslideScreening", ctx(landslide));

/** Words that would turn a missing or unvalidated result into reassurance. "not a statement of low or no hazard" is the
 *  one sentence allowed to contain "low" and "no hazard" — it is removed before the search. */
const reassures = (text: string | null) =>
  /\b(low|no|minimal|negligible)\s+(risk|hazard|susceptibility)\b|\bsafe\b|\bstable\b|\bvalidated\b/i
    .test((text ?? "").replace(/not a statement of low or no hazard/gi, "").replace(/unvalidated/gi, ""));

describe("landslide screening row (M9) — status only", () => {
  it("is a status row that is off by default, has no legend and can never be switched on", () => {
    const def = LAYERS.find((l) => l.id === "landslideScreening")!;
    expect(def.kind).toBe("status");
    expect(def.defaultOn).toBe(false);
    expect(def.legend("dark")).toEqual([]);
    expect(defaultLayerStates().landslideScreening.on).toBe(false);
    for (const c of [answer("processed_awaiting_qc", 1), answer("acquired", 0), answer("inconsistent_validation_record", 1),
                     { state: "loading" } as HazardCoverage, { state: "error", message: "x" } as HazardCoverage]) {
      expect(isSwitchable(row(c))).toBe(false);
    }
  });

  it("processed, awaiting QC: says how many layers have a product and that nothing is drawn — no reassurance", () => {
    const a = row(answer("processed_awaiting_qc", 1));
    expect(a.state).toBe("status_only");
    expect(availabilityText(a)).toContain("5 of 10 landslide layers have a produced product");
    expect(availabilityText(a)).toContain("no value, class or raster is served");
    expect(reassures(availabilityText(a))).toBe(false);
  });

  it("no run registered in the twin database: zero products is reported as zero products, not as low hazard", () => {
    const a = row(answer("acquired", 0));
    expect(a.state).toBe("status_only");
    expect(availabilityText(a)).toContain("0 of 10 landslide layers have a produced product");
    expect(reassures(availabilityText(a))).toBe(false);
  });

  it("an invalid product record (inconsistent validation record) stays a status and is never offered as a layer", () => {
    const a = row(answer("inconsistent_validation_record", 1));
    expect(a.state).toBe("status_only");
    expect(reassures(availabilityText(a))).toBe(false);
  });

  it("a 'validated' state — which the twin cannot return in this version — would still draw nothing", () => {
    const a = row(answer("validated", 1));
    expect(a.state).toBe("status_only");
    expect(isSwitchable(a)).toBe(false);
  });

  it("while the twin is asked, and when it does not answer, nothing is known — said as such", () => {
    expect(row({ state: "loading" }).state).toBe("loading");
    const down = row({ state: "error", message: "the twin is not answering" });
    expect(down.state).toBe("unavailable");
    expect(availabilityText(down)).toContain("landslide coverage could not be read (the twin is not answering)");
    expect(availabilityText(down)).toContain("not a statement of low or no hazard");
    expect(reassures(availabilityText(down))).toBe(false);
  });
});
