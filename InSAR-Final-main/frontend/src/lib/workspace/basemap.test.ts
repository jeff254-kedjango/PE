// The basemap archive is trusted only for what it says about itself; a missing file or an SPA fallback page is
// "not installed", never a map.
import { describe, expect, it, vi } from "vitest";
import { basemap } from "../../test-utils/workspaceFixtures";
import { NO_BASEMAP, basemapCovers, probeBasemap } from "./basemap";

const answer = (body: string | Uint8Array, status = 200) => vi.fn(async () => new Response(body as BodyInit, { status })) as unknown as typeof fetch;

describe("the basemap archive", () => {
  it("is not installed when the file is missing", async () => {
    expect(await probeBasemap("/tiles/x.pmtiles", answer("", 404))).toEqual(NO_BASEMAP);
  });

  it("is not installed when the server answers a missing file with its index page (status 200)", async () => {
    const info = await probeBasemap("/tiles/x.pmtiles", answer("<!doctype html><html>"));
    expect(info.available).toBe(false);
    expect(info.reason).toContain("No basemap archive is installed");
  });

  it("never throws when the archive cannot be reached", async () => {
    const failing = vi.fn(async () => { throw new TypeError("network"); }) as unknown as typeof fetch;
    const info = await probeBasemap("/tiles/x.pmtiles", failing);
    expect(info.available).toBe(false);
    expect(info.reason).toBe("The basemap archive could not be read.");
  });

  it("covers a position inside its own bounds only", () => {
    const b = basemap();
    expect(basemapCovers(b, 36.8219, -1.2864)).toBe(true);      // Nairobi
    expect(basemapCovers(b, 39.6682, -4.0547)).toBe(true);      // Mombasa
    expect(basemapCovers(b, 36.0722, -0.2876)).toBe(false);     // Nakuru: outside the installed archive
    expect(basemapCovers(NO_BASEMAP, 36.8219, -1.2864)).toBe(false);
    expect(basemapCovers(null, 36.8219, -1.2864)).toBe(false);
  });
});
