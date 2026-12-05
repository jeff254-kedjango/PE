// M7 hardening (2026-12-05): while another area is loading, the previous area's bundle is not handed out under the
// new area's code (its buildings, counts and CSV export would carry the wrong name).
import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Bundle } from "./bundle";

const pending = new Map<string, { resolve: (b: Bundle) => void; reject: (e: Error) => void }>();
vi.mock("./bundle", () => ({
  fetchBundle: vi.fn((code: string) => new Promise<Bundle>((resolve, reject) => pending.set(code, { resolve, reject }))),
}));
vi.mock("./access", () => ({ reportAccessRevoked: vi.fn() }));

import { fetchBundle } from "./bundle";
import { reportAccessRevoked } from "./access";
import { useAoiBundle } from "./useAois";

const bundleOf = (code: string) => ({ header: { aoi: { code } } }) as unknown as Bundle;

describe("useAoiBundle", () => {
  beforeEach(() => { pending.clear(); vi.clearAllMocks(); });

  it("returns null while the newly selected area loads, never the previous area's bundle", async () => {
    const { result, rerender } = renderHook(({ code }: { code: string | null }) => useAoiBundle(code), { initialProps: { code: "huruma" as string | null } });
    expect(result.current.bundle).toBeNull();
    await act(async () => { pending.get("huruma")!.resolve(bundleOf("huruma")); });
    await waitFor(() => expect(result.current.bundle?.header.aoi.code).toBe("huruma"));

    rerender({ code: "mombasa" });
    expect(result.current.bundle).toBeNull();                     // in the same render as the switch
    await act(async () => { await Promise.resolve(); });
    expect(result.current.bundle).toBeNull();                     // … and for as long as mombasa is pending
    await act(async () => { pending.get("mombasa")!.resolve(bundleOf("mombasa")); });
    await waitFor(() => expect(result.current.bundle?.header.aoi.code).toBe("mombasa"));

    rerender({ code: "huruma" });                                 // cached: available again at once, one fetch per area
    await waitFor(() => expect(result.current.bundle?.header.aoi.code).toBe("huruma"));
    expect(fetchBundle).toHaveBeenCalledTimes(2);
  });

  it("keeps returning null when the new area's bundle cannot be loaded", async () => {
    const { result, rerender } = renderHook(({ code }: { code: string }) => useAoiBundle(code), { initialProps: { code: "huruma" } });
    await act(async () => { pending.get("huruma")!.resolve(bundleOf("huruma")); });
    await waitFor(() => expect(result.current.bundle).not.toBeNull());
    rerender({ code: "mombasa" });
    await act(async () => { pending.get("mombasa")!.reject(new Error("bundle fetch failed: 503")); });
    await waitFor(() => expect(result.current.error).toMatchObject({ kind: "http", status: 503 }));
    expect(result.current.bundle).toBeNull();
    // access revoked while switching: the gate takes over and the old area's data is not left on screen
    rerender({ code: "kilimani" });
    await act(async () => { pending.get("kilimani")!.reject(new Error("bundle fetch failed: 401")); });
    await waitFor(() => expect(reportAccessRevoked).toHaveBeenCalled());
    expect(result.current.bundle).toBeNull();
  });
});
