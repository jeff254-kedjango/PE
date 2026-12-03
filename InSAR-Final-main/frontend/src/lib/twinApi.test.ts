import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./telemetry", () => ({ authHeaders: () => ({ Authorization: "Bearer test-token" }) }));
const reportAccessRevoked = vi.fn();
vi.mock("./access", () => ({ reportAccessRevoked: () => reportAccessRevoked() }));

import { TwinApiError, refusedDecision, twinApi } from "./twinApi";

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });

describe("twin API client", () => {
  const fetchMock = vi.fn();
  beforeEach(() => { fetchMock.mockReset(); reportAccessRevoked.mockReset(); vi.stubGlobal("fetch", fetchMock); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("sends the Weespas token on every request and reads through the same-origin base", async () => {
    fetchMock.mockResolvedValue(json(200, { subject: "u", role: "staff", is_reviewer: true, permissions: [], reviewer_roles: [] }));
    const me = await twinApi.me();
    expect(me.is_reviewer).toBe(true);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/twin-api/v1/me");
    expect(init.method).toBe("GET");
    expect(init.headers.Authorization).toBe("Bearer test-token");
  });

  it("asks for buildings by a bounded bbox and addresses an asset by its wsp_id", async () => {
    fetchMock.mockResolvedValue(json(200, { features: [], count: 0, next_cursor: null }));
    await twinApi.assetsInBbox([36.8, -1.3, 36.81, -1.29]);
    expect(fetchMock.mock.calls[0][0]).toBe("/twin-api/v1/assets?bbox=36.8000000%2C-1.3000000%2C36.8100000%2C-1.2900000&limit=500");
    fetchMock.mockResolvedValue(json(200, {}));
    await twinApi.asset("wsp:building:01M8HR6FWM27TH6T93MWHCHKDC");
    expect(fetchMock.mock.calls[1][0]).toBe("/twin-api/v1/assets/wsp%3Abuilding%3A01M8HR6FWM27TH6T93MWHCHKDC");
  });

  it("turns the API's error shape into a typed error", async () => {
    fetchMock.mockResolvedValue(json(403, { error: { code: "forbidden", message: "Identity review is limited to Weespas staff", request_id: "req-1" } }));
    const err = await twinApi.queue().catch((e) => e);
    expect(err).toBeInstanceOf(TwinApiError);
    expect([err.status, err.code, err.message, err.requestId, err.forbidden, err.unavailable]).toEqual(
      [403, "forbidden", "Identity review is limited to Weespas staff", "req-1", true, false]);
    expect(reportAccessRevoked).not.toHaveBeenCalled();
  });

  it("ends the session for the whole client on 401, and only on 401", async () => {
    fetchMock.mockResolvedValue(json(401, { error: { code: "unauthenticated", message: "Session revoked", request_id: "r" } }));
    await expect(twinApi.me()).rejects.toMatchObject({ status: 401, code: "unauthenticated" });
    expect(reportAccessRevoked).toHaveBeenCalledTimes(1);
    fetchMock.mockResolvedValue(json(503, { error: { code: "authorization_unavailable", message: "unavailable", request_id: "r" } }));
    await expect(twinApi.me()).rejects.toMatchObject({ status: 503, unavailable: true });
    expect(reportAccessRevoked).toHaveBeenCalledTimes(1);
  });

  it("reports an unreachable service and a non-JSON answer without throwing something else", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(twinApi.me()).rejects.toMatchObject({ status: 0, code: "network_error", unavailable: true });
    fetchMock.mockResolvedValue(new Response("<html>bad gateway</html>", { status: 502, headers: { "X-Request-ID": "gw-7" } }));
    await expect(twinApi.me()).rejects.toMatchObject({ status: 502, code: "error", requestId: "gw-7" });
  });

  it("files a decision as a confirmed, idempotent POST bound to the evidence", async () => {
    fetchMock.mockResolvedValue(json(201, { request_uid: "r-1", status: "applied", outcome: "same", affected_wsp_ids: [] }));
    const res = await twinApi.decide("11111111-2222-4333-8444-555555555555",
      { outcome: "same", reason: "one house", evidence_fingerprint: "ab".repeat(32) }, "key-0001-abcdef");
    expect(res.status).toBe("applied");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/twin-api/v1/match-proposals/11111111-2222-4333-8444-555555555555/adjudications");
    expect(init.method).toBe("POST");
    expect(init.headers["Idempotency-Key"]).toBe("key-0001-abcdef");
    expect(init.headers["Content-Type"]).toBe("application/json");
    expect(JSON.parse(init.body)).toEqual({ outcome: "same", reason: "one house", evidence_fingerprint: "ab".repeat(32), confirm: true });
  });

  it("recognises a refused decision and leaves other errors alone", () => {
    const refused = new TwinApiError(409, "decision_refused", "already adjudicated", "r", { decision: { status: "refused", refusal: "already adjudicated" } });
    expect(refusedDecision(refused)).toMatchObject({ status: "refused", refusal: "already adjudicated" });
    expect(refusedDecision(new TwinApiError(409, "stale_evidence", "stale"))).toBeNull();
    expect(refusedDecision(new Error("x"))).toBeNull();
  });
});

describe("twin API client — 3D content (M6)", () => {
  const fetchMock = vi.fn();
  beforeEach(() => { fetchMock.mockReset(); reportAccessRevoked.mockReset(); vi.stubGlobal("fetch", fetchMock); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("asks what 3D content the instance serves", async () => {
    fetchMock.mockResolvedValue(json(200, { buildings: { available: false }, terrain: { available: false }, note: "" }));
    const s = await twinApi.scene3d();
    expect(s.buildings.available).toBe(false);
    expect(fetchMock.mock.calls[0][0]).toBe("/twin-api/v1/3d");
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer test-token");
  });

  it("fetches tiles with the session and maps failures to the client's error type", async () => {
    const { twinFetch, twinUrl } = await import("./twinApi");
    expect(twinUrl("/v1/3d/tiles/tileset.json")).toBe("/twin-api/v1/3d/tiles/tileset.json");
    fetchMock.mockResolvedValue(new Response(new Uint8Array([1, 2, 3]), { status: 200 }));
    const ok = await twinFetch(twinUrl("/v1/3d/tiles/nairobi/tiles/r.glb"));
    expect(new Uint8Array(await ok.arrayBuffer())).toEqual(new Uint8Array([1, 2, 3]));
    expect(fetchMock.mock.calls[0][0]).toBe("/twin-api/v1/3d/tiles/nairobi/tiles/r.glb");
    expect(fetchMock.mock.calls[0][1].headers).toEqual({ Authorization: "Bearer test-token" });
    fetchMock.mockResolvedValue(json(503, { error: { code: "content_unavailable", message: "The tile is listed but not present on this server", request_id: "req-7" } }));
    const err = await twinFetch(twinUrl("/v1/3d/tiles/nairobi/tiles/r0.glb")).catch((e) => e);
    expect(err).toBeInstanceOf(TwinApiError);
    expect([err.status, err.code, err.message, err.requestId]).toEqual([503, "content_unavailable", "The tile is listed but not present on this server", "req-7"]);
    expect(reportAccessRevoked).not.toHaveBeenCalled();
  });

  it("ends the session for the whole client when a tile request is refused as unauthenticated", async () => {
    const { twinFetch } = await import("./twinApi");
    fetchMock.mockResolvedValue(json(401, { error: { code: "unauthenticated", message: "No valid session", request_id: "req-8" } }));
    const err = await twinFetch("/twin-api/v1/3d/tiles/tileset.json").catch((e) => e);
    expect(err.status).toBe(401);
    expect(reportAccessRevoked).toHaveBeenCalledTimes(1);
  });

  it("reports an unreachable service, and lets an aborted request stay an abort", async () => {
    const { twinFetch } = await import("./twinApi");
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const err = await twinFetch("/twin-api/v1/3d/tiles/tileset.json").catch((e) => e);
    expect([err.status, err.code, err.unavailable]).toEqual([0, "network_error", true]);
    fetchMock.mockRejectedValue(new DOMException("The operation was aborted", "AbortError"));
    const aborted = await twinFetch("/twin-api/v1/3d/tiles/tileset.json").catch((e) => e);
    expect(aborted).not.toBeInstanceOf(TwinApiError);
    expect(aborted.name).toBe("AbortError");
  });
});
