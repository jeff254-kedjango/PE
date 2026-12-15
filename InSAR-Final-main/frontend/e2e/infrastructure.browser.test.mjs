// M10 critical infrastructure in a REAL browser (headless Chromium, WebGL in software) driving the real workspace,
// served by this frontend's own Vite dev server. The six infrastructure routes of the twin API — and the few other
// routes the workspace asks for at start (access check, twin scene, InSAR registry, hazard coverage) — are
// INTERCEPTED in the browser and answered with SYNTHETIC fixtures. No twin, database or network is involved: this
// tests the client against the twin's documented response shapes (twin/api/infrastructure.py), not the twin itself,
// and no record here is real infrastructure.
//
// Run (node's test runner + the `playwright` library this frontend already depends on, whose Chromium build is the
// one installed in ~/.cache/ms-playwright):
//   node --test --test-reporter=spec e2e/infrastructure.browser.test.mjs
// Environment: E2E_OUTPUT_DIR — where screenshots and the browser log are written (default: a temp directory).
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { createServer } from "vite";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const OUT = process.env.E2E_OUTPUT_DIR || fs.mkdtempSync(path.join(os.tmpdir(), "infra-browser-"));
fs.mkdirSync(OUT, { recursive: true });

// ---- SYNTHETIC fixtures (the shapes of twin/api/infrastructure.py) ------------------------------------------------
const FAMILIES = { road: "Roads (segments)", bridge: "Bridges and culverts", dam_reservoir: "Dams and reservoirs",
  utility: "Utility assets (power, water, sanitation)", facility: "Facilities (health, schools, other)" };
const COUNTIES = { "KE-28": "Mombasa", "KE-30": "Nairobi", "KE-31": "Nakuru" };
const DEFAULT_STATE = { road: "not_acquired", bridge: "unavailable", dam_reservoir: "not_acquired", utility: "not_acquired", facility: "not_acquired" };
const CENTRE = [36.8112, -1.2898];
const ulid = (n) => `01JF${String(n).padStart(22, "0")}`;

function coverage(records) {
  return {
    statement: "Infrastructure coverage states. SYNTHETIC browser-test answer: a family without data is NOT 'no infrastructure'.",
    counties: COUNTIES, families: FAMILIES, contract: "pe-infrastructure-contract/1",
    validation: "NOT VERIFIED — no independent reference sample",
    coverage: Object.keys(FAMILIES).flatMap((family) => Object.keys(COUNTIES).map((county) => ({
      family, title: FAMILIES[family], county, county_name: COUNTIES[county], state: DEFAULT_STATE[family], state_source: "infrastructure_contract_default",
      reason: `SYNTHETIC reason (${family}, ${county})`, external_dependency: "SYNTHETIC dependency", acquisition_status: "NOT ACQUIRED",
      public_records: { real: 0, synthetic: records[`${family}|${county}`] ?? 0 }, positional_accuracy: "NOT VERIFIED",
      meaning: "no data for this family here is NOT 'no infrastructure' — nothing is known",
    }))),
  };
}
const SOURCE = { source_id: "m10.synthetic_fixture", catalogue_ref: "SYNTHETIC", source_version: "fixture-1", source_date: "2026-12-01", licence: "synthetic_no_licence" };
const record = (over) => ({
  status: "active", family: "bridge", asset_type: "road_bridge", sensitivity_class: "C0", sensitivity: "Public geographic",
  attributes: { asset_class: "SYNTHETIC class", owner_operator: "SYNTHETIC operator", source_date: "2026-12-01", missing: [] },
  county: "KE-30", geometry_type: "LineString", geometry_version: 1, crs: "EPSG:4326", positional_accuracy: "NOT VERIFIED", source: SOURCE,
  synthetic: true, synthetic_note: "SYNTHETIC TEST FIXTURE — not a road, bridge, dam, utility or facility of the real world", ...over,
});
// six public bridges of every kind, about 45 m each, within ~70 m of the view's centre (on screen whatever the panels)
const BRIDGE_TYPES = ["road_bridge", "rail_bridge", "railway_bridge", "footbridge", "pedestrian_bridge", "culvert"];
const bridgeLine = (i) => {
  const x = CENTRE[0] - 0.0006 + (i % 3) * 0.0006, y = CENTRE[1] - 0.0003 + Math.floor(i / 3) * 0.0006;
  return { type: "LineString", coordinates: [[x - 0.0002, y], [x + 0.0002, y]] };
};
const C0 = BRIDGE_TYPES.map((t, i) => record({ wsp_id: `wsp:bridge:${ulid(i + 1)}`, asset_type: t, geometry: bridgeLine(i) }));
C0.push(record({ wsp_id: `wsp:facility:${ulid(13)}`, family: "facility", asset_type: "health_facility", geometry_type: "Point",
                 geometry: { type: "Point", coordinates: [CENTRE[0] + 0.0004, CENTRE[1] + 0.0004] } }));
// records that must never be drawn, queried or exported — placed right in the middle of the view, so a leak would show
const forbidden = (n, over) => record({
  wsp_id: `wsp:bridge:${ulid(900 + n)}`,
  attributes: { asset_class: `FORBIDDEN-CLASS-${n}`, owner_operator: `FORBIDDEN-OPERATOR-${n}`, source_date: "2026-12-01", missing: [] },
  geometry: { type: "LineString", coordinates: [[CENTRE[0] - 0.0004, CENTRE[1] + 0.00005 * n], [CENTRE[0] + 0.0004, CENTRE[1] + 0.00005 * n]] }, ...over,
});
const LEAKS = [
  forbidden(1, { sensitivity_class: "C4", sensitivity: "Sensitive infrastructure" }),
  forbidden(2, { wsp_id: `wsp:dam_reservoir:${ulid(902)}`, family: "dam_reservoir", asset_type: "dam_spillway_gate", sensitivity_class: "C4" }),
  (() => { const r = forbidden(3, {}); delete r.sensitivity_class; return r; })(),
  forbidden(4, { wsp_id: `wsp:utility_asset:${ulid(904)}`, family: "utility", asset_type: "power_substation" }),
  forbidden(5, { sensitivity_class: "C4", audited: true, capability: "institutional_read" }),
];
const FORBIDDEN = [...LEAKS.map((r) => r.wsp_id), ...LEAKS.map((r) => r.attributes.owner_operator), ...LEAKS.map((r) => r.attributes.asset_class),
  "dam_spillway_gate", "power_substation", "institutional_read"];
const page = (features) => ({ features, count: features.length, next_cursor: null,
  bounds: { limit: 500, page_max: 500, max_bbox_km2: 1, crs: "EPSG:4326", families: Object.keys(FAMILIES).sort() },
  restricted: { class: "C4", cell_size_m: 1000, cells: [], truncated: false, note: "No cell is NOT 'no sensitive infrastructure'" },
  note: "An empty or short list is not 'no infrastructure'", coverage: [] });
const exportOf = (features) => ({ type: "FeatureCollection", count: features.length, next_cursor: null, crs: "EPSG:4326",
  restricted: { class: "C4", exported: false },
  features: features.map((f) => ({ type: "Feature", id: f.wsp_id, geometry: f.geometry, properties: Object.fromEntries(Object.entries(f).filter(([k]) => k !== "geometry")) })) });
const json = (route, status, body) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

// ---- the server and the browser ------------------------------------------------------------------------------------
const freePort = () => new Promise((resolve) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => resolve(p)); }); });
let server, browser, BASE;

before(async () => {
  const port = await freePort();
  server = await createServer({ root: ROOT, configFile: path.join(ROOT, "vite.config.ts"), logLevel: "warn",
                                server: { host: "127.0.0.1", port, strictPort: true, hmr: false } });
  await server.listen();
  BASE = `http://127.0.0.1:${port}`;
  browser = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--enable-webgl"] });
});
after(async () => { await browser?.close(); await server?.close(); });

/** A page whose every API request is answered by the fixtures; records every request the page made. */
async function open(t, { records, assets, exported }) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
  const p = await ctx.newPage();
  const log = { requests: [], console_errors: [], page_errors: [] };
  p.on("console", (m) => { if (m.type() === "error") log.console_errors.push(m.text()); });
  p.on("pageerror", (e) => log.page_errors.push(String(e)));
  await p.route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const at = url.pathname;
    if (at.startsWith("/twin-api/") || at.startsWith("/api/") || url.port === "8000") {
      log.requests.push({ method: req.method(), url: req.url(), headers: await req.allHeaders() });
    }
    if (url.port === "8000") return at.endsWith("/insar/verify") ? json(route, 200, { ok: true }) : route.fulfill({ status: 204 });
    if (at === "/api/aois") return json(route, 200, []);
    if (at.startsWith("/api/")) return json(route, 404, { detail: "not in this test" });
    if (at.startsWith("/tiles/") || at.startsWith("/fonts/")) return route.fulfill({ status: 404, body: "" });
    if (!at.startsWith("/twin-api/")) return route.continue();
    const api = at.slice("/twin-api".length);
    if (api === "/v1/3d") return json(route, 200, { buildings: { available: false }, terrain: { available: false }, note: "SYNTHETIC: no 3D content in this test" });
    if (api === "/v1/flood/coverage" || api === "/v1/landslide/coverage") return json(route, 200, { statement: "SYNTHETIC", coverage: [] });
    if (api === "/v1/infrastructure/coverage") return json(route, 200, coverage(records));
    if (api === "/v1/infrastructure/assets") return json(route, 200, page(assets));
    if (api.startsWith("/v1/infrastructure/assets/")) {
      const one = assets.find((a) => a.wsp_id === decodeURIComponent(api.split("/").pop()));
      return one ? json(route, 200, one) : json(route, 404, { error: { code: "not_found", message: "No infrastructure asset has this identifier" } });
    }
    if (api === "/v1/infrastructure/export") return json(route, 200, exportOf(exported ?? assets));
    if (api === "/v1/infrastructure/restricted" || api === "/v1/infrastructure/quality") {
      return json(route, 403, { error: { code: "forbidden", message: "not for this session" } });
    }
    return json(route, 404, { error: { code: "not_found", message: "not in this test" } });
  });
  await p.goto(`${BASE}/?view=3d&wt=synthetic-e2e-token&at=${CENTRE[0]},${CENTRE[1]},18`);
  await p.waitForFunction(() => !!window.__twin3dE2E?.map?.(), null, { timeout: 60_000 });
  await p.evaluate((c) => window.__twin3dE2E.jumpTo({ center: c, zoom: 18, pitch: 0, bearing: 0 }), CENTRE);
  t.after(async () => {
    fs.writeFileSync(path.join(OUT, `${t.name.replace(/\W+/g, "-").slice(0, 60)}.browser-log.json`), JSON.stringify(log, null, 1));
    await ctx.close();
  });
  return { p, log };
}

const INFRA_LAYERS = ["infra-bridges-line", "infra-bridges-fill", "infra-bridges-point", "infra-roads", "infra-dams-fill", "infra-dams-line",
  "infra-facilities-fill", "infra-facilities-point"];
/** The identifiers MapLibre draws in the view now, per style layer (queryRenderedFeatures on the live map). */
const renderedIds = (p) => p.evaluate((layers) => {
  const m = window.__twin3dE2E.map();
  const present = layers.filter((l) => m.getLayer(l));
  return m.queryRenderedFeatures({ layers: present }).map((f) => ({ layer: f.layer.id, wsp: f.properties.wsp_id }));
}, INFRA_LAYERS);
const noForbidden = (what, text) => { for (const f of FORBIDDEN) assert.ok(!text.includes(f), `${what} holds ${f}`); };

describe("M10 infrastructure in the browser (SYNTHETIC intercepted API)", () => {
  test("bridges are drawn as their own layer; class C4 is not drawn, not selectable, not exported", async (t) => {
    const { p, log } = await open(t, { records: { "bridge|KE-30": 6, "facility|KE-30": 1 }, assets: [...C0, ...LEAKS] });
    // the bridges row: available here, switched on by default
    await p.getByTestId("layer-infraBridges").waitFor();
    await p.waitForFunction(() => document.querySelector('[data-testid="layer-infraBridges"]')?.getAttribute("data-on") === "true", null, { timeout: 30_000 });
    await p.waitForFunction(() => window.__twin3dE2E.rendered("infra-bridges-line") > 0, null, { timeout: 60_000 });
    await p.waitForFunction(() => window.__twin3dE2E.map().loaded(), null, { timeout: 30_000 });

    await p.screenshot({ path: path.join(OUT, "r2-frontend-infra-bridges.png") });
    const drawn = await renderedIds(p);
    fs.writeFileSync(path.join(OUT, "r2-frontend-infra-rendered.json"), JSON.stringify(drawn, null, 1));
    const drawnIds = new Set(drawn.map((d) => d.wsp));
    for (const b of C0.filter((r) => r.family === "bridge")) assert.ok(drawnIds.has(b.wsp_id), `bridge ${b.wsp_id} (${b.asset_type}) is drawn`);
    assert.ok(drawn.filter((d) => d.layer === "infra-bridges-line").length >= 6, "six bridge lines rendered");
    for (const l of LEAKS) assert.ok(!drawnIds.has(l.wsp_id), `withheld record ${l.wsp_id} is not drawn`);
    assert.ok(!drawn.some((d) => d.layer.startsWith("infra-facilities")), "facilities are off by default: not drawn");
    // the map's own source data and the page hold nothing of the withheld records
    noForbidden("map source", await p.evaluate(() => JSON.stringify(window.__twin3dE2E.map().getStyle().sources.infrastructure)));
    noForbidden("page DOM", await p.content());

    // a click on a public railway bridge opens its record — family, type, source, SYNTHETIC, accuracy
    const rail = C0[1];
    const mid = rail.geometry.coordinates.reduce((a, c) => [a[0] + c[0] / 2, a[1] + c[1] / 2], [0, 0]);
    const pt = await p.evaluate(([lon, lat]) => window.__twin3dE2E.groundPoint(lon, lat), mid);
    const box = await p.getByTestId("twin3d-map").boundingBox();
    await p.mouse.click(box.x + pt.x, box.y + pt.y);
    const info = p.getByTestId("infra-info");
    await info.waitFor({ timeout: 15_000 });
    assert.equal(await info.getAttribute("data-wsp"), rail.wsp_id);
    const infoText = await info.innerText();
    assert.match(infoText, /Railway bridge/);
    assert.match(infoText, /SYNTHETIC/);
    assert.match(infoText, /m10\.synthetic_fixture/);
    assert.match(infoText, /NOT VERIFIED/);
    await p.screenshot({ path: path.join(OUT, "r2-frontend-infra-bridge-selected.png") });

    // the C4 status row says it is withheld and that records were dropped unseen — nothing of them
    await p.getByTestId("layer-details-infraRestricted").click();
    const restricted = await p.getByTestId("layer-detail-infraRestricted").innerText();
    assert.match(restricted, /Sensitive infrastructure \(class C4\) is withheld from this map/);
    assert.match(restricted, /5 records that this client may not show reached it and were dropped unseen/);

    // export: the downloaded file holds the public records only
    const [download] = await Promise.all([p.waitForEvent("download"), p.getByTestId("infra-export").click()]);
    const file = JSON.parse(fs.readFileSync(await download.path(), "utf8"));
    assert.equal(file.features.length, C0.length);
    assert.ok(file.features.every((f) => f.properties.sensitivity_class === "C0"));
    assert.deepEqual(file.restricted, { class: "C4", exported: false });
    noForbidden("exported file", JSON.stringify(file));
    assert.match(await p.getByTestId("infra-export-result").innerText(), /7 public records exported \(7 SYNTHETIC\).*5 records were not public and left out/s);

    // the network: no restricted read, no include_restricted, no access reason; details asked for the clicked public record only
    const infra = log.requests.filter((r) => r.url.includes("/v1/infrastructure/"));
    assert.ok(!infra.some((r) => r.url.includes("/v1/infrastructure/restricted")), "the restricted route is never called");
    assert.ok(!infra.some((r) => r.url.includes("include_restricted")), "include_restricted is never asked for");
    assert.ok(!infra.some((r) => "x-access-reason" in r.headers), "no access reason is ever sent");
    const details = infra.filter((r) => /\/v1\/infrastructure\/assets\/wsp/.test(r.url)).map((r) => decodeURIComponent(r.url.split("/assets/")[1]));
    assert.deepEqual([...new Set(details)], [rail.wsp_id]);
    assert.ok(infra.some((r) => r.url.includes("/v1/infrastructure/coverage")));
    assert.ok(infra.some((r) => /\/v1\/infrastructure\/assets\?bbox=/.test(r.url)));
    assert.ok(infra.some((r) => r.url.includes("/v1/infrastructure/export?bbox=")));
    assert.deepEqual(log.page_errors, []);
  });

  test("no data acquired: every family and county says data unavailable / not acquired — never 'no infrastructure'", async (t) => {
    const { p, log } = await open(t, { records: {}, assets: [] });
    await p.waitForFunction(() => document.querySelector('[data-testid="layer-infraBridges"]')?.getAttribute("data-availability") === "unavailable", null, { timeout: 30_000 });
    assert.equal(await p.getByTestId("layer-switch-infraBridges").isDisabled(), true);
    await p.getByTestId("layer-details-infraBridges").click();
    const detail = await p.getByTestId("layer-detail-infraBridges").innerText();
    assert.match(detail, /Nairobi: Data unavailable\. No public record is registered for this family\./);
    assert.match(detail, /not ‘no infrastructure’/);
    await p.getByTestId("infra-coverage-all").click();
    const cells = p.getByTestId("infra-coverage-cell");
    assert.equal(await cells.count(), 15);
    const cats = await cells.evaluateAll((els) => els.map((e) => e.getAttribute("data-category")));
    assert.deepEqual(cats.sort(), [...Array(12).fill("not_acquired"), ...Array(3).fill("unavailable")]);
    for (const text of await cells.allInnerTexts()) assert.ok(!/no infrastructure/i.test(text.replace(/‘no infrastructure’/g, "")), text);
    await p.waitForTimeout(1500);                                         // a view report and any request it would cause
    assert.equal((await renderedIds(p)).length, 0);
    assert.ok(!log.requests.some((r) => /\/v1\/infrastructure\/assets/.test(r.url)), "nothing to ask for: no assets request");
    await p.screenshot({ path: path.join(OUT, "r2-frontend-infra-unavailable.png") });
    assert.deepEqual(log.page_errors, []);
  });
});
