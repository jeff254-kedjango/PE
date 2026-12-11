// Ground heights for the study area's footprints come from the terrain's own elevation tiles, interpolated as the
// map interpolates them; without terrain they are 0 — the flat plane the map then draws.
import { describe, expect, it } from "vitest";
import { scene } from "../../test-utils/twin3dFixtures";
import { DemSampler, groundHeights, terrariumToElevation, tileXY } from "./dem";

const terrain = { ...scene().terrain, counties: undefined, max_zoom: 12 };

/** A 4 × 4 elevation tile whose height rises 10 m per pixel to the east and 100 m per pixel to the south. */
function tile(base = 1000) {
  const size = 4;
  const data = new Uint8ClampedArray(size * size * 4);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const v = base + 10 * x + 100 * y + 32768;
    const i = (y * size + x) * 4;
    data[i] = Math.floor(v / 256); data[i + 1] = Math.floor(v % 256); data[i + 2] = Math.round((v % 1) * 256); data[i + 3] = 255;
  }
  return { data, width: size, height: size };
}
/** The position at fractional pixel (px, py) of z-12 tile (x, y), for a 4-pixel tile. */
function at(x: number, y: number, px: number, py: number): [number, number] {
  const n = 2 ** 12, fx = x + px / 4, fy = y + py / 4;
  return [(fx / n) * 360 - 180, (Math.atan(Math.sinh(Math.PI * (1 - (2 * fy) / n))) * 180) / Math.PI];
}

describe("elevation tiles", () => {
  it("decodes Terrarium: elevation = R * 256 + G + B / 256 − 32768", () => {
    expect(Array.from(terrariumToElevation(Uint8Array.from([128, 0, 0, 255, 134, 120, 128, 255, 127, 255, 0, 255]), 2).slice(0, 3))).toEqual([0, 1656.5, -1]);
  });

  it("finds the tile a position lies in", () => {
    const [fx, fy] = tileXY(36.874, -1.251, 12);
    expect([Math.floor(fx), Math.floor(fy)]).toEqual([2467, 2062]);
  });

  it("interpolates between the four surrounding pixels, a pixel's value standing at its upper-left corner", async () => {
    const asked: string[] = [];
    const s = new DemSampler(terrain, async (url) => { asked.push(url); return new ArrayBuffer(1); }, async () => tile());
    const p = at(2467, 2062, 1.5, 2.25);
    await s.prepare([p[0], p[1]]);
    expect(asked).toEqual(["/twin-api/v1/3d/terrain/12/2467/2062.png"]);
    expect(s.at(...at(2467, 2062, 1, 2))).toBeCloseTo(1210, 3);
    expect(s.at(p[0], p[1])).toBeCloseTo(1000 + 15 + 225, 3);
    // nothing loaded there: flat, as the map draws it
    expect(s.at(...at(2470, 2062, 1, 1))).toBe(0);
  });

  it("is flat where the terrain has no tile — a failed or uncovered tile is not an error", async () => {
    const failing = new DemSampler(terrain, async () => { throw new Error("404"); }, async () => tile());
    await failing.prepare(at(2467, 2062, 1, 1));
    expect(failing.at(...at(2467, 2062, 1, 1))).toBe(0);
    const outside = new DemSampler({ ...terrain, counties: { nairobi: { extent: [36.64, -1.46, 37.13, -1.13] } } }, async () => { throw new Error("should not be asked"); }, async () => tile());
    await outside.prepare([39.66, -4.05]);
    expect(outside.at(39.66, -4.05)).toBe(0);
  });

  it("gives every footprint the lowest and the mean ground under it", async () => {
    const s = new DemSampler(terrain, async () => new ArrayBuffer(1), async () => tile());
    const a = at(2467, 2062, 1, 1), b = at(2467, 2062, 2, 1), c = at(2467, 2062, 2, 2), d = at(2467, 2062, 1, 2);
    const coords = Float32Array.from([...a, ...b, ...c, ...d]);
    const g = await groundHeights(s, coords, Int32Array.from([0, 8]));
    expect(g.fromTerrain).toBe(true);
    // float32 positions: within a metre of the exact pixel values (1110, 1120, 1220, 1210)
    expect(Math.abs(g.base[0] - 1110)).toBeLessThan(2);
    expect(Math.abs(g.mean[0] - 1165)).toBeLessThan(2);
    expect(g.vertex.length).toBe(4);
    expect(g.base[0]).toBeLessThanOrEqual(Math.min(...g.vertex));
  });

  it("without terrain every height is 0 and says so", async () => {
    const g = await groundHeights(null, Float32Array.from([36.87, -1.25, 36.88, -1.25]), Int32Array.from([0, 4]));
    expect(g.fromTerrain).toBe(false);
    expect(Array.from(g.vertex)).toEqual([0, 0]);
    expect(Array.from(g.base)).toEqual([0]);
    const unavailable = new DemSampler({ available: false });
    expect((await groundHeights(unavailable, Float32Array.from([36.87, -1.25]), Int32Array.from([0, 2]))).fromTerrain).toBe(false);
  });
});
