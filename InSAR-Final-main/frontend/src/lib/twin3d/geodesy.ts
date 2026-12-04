/**
 * WGS 84 arithmetic for the 3D view: tile content arrives in a tile-local east-north-up frame with a transform to
 * ECEF (3D Tiles); the map draws lon / lat / height. Everything here is plain float64 maths, no projection library.
 */
export const WGS84_A = 6378137.0;
const F = 1 / 298.257223563;
const E2 = F * (2 - F);
const B = WGS84_A * (1 - F);
const EP2 = (WGS84_A * WGS84_A - B * B) / (B * B);
const DEG = 180 / Math.PI;

/** ECEF metres -> [lon°, lat°, height m] (Bowring, two refinements). Writes into `out` at `o`. */
export function ecefToGeodetic(x: number, y: number, z: number, out: Float64Array | number[], o = 0): void {
  const p = Math.hypot(x, y);
  const theta = Math.atan2(z * WGS84_A, p * B);
  const st = Math.sin(theta), ct = Math.cos(theta);
  let lat = Math.atan2(z + EP2 * B * st * st * st, p - E2 * WGS84_A * ct * ct * ct);
  let n = 0, h = 0;
  for (let i = 0; i < 2; i++) {
    const s = Math.sin(lat);
    n = WGS84_A / Math.sqrt(1 - E2 * s * s);
    h = p / Math.cos(lat) - n;
    lat = Math.atan2(z, p * (1 - (E2 * n) / (n + h)));
  }
  const s = Math.sin(lat);
  n = WGS84_A / Math.sqrt(1 - E2 * s * s);
  out[o] = Math.atan2(y, x) * DEG;
  out[o + 1] = lat * DEG;
  out[o + 2] = p / Math.cos(lat) - n;
}

/** Product of two column-major 4x4 matrices (a · b), as 3D Tiles composes a tile's transform with its parent's. */
export function multiply(a: readonly number[], b: readonly number[]): number[] {
  const out = new Array<number>(16);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      let s = 0;
      for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
      out[c * 4 + r] = s;
    }
  }
  return out;
}

export const IDENTITY: readonly number[] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

/** Metres per degree of longitude / latitude at a latitude (ellipsoidal radii of curvature). */
export function metresPerDegree(latDeg: number): [number, number] {
  const lat = latDeg / DEG;
  const s = Math.sin(lat);
  const w = Math.sqrt(1 - E2 * s * s);
  return [((WGS84_A / w) * Math.cos(lat)) / DEG, (WGS84_A * (1 - E2)) / (w * w * w) / DEG];
}

/** Distance in metres from a point (lon°, lat°, h) to a 3D Tiles region [w, s, e, n (radians), minH, maxH]; 0 inside. */
export function distanceToRegion(lon: number, lat: number, h: number, region: readonly number[]): number {
  const w = region[0] * DEG, s = region[1] * DEG, e = region[2] * DEG, n = region[3] * DEG;
  const clon = Math.min(Math.max(lon, w), e), clat = Math.min(Math.max(lat, s), n);
  const [mLon, mLat] = metresPerDegree(clat);
  const dx = (lon - clon) * mLon, dy = (lat - clat) * mLat;
  const dz = h < region[4] ? region[4] - h : h > region[5] ? h - region[5] : 0;
  return Math.hypot(dx, dy, dz);
}

/** Does a region (radians) intersect a lon/lat box in degrees [w, s, e, n]? */
export function regionIntersects(region: readonly number[], box: readonly number[]): boolean {
  return region[0] * DEG <= box[2] && region[2] * DEG >= box[0] && region[1] * DEG <= box[3] && region[3] * DEG >= box[1];
}

export function regionCentre(region: readonly number[]): [number, number] {
  return [((region[0] + region[2]) / 2) * DEG, ((region[1] + region[3]) / 2) * DEG];
}

/**
 * Does a region (radians) intersect a convex polygon of lon/lat points in degrees (the ground the camera sees)?
 * Separating-axis test in the lon/lat plane — exact for a rectangle against a convex polygon, and the extents here
 * are a few kilometres, where that plane is as good as flat.
 */
export function regionIntersectsPolygon(region: readonly number[], polygon: readonly (readonly [number, number])[]): boolean {
  const w = region[0] * DEG, s = region[1] * DEG, e = region[2] * DEG, n = region[3] * DEG;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const [x, y] of polygon) { minX = Math.min(minX, x); maxX = Math.max(maxX, x); minY = Math.min(minY, y); maxY = Math.max(maxY, y); }
  if (minX > e || maxX < w || minY > n || maxY < s) return false;              // the rectangle's own axes
  const corners: [number, number][] = [[w, s], [e, s], [e, n], [w, n]];
  for (let i = 0; i < polygon.length; i++) {                                    // the polygon's edge normals
    const [ax, ay] = polygon[i], [bx, by] = polygon[(i + 1) % polygon.length];
    const nx = by - ay, ny = ax - bx;
    if (nx === 0 && ny === 0) continue;
    let pMin = Infinity, pMax = -Infinity, rMin = Infinity, rMax = -Infinity;
    for (const [x, y] of polygon) { const d = x * nx + y * ny; pMin = Math.min(pMin, d); pMax = Math.max(pMax, d); }
    for (const [x, y] of corners) { const d = x * nx + y * ny; rMin = Math.min(rMin, d); rMax = Math.max(rMax, d); }
    if (pMin > rMax || pMax < rMin) return false;
  }
  return true;
}

export interface ViewGeometry {
  /** camera position: degrees, and metres above the ground plane at the centre of the view */
  lon: number; lat: number; aboveGround: number;
  /** the ground the view covers: its four corners (top-left, top-right, bottom-right, bottom-left), and their box */
  footprint: [number, number][];
  box: [number, number, number, number];
}

/**
 * The camera and the ground it sees, from the view's own parameters — the camera model of the map (MapLibre): the
 * centre of the view is on the ground, the camera looks at it from `pitch` degrees off the vertical, `bearing`
 * degrees clockwise from north, at the distance at which one pixel at the centre is the zoom level's ground
 * resolution. Pure geometry on a ground plane: no map, no GPU, no terrain read-back (a pixel read per corner per
 * frame is what the map's own `unproject` costs when terrain is on). A corner whose ray does not come down within
 * `maxReach` camera heights (near or above the horizon) is taken at that reach.
 */
export function viewGeometry(v: { center: readonly [number, number]; zoom: number; pitch: number; bearing: number; width: number; height: number; fovy: number },
                             maxReach = 15): ViewGeometry {
  const rad = Math.PI / 180;
  const [mLon, mLat] = metresPerDegree(v.center[1]);
  const metresPerPixel = (2 * Math.PI * WGS84_A * Math.cos(v.center[1] * rad)) / (512 * 2 ** v.zoom);
  const D = (0.5 * v.height) / Math.tan(v.fovy / 2);                // camera-to-centre distance, pixels
  const d = D * metresPerPixel;
  const pitch = v.pitch * rad, bearing = v.bearing * rad;
  const H = d * Math.cos(pitch);
  // unit vectors in (east, north, up): forward = from the camera to the centre, right, and the screen's up
  const f = [Math.sin(bearing) * Math.sin(pitch), Math.cos(bearing) * Math.sin(pitch), -Math.cos(pitch)];
  const r = [Math.cos(bearing), -Math.sin(bearing), 0];
  const u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]];
  const cam = [-f[0] * d, -f[1] * d];                                // camera position east / north of the centre
  const corner = (px: number, py: number): [number, number] => {
    const dx = px - v.width / 2, dy = v.height / 2 - py;
    const dir = [f[0] * D + r[0] * dx + u[0] * dy, f[1] * D + r[1] * dx + u[1] * dy, f[2] * D + r[2] * dx + u[2] * dy];
    const horizontal = Math.hypot(dir[0], dir[1]) || 1e-12;
    let reach = dir[2] < 0 ? (H * horizontal) / -dir[2] : Infinity;   // ground distance from the camera's foot
    reach = Math.min(reach, maxReach * H);
    return [v.center[0] + (cam[0] + (dir[0] / horizontal) * reach) / mLon, v.center[1] + (cam[1] + (dir[1] / horizontal) * reach) / mLat];
  };
  const footprint = [corner(0, 0), corner(v.width, 0), corner(v.width, v.height), corner(0, v.height)];
  const lons = footprint.map((p) => p[0]), lats = footprint.map((p) => p[1]);
  return { lon: v.center[0] + cam[0] / mLon, lat: v.center[1] + cam[1] / mLat, aboveGround: H, footprint,
           box: [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)] };
}

/** The map's vertical field of view (MapLibre's default), radians. */
export const MAP_FOVY = (36.87 * Math.PI) / 180;

