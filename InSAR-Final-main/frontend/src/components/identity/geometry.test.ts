import { describe, expect, it } from "vitest";
import { boundsOf } from "./geometry";

describe("boundsOf", () => {
  it("covers every coordinate of polygons and multipolygons, lon/lat", () => {
    const poly = { type: "Polygon", coordinates: [[[36.81, -1.29], [36.82, -1.29], [36.82, -1.28], [36.81, -1.29]]] };
    const multi = { type: "MultiPolygon", coordinates: [[[[36.80, -1.30], [36.805, -1.30], [36.805, -1.295], [36.80, -1.30]]]] };
    expect(boundsOf([poly])).toEqual([36.81, -1.29, 36.82, -1.28]);
    expect(boundsOf([poly, multi, null, undefined])).toEqual([36.80, -1.30, 36.82, -1.28]);
  });
  it("is null when there is no geometry to show", () => {
    expect(boundsOf([])).toBeNull();
    expect(boundsOf([null])).toBeNull();
  });
});
