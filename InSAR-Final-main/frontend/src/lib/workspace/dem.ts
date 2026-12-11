/**
 * Ground heights for things the workspace draws ON the terrain but that carry no height of their own: the InSAR
 * study-area buildings and their overlays (2D footprints), the reference point, the shop pins.
 *
 * The heights are read from the SAME elevation tiles the map's terrain is made of (the twin's Terrarium tiles, at
 * their deepest level) and interpolated the way the map interpolates them, so a footprint stands where the map draws
 * the ground under it. They are a DRAWING quantity: the level a prism is drawn from. They are never shown as a
 * building's elevation and never enter an InSAR reading.
 *
 * No terrain (or a tile outside its coverage): the height is 0 — exactly what the map draws there (a flat plane).
 */
import { twinFetch, type Scene3D } from "../twinApi";
import { terrainTileUrl } from "../twin3d/terrainPrefetch";

export type Terrain = Scene3D["terrain"];
/** Decodes one elevation tile (PNG bytes) into RGBA pixels. Injected in tests; a canvas in the browser. */
export type TileDecoder = (png: ArrayBuffer) => Promise<{ data: Uint8ClampedArray | Uint8Array; width: number; height: number }>;

export interface DemTile { z: number; x: number; y: number; size: number; elevation: Float32Array }

/** Terrarium: elevation_m = R * 256 + G + B / 256 − 32768. */
export function terrariumToElevation(rgba: Uint8ClampedArray | Uint8Array, size: number): Float32Array {
  const out = new Float32Array(size * size);
  for (let i = 0; i < out.length; i++) out[i] = rgba[i * 4] * 256 + rgba[i * 4 + 1] + rgba[i * 4 + 2] / 256 - 32768;
  return out;
}

async function canvasDecode(png: ArrayBuffer): Promise<{ data: Uint8ClampedArray; width: number; height: number }> {
  // colour-space conversion and alpha premultiplication would change the encoded heights: both are switched off
  const bitmap = await createImageBitmap(new Blob([png], { type: "image/png" }), { colorSpaceConversion: "none", premultiplyAlpha: "none" });
  const canvas = document.createElement("canvas");
  canvas.width = bitmap.width; canvas.height = bitmap.height;
  const ctx = canvas.getContext("2d", { willReadFrequently: true }) as CanvasRenderingContext2D;
  ctx.drawImage(bitmap, 0, 0);
  bitmap.close?.();
  const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
  return { data: img.data, width: img.width, height: img.height };
}

/** Fractional web-mercator tile coordinates of a position at level z. */
export function tileXY(lon: number, lat: number, z: number): [number, number] {
  const n = 2 ** z, rad = (lat * Math.PI) / 180;
  return [((lon + 180) / 360) * n, ((1 - Math.asinh(Math.tan(rad)) / Math.PI) / 2) * n];
}

function tileBox(z: number, x: number, y: number): [number, number, number, number] {
  const n = 2 ** z;
  const lat = (yy: number) => (Math.atan(Math.sinh(Math.PI * (1 - (2 * yy) / n))) * 180) / Math.PI;
  return [(x / n) * 360 - 180, lat(y + 1), ((x + 1) / n) * 360 - 180, lat(y)];
}

/**
 * The elevation tiles of a terrain, loaded on demand and kept. One sampler per terrain description.
 */
export class DemSampler {
  private readonly tiles = new Map<string, Promise<DemTile | null>>();
  private readonly ready = new Map<string, DemTile | null>();
  readonly z: number;

  constructor(private readonly terrain: Terrain,
              private readonly fetchTile: (url: string) => Promise<ArrayBuffer> = async (url) => (await twinFetch(url)).arrayBuffer(),
              private readonly decode: TileDecoder = canvasDecode) {
    this.z = terrain.max_zoom ?? 12;
  }

  get available(): boolean { return !!(this.terrain.available && this.terrain.tiles); }

  private covered(x: number, y: number): boolean {
    const extents = Object.values(this.terrain.counties ?? {}).map((c) => c.extent);
    if (extents.length === 0) return true;
    const [w, s, e, n] = tileBox(this.z, x, y);
    return extents.some((b) => b[0] <= e && b[2] >= w && b[1] <= n && b[3] >= s);
  }

  private load(x: number, y: number): Promise<DemTile | null> {
    const key = `${x}/${y}`;
    let p = this.tiles.get(key);
    if (!p) {
      p = (async () => {
        if (!this.available || !this.covered(x, y)) return null;
        try {
          const img = await this.decode(await this.fetchTile(terrainTileUrl(this.terrain, this.z, x, y)));
          if (img.width !== img.height) return null;
          return { z: this.z, x, y, size: img.width, elevation: terrariumToElevation(img.data, img.width) };
        } catch {
          return null;                       // a tile that is not there is flat, as on the map
        }
      })();
      void p.then((t) => this.ready.set(key, t));
      this.tiles.set(key, p);
    }
    return p;
  }

  /** Load every elevation tile a set of positions needs. `coords` is flat lon, lat, lon, lat, … */
  async prepare(coords: ArrayLike<number>): Promise<void> {
    const wanted = new Set<string>();
    const n = 2 ** this.z;
    for (let i = 0; i + 1 < coords.length; i += 2) {
      const [fx, fy] = tileXY(coords[i], coords[i + 1], this.z);
      const x = Math.floor(fx), y = Math.floor(fy);
      wanted.add(`${x}/${y}`);
      // a position in the last pixel column / row of a tile is interpolated with the next tile's first
      if (fx - x > 1 - 1 / 256 && x + 1 < n) wanted.add(`${x + 1}/${y}`);
      if (fy - y > 1 - 1 / 256 && y + 1 < n) wanted.add(`${x}/${y + 1}`);
    }
    await Promise.all([...wanted].map((k) => { const [x, y] = k.split("/").map(Number); return this.load(x, y); }));
  }

  private pixel(x: number, y: number, px: number, py: number): number | null {
    let tx = x, ty = y, ix = px, iy = py;
    const size = this.ready.get(`${x}/${y}`)?.size ?? 256;
    if (ix >= size) { ix -= size; tx += 1; }
    if (iy >= size) { iy -= size; ty += 1; }
    const tile = this.ready.get(`${tx}/${ty}`);
    if (!tile) return null;
    return tile.elevation[iy * tile.size + ix];
  }

  /**
   * Elevation at a position, from tiles already loaded (`prepare`); 0 where there is no tile. Bilinear between the
   * four surrounding pixels, a pixel's value standing at its upper-left corner — the convention of the map's terrain.
   */
  at(lon: number, lat: number): number {
    const [fx, fy] = tileXY(lon, lat, this.z);
    const x = Math.floor(fx), y = Math.floor(fy);
    const tile = this.ready.get(`${x}/${y}`);
    if (!tile) return 0;
    const u = (fx - x) * tile.size, v = (fy - y) * tile.size;
    const px = Math.min(tile.size - 1, Math.floor(u)), py = Math.min(tile.size - 1, Math.floor(v));
    const a = tile.elevation[py * tile.size + px];
    const b = this.pixel(x, y, px + 1, py) ?? a;
    const c = this.pixel(x, y, px, py + 1) ?? a;
    const d = this.pixel(x, y, px + 1, py + 1) ?? b;
    const s = u - px, t = v - py;
    return (a * (1 - s) + b * s) * (1 - t) + (c * (1 - s) + d * s) * t;
  }
}

/** Ground heights of a set of footprints. */
export interface GroundHeights {
  /** Elevation at every vertex (the order of `coords`). */
  vertex: Float32Array;
  /** Per footprint: the lowest vertex — a prism drawn from here leaves no gap under it on a slope. */
  base: Float32Array;
  /** Per footprint: the mean of its vertices — where its roof height is counted from. */
  mean: Float32Array;
  /** False when no terrain was available: every height is 0 and means "the flat drawing plane". */
  fromTerrain: boolean;
}

/**
 * Ground heights for footprints given as flat lon/lat `coords` and `offsets` (in float units, as the InSAR bundle's
 * ring_offsets: footprint i is coords[offsets[i] .. offsets[i + 1])).
 */
export async function groundHeights(sampler: DemSampler | null, coords: Float32Array, offsets: Int32Array): Promise<GroundHeights> {
  const count = Math.max(0, offsets.length - 1);
  const vertex = new Float32Array(coords.length / 2);
  const base = new Float32Array(count), mean = new Float32Array(count);
  if (!sampler?.available) return { vertex, base, mean, fromTerrain: false };
  await sampler.prepare(coords);
  for (let v = 0; v < vertex.length; v++) vertex[v] = sampler.at(coords[v * 2], coords[v * 2 + 1]);
  for (let i = 0; i < count; i++) {
    const s = offsets[i] >> 1, e = offsets[i + 1] >> 1;
    let lo = Infinity, sum = 0;
    for (let v = s; v < e; v++) { if (vertex[v] < lo) lo = vertex[v]; sum += vertex[v]; }
    base[i] = e > s ? lo : 0;
    mean[i] = e > s ? sum / (e - s) : 0;
  }
  return { vertex, base, mean, fromTerrain: true };
}
