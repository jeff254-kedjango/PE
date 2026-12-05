// M7 hardening (2026-12-05): a deep link selects a building only for a well-formed id. `?building=` (empty) used to
// parse as building 0 and open that building's analysis.
import { beforeEach, describe, expect, it, vi } from "vitest";

async function parse(search: string) {
  vi.resetModules();                                    // the module memoizes the first parse
  window.history.replaceState(null, "", `/${search}`);
  const { initTelemetryFromUrl } = await import("./telemetry");
  return initTelemetryFromUrl();
}

describe("deep-link building id", () => {
  beforeEach(() => window.history.replaceState(null, "", "/"));

  it.each([["?aoi=huruma&building=", null], ["?aoi=huruma&building=%20", null], ["?aoi=huruma&building=0x10", null],
           ["?aoi=huruma&building=1.5", null], ["?aoi=huruma&building=-3", null], ["?aoi=huruma&building=1e3", null],
           ["?aoi=huruma&building=abc", null], ["?aoi=huruma", null],
           ["?aoi=huruma&building=0", 0], ["?aoi=huruma&building=123", 123]])("%s → %s", async (search, want) => {
    const got = await parse(search as string);
    expect(got.aoi).toBe("huruma");
    expect(got.building).toBe(want);
    expect(window.location.search).toBe("");            // the integration parameters are stripped either way
  });
});
