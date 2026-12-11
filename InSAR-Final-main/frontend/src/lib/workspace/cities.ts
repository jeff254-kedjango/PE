/**
 * The three cities of the workspace and what belongs to which.
 *
 * A city here is a COUNTY frame (the bounding box the InSAR county configuration and the twin's terrain use —
 * backend/scripts/counties.py), not a boundary: it decides which InSAR study areas are listed under a city and where
 * the camera goes. Nothing analytical is derived from it.
 */
import type { AoiSummary } from "../useAois";

export type CityKey = "nairobi" | "mombasa" | "nakuru";
export type Bbox = readonly [west: number, south: number, east: number, north: number];

export interface City {
  key: CityKey;
  label: string;
  /** ISO 3166-2 code of the county (the twin's flood / landslide coverage is keyed by it). */
  county: string;
  center: [number, number];
  zoom: number;
  /** County bounding box, rounded outward to 0.001° (backend/scripts/counties.py). */
  bbox: Bbox;
}

export const CITIES: readonly City[] = [
  { key: "nairobi", label: "Nairobi", county: "KE-30", center: [36.8219, -1.2864], zoom: 15.2, bbox: [36.659, -1.445, 37.105, -1.16] },
  { key: "mombasa", label: "Mombasa", county: "KE-28", center: [39.6682, -4.0547], zoom: 15.2, bbox: [39.566, -4.156, 39.764, -3.918] },
  { key: "nakuru", label: "Nakuru", county: "KE-31", center: [36.0722, -0.2876], zoom: 15.2, bbox: [35.412, -1.156, 36.596, 0.235] },
];

export const cityOf = (key: CityKey): City => CITIES.find((c) => c.key === key) as City;

export function contains(b: Bbox, lon: number, lat: number): boolean {
  return b[0] <= lon && lon <= b[2] && b[1] <= lat && lat <= b[3];
}
export function intersects(a: Bbox, b: Bbox): boolean {
  return a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];
}

/** The city a position lies in, or null (outside all three county frames). */
export function cityAt(lon: number, lat: number): CityKey | null {
  return CITIES.find((c) => contains(c.bbox, lon, lat))?.key ?? null;
}

/** The city an InSAR study area belongs to: the county frame its centre lies in. Null when it lies in none. */
export function cityOfAoi(aoi: Pick<AoiSummary, "center_lon" | "center_lat">): CityKey | null {
  return cityAt(aoi.center_lon, aoi.center_lat);
}

/** The study areas of a city, in the registry's order. */
export function aoisOfCity(aois: readonly AoiSummary[] | null, city: CityKey): AoiSummary[] {
  return (aois ?? []).filter((a) => cityOfAoi(a) === city);
}
