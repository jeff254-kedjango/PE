/**
 * A parsed tile turned into what the map draws: vertex positions as lon / lat / height (float64), a baked light
 * factor per vertex, and the vertex range of every building (so a pick returns a building, and a selection recolours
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
  // `flatten`: there is no terrain to stand on. Each building is lowered by the level it was DRAWN from
  // (`drawn_base_m` — its surface elevation, or the drawing fallback when that is unknown), exactly once, so that
  // every prism rises from the flat ground plane at 0. That 0 is a drawing plane, not an elevation.
  const base = flatten ? (tile.columns.drawn_base_m as ArrayLike<number> | undefined) : undefined;
  if (flatten && !base) throw new TileFormatError("the tile does not say where its buildings are drawn from");
  const m = transform;
  const positions = new Float64Array(n * 3);
  const shade = new Uint8Array(n);
  const src = tile.positions, nrm = tile.normals;
  let west = Infinity, south = Infinity, east = -Infinity, north = -Infinity;
  for (let i = 0; i < n; i++) {
    // glTF (x, y, z) = (east, up, -north) -> frame (east, north, up)
    const e = src[i * 3], u = src[i * 3 + 1], nn = -src[i * 3 + 2];
    const x = m[0] * e + m[4] * nn + m[8] * u + m[12];
    const y = m[1] * e + m[5] * nn + m[9] * u + m[13];
    const z = m[2] * e + m[6] * nn + m[10] * u + m[14];
    ecefToGeodetic(x, y, z, positions, i * 3);
    if (base) positions[i * 3 + 2] -= Number(base[tile.featureIds[i]]);
    const lon = positions[i * 3], lat = positions[i * 3 + 1];
    if (lon < west) west = lon;
    if (lon > east) east = lon;
    if (lat < south) south = lat;
    if (lat > north) north = lat;
    const lambert = Math.max(0, nrm[i * 3] * LIGHT[0] + -nrm[i * 3 + 2] * LIGHT[1] + nrm[i * 3 + 1] * LIGHT[2]);
    shade[i] = Math.round(255 * (0.5 + 0.5 * lambert));
  }
  const startIndices = new Uint32Array(tile.count + 1);
  let prev = -1;
  for (let i = 0; i < n; i++) {
    const f = tile.featureIds[i];
    if (f !== prev) {
      if (f !== prev + 1 || f >= tile.count) throw new TileFormatError("vertices are not grouped by building");
      startIndices[f] = i;
      prev = f;
    }
  }
  if (prev !== tile.count - 1) throw new TileFormatError("a building of the tile has no geometry");
  startIndices[tile.count] = n;
  return { positions, shade, startIndices, indices: tile.indices, count: tile.count, bounds: [west, south, east, north],
           bytes: positions.byteLength + shade.byteLength + startIndices.byteLength + tile.indices.byteLength };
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
