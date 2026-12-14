// Shops of the twin's buildings: asked of Weespas in batches, by permanent identity only. Nothing is placed on a
// building that was not asked about, and nothing is asked without a session. SYNTHETIC identities.
import { afterEach, describe, expect, it, vi } from "vitest";

const session: { token: string | null } = { token: "t" };
vi.mock("../telemetry", () => ({
  WEESPAS_API: "http://weespas.test/api/v1",
  WEESPAS_WEB_ORIGIN: "http://weespas.test",
  getTelemetryToken: () => session.token,
  authHeaders: () => (session.token ? { Authorization: `Bearer ${session.token}` } : {}),
}));

import { BATCH, SHOP_CART_COLOUR, fetchShopsByBuildings, shopProfileUrl } from "./twinShops";

const wsp = (n: number) => `wsp:building:01HZX5K3QJ8M9N2P4R6S7T8V${String(n).padStart(2, "0")}`;
const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response;
afterEach(() => { session.token = "t"; });

describe("shops of the twin's buildings", () => {
  it("asks in batches, once per identity, and keeps only shops listed under an asked building", async () => {
    const calls: string[][] = [];
    const fetcher = vi.fn(async (url: string, _init?: RequestInit) => {
      const asked = new URL(url).searchParams.getAll("wsp_id");
      calls.push(asked);
      return ok({ partial: false, buildings: {
        ...(asked.includes(wsp(1)) ? { [wsp(1)]: [
          { shop_id: "s-a", name: "Duka la Juma", category: "grocery", wsp_id: wsp(1), floor: "G" },
          { shop_id: "s-b", name: "Salon Pendo", category: null, wsp_id: wsp(1) },
          { shop_id: "s-x", name: "Listed under the wrong building", wsp_id: wsp(2) },
          { name: "No id", wsp_id: wsp(1) },
        ] } : {}),
        [wsp(98)]: [{ shop_id: "s-y", name: "Not asked", wsp_id: wsp(98) }],
      } });
    });
    const ids = [...Array.from({ length: BATCH + 10 }, (_, i) => wsp(i % 60)), wsp(1)];
    const a = await fetchShopsByBuildings(ids, fetcher as unknown as typeof fetch);
    expect(calls.map((c) => c.length)).toEqual([BATCH, 10]);               // 60 distinct identities: two requests
    expect(new Set(calls.flat()).size).toBe(60);
    expect([...a.byWsp.keys()]).toEqual([wsp(1)]);
    expect(a.byWsp.get(wsp(1))).toEqual([
      { shop_id: "s-a", name: "Duka la Juma", category: "grocery", wsp_id: wsp(1), floor: "G" },
      { shop_id: "s-b", name: "Salon Pendo", category: null, wsp_id: wsp(1) },
    ]);
    expect(a.answered).toHaveLength(60);
    expect(a.partial).toBe(false);
    expect(fetcher.mock.calls[0][0]).toMatch(/^http:\/\/weespas\.test\/api\/v1\/insar\/shops\/by-buildings\?wsp_id=/);
    expect(fetcher.mock.calls[0][1]?.headers).toEqual({ Authorization: "Bearer t" });
  });

  it("asks nothing without a session, and nothing for no identities", async () => {
    const fetcher = vi.fn();
    session.token = null;
    expect((await fetchShopsByBuildings([wsp(1)], fetcher as unknown as typeof fetch)).byWsp.size).toBe(0);
    session.token = "t";
    await fetchShopsByBuildings([], fetcher as unknown as typeof fetch);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("degrades to partial — not to 'no shops' — when Weespas or commerce does not answer", async () => {
    const down = await fetchShopsByBuildings([wsp(1)], (async () => ({ ok: false, status: 503 })) as unknown as typeof fetch);
    expect([down.partial, down.answered, down.byWsp.size]).toEqual([true, [], 0]);
    const degraded = await fetchShopsByBuildings([wsp(1)], (async () => ok({ buildings: {}, partial: true })) as unknown as typeof fetch);
    expect([degraded.partial, degraded.answered]).toEqual([true, []]);
    const thrown = await fetchShopsByBuildings([wsp(1)], (async () => { throw new TypeError("offline"); }) as unknown as typeof fetch);
    expect(thrown.partial).toBe(true);
  });

  it("links a shop to its page in the Weespas app, by its id, and draws the cart in #C1121F", () => {
    expect(shopProfileUrl("shop a/1")).toBe("http://weespas.test/trade/shops/shop%20a%2F1");
    expect(SHOP_CART_COLOUR.toLowerCase()).toBe("#c1121f");
  });
});
