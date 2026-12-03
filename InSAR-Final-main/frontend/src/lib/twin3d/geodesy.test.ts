import { describe, expect, it } from "vitest";
import { IDENTITY, WGS84_A, distanceToRegion, ecefToGeodetic, metresPerDegree, multiply, regionCentre, regionIntersects, regionIntersectsPolygon } from "./geodesy";
import { region } from "../../test-utils/twin3dFixtures";

describe("3D geodesy", () => {
  it("turns ECEF back into longitude, latitude and height", () => {
    const out = [0, 0, 0];
    ecefToGeodetic(WGS84_A, 0, 0, out);
    expect(out.map((v) => +v.toFixed(6))).toEqual([0, 0, 0]);
    ecefToGeodetic(0, WGS84_A + 1000, 0, out);
    expect(out.map((v) => +v.toFixed(6))).toEqual([90, 0, 1000]);
    // Nairobi, 1650 m: the ECEF position computed by the builder's own forward formula
    // (PE/twin/tiles3d/geodesy.py geodetic_to_ecef(36.8055, -1.2921, 1650.0)) must come back
    ecefToGeodetic(5106838.5512, 3821167.9695, -142898.3618, out);
    expect(out[0]).toBeCloseTo(36.8055, 8);
    expect(out[1]).toBeCloseTo(-1.2921, 8);
    expect(out[2]).toBeCloseTo(1650, 3);
  });

  it("composes column-major transforms the way 3D Tiles nests them", () => {
    const move = (x: number, y: number, z: number) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1];
    expect(multiply(IDENTITY, move(1, 2, 3))).toEqual(move(1, 2, 3));
    expect(multiply(move(10, 0, 0), move(1, 2, 3))).toEqual(move(11, 2, 3));
    const rotZ = [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];             // x -> y
    expect(multiply(rotZ, move(1, 0, 0)).slice(12, 15)).toEqual([0, 1, 0]);      // parent rotation applies to the child's offset
  });

  it("measures the distance from a camera to a tile's region, and 0 inside it", () => {
    const r = region(36.8, -1.3, 36.9, -1.2, 1500, 1700);
    expect(distanceToRegion(36.85, -1.25, 1600, r)).toBe(0);
    expect(distanceToRegion(36.85, -1.25, 2700, r)).toBeCloseTo(1000, 6);
    const [mLon, mLat] = metresPerDegree(-1.25);
    expect(mLon).toBeGreaterThan(111200); expect(mLon).toBeLessThan(111330);
    expect(mLat).toBeGreaterThan(110550); expect(mLat).toBeLessThan(110600);
    expect(distanceToRegion(36.7, -1.25, 1600, r)).toBeCloseTo(0.1 * mLon, 0);
    expect(distanceToRegion(36.7, -1.25, 2700, r)).toBeCloseTo(Math.hypot(0.1 * mLon, 1000), 0);   // beside AND above
  });

  it("tests a region against the visible box and finds its centre", () => {
    const r = region(36.8, -1.3, 36.9, -1.2);
    expect(regionIntersects(r, [36.85, -1.25, 37, -1])).toBe(true);
    expect(regionIntersects(r, [36.95, -1.25, 37, -1])).toBe(false);
    expect(regionIntersects(r, [36.0, -1.19, 37, -1])).toBe(false);
    expect(regionCentre(r).map((v) => +v.toFixed(6))).toEqual([36.85, -1.25]);
  });

  it("tests a region against the trapezoid of ground a pitched camera sees, not against that trapezoid's box", () => {
    // a view looking north-east: narrow near the camera (south-west), wide far away
    const view: [number, number][] = [[36.80, -1.30], [36.81, -1.31], [36.86, -1.27], [36.83, -1.24]];
    expect(regionIntersectsPolygon(region(36.82, -1.28, 36.83, -1.27), view)).toBe(true);     // inside
    expect(regionIntersectsPolygon(region(36.79, -1.305, 36.805, -1.295), view)).toBe(true);  // over a corner
    expect(regionIntersectsPolygon(region(36.70, -1.40, 36.90, -1.20), view)).toBe(true);     // contains the view
    // inside the view's bounding box [36.80, -1.31, 36.86, -1.24] but outside the trapezoid: not seen
    expect(regionIntersects(region(36.845, -1.305, 36.855, -1.295), [36.80, -1.31, 36.86, -1.24])).toBe(true);
    expect(regionIntersectsPolygon(region(36.845, -1.305, 36.855, -1.295), view)).toBe(false);
    expect(regionIntersectsPolygon(region(36.801, -1.25, 36.81, -1.241), view)).toBe(false);
    expect(regionIntersectsPolygon(region(36.90, -1.30, 36.91, -1.29), view)).toBe(false);    // outside everything
    // the winding of the polygon does not matter
    expect(regionIntersectsPolygon(region(36.845, -1.305, 36.855, -1.295), [...view].reverse())).toBe(false);
    expect(regionIntersectsPolygon(region(36.82, -1.28, 36.83, -1.27), [...view].reverse())).toBe(true);
  });
});
