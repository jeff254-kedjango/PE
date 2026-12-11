// Where a study area draws real footprints itself, the twin's blocks of the same buildings are left out — whole
// buildings, by their centre; nothing else of the tile changes.
import { describe, expect, it } from "vitest";
import { parseTile } from "../twin3d/glb";
import { buildTileMesh } from "../twin3d/mesh";
import { TILE_INFO, tileBytes } from "../../test-utils/twin3dFixtures";
import { indicesOutside } from "./clip";

const mesh = buildTileMesh(parseTile(tileBytes()), TILE_INFO.transform);
const centre = (k: number): [number, number] => {
  let lon = 0, lat = 0;
  const a = mesh.startIndices[k], b = mesh.startIndices[k + 1];
  for (let i = a; i < b; i++) { lon += mesh.positions[i * 3]; lat += mesh.positions[i * 3 + 1]; }
  return [lon / (b - a), lat / (b - a)];
};
const buildingOf = (v: number) => { let k = 0; while (v >= mesh.startIndices[k + 1]) k++; return k; };

describe("leaving out the twin's blocks inside a study area", () => {
  it("returns the tile's own triangles when the box does not touch the tile, or holds none of its buildings", () => {
    expect(indicesOutside(mesh, [10, 10, 11, 11])).toBe(mesh.indices);
    const [w, s] = mesh.bounds;
    expect(indicesOutside(mesh, [w - 0.01, s - 0.01, w - 0.001, s - 0.001])).toBe(mesh.indices);
  });

  it("removes exactly the triangles of the buildings whose centre lies in the box", () => {
    const [lon, lat] = centre(1);
    const eps = 1e-6;
    const out = indicesOutside(mesh, [lon - eps, lat - eps, lon + eps, lat + eps]);
    const kept = new Set(Array.from(out, buildingOf));
    expect(kept.has(1)).toBe(false);
    for (let k = 0; k < mesh.count; k++) if (k !== 1) expect(kept.has(k), `building ${k}`).toBe(true);
    const removed = Array.from(mesh.indices).filter((v) => buildingOf(v) === 1).length;
    expect(out.length).toBe(mesh.indices.length - removed);
    expect(out.length % 3).toBe(0);
  });

  it("removes every building when the box holds the whole tile", () => {
    expect(indicesOutside(mesh, [-180, -90, 180, 90]).length).toBe(0);
  });
});
