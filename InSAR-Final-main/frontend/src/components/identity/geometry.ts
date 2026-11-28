/** Bounding boxes of GeoJSON geometries (EPSG:4326, lon/lat) — kept apart from the map so that it can be used
 *  without loading the map (and in unit tests, where WebGL does not exist). */
import type { Geometry } from "../../lib/twinApi";

export type Bbox = [number, number, number, number];

function coords(g: Geometry | null | undefined, out: [number, number][] = []): [number, number][] {
  const walk = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === "number" && typeof c[1] === "number") out.push([c[0], c[1]]);
    else if (Array.isArray(c)) c.forEach(walk);
  };
  if (g) walk(g.coordinates);
  return out;
}

export function boundsOf(geometries: (Geometry | null | undefined)[]): Bbox | null {
  const pts = geometries.flatMap((g) => coords(g));
  if (pts.length === 0) return null;
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}
