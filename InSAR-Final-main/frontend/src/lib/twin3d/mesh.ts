/**
 * A parsed tile turned into what the map draws: vertex positions as lon / lat / height (float64), a light factor
 * per vertex computed from the faces' own winding (tiles store no normals), and the vertex range of every building (so a pick returns a building, and a selection recolours
 * one). The tile's frame is taken to ECEF with its 3D Tiles transform and from there to geodetic coordinates —
 * exact at any distance from the tile origin, which a flat "metres from the origin" approximation is not for a
 * county-wide root tile.
 */
import { ecefToGeodetic } from "./geodesy";
import { TileFormatError, type ParsedTile } from "./glb";

export interface TileMesh {
  positions: Float64Array;      // lon°, lat°, height m per vertex
  shade: Uint8Array;            // 0..255 light factor per vertex
  startIndices: Uint32Array;    // first vertex of each building, plus the vertex count at the end
  indices: Uint32Array;
  count: number;
  bounds: [number, number, number, number];   // west, south, east, north (degrees)
  bytes: number;
}

// light from the north-west, above (east, north, up); walls facing it are brighter, roofs brightest
const LIGHT = (() => { const v = [-0.45, 0.55, 0.7]; const n = Math.hypot(v[0], v[1], v[2]); return v.map((c) => c / n); })();

export function buildTileMesh(tile: ParsedTile, transform: readonly number[], flatten = false): TileMesh {
  const n = tile.positions.length / 3;
  // `flatten`: there is no terrain to stand on. Each building is lowered by the level it was DRAWN from, exactly once,
  // so that every prism rises from the flat ground plane at 0. That 0 is a drawing plane, not an elevation. Format /4:
  // vertex heights are WGS 84 ellipsoidal, h = H + N, so the level drawn from is `drawn_base_m` (orthometric: the
  // surface elevation, or the drawing fallback when that is unknown) + `geoid_undulation_m` (N at the building).
  const drawn = flatten ? (tile.columns.drawn_base_m as ArrayLike<number> | undefined) : undefined;
  const undulation = flatten ? (tile.columns.geoid_undulation_m as ArrayLike<number> | undefined) : undefined;
  if (flatten && (!drawn || !undulation)) throw new TileFormatError("the tile does not say where its buildings are drawn from");
  const base = drawn && undulation ? Float64Array.from({ length: tile.count }, (_, k) => Number(drawn[k]) + Number(undulation[k])) : undefined;
  const m = transform;
  const src = tile.positions, fid = tile.featureIds, idx = tile.indices;

  // 1. every stored vertex once: tile frame -> ECEF -> lon / lat / height
  const geo = new Float64Array(n * 3);
  let west = Infinity, south = Infinity, east = -Infinity, north = -Infinity;
  for (let i = 0; i < n; i++) {
    // glTF (x, y, z) = (east, up, -north) -> frame (east, north, up)
    const e = src[i * 3], u = src[i * 3 + 1], nn = -src[i * 3 + 2];
    ecefToGeodetic(m[0] * e + m[4] * nn + m[8] * u + m[12], m[1] * e + m[5] * nn + m[9] * u + m[13], m[2] * e + m[6] * nn + m[10] * u + m[14], geo, i * 3);
    if (base) geo[i * 3 + 2] -= base[fid[i]];
    const lon = geo[i * 3], lat = geo[i * 3 + 1];
    if (lon < west) west = lon;
    if (lon > east) east = lon;
    if (lat < south) south = lat;
    if (lat > north) north = lat;
  }

  // 2. the faces. A tile stores a vertex per footprint corner (foot and roof), shared by the faces that meet there,
  //    and no normals: a face's light comes from its own winding. A vertex is therefore drawn once per DIFFERENTLY
  //    lit face it belongs to (a roof corner: the roof and two walls) — the layout a flat-shaded prism needs.
  const tris = idx.length / 3;
  const slotShade = new Int16Array(n * 3).fill(-1);
  const slotIndex = new Int32Array(n * 3);
  let cap = n * 2 + 16, count = 0;
  let from = new Uint32Array(cap);                 // drawn vertex -> stored vertex
  let shade = new Uint8Array(cap);
  const indices = new Uint32Array(idx.length);
  const startIndices = new Uint32Array(tile.count + 1);
  let prev = -1;
  for (let t = 0; t < tris; t++) {
    const a = idx[t * 3], b = idx[t * 3 + 1], c = idx[t * 3 + 2];
    const f = fid[a];
    if (f !== prev) {
      if (f !== prev + 1 || f >= tile.count) throw new TileFormatError("triangles are not grouped by building");
      startIndices[f] = count;
      prev = f;
    }
    if (fid[b] !== f || fid[c] !== f) throw new TileFormatError("a triangle joins two buildings");
    // geometric normal (counter-clockwise rule) in the tile frame; (x, y, z) = (east, up, -north)
    const ux = src[b * 3] - src[a * 3], uy = src[b * 3 + 1] - src[a * 3 + 1], uz = src[b * 3 + 2] - src[a * 3 + 2];
    const vx = src[c * 3] - src[a * 3], vy = src[c * 3 + 1] - src[a * 3 + 1], vz = src[c * 3 + 2] - src[a * 3 + 2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const len = Math.hypot(nx, ny, nz) || 1;
    const lambert = Math.max(0, (nx * LIGHT[0] - nz * LIGHT[1] + ny * LIGHT[2]) / len);
    const s = Math.round(255 * (0.5 + 0.5 * lambert));
    for (let k = 0; k < 3; k++) {
      const v = idx[t * 3 + k];
      let found = -1;
      for (let q = 0; q < 3; q++) {
        const cur = slotShade[v * 3 + q];
        if (cur === s) { found = slotIndex[v * 3 + q]; break; }
        if (cur === -1) {
          slotShade[v * 3 + q] = s;
          slotIndex[v * 3 + q] = count;
          break;
        }
      }
      if (found < 0) {
        if (count === cap) {
          cap *= 2;
          const f2 = new Uint32Array(cap); f2.set(from); from = f2;
          const s2 = new Uint8Array(cap); s2.set(shade); shade = s2;
        }
        from[count] = v;
        shade[count] = s;
        found = count++;
      }
      indices[t * 3 + k] = found;
    }
  }
  if (prev !== tile.count - 1) throw new TileFormatError("a building of the tile has no geometry");
  startIndices[tile.count] = count;
  const positions = new Float64Array(count * 3);
  for (let i = 0; i < count; i++) {
    const v = from[i] * 3;
    positions[i * 3] = geo[v]; positions[i * 3 + 1] = geo[v + 1]; positions[i * 3 + 2] = geo[v + 2];
  }
  const lit = shade.slice(0, count);
  return { positions, shade: lit, startIndices, indices, count: tile.count, bounds: [west, south, east, north],
           bytes: positions.byteLength + lit.byteLength + startIndices.byteLength + indices.byteLength };
}

export type Rgb = readonly [number, number, number];

/** Per-vertex RGBA for a tile: `base(k)` is the building's flat colour, darkened by the baked light factor. */
export function colourTile(mesh: TileMesh, base: (building: number) => Rgb, alpha = 255): Uint8Array {
  const out = new Uint8Array(mesh.shade.length * 4);
  for (let k = 0; k < mesh.count; k++) {
    const [r, g, b] = base(k);
    for (let i = mesh.startIndices[k]; i < mesh.startIndices[k + 1]; i++) {
      const s = mesh.shade[i] / 255;
      out[i * 4] = r * s; out[i * 4 + 1] = g * s; out[i * 4 + 2] = b * s; out[i * 4 + 3] = alpha;
    }
  }
  return out;
}
