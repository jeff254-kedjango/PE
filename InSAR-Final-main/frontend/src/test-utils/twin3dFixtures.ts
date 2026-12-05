/** SYNTHETIC fixtures of the 3D view's unit tests. The tile was written by the real encoder (PE/twin/tiles3d). */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import type { Scene3D } from "../lib/twinApi";

const dir = resolve(__dirname, "fixtures");
export const TILE_INFO = JSON.parse(readFileSync(resolve(dir, "m6-tile.json"), "utf8")) as {
  transform: number[]; origin: [number, number, number]; count: number; vertices: number; triangles: number;
  centres: [number, number][]; base: (number | null)[]; drawn: number[]; undulation: number[]; no_data: number; height: number[]; wsp_id: string; candidates: string[];
};
/** `m6-tile.glb`: building 0 has a (test) wsp_id. `m6-tile-candidates.glb`: the same geometry, candidates only. */
/** `*.delta1`: the same tile in its wire form, written by the real encoder (PE/twin/tiles3d/wire.py). */
export function tileBytes(name: "m6-tile.glb" | "m6-tile-candidates.glb" | "m6-tile.delta1" | "m6-tile-candidates.delta1" = "m6-tile.glb"): ArrayBuffer {
  const b = readFileSync(resolve(dir, name));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer;
}

const RAD = Math.PI / 180;
export const region = (w: number, s: number, e: number, n: number, lo = 1500, hi = 1700) => [w * RAD, s * RAD, e * RAD, n * RAD, lo, hi];

/** A two-level tileset: a root with content and four children. `refine`: REPLACE as the builder writes a county
 *  (format /3: the children take the root's place), ADD as formats /1 and /2 did (the client reads both). */
export function countyTileset(transform = TILE_INFO.transform, refine: "ADD" | "REPLACE" = "ADD") {
  const child = (i: number, w: number, s: number) => ({ boundingVolume: { region: region(w, s, w + 0.01, s + 0.01) }, geometricError: 0,
    content: { uri: `tiles/r${i}.glb` }, transform: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100 * i, 0, 0, 1] });
  return { asset: { version: "1.1" }, geometricError: 150,
    root: { boundingVolume: { region: region(36.8, -1.31, 36.82, -1.29) }, geometricError: 150, refine, transform,
            content: { uri: "tiles/r.glb" }, children: [child(0, 36.8, -1.31), child(1, 36.81, -1.31), child(2, 36.8, -1.3), child(3, 36.81, -1.3)] } };
}
/** A county tileset whose south-west quarter continues in a second file beside it (format /3 subtree tilesets). */
export function countyWithSubtree() {
  const doc = countyTileset(TILE_INFO.transform, "REPLACE") as any;
  const stub = doc.root.children[0];
  doc.root.children[0] = { boundingVolume: stub.boundingVolume, geometricError: 40, content: { uri: "subtree-r0.json" } };
  const leaf = (i: number, w: number, s: number) => ({ boundingVolume: { region: region(w, s, w + 0.005, s + 0.005) }, geometricError: 0, content: { uri: `tiles/r0${i}.glb` } });
  const subtree = { asset: { version: "1.1" }, geometricError: 40,
    root: { boundingVolume: stub.boundingVolume, geometricError: 40, refine: "REPLACE", transform: stub.transform, content: { uri: "tiles/r0.glb" },
            children: [leaf(0, 36.8, -1.31), leaf(1, 36.805, -1.31), leaf(2, 36.8, -1.305), leaf(3, 36.805, -1.305)] } };
  return { county: doc, subtree };
}
export function rootTileset() {
  return { asset: { version: "1.1" }, geometricError: 600,
    root: { boundingVolume: { region: region(36.8, -1.31, 36.82, -1.29) }, geometricError: 600, refine: "ADD",
            children: [{ boundingVolume: { region: region(36.8, -1.31, 36.82, -1.29) }, geometricError: 150, content: { uri: "nairobi/tileset.json" } }] } };
}

export function scene(over: Partial<Scene3D["buildings"]> = {}, terrain: Partial<Scene3D["terrain"]> = {}): Scene3D {
  return {
    buildings: { available: true, tileset: "/v1/3d/tiles/tileset.json", format: "pe-m6-lod1-tileset/4", processing_run_id: "m4run-0123456789abcdef",
                 identity_scope: "none", distribution: "internal_engineering_only: …", buildings: 1234,
                 counties: { nairobi: { buildings: 1000, tiles: 3 }, mombasa: { buildings: 234, tiles: 1 } },
                 height: { nominal_height_m: 3, nominal_is: "a fixed drawing height" },
                 elevation: { no_data: -9999, buildings_without_surface_elevation: 0, vertical_reference: "EGM2008 orthometric … WITHOUT a geoid correction" }, ...over },
    terrain: { available: true, tiles: "/v1/3d/terrain/{z}/{x}/{y}.png", tile_size: 256, encoding: "terrarium", min_zoom: 8, max_zoom: 12,
               surface: "Copernicus GLO-30 DSM — a digital SURFACE model, not bare earth", bounds: [35.39, -4.18, 39.79, 0.26],
               counties: { nairobi: { extent: [36.64, -1.46, 37.13, -1.13] } }, ...terrain },
    note: "…",
  };
}
