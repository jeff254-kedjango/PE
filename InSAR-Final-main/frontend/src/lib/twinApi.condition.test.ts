/** The M12 calls of the twin API client against a stubbed fetch: which URL each asks, and how a refusal surfaces. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./telemetry", () => ({ authHeaders: () => ({ Authorization: "Bearer test-token" }) }));
vi.mock("./access", () => ({ reportAccessRevoked: () => {} }));

import { TwinApiError, twinApi } from "./twinApi";

const WSP = "wsp:building:01JSYNTHET1CC0ND1T10N00001", PATH = "/twin-api/v1/assets/wsp%3Abuilding%3A01JSYNTHET1CC0ND1T10N00001";
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("twin API client — building condition and BIM (M12)", () => {
  const fetchMock = vi.fn();
  beforeEach(() => { fetchMock.mockReset(); vi.stubGlobal("fetch", fetchMock); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("asks for the public scope by default and for the owner scope only when told to", async () => {
    fetchMock.mockImplementation(async () => json(200, { scope: "public", attributes: [] }));
    await twinApi.condition(WSP);
    await twinApi.condition(WSP, "public");
    await twinApi.condition(WSP, "owner");
    expect(fetchMock.mock.calls.map((c) => c[0])).toEqual([`${PATH}/condition`, `${PATH}/condition`, `${PATH}/condition?scope=owner`]);
    expect(fetchMock.mock.calls.every((c) => c[1].method === "GET" && c[1].headers.Authorization === "Bearer test-token")).toBe(true);
    // a browser never holds an ownership attestation: the header is never sent from here
    expect(fetchMock.mock.calls.every((c) => !Object.keys(c[1].headers).some((h) => /attestation/i.test(h)))).toBe(true);
  });

  it("surfaces the owner refusal as a forbidden TwinApiError", async () => {
    fetchMock.mockResolvedValue(json(403, { error: { code: "forbidden", message: "These records are available to the verified owner of the building only", request_id: "r1" } }));
    const err = await twinApi.condition(WSP, "owner").catch((e) => e);
    expect(err).toBeInstanceOf(TwinApiError);
    expect([err.status, err.forbidden, err.unavailable]).toEqual([403, true, false]);
  });

  it("reads the BIM record and a product file's bytes through the tile route", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { contract: "pe-m12-bim/1", products: [] }));
    expect((await twinApi.bim(WSP)).contract).toBe("pe-m12-bim/1");
    expect(fetchMock.mock.calls[0][0]).toBe(`${PATH}/bim`);
    fetchMock.mockResolvedValueOnce(new Response(new Uint8Array([103, 108, 84, 70]), { status: 200, headers: { "Content-Type": "model/gltf-binary" } }));
    const bytes = await twinApi.bimTile(WSP, "shell.glb");
    expect(Array.from(new Uint8Array(bytes))).toEqual([103, 108, 84, 70]);
    expect(fetchMock.mock.calls[1][0]).toBe(`${PATH}/bim/tiles/shell.glb`);
    expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer test-token");
    fetchMock.mockResolvedValueOnce(json(403, { error: { code: "forbidden", message: "no" } }));
    expect((await twinApi.bimTile(WSP, "tileset.json").catch((e) => e)).forbidden).toBe(true);
  });
});
