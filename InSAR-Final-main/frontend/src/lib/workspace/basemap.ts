/**
 * The vector basemap archive (PMTiles, Protomaps schema — scripts/fetch_pmtiles.sh): is it installed, where does it
 * reach, and which source layers does it really hold.
 *
 * Roads, water, land use and mapped vegetation come from this one file and from nowhere else (no PE service serves
 * them). What the workspace says about those layers is therefore read from the archive itself — its own bounds and its
 * own list of vector layers — never assumed: a city outside the archive's bounds has no roads to show, and says so.
 */
import type { Bbox } from "./cities";

export const BASEMAP_URL = "/tiles/nairobi.pmtiles";

export interface BasemapInfo {
  available: boolean;
  url: string;
  /** West, south, east, north of the archive (its header), or null when it is not installed. */
  bounds: Bbox | null;
  maxZoom: number;
  /** Source layers the archive's metadata lists (`roads`, `water`, `landuse`, `pois`, …). */
  layers: ReadonlySet<string>;
  /** "Protomaps Basemap 4.x" — the schema name and version, as the archive states them. */
  name: string | null;
  /** When the OpenStreetMap data behind the archive was current (the build's replication time), or null. */
  osmDate: string | null;
  /** Why it is not available (shown to the user), when it is not. */
  reason: string | null;
}

export const NO_BASEMAP: BasemapInfo = {
  available: false, url: BASEMAP_URL, bounds: null, maxZoom: 0, layers: new Set(), name: null, osmDate: null,
  reason: "No basemap archive is installed on this instance (frontend/public/tiles/nairobi.pmtiles).",
};

// ASCII "PMTiles"
const MAGIC = [0x50, 0x4d, 0x54, 0x69, 0x6c, 0x65, 0x73];

/**
 * Look at the archive. Never throws: a missing file, an SPA fallback page served with 200 (the dev server and most
 * static hosts answer a missing file with index.html — hence the magic-number check before anything is trusted), or
 * an unreadable header all resolve to "not available" with the reason.
 */
export async function probeBasemap(url: string = BASEMAP_URL, fetcher: typeof fetch = fetch): Promise<BasemapInfo> {
  try {
    const res = await fetcher(url, { headers: { Range: "bytes=0-6" } });
    if (!res.ok) return NO_BASEMAP;
    const head = new Uint8Array(await res.arrayBuffer());
    if (head.length < 7 || !MAGIC.every((b, i) => head[i] === b)) return NO_BASEMAP;
    // the archive's reader is loaded only now that there is an archive to read (it is not part of the first chunk)
    const { PMTiles } = await import("pmtiles");
    const archive = new PMTiles(url);
    const header = await archive.getHeader();
    const meta = (await archive.getMetadata()) as Record<string, unknown> | null;
    const vector = Array.isArray(meta?.vector_layers) ? (meta?.vector_layers as { id?: unknown }[]) : [];
    const replication = meta?.["planetiler:osm:osmosisreplicationtime"];
    return {
      available: true, url,
      bounds: [header.minLon, header.minLat, header.maxLon, header.maxLat],
      maxZoom: header.maxZoom,
      layers: new Set(vector.map((l) => String(l.id ?? "")).filter(Boolean)),
      name: [meta?.name, meta?.version].filter((v) => typeof v === "string" && v).join(" ") || null,
      osmDate: typeof replication === "string" ? replication.slice(0, 10) : null,
      reason: null,
    };
  } catch {
    return { ...NO_BASEMAP, reason: "The basemap archive could not be read." };
  }
}

/** Does the archive reach a position? (Its bounds are a rectangle: inside it, tiles exist down to its max zoom.) */
export function basemapCovers(info: BasemapInfo | null, lon: number, lat: number): boolean {
  const b = info?.bounds;
  return !!info?.available && !!b && b[0] <= lon && lon <= b[2] && b[1] <= lat && lat <= b[3];
}
