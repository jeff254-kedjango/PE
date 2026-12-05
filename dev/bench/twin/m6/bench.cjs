// M6 performance driver — 05 P-07 / P-08 / P-09 / P-10 on the twin client's 3D view (MapLibre + deck.gl), and the
// same procedures on CesiumJS over the SAME tiles, terrain, session, viewport and scripted camera path, for the
// renderer comparison. See README.md; run through run-profile.sh, which applies the profile's network with tc netem.
//
//   NODE_PATH=<repo>/ci/e2e-tools/node_modules node bench.cjs --state <state.json of a running twin e2e stack>
//        --mode p07|p08|p10  [--renderer deck|cesium] [--profile LC|SC|DEV] [--n <observations or runs or clicks>]
//        [--locations all|<key>,<key>…] [--seconds 60] [--gl hardware|swiftshader] [--cesium-port 0] --out <file.json>
//
//   p07  initial useful 3D scene: navigation start -> `twin:3d-usable` (terrain and the buildings of the view drawn
//        and pickable), a fresh browser context (cold cache) per observation, cycling over the locations
//   p08  frame times over the scripted 60 s camera path (orbit, two fly-tos, zoom), a fresh context per run, first
//        5 s excluded — and P-09 in the same run: peak memory during the path and 5 selections
//   p10  click -> highlight drawn + detail panel populated (exploratory; deck only)
//
// It measures; it does not judge. The "environment" block of the output says what the run really was.
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { chromium, request } = require('@playwright/test');

const arg = (name, def) => { const i = process.argv.indexOf(`--${name}`); return i > 0 ? process.argv[i + 1] : def; };
const state = JSON.parse(fs.readFileSync(arg('state'), 'utf8'));
const mode = arg('mode', 'p08');
const renderer = arg('renderer', 'deck');
const profile = arg('profile', 'DEV');
const seconds = Number(arg('seconds', '60'));
const gl = arg('gl', 'hardware');
const PROFILES = { LC: [1366, 768], SC: [1920, 1080], DEV: [1366, 768] };
const [vw, vh] = (arg('viewport') || PROFILES[profile].join('x')).split('x').map(Number);
const HERE = __dirname;
const LOCATIONS = JSON.parse(fs.readFileSync(path.join(HERE, 'locations.json'), 'utf8')).locations;
const wanted = arg('locations', 'all');
const locations = Object.entries(LOCATIONS).filter(([k]) => wanted === 'all' || wanted.split(',').includes(k)).map(([key, v]) => ({ key, ...v }));
if (!locations.length) throw new Error(`no location matches --locations ${wanted}`);
const n = Number(arg('n', mode === 'p07' ? '100' : mode === 'p08' ? '20' : '200'));
const PICK_RADIUS = Number(arg('pick-radius', '0'));   // how a click target is chosen: 0 = the exact pixel (what a click picks)
const ZOOM = 15.78;            // camera ≈ 800 m above the ground at pitch 60° in a 768 px high view (05 §4)
const CESIUM = path.join(HERE, 'node_modules', 'cesium', 'Build', 'Cesium');
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.wasm': 'application/wasm', '.png': 'image/png', '.svg': 'image/svg+xml' };

/** The Cesium page and its assets, with /twin-api piped to the twin API byte for byte (compressed bodies stay compressed). */
function serveCesium(port) {
  const api = new URL(state.api_url);
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://x');
    if (url.pathname.startsWith('/twin-api/')) {
      const up = http.request({ host: api.hostname, port: api.port, method: req.method, path: url.pathname.slice('/twin-api'.length) + url.search,
                                headers: { ...req.headers, host: api.host } }, (r) => { res.writeHead(r.statusCode, r.headers); r.pipe(res); });
      up.on('error', (e) => { res.writeHead(502); res.end(String(e)); });
      req.pipe(up);
      return;
    }
    const file = url.pathname === '/' ? path.join(HERE, 'cesium.html') : url.pathname === '/cesium-bench.js' ? path.join(HERE, 'cesium-bench.js')
      : url.pathname.startsWith('/cesium/') ? path.join(CESIUM, path.normalize(url.pathname.slice(8)).replace(/^(\.\.[/\\])+/, '')) : null;
    if (!file || !file.startsWith(HERE) || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((ok) => server.listen(port, '127.0.0.1', () => ok(server)));
}

/** The scripted camera path of P-08, a pure function of time: orbit, two fly-tos, zoom — identical for every run. */
function pathAt(t, T, c0, z0) {
  const k = 111320, lerp = (a, b, u) => a + (b - a) * u, ease = (u) => u * u * (3 - 2 * u);
  const c1 = [c0[0] + 600 / (k * Math.cos(c0[1] * Math.PI / 180)), c0[1]], c2 = [c0[0], c0[1] + 600 / 110574];
  const u = Math.min(t / T, 1);
  if (u < 1 / 3) return { center: c0, zoom: z0, pitch: 60, bearing: -20 + 360 * (u * 3) };
  if (u < 8 / 15) { const v = ease((u - 1 / 3) / (1 / 5)); return { center: [lerp(c0[0], c1[0], v), lerp(c0[1], c1[1], v)], zoom: z0 - 0.8 * Math.sin(Math.PI * v), pitch: 60, bearing: -20 }; }
  if (u < 11 / 15) { const v = ease((u - 8 / 15) / (1 / 5)); return { center: [lerp(c1[0], c2[0], v), lerp(c1[1], c2[1], v)], zoom: z0 - 0.8 * Math.sin(Math.PI * v), pitch: 60, bearing: -20 + 40 * v }; }
  const v = (u - 11 / 15) / (4 / 15);
  return { center: c2, zoom: z0 + 1.4 * Math.sin(Math.PI * v), pitch: 60 - 15 * Math.sin(Math.PI * v), bearing: 20 };
}

/** Nearest-rank percentile (05 §2). */
const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.max(0, Math.ceil(p * s.length) - 1))] : null; };
const summary = (xs, digits = 1) => (xs.length ? { n: xs.length, p50: +pct(xs, 0.5).toFixed(digits), p75: +pct(xs, 0.75).toFixed(digits), p95: +pct(xs, 0.95).toFixed(digits),
                                                    p99: +pct(xs, 0.99).toFixed(digits), min: +Math.min(...xs).toFixed(digits), max: +Math.max(...xs).toFixed(digits) } : { n: 0 });
/** 95% bootstrap confidence interval of a percentile (05 §2), seeded. */
function bootstrap(xs, p, rounds = 2000) {
  if (xs.length < 2) return null;
  let s = 20261203;
  const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
  const stats = [];
  for (let r = 0; r < rounds; r++) { const sample = Array.from({ length: xs.length }, () => xs[Math.floor(rnd() * xs.length)]); stats.push(pct(sample, p)); }
  return [+pct(stats, 0.025).toFixed(1), +pct(stats, 0.975).toFixed(1)];
}

const rssKb = (pid) => { try { return Number(/VmRSS:\s+(\d+)/.exec(fs.readFileSync(`/proc/${pid}/status`, 'utf8'))[1]); } catch { return 0; } };

/** A session token for one observation / run. The test authority's tokens last 30 minutes: a campaign step is longer
 *  (the first P-08 campaign lost its last two runs to a token minted at the start of the step). */
async function freshToken() {
  const ctx = await request.newContext();
  const tok = (await (await ctx.post(`${state.authority_url}/__test/token`, { data: { sub: 'weespas-user-0007', role: 'user' } })).json()).token;
  await ctx.dispose();
  return tok;
}

/** Diagnostic (cpuprofile mode only): counts the WebGL calls that create, destroy, upload and draw. */
const GL_COUNTERS = `(() => {
  const c = (window.__glCounts = { bytes: 0 });
  const P = WebGL2RenderingContext.prototype;
  for (const name of ['createProgram', 'linkProgram', 'deleteProgram', 'createShader', 'compileShader', 'createBuffer', 'deleteBuffer', 'createFramebuffer', 'deleteFramebuffer',
                      'createTexture', 'deleteTexture', 'createVertexArray', 'deleteVertexArray', 'bufferData', 'bufferSubData', 'texImage2D', 'texStorage2D', 'drawElements', 'drawArrays',
                      'drawElementsInstanced', 'drawArraysInstanced', 'readPixels', 'checkFramebufferStatus', 'useProgram', 'bindFramebuffer', 'clear']) {
    const orig = P[name];
    P[name] = function (...args) { c[name] = (c[name] || 0) + 1; if (name === 'bufferData' && args[1] && args[1].byteLength) c.bytes += args[1].byteLength; return orig.apply(this, args); };
  }
})();`;

/* The client path under measurement (2026-12-04, 14 §14). PE_BENCH_CLIENT=baseline switches the measures of 14 §14 off
 * in the bench build (frontend lib/twin3d/options.ts: tile stream on the page's thread and the map waiting for it, GLB
 * tiles as stored, root tileset fetched, MapLibre's own terrain mesh) — the path as it was at 5310772, measured by the
 * same build on the same machine. A JSON object switches single measures: PE_BENCH_CLIENT='{"worker":false}'. */
const CLIENT = process.env.PE_BENCH_CLIENT || 'shipped';
const CLIENT_OPTIONS = CLIENT === 'shipped' ? null : CLIENT === 'baseline' ? { worker: false, wireForm: false, inlineRoot: false, fitTerrainMesh: false } : JSON.parse(CLIENT);
async function newContext(browser) {
  const context = await browser.newContext({ viewport: { width: vw, height: vh }, deviceScaleFactor: 1 });   // a fresh profile: cold cache
  if (CLIENT_OPTIONS) await context.addInitScript(`window.__twin3dOptions = ${JSON.stringify(CLIENT_OPTIONS)};`);
  return context;
}
/* Every request of the page AND of its workers, finished: the tile stream of the twin client runs in a worker
 * (14 §14), whose requests a CDP session of the page alone does not see. Playwright reports both. `bytes` is what
 * came over the wire for the response (headers + encoded body), as Network.loadingFinished's encodedDataLength was. */
function watchNetwork(page) {
  const rows = [];
  page.on('requestfinished', (req) => {
    const row = { url: req.url(), bytes: 0, status: null, encoding: null };
    rows.push(row);
    const t = req.timing();
    row.start = t.startTime; row.first_byte = t.startTime + Math.max(0, t.responseStart); row.end = t.startTime + Math.max(0, t.responseEnd);
    row.done = Promise.all([req.sizes().then((z) => { row.bytes = z.responseBodySize + z.responseHeadersSize; }).catch(() => {}),
                            req.response().then((r) => { if (r) { row.status = r.status(); row.encoding = r.headers()['content-encoding'] || null; row.media = r.headers()['content-type'] || null; } }).catch(() => {})]);
  });
  return { rows, settle: () => Promise.all(rows.map((r) => r.done)) };
}

async function open(browser, _tok, origin, loc) {
  const tok = await freshToken();
  const context = await newContext(browser);
  if (mode === 'cpuprofile') await context.addInitScript(GL_COUNTERS);
  if (mode === 'layercost') await context.addInitScript(`(() => { const f = window.fetch; window.__tileReqs = []; window.fetch = function (u, o) { if (String(u).endsWith('.glb')) window.__tileReqs.push({ url: String(u), headers: o && o.headers }); return f.apply(this, arguments); }; })();`);
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 300)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
  const network = watchNetwork(page);
  const cdp = await context.newCDPSession(page);
  const at = `${loc.center[0]},${loc.center[1]},${ZOOM}`;
  if (renderer === 'deck') {
    await page.goto(`${state.web_url}/?view=3d&at=${at}${process.env.PE_BENCH_EXTRA_QUERY || ''}&wt=${encodeURIComponent(tok)}`);
  } else {
    await page.goto(`${origin}/?at=${at}#wt=${encodeURIComponent(tok)}`);
  }
  // 05 P-07: navigation start -> the `twin:3d-usable` mark (both pages set it when the view's terrain and buildings are drawn)
  await page.waitForFunction(() => performance.getEntriesByName('twin:3d-usable').length > 0 || !!window.__benchError, null, { timeout: 180000, polling: 50 });
  const failed = await page.evaluate(() => window.__benchError || null);
  if (failed) throw new Error(`page failed: ${failed}`);
  const usableMs = await page.evaluate(() => performance.getEntriesByName('twin:3d-usable')[0].startTime);
  if (renderer === 'deck') {
    await page.evaluate(() => {
      const e = window.__twin3dE2E;
      window.__bench = { renderer: 'deck.gl (MapLibre + deck.gl, the twin client)', setCamera: (v) => e.jumpTo(v),
        stats: () => { const s = e.stats(); return { tiles_drawn: s.drawn, buildings_in_view: s.buildings, tiles_loaded: s.cached, failed: s.failed, mesh_mb: +(s.cachedBytes / 1e6).toFixed(1) }; },
        pickAt: (x, y, radius) => e.pickAt(x, y, radius), ground: (c) => e.terrainElevation(c[0], c[1]) };
    });
  }
  await network.settle();
  return { context, page, cdp, errors, usableMs, net: () => ({ requests: network.rows.length, transferred_mb: +(network.rows.reduce((a, r) => a + r.bytes, 0) / 1e6).toFixed(2) }) };
}

async function rendererProcesses(browser) {
  const b = await browser.newBrowserCDPSession();
  const { processInfo } = await b.send('SystemInfo.getProcessInfo');
  await b.detach();
  return { renderers: processInfo.filter((p) => p.type === 'renderer').map((p) => p.id), gpu: processInfo.filter((p) => p.type === 'GPU').map((p) => p.id) };
}

async function p07(browser, tok, origin) {
  const obs = [];
  for (let i = 0; i < n; i++) {
    const loc = locations[i % locations.length];
    const t0 = Date.now();
    try {
      const o = await open(browser, tok, origin, loc);
      const st = await o.page.evaluate(() => window.__bench.stats());
      // "pickable": a pick in the middle of the view answers (a building reference, or null over empty ground) without throwing
      const pick = await o.page.evaluate(([x, y]) => { try { return { ok: true, ref: window.__bench.pickAt(x, y) }; } catch (e) { return { ok: false, ref: String(e) }; } }, [vw / 2, vh / 2]);
      obs.push({ i, location: loc.key, usable_ms: Math.round(o.usableMs), ...st, pick_ok: pick.ok, ...o.net(), errors: o.errors });
      await o.context.close();
    } catch (e) { obs.push({ i, location: loc.key, failed: String(e).slice(0, 300), wall_ms: Date.now() - t0 }); }
    process.stderr.write(`[p07 ${renderer}] ${i + 1}/${n} ${loc.key} ${obs[obs.length - 1].usable_ms ?? 'FAILED'} ms\n`);
  }
  const ok = obs.filter((o) => o.usable_ms !== undefined).map((o) => o.usable_ms);
  const by = {};
  for (const o of obs) if (o.usable_ms !== undefined) (by[o.location] = by[o.location] || []).push(o.usable_ms);
  return { measure: 'P-07', definition: 'navigation start -> performance mark twin:3d-usable (ms); cold cache, fresh context per observation', observations: obs,
           failed_observations: obs.filter((o) => o.usable_ms === undefined).length, summary_ms: summary(ok, 0),
           p75_ci95: bootstrap(ok, 0.75), p95_ci95: bootstrap(ok, 0.95), by_location_ms: Object.fromEntries(Object.entries(by).map(([k, v]) => [k, summary(v, 0)])) };
}

async function p08(browser, tok, origin) {
  const loc = locations[0];
  const runs = [];
  for (let r = 0; r < n; r++) {
    try {
      const o = await open(browser, tok, origin, loc);
      const ground = (await o.page.evaluate((c) => window.__bench.ground(c), loc.center)) ?? 0;      // the terrain under the start
      const procs = await rendererProcesses(browser);
      let peakRenderer = 0, peakGpu = 0, peakHeap = 0;
      const sample = async () => {
        peakRenderer = Math.max(peakRenderer, ...procs.renderers.map(rssKb));
        peakGpu = Math.max(peakGpu, ...procs.gpu.map(rssKb));
        try { peakHeap = Math.max(peakHeap, await o.page.evaluate(() => (performance.memory ? performance.memory.usedJSHeapSize : 0))); } catch { /* page busy */ }
      };
      const timer = setInterval(sample, 1000);
      const deltas = await o.page.evaluate(async ([fn, T, c0, z0, g]) => {
        const at = new Function(`return (${fn})`)();
        const out = [];
        await new Promise((done) => {
          const start = performance.now();
          let last = start;
          const step = (now) => {
            out.push(now - last); last = now;
            const t = (now - start) / 1000;
            if (t >= T) { done(); return; }
            window.__bench.setCamera(at(t, T, c0, z0), g);
            requestAnimationFrame(step);
          };
          requestAnimationFrame(step);
        });
        return out.slice(1);
      }, [pathAt.toString(), seconds, loc.center, ZOOM, ground]);
      // P-09: … + 5 selections
      let selections = 0;
      for (let k = 0; k < 5; k++) {
        const x = Math.round(vw * (0.3 + 0.1 * k)), y = Math.round(vh * (0.45 + 0.07 * k));
        if (renderer === 'deck') { await o.page.mouse.click(x, y); await o.page.waitForTimeout(300); selections++; }
        else { await o.page.evaluate(([px, py]) => window.__bench.select(px, py), [x, y]); await o.page.waitForTimeout(300); selections++; }
      }
      await sample();
      clearInterval(timer);
      const uasm = await o.page.evaluate(async () => {
        if (!window.crossOriginIsolated || !performance.measureUserAgentSpecificMemory) return null;
        try { return (await Promise.race([performance.measureUserAgentSpecificMemory(), new Promise((_, no) => setTimeout(() => no(new Error('timeout')), 20000))])).bytes; } catch { return null; }
      });
      const warm = []; let acc = 0;
      for (const d of deltas) { acc += d; if (acc > 5000) warm.push(d); }                 // first 5 s excluded (05 P-08)
      const st = await o.page.evaluate(() => window.__bench.stats());
      runs.push({ run: r + 1, location: loc.key, usable_ms: Math.round(o.usableMs), frames_total: deltas.length, frames_after_5s: warm.length,
                  median_ms: +pct(warm, 0.5).toFixed(2), p95_ms: +pct(warm, 0.95).toFixed(2), p99_ms: +pct(warm, 0.99).toFixed(2), median_fps: +(1000 / pct(warm, 0.5)).toFixed(1),
                  peak_renderer_rss_mb: +(peakRenderer / 1024).toFixed(1), peak_gpu_process_rss_mb: +(peakGpu / 1024).toFixed(1), peak_js_heap_mb: +(peakHeap / 1e6).toFixed(1),
                  measure_user_agent_specific_memory_mb: uasm === null ? null : +(uasm / 1e6).toFixed(1), selections, at_end: st, ...o.net(), errors: o.errors,
                  raw_frame_ms: warm.map((d) => +d.toFixed(1)) });
      await o.context.close();
      const last = runs[runs.length - 1];
      process.stderr.write(`[p08 ${renderer}] run ${r + 1}/${n}: ${last.frames_after_5s} frames, median ${last.median_ms} ms (${last.median_fps} fps), p95 ${last.p95_ms} ms, renderer ${last.peak_renderer_rss_mb} MB, gpu ${last.peak_gpu_process_rss_mb} MB\n`);
    } catch (e) { runs.push({ run: r + 1, failed: String(e).slice(0, 300) }); process.stderr.write(`[p08 ${renderer}] run ${r + 1} FAILED ${String(e).slice(0, 200)}\n`); }
  }
  const ok = runs.filter((r) => !r.failed);
  const all = ok.flatMap((r) => r.raw_frame_ms);
  const tab = ok.map((r) => r.peak_renderer_rss_mb), tabGpu = ok.map((r) => r.peak_renderer_rss_mb + r.peak_gpu_process_rss_mb);
  return { measure: 'P-08 (+ P-09)', camera_path: { seconds, definition: 'bench.cjs pathAt(): orbit 360° (1/3), fly-to 600 m east (1/5), fly-to 600 m north (1/5), zoom in/out with tilt (4/15); pitch 60°, zoom 15.78' },
           runs, failed_runs: runs.length - ok.length,
           p08: { runs: ok.length, frames: all.length, median_frame_ms: all.length ? +pct(all, 0.5).toFixed(2) : null, median_fps: all.length ? +(1000 / pct(all, 0.5)).toFixed(1) : null,
                  p95_frame_ms: all.length ? +pct(all, 0.95).toFixed(2) : null, p99_frame_ms: all.length ? +pct(all, 0.99).toFixed(2) : null,
                  per_run_worst: ok.length ? { lowest_median_fps: Math.min(...ok.map((r) => r.median_fps)), highest_p95_ms: Math.max(...ok.map((r) => r.p95_ms)) } : null },
           p09: { runs: ok.length, definition: 'max per run of the renderer (tab) process resident memory, sampled every second during the path and 5 selections; the GPU process is reported beside it',
                  p95_of_run_peaks_tab_mb: tab.length ? pct(tab, 0.95) : null, max_tab_mb: tab.length ? Math.max(...tab) : null,
                  p95_of_run_peaks_tab_plus_gpu_process_mb: tabGpu.length ? +pct(tabGpu, 0.95).toFixed(1) : null,
                  measure_user_agent_specific_memory_mb: summary(ok.map((r) => r.measure_user_agent_specific_memory_mb).filter((v) => v !== null)) } };
}

async function p10(browser, tok, origin) {
  if (renderer !== 'deck') throw new Error('p10 measures the twin client (deck)');
  const loc = locations[0];
  const o = await open(browser, tok, origin, loc);
  const { page } = o;
  await page.evaluate(() => {
    const w = window; w.__p10 = { down: 0, done: 0, ref: null };
    document.addEventListener('pointerdown', () => { w.__p10.down = performance.now(); w.__p10.done = 0; }, true);
    new MutationObserver(() => {
      const el = document.querySelector('[data-testid="building-panel"]');
      const ref = el ? el.getAttribute('data-ref') : null;
      if (ref && ref !== w.__p10.ref && w.__p10.down && !w.__p10.done) {
        w.__p10.ref = ref;
        // panel populated; the highlight is drawn with the next frame
        requestAnimationFrame(() => requestAnimationFrame(() => { w.__p10.done = performance.now(); }));
      }
    }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-ref'] });
  });
  const box = await page.getByTestId('twin3d-map').boundingBox();
  let seed = 20261203;
  const rnd = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };
  const clicks = [];
  let attempts = 0, last = null;
  while (clicks.length < n && attempts < n * 6) {
    attempts++;
    const x = Math.round(box.width * (0.08 + 0.84 * rnd())), y = Math.round(box.height * (0.25 + 0.55 * rnd()));
    // the target is what a click at that pixel selects: the EXACT pixel (radius 0). The first P-10 run chose its
    // targets with a one-pixel tolerance and then clicked beside 12 of 200 buildings (README "Selection").
    const ref = await page.evaluate(([px, py, r]) => window.__bench.pickAt(px, py, r), [x, y, PICK_RADIUS]);
    if (!ref || ref === last) continue;                        // empty ground, or the building already selected
    await page.mouse.click(box.x + x, box.y + y);
    try {
      await page.waitForFunction((r) => window.__p10.done > 0 && window.__p10.ref === r, ref, { timeout: 10000, polling: 20 });
      clicks.push({ ref_kind: ref.startsWith('wsp:') ? 'wsp' : 'candidate', ms: +(await page.evaluate(() => window.__p10.done - window.__p10.down)).toFixed(1) });
      last = ref;
    } catch { clicks.push({ failed: true, ref }); last = null; }
    if (clicks.length % 25 === 0) process.stderr.write(`[p10] ${clicks.length}/${n}\n`);
  }
  await o.context.close();
  const ok = clicks.filter((c) => !c.failed).map((c) => c.ms);
  return { measure: 'P-10 (exploratory)', definition: 'pointerdown on a building -> detail panel shows that building and two animation frames have passed (the highlight is drawn); random visible buildings, seeded',
           location: loc.key, clicks, failed_clicks: clicks.filter((c) => c.failed).length, summary_ms: summary(ok), p95_ci95: bootstrap(ok, 0.95) };
}

/** Diagnostic: where the time of one initial scene goes — every request with its start, end and bytes on the wire. */
async function timeline(browser, tok, origin) {
  const out = [];
  for (const loc of locations) {
    const context = await newContext(browser);
    const page = await context.newPage();
    const network = watchNetwork(page);                 // the page's requests and its workers' (the tile stream's)
    const at = `${loc.center[0]},${loc.center[1]},${ZOOM}`;
    const token = await freshToken();
    await page.goto(renderer === 'deck' ? `${state.web_url}/?view=3d&at=${at}&wt=${encodeURIComponent(token)}` : `${origin}/?at=${at}#wt=${encodeURIComponent(token)}`);
    await page.waitForFunction(() => performance.getEntriesByName('twin:3d-usable').length > 0 || !!window.__benchError, null, { timeout: 180000, polling: 50 });
    const usable = await page.evaluate(() => performance.getEntriesByName('twin:3d-usable')[0].startTime);
    const kind = (u) => (/\/v1\/3d\/terrain\//.test(u) ? 'terrain png' : /\.glb(\?|$)/.test(u) ? 'building tiles' : /tileset\.json|subtree-r[0-3]*\.json/.test(u) ? 'tileset json'
      : /\/v1\/|\/api\/v1\/|insar\/verify/.test(u) ? 'api json' : /\.(js|mjs)(\?|$)/.test(u) ? 'app js' : /\.css(\?|$)/.test(u) ? 'app css' : /cesium\//.test(u) ? 'cesium assets' : 'document / other');
    await network.settle();
    const seen = network.rows.filter((r) => !r.url.startsWith('data:') && !r.url.startsWith('blob:'));
    const t0 = Math.min(...seen.map((r) => r.start));   // the navigation request
    const rows = seen
      .map((r) => ({ kind: kind(r.url), path: new URL(r.url).pathname.slice(-60), start_ms: Math.round(r.start - t0), first_byte_ms: Math.round(r.first_byte - t0), end_ms: Math.round(r.end - t0), bytes: r.bytes, encoding: r.encoding, media: r.media, status: r.status }))
      .filter((r) => r.end_ms <= usable + 50).sort((a, b) => a.start_ms - b.start_ms);
    const by = {};
    for (const r of rows) { const b = (by[r.kind] = by[r.kind] || { requests: 0, kb: 0, first_start_ms: r.start_ms, last_end_ms: 0 }); b.requests++; b.kb += r.bytes / 1000; b.last_end_ms = Math.max(b.last_end_ms, r.end_ms); }
    for (const b of Object.values(by)) b.kb = Math.round(b.kb);
    const st = renderer === 'deck' ? await page.evaluate(() => { const s = window.__twin3dE2E.stats(); return { tiles_drawn: s.drawn, buildings_in_view: s.buildings }; }) : await page.evaluate(() => window.__bench.stats());
    out.push({ location: loc.key, usable_ms: Math.round(usable), ...st, total_kb: Math.round(rows.reduce((a, r) => a + r.bytes, 0) / 1000), by_kind: by, requests: rows });
    process.stderr.write(`[timeline ${renderer}] ${loc.key}: usable ${Math.round(usable)} ms, ${JSON.stringify(by)}\n`);
    await context.close();
  }
  return { measure: 'timeline (diagnostic)', timelines: out };
}

/** Diagnostic (never acceptance — 05 §1.1 does not use CPU throttling): the first 3D load on a CONSTRAINED client,
 *  emulated on this machine. Chromium's CPU throttling (CDP Emulation.setCPUThrottlingRate: the page's renderer runs
 *  N times slower; Chromium does not document that dedicated workers are slowed as well) and a phone-sized viewport
 *  with a phone's device pixel ratio, on the same workload and network as P-07. Per load: navigation → `twin:3d-usable`,
 *  the main thread's long tasks (PerformanceObserver 'longtask', ≥ 50 ms) before usable and their blocking time
 *  (the part of each over 50 ms), the JS heap at usable, and the tab's (renderer process) resident memory — its peak
 *  during the load and at usable. A laptop with a slowed CPU is not a phone: a phone's GPU, memory limits, thermal
 *  behaviour and browser differ. PE_BENCH_CONSTRAINED='[{"name":…,"cpu":4,"viewport":"412x915","dpr":2.625,"mobile":true}]'
 *  replaces the profiles below. */
const CONSTRAINED = process.env.PE_BENCH_CONSTRAINED ? JSON.parse(process.env.PE_BENCH_CONSTRAINED) : [
  { name: 'LC viewport, CPU as is (reference for this run)', cpu: 1, viewport: `${vw}x${vh}`, dpr: 1, mobile: false },
  { name: 'LC viewport, CPU throttled 4x', cpu: 4, viewport: `${vw}x${vh}`, dpr: 1, mobile: false },
  { name: 'LC viewport, CPU throttled 6x', cpu: 6, viewport: `${vw}x${vh}`, dpr: 1, mobile: false },
  { name: 'phone-sized: 412x915 CSS px at DPR 2.625 (mobile, touch), CPU throttled 4x', cpu: 4, viewport: '412x915', dpr: 2.625, mobile: true },
];
const LONGTASKS = `(() => { window.__longtasks = []; try { new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__longtasks.push([e.startTime, e.duration]); }).observe({ type: 'longtask', buffered: true }); } catch (e) { window.__longtasks = null; } })();`;
async function constrained(browser) {
  if (renderer !== 'deck') throw new Error('constrained measures the twin client (deck)');
  const out = [];
  for (const prof of CONSTRAINED) {
    const [w, h] = prof.viewport.split('x').map(Number);
    for (let i = 0; i < n; i++) {
      for (const loc of locations) {
        const row = { profile: prof.name, cpu_throttling_rate: prof.cpu, viewport: prof.viewport, device_scale_factor: prof.dpr, mobile: !!prof.mobile, location: loc.key, repetition: i + 1 };
        const context = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: prof.dpr, isMobile: !!prof.mobile, hasTouch: !!prof.mobile });
        let sampler = null;
        try {
          if (CLIENT_OPTIONS) await context.addInitScript(`window.__twin3dOptions = ${JSON.stringify(CLIENT_OPTIONS)};`);
          await context.addInitScript(LONGTASKS);
          const page = await context.newPage();
          const errors = [];
          page.on('pageerror', (e) => errors.push(String(e).slice(0, 300)));
          const cdp = await context.newCDPSession(page);
          await cdp.send('Emulation.setCPUThrottlingRate', { rate: prof.cpu });
          const procs = await rendererProcesses(browser);
          let peak = 0, peakGpu = 0;
          sampler = setInterval(() => { peak = Math.max(peak, ...procs.renderers.map(rssKb)); peakGpu = Math.max(peakGpu, ...procs.gpu.map(rssKb)); }, 250);
          const token = await freshToken();
          await page.goto(`${state.web_url}/?view=3d&at=${loc.center[0]},${loc.center[1]},${ZOOM}&wt=${encodeURIComponent(token)}`);
          await page.waitForFunction(() => performance.getEntriesByName('twin:3d-usable').length > 0 || !!window.__benchError, null, { timeout: 600000, polling: 100 });
          const failed = await page.evaluate(() => window.__benchError || null);
          if (failed) throw new Error(`page failed: ${failed}`);
          const atUsable = Math.max(...procs.renderers.map(rssKb));
          const m = await page.evaluate(() => {
            const usable = performance.getEntriesByName('twin:3d-usable')[0].startTime;
            const lt = (window.__longtasks || []).filter(([s]) => s <= usable);
            const s = window.__twin3dE2E.stats();
            return { usable, longtasks: window.__longtasks === null ? null : lt, heap: performance.memory ? performance.memory.usedJSHeapSize : null,
                     tiles_drawn: s.drawn, buildings_in_view: s.buildings };
          });
          clearInterval(sampler); sampler = null;
          peak = Math.max(peak, atUsable);
          const lt = m.longtasks || [];
          Object.assign(row, { usable_ms: Math.round(m.usable), tiles_drawn: m.tiles_drawn, buildings_in_view: m.buildings_in_view,
            longtasks_before_usable: m.longtasks === null ? null : lt.length, longtask_ms_before_usable: Math.round(lt.reduce((a, [, d]) => a + d, 0)),
            blocking_ms_before_usable: Math.round(lt.reduce((a, [, d]) => a + Math.max(0, d - 50), 0)), longest_task_ms: lt.length ? Math.round(Math.max(...lt.map(([, d]) => d))) : 0,
            js_heap_mb_at_usable: m.heap === null ? null : +(m.heap / 1e6).toFixed(1), tab_rss_mb_at_usable: +(atUsable / 1024).toFixed(1),
            tab_rss_mb_peak_during_load: +(peak / 1024).toFixed(1), gpu_process_rss_mb_peak_during_load: +(peakGpu / 1024).toFixed(1), errors });
        } catch (e) { row.failed = String(e).slice(0, 300); }
        if (sampler) clearInterval(sampler);
        await context.close();
        out.push(row);
        process.stderr.write(`[constrained] ${prof.name} | ${loc.key} #${i + 1}: ${row.usable_ms ?? 'FAILED ' + row.failed} ms, long tasks ${row.longtasks_before_usable} (${row.longtask_ms_before_usable} ms, longest ${row.longest_task_ms}), heap ${row.js_heap_mb_at_usable} MB, tab ${row.tab_rss_mb_at_usable} / peak ${row.tab_rss_mb_peak_during_load} MB\n`);
      }
    }
  }
  const med = (xs) => (xs.length ? pct(xs, 0.5) : null);
  const summaryByProfile = CONSTRAINED.map((p) => {
    const rows = out.filter((r) => r.profile === p.name && r.usable_ms !== undefined);
    return { profile: p.name, loads: rows.length, failed: out.filter((r) => r.profile === p.name && r.failed).length,
             usable_ms: summary(rows.map((r) => r.usable_ms), 0),
             median_longtask_ms_before_usable: med(rows.map((r) => r.longtask_ms_before_usable)), median_blocking_ms_before_usable: med(rows.map((r) => r.blocking_ms_before_usable)),
             median_longest_task_ms: med(rows.map((r) => r.longest_task_ms)), median_js_heap_mb_at_usable: med(rows.map((r) => r.js_heap_mb_at_usable).filter((v) => v !== null)),
             max_tab_rss_mb_peak_during_load: rows.length ? Math.max(...rows.map((r) => r.tab_rss_mb_peak_during_load)) : null,
             median_tab_rss_mb_at_usable: med(rows.map((r) => r.tab_rss_mb_at_usable)) };
  });
  return { measure: 'constrained client (DIAGNOSTIC — emulated on this laptop; not a phone, not acceptance)',
           definition: 'per load: navigation -> twin:3d-usable; long tasks (>= 50 ms) of the page main thread before usable; JS heap (performance.memory) at usable; tab = renderer process RSS (peak sampled every 250 ms during the load, and at usable). CPU throttling: CDP Emulation.setCPUThrottlingRate on the page.',
           profiles: CONSTRAINED, loads: out, summary_by_profile: summaryByProfile };
}

/** Diagnostic: what a frame costs, by taking parts of the scene away. deck only. */
async function fpsprobe(browser, tok, origin) {
  if (renderer !== 'deck') throw new Error('fpsprobe measures the twin client (deck)');
  const loc = locations[0];
  // what the rig itself allows: an empty page's frame cadence — measured in its own context BEFORE the scene is opened
  // (a second tab beside the scene would put the scene's tab in the background and stop its frames)
  const blankContext = await browser.newContext({ viewport: { width: vw, height: vh }, deviceScaleFactor: 1 });
  const blank = await blankContext.newPage();
  const cadence = await blank.evaluate(async () => { const out = []; await new Promise((done) => { const t0 = performance.now(); let last = t0;
    const step = (now) => { out.push(now - last); last = now; if (now - t0 >= 5000) done(); else requestAnimationFrame(step); }; requestAnimationFrame(step); }); return out.slice(5); });
  await blankContext.close();
  const cadenceRow = { variant: 'empty page (the rig\'s own frame cadence)', frames: cadence.length, median_ms: +pct(cadence, 0.5).toFixed(1), p95_ms: +pct(cadence, 0.95).toFixed(1), fps: +(1000 / pct(cadence, 0.5)).toFixed(1) };
  process.stderr.write(`[fpsprobe] ${JSON.stringify(cadenceRow)}\n`);
  const o = await open(browser, tok, origin, loc);
  const { page } = o;
  const orbit = (secs) => page.evaluate(async (T) => {
    const m = window.__twin3dE2E, start = m.camera().bearing, out = [];
    await new Promise((done) => { const t0 = performance.now(); let last = t0;
      const step = (now) => { out.push(now - last); last = now; if (now - t0 >= T * 1000) { done(); return; } m.jumpTo({ bearing: start + ((now - t0) / 1000) * 6 }); requestAnimationFrame(step); };
      requestAnimationFrame(step); });
    return out.slice(1);
  }, secs);
  const measure = async (label, extra = {}) => {
    const all = await orbit(12);
    const d = all.length > 30 ? all.slice(10) : all;              // a scene that stalls gives few frames: keep them all
    const st = await page.evaluate(() => { const s = window.__twin3dE2E.stats(); const layers = window.__twin3dE2E.deck().props.layers; return { tiles: s.drawn, buildings: s.buildings, layers_drawn: layers.filter((l) => l.props.visible !== false).length, layers_held: layers.length }; });
    const row = { variant: label, frames: d.length, median_ms: +pct(d, 0.5).toFixed(1), p95_ms: +pct(d, 0.95).toFixed(1), fps: +(1000 / pct(d, 0.5)).toFixed(1), ...st, ...extra };
    process.stderr.write(`[fpsprobe] ${JSON.stringify(row)}\n`);
    return row;
  };
  const rows = [];
  rows.push(cadenceRow);
  rows.push(await measure('scene as shipped'));
  rows.push(await measure('scene as shipped, second pass (everything is loaded and uploaded)'));
  await page.evaluate(() => { const d = window.__twin3dE2E.deck(); window.__benchLayers = d.props.layers; d.setProps({ layers: [] }); });
  rows.push(await measure('no building layers (terrain + hillshade only)'));
  await page.evaluate(() => window.__twin3dE2E.deck().setProps({ layers: window.__benchLayers }));
  const counts = await page.evaluate(() => window.__twin3dE2E.deck().props.layers.filter((l) => l.props.visible !== false).map((l) => ({ vertices: l.props.data.attributes.getPolygon.value.length / 3, indices: l.props.data.attributes.indices.value.length })));
  const total = counts.reduce((a, c) => ({ vertices: a.vertices + c.vertices, indices: a.indices + c.indices }), { vertices: 0, indices: 0 });
  const terrainTiles = await page.evaluate(() => { const m = window.__twin3dE2E.map(); try { const zs = {}; for (const t of m.terrain.tileManager.getRenderableTiles()) zs[t.tileID.overscaledZ] = (zs[t.tileID.overscaledZ] || 0) + 1;
    return { fitted: !!m.terrain.__twinFitted, mesh_size: m.terrain.meshSize, tiles: Object.keys(m.terrain.tileManager._tiles || {}).length, drawn_tiles_by_zoom: zs }; } catch (e) { return String(e); } });
  await page.evaluate(() => window.__twin3dE2E.map().setLayoutProperty('relief', 'visibility', 'none'));
  rows.push(await measure('hillshade layer hidden (terrain on)'));
  await page.evaluate(() => window.__twin3dE2E.map().setLayoutProperty('relief', 'visibility', 'visible'));
  // the terrain mesh at fixed sizes. Where the client fits the mesh to the elevation data (14 §14: terrainMesh.ts)
  // the size is given to its fit (`__twinMeshOverride`); otherwise to MapLibre's own field, as before.
  const mesh = (cells) => page.evaluate((c) => { const t = window.__twin3dE2E.map().terrain; if (t.__twinFitted) t.__twinMeshOverride = c; else if (c !== null) { t.meshSize = c; t._meshCache = {}; } }, cells);
  await mesh(128);
  rows.push(await measure('terrain mesh 128 x 128 for every tile (MapLibre\'s own mesh)'));
  await mesh(64);
  rows.push(await measure('terrain mesh 64 x 64 for every tile'));
  await mesh(32);
  rows.push(await measure('terrain mesh 32 x 32 for every tile'));
  await mesh(terrainTiles && terrainTiles.fitted ? null : 128);
  await page.evaluate(() => window.__twin3dE2E.map().setTerrain(null));
  rows.push(await measure('terrain off (flat ground), hillshade on'));
  await page.evaluate(() => window.__twin3dE2E.map().setLayoutProperty('relief', 'visibility', 'none'));
  rows.push(await measure('terrain off, hillshade off'));
  await o.context.close();
  return { measure: 'fpsprobe (diagnostic)', location: loc.key, scene: { ...total, layers: counts.length, terrain: terrainTiles }, variants: rows };
}

/** Diagnostic: where the main thread's time goes during the P-08 camera path (V8 sampling profiler over CDP), and
 *  when the long frames happen. The profiler slows the page down: the frame times of this mode are not P-08. */
async function cpuprofile(browser, tok, origin) {
  const loc = locations[0];
  const o = await open(browser, tok, origin, loc);
  const ground = (await o.page.evaluate((c) => window.__bench.ground(c), loc.center)) ?? 0;
  await o.cdp.send('Profiler.enable');
  await o.cdp.send('Profiler.setSamplingInterval', { interval: 1000 });
  await o.cdp.send('Profiler.start');
  const frames = await o.page.evaluate(async ([fn, T, c0, z0, g]) => {
    const at = new Function(`return (${fn})`)();
    const out = [];
    await new Promise((done) => { const start = performance.now(); let last = start;
      const step = (now) => { const st = window.__twin3dE2E ? window.__twin3dE2E.stats() : {}; out.push([Math.round(now - start), Math.round(now - last), st.cached, st.loading, st.drawn, st.wanted, st.requests, { ...window.__glCounts }]); last = now; const t = (now - start) / 1000; if (t >= T) { done(); return; } window.__bench.setCamera(at(t, T, c0, z0), g); requestAnimationFrame(step); };
      requestAnimationFrame(step); });
    return out.slice(1);
  }, [pathAt.toString(), seconds, loc.center, ZOOM, ground]);
  const { profile: prof } = await o.cdp.send('Profiler.stop');
  const self = new Map(), byId = new Map(prof.nodes.map((nd) => [nd.id, nd]));
  const dt = prof.timeDeltas || [];
  let total = 0;
  for (let i = 0; i < prof.samples.length; i++) {
    const nd = byId.get(prof.samples[i]); const f = nd.callFrame; const ms = (dt[i] || 0) / 1000; total += ms;
    const key = `${f.functionName || '(anonymous)'} @ ${(f.url || '').split('/').pop()}:${f.lineNumber}:${f.columnNumber}`;
    self.set(key, (self.get(key) || 0) + ms);
  }
  // who calls the GPU entry points that block (a synchronous round trip to the GPU process)
  const parentOf = new Map();
  for (const nd of prof.nodes) for (const c of nd.children || []) parentOf.set(c, nd.id);
  const callers = {};
  for (let i = 0; i < prof.samples.length; i++) {
    const nd = byId.get(prof.samples[i]);
    if (!['checkFramebufferStatus', 'bufferSubData', 'readPixels', 'getError', 'finish', 'texImage2D', 'bufferData', 'clientWaitSync', 'getParameter'].includes(nd.callFrame.functionName) || nd.callFrame.url) continue;
    const chain = [];
    for (let q = parentOf.get(nd.id), k = 0; q && k < 7; q = parentOf.get(q), k++) { const f = byId.get(q).callFrame; chain.push(`${f.functionName || '(anonymous)'}@${(f.url || '').split('/').pop().slice(0, 14)}:${f.columnNumber}`); }
    const key = `${nd.callFrame.functionName} <- ${chain.join(' <- ')}`;
    callers[key] = (callers[key] || 0) + (dt[i] || 0) / 1000;
  }
  const blocking = Object.entries(callers).sort((a, b) => b[1] - a[1]).slice(0, 12).map(([chain, ms]) => ({ chain, self_ms: Math.round(ms) }));
  for (const r of blocking.slice(0, 8)) process.stderr.write(`[cpuprofile] blocking ${String(r.self_ms).padStart(6)} ms  ${r.chain}\n`);
  const top = [...self.entries()].sort((a, b) => b[1] - a[1]).slice(0, 40).map(([fn, ms]) => ({ fn, self_ms: Math.round(ms), share: +(ms / total).toFixed(3) }));
  const long = frames.map((f, i) => ({ f, prev: frames[i - 1] })).filter(({ f }) => f[1] > 400).map(({ f, prev }) => ({ at_s: +(f[0] / 1000).toFixed(1), frame_ms: f[1],
    tiles_arrived_during: prev ? f[2] - prev[2] : null, loading_before: prev ? prev[3] : null, loading_after: f[3], drawn: f[4], wanted: f[5], requests_started_during: prev ? f[6] - prev[6] : null }));
  const glDelta = (x, y) => Object.fromEntries(Object.keys(y).map((k) => [k, y[k] - (x[k] || 0)]).filter(([, v]) => v));
  const glLong = frames.map((f, i) => ({ f, prev: frames[i - 1] })).filter(({ f, prev }) => prev && f[1] > 400).map(({ f, prev }) => ({ at_s: +(f[0] / 1000).toFixed(1), frame_ms: f[1], gl_calls_in_the_frame_before: glDelta(prev[7], f[7]) }));
  const typical = frames.map((f, i) => ({ f, prev: frames[i - 1] })).filter(({ f, prev }) => prev && f[1] <= 150).slice(-3).map(({ f, prev }) => ({ frame_ms: f[1], gl: glDelta(prev[7], f[7]) }));
  for (const r of glLong.slice(0, 12)) process.stderr.write(`[cpuprofile] gl ${JSON.stringify(r)}\n`);
  for (const r of typical) process.stderr.write(`[cpuprofile] gl typical short frame ${JSON.stringify(r)}\n`);
  process.stderr.write(`[cpuprofile] gl totals ${JSON.stringify(frames.length ? glDelta(frames[0][7], frames[frames.length - 1][7]) : {})}\n`);
  for (const f of frames) f.length = 7;
  const quiet = frames.filter((f, i) => i > 0 && f[2] === frames[i - 1][2] && f[3] === 0 && frames[i - 1][3] === 0).map((f) => f[1]);
  const busy = frames.filter((f, i) => i > 0 && (f[3] > 0 || frames[i - 1][3] > 0)).map((f) => f[1]);
  process.stderr.write(`[cpuprofile] frames with nothing loading: ${quiet.length}, median ${pct(quiet, 0.5)} ms, p95 ${pct(quiet, 0.95)} ms; frames while tiles are loading: ${busy.length}, median ${pct(busy, 0.5)} ms, p95 ${pct(busy, 0.95)} ms\n`);
  for (const r of top.slice(0, 25)) process.stderr.write(`[cpuprofile] ${String(r.self_ms).padStart(7)} ms ${(r.share * 100).toFixed(1).padStart(5)}%  ${r.fn}\n`);
  process.stderr.write(`[cpuprofile] frames ${frames.length}, long frames ${JSON.stringify(long)}\n`);
  const stats = await o.page.evaluate(() => window.__bench.stats());
  const res = { measure: 'cpuprofile (diagnostic; not P-08)', location: loc.key, seconds, profiled_ms: Math.round(total), frames: frames.length, long_frames: long, top_self_time: top, blocking_gpu_calls: blocking, at_end: stats, errors: o.errors.slice(0, 5) };
  await o.context.close();
  return res;
}

/** Diagnostic: what it costs the GPU when a building layer appears. During a slow orbit at a place whose tiles are all
 *  loaded, layers are added one every two seconds — first four of ONE triangle (the fixed cost of a layer), then four
 *  copies of a real tile's data (the cost of its size) — and the frame times around each addition are recorded. */
async function layercost(browser, tok, origin) {
  if (renderer !== 'deck') throw new Error('layercost measures the twin client (deck)');
  const loc = locations[0];
  const o = await open(browser, tok, origin, loc);
  await o.page.waitForTimeout(8000);                              // let the first view's own loading end
  const res = await o.page.evaluate(async () => {
    const m = window.__twin3dE2E, deck = m.deck();
    const real = deck.props.layers.filter((l) => l.props.visible !== false).sort((a, b) => b.props.data.attributes.getPolygon.value.length - a.props.data.attributes.getPolygon.value.length)[0];
    const L = real.constructor;
    const c = m.camera();
    const tiny = (k) => new L({ id: `bench-tiny-${k}`, _normalize: false, extruded: false, filled: true, positionFormat: 'XYZ',
      data: { length: 1, startIndices: new Uint32Array([0, 3]), attributes: { getPolygon: { value: new Float64Array([c.center[0], c.center[1], 3000 + k, c.center[0] + 1e-4, c.center[1], 3000 + k, c.center[0], c.center[1] + 1e-4, 3000 + k]), size: 3 },
        indices: { value: new Uint32Array([0, 1, 2]), size: 1 }, getFillColor: { value: new Uint8Array([255, 0, 0, 255, 255, 0, 0, 255, 255, 0, 0, 255]), size: 4 } } } });
    const copy = (k) => { const d = real.props.data, a = d.attributes; const pos = Float64Array.from(a.getPolygon.value); for (let i = 2; i < pos.length; i += 3) pos[i] += 400 * (k + 1);
      return new L({ id: `bench-copy-${k}`, _normalize: false, extruded: false, filled: true, positionFormat: 'XYZ',
        data: { length: d.length, startIndices: d.startIndices, attributes: { getPolygon: { value: pos, size: 3 }, indices: { value: Uint32Array.from(a.indices.value), size: 1 }, getFillColor: { value: Uint8Array.from(a.getFillColor.value), size: 4 } } } }); };
    const extra = [], events = [], frames = [];
    const start0 = m.camera().bearing;
    await new Promise((done) => { const t0 = performance.now(); let last = t0, next = 0;
      const step = (now) => { frames.push([Math.round(now - t0), Math.round(now - last)]); last = now; const t = (now - t0) / 1000;
        if (t >= 34) { done(); return; }
        if (!window.__netStarted && t >= 22) {                      // downloads only: the bytes are fetched and thrown away, nothing reaches WebGL
          window.__netStarted = true; events.push({ at_ms: Math.round(now - t0), what: 'network only: 12 tile downloads, 6 at a time, discarded' });
          const reqs = window.__tileReqs.slice(0, 12); let k = 0;
          const one = async () => { while (k < reqs.length) { const r = reqs[k++]; try { await (await fetch(r.url + '?bench=' + Math.random(), { headers: r.headers })).arrayBuffer(); } catch (e) { /* ignore */ } } };
          window.__netDone = Promise.all([one(), one(), one(), one(), one(), one()]).then(() => events.push({ at_ms: Math.round(performance.now() - t0), what: 'network only: finished' }));
        }
        if (next < 8 && t >= 4 + 2 * next) { extra.push(next < 4 ? tiny(next) : copy(next - 4)); events.push({ at_ms: Math.round(now - t0), what: next < 4 ? 'one triangle' : 'copy of a real tile' }); next++; }
        deck.setProps({ layers: [...deck.props.layers.filter((l) => !String(l.id).startsWith('bench-')), ...extra] });
        m.jumpTo({ bearing: start0 + t * 0.2 }); requestAnimationFrame(step); };
      requestAnimationFrame(step); });
    const a = real.props.data.attributes;
    return { real_tile: { vertices: a.getPolygon.value.length / 3, indices: a.indices.value.length, buildings: real.props.data.length }, events, frames };
  });
  const netStart = (res.events.find((e) => e.what.startsWith('network only: 12')) || {}).at_ms, netEnd = (res.events.find((e) => e.what === 'network only: finished') || {}).at_ms || 34000;
  const during = res.frames.filter(([t]) => t > netStart && t <= netEnd).map(([, d]) => d), calm = res.frames.filter(([t]) => t > 20000 && t <= netStart).map(([, d]) => d);
  process.stderr.write(`[layercost] network only (${netStart}–${netEnd} ms): ${during.length} frames, median ${pct(during, 0.5)} ms, p95 ${pct(during, 0.95)} ms, worst ${Math.max(0, ...during)} ms; the 2 s before: ${calm.length} frames, median ${pct(calm, 0.5)} ms, worst ${Math.max(0, ...calm)} ms\n`);
  const rows = res.events.filter((e) => !e.what.startsWith('network')).map((e) => { const after = res.frames.filter(([t]) => t > e.at_ms && t <= e.at_ms + 1900); return { ...e, worst_frame_ms_in_next_1_9s: Math.max(0, ...after.map(([, d]) => d)), frames_in_next_1_9s: after.length }; });
  const before = res.frames.filter(([t]) => t > 1000 && t < 3900).map(([, d]) => d);
  for (const r of rows) process.stderr.write(`[layercost] ${JSON.stringify(r)}\n`);
  process.stderr.write(`[layercost] before any addition: median ${pct(before, 0.5)} ms, worst ${Math.max(...before)} ms; real tile ${JSON.stringify(res.real_tile)}\n`);
  await o.context.close();
  return { measure: 'layercost (diagnostic)', location: loc.key, network_only: { start_ms: netStart, end_ms: netEnd, frames: during.length, median_ms: pct(during, 0.5), p95_ms: pct(during, 0.95), worst_ms: Math.max(0, ...during), before_median_ms: pct(calm, 0.5) }, real_tile: res.real_tile, steady_before: { median_ms: pct(before, 0.5), worst_ms: Math.max(...before) }, additions: rows };
}

/** Diagnostic: a Chromium trace of the GPU process during the camera path — which of its tasks are the long ones. */
async function gputrace(browser, tok, origin) {
  const loc = locations[0];
  const o = await open(browser, tok, origin, loc);
  const ground = (await o.page.evaluate((c) => window.__bench.ground(c), loc.center)) ?? 0;
  await browser.startTracing(o.page, { categories: ['toplevel', 'gpu', 'viz', 'cc', 'disabled-by-default-gpu.service', 'disabled-by-default-gpu.debug', 'disabled-by-default-gpu.decoder', 'ipc', 'mojom', 'loading', 'net', 'netlog'] });
  const frames = await o.page.evaluate(async ([fn, T, c0, z0, g]) => {
    const at = new Function(`return (${fn})`)();
    const out = [];
    await new Promise((done) => { const start = performance.now(); let last = start;
      const step = (now) => { out.push(Math.round(now - last)); last = now; const t = (now - start) / 1000; if (t >= T) { done(); return; } window.__bench.setCamera(at(t, T, c0, z0), g); requestAnimationFrame(step); };
      requestAnimationFrame(step); });
    return out.slice(1);
  }, [pathAt.toString(), seconds, loc.center, ZOOM, ground]);
  const trace = JSON.parse((await browser.stopTracing()).toString());
  const ev = trace.traceEvents || trace;
  const procName = {}, threadName = {};
  for (const e of ev) { if (e.ph === 'M' && e.name === 'process_name') procName[e.pid] = e.args.name; if (e.ph === 'M' && e.name === 'thread_name') threadName[`${e.pid}:${e.tid}`] = e.args.name; }
  const by = new Map(), longest = [];
  for (const e of ev) {
    if (e.ph !== 'X' || !e.dur) continue;
    const who = `${procName[e.pid] || e.pid} / ${threadName[`${e.pid}:${e.tid}`] || e.tid}`;
    const key = `${who} :: ${e.name}`;
    const b = by.get(key) || { ms: 0, n: 0, max: 0 }; b.ms += e.dur / 1000; b.n++; b.max = Math.max(b.max, e.dur / 1000); by.set(key, b);
    if (e.dur > 300000) longest.push({ who, name: e.name, ms: Math.round(e.dur / 1000), args: JSON.stringify(e.args || {}).slice(0, 160) });
  }
  const top = [...by.entries()].sort((a, b) => b[1].ms - a[1].ms).slice(0, 45).map(([k, v]) => ({ what: k, total_ms: Math.round(v.ms), count: v.n, max_ms: Math.round(v.max) }));
  for (const r of top.slice(0, 32)) process.stderr.write(`[gputrace] ${String(r.total_ms).padStart(7)} ms  n=${String(r.count).padStart(6)}  max ${String(r.max_ms).padStart(5)} ms  ${r.what}\n`);
  longest.sort((a, b) => b.ms - a.ms);
  for (const r of longest.slice(0, 25)) process.stderr.write(`[gputrace] long ${r.ms} ms  ${r.who} :: ${r.name} ${r.args}\n`);
  process.stderr.write(`[gputrace] frames ${frames.length}, >400 ms: ${frames.filter((d) => d > 400).length}, events ${ev.length}\n`);
  await o.context.close();
  return { measure: 'gputrace (diagnostic; not P-08)', location: loc.key, seconds, frames: frames.length, top_tasks: top, longest_tasks: longest.slice(0, 60) };
}

/** Diagnostic for the selection observation (P-10): the same seeded clicks, with what was under the pointer and what
 *  the client then showed recorded for every attempt. */
async function clicks(browser, tok, origin) {
  if (renderer !== 'deck') throw new Error('clicks measures the twin client (deck)');
  const loc = locations[0];
  const o = await open(browser, tok, origin, loc);
  const { page } = o;
  const box = await page.getByTestId('twin3d-map').boundingBox();
  let seed = 20261203;
  const rnd = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };
  const under = (x, y) => page.evaluate(([px, py]) => {
    const d = window.__twin3dE2E.deck();
    const id = (r) => { const h = d.pickObject({ x: px, y: py, radius: r }); return h && h.layer ? `${h.layer.id}#${h.index}` : null; };
    return { exact: id(0), radius1: id(1), ref_radius1: window.__twin3dE2E.pickAt(px, py, 1), ref_exact: window.__twin3dE2E.pickAt(px, py, 0) };
  }, [x, y]);
  const shown = () => page.evaluate(() => { const el = document.querySelector('[data-testid="building-panel"]'); return { panel: el ? el.getAttribute('data-ref') : null, selected: window.__twin3dE2E.selected(), settled: window.__twin3dE2E.stats().settled }; });
  const attempts = [];
  let last = null, tries = 0;
  while (attempts.length < n && tries < n * 6) {
    tries++;
    const x = Math.round(box.width * (0.08 + 0.84 * rnd())), y = Math.round(box.height * (0.25 + 0.55 * rnd()));
    const before = await under(x, y);
    const target = PICK_RADIUS === 0 ? before.ref_exact : before.ref_radius1;      // as the P-10 procedure chooses it
    if (!target || target === last) continue;
    const el = await page.evaluate(([px, py]) => { const e = document.elementFromPoint(px, py); return e ? `${e.tagName.toLowerCase()}${e.dataset.testid ? `[${e.dataset.testid}]` : ''}.${String(e.className).slice(0, 40)}` : null; }, [box.x + x, box.y + y]);
    await page.mouse.click(box.x + x, box.y + y);
    let after = null, ok = false;
    const t0 = Date.now();
    while (Date.now() - t0 < 5000) { after = await shown(); if (after.panel === target) { ok = true; break; } await page.waitForTimeout(25); }
    const row = { i: attempts.length, x, y, element_at_point: el, exact_pick_is_radius1_pick: before.exact === before.radius1, exact_pick: before.exact ? 'a building' : 'nothing', ok,
                  panel_after: after.panel === target ? 'the building' : after.panel === null ? 'no panel' : after.panel === last ? 'still the previous building' : 'another building', ms: Date.now() - t0 };
    attempts.push(row);
    last = ok ? target : after.panel;
    if (!ok) process.stderr.write(`[clicks] FAILED ${JSON.stringify(row)}\n`);
  }
  await o.context.close();
  const failed = attempts.filter((a) => !a.ok);
  const tally = (rows, key) => rows.reduce((m, r) => { m[r[key]] = (m[r[key]] || 0) + 1; return m; }, {});
  return { measure: 'clicks (diagnostic of the P-10 selection observation)', location: loc.key,
           target_chosen_by: PICK_RADIUS === 0 ? 'the exact pixel (radius 0): what a click picks' : `a pick with a ${PICK_RADIUS}-pixel tolerance (the first P-10 procedure)`, attempts_total: attempts.length, selected: attempts.length - failed.length, failed: failed.length,
           failed_by_what_was_exactly_under_the_pointer: tally(failed, 'exact_pick'), failed_by_what_the_panel_showed: tally(failed, 'panel_after'),
           failed_by_element_at_point: tally(failed, 'element_at_point'), ok_by_exact_pick: tally(attempts.filter((a) => a.ok), 'exact_pick'), attempts };
}

(async () => {
  const cesiumServer = renderer === 'cesium' ? await serveCesium(Number(arg('cesium-port', '0'))) : null;
  const origin = cesiumServer ? `http://127.0.0.1:${cesiumServer.address().port}` : null;
  const tok = null;                                         // each observation mints its own (freshToken)
  const headed = gl === 'hardware';
  const browser = await chromium.launch({
    headless: !headed,
    args: [...(headed ? [`--window-size=${vw + 16},${vh + 140}`, '--window-position=0,0'] : ['--use-angle=swiftshader', '--enable-unsafe-swiftshader']),
           '--ignore-gpu-blocklist', '--enable-webgl', '--enable-precise-memory-info', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
           '--disable-background-timer-throttling'],
  });
  const probe = await browser.newPage();
  const info = await probe.evaluate(() => { const c = document.createElement('canvas').getContext('webgl2'); const d = c && c.getExtension('WEBGL_debug_renderer_info');
    return { userAgent: navigator.userAgent, webgl_renderer: c ? c.getParameter(d ? d.UNMASKED_RENDERER_WEBGL : c.RENDERER) : null, logical_cpus: navigator.hardwareConcurrency, device_memory_gb: navigator.deviceMemory || null }; });
  await probe.close();
  const started = new Date().toISOString();
  // The rig itself: a fixed piece of CPU work timed twice a second for as long as the measurement runs. On a laptop
  // (and under WSL, where the host decides) the CPU's speed is not constant — thermal throttling and host activity
  // slow it several-fold for seconds at a time, and a frame-time or load-time measurement taken then measures the
  // machine, not the client. The result records how steady the CPU was, so a disturbed run can be told from a clean one.
  const spin = () => { const t = process.hrtime.bigint(); let x = 0; for (let i = 0; i < 1e6; i++) x = (x + i * i) % 9973; return Number(process.hrtime.bigint() - t) / 1e6; };
  const cpuSamples = [];
  const cpuTimer = setInterval(() => cpuSamples.push([Date.now(), spin()]), 500);
  const result = await ({ p07, p08, p10, timeline, constrained, fpsprobe, clicks, cpuprofile, layercost, gputrace }[mode])(browser, tok, origin);
  clearInterval(cpuTimer);
  const spins = cpuSamples.map(([, ms]) => ms), best = spins.length ? Math.min(...spins) : null;
  const rig = spins.length ? { what: 'a fixed CPU loop timed every 0.5 s during the measurement (node process on the client host)', samples: spins.length, fastest_ms: +best.toFixed(2), median_ms: +pct(spins, 0.5).toFixed(2),
    p95_ms: +pct(spins, 0.95).toFixed(2), slowest_ms: +Math.max(...spins).toFixed(2), share_slower_than_2x_fastest: +(spins.filter((v) => v > 2 * best).length / spins.length).toFixed(3),
    share_slower_than_4x_fastest: +(spins.filter((v) => v > 4 * best).length / spins.length).toFixed(3),
    reading: 'steady when the median is within ~1.5x of the fastest and almost no sample is 2x slower; otherwise the CPU was throttled or taken by the host during the measurement' } : null;
  if (rig) console.log(`rig cpu probe: fastest ${rig.fastest_ms} ms, median ${rig.median_ms} ms, p95 ${rig.p95_ms} ms, slowest ${rig.slowest_ms} ms; >2x fastest in ${(rig.share_slower_than_2x_fastest * 100).toFixed(1)}% of samples, >4x in ${(rig.share_slower_than_4x_fastest * 100).toFixed(1)}%`);
  await browser.close();
  if (cesiumServer) cesiumServer.close();
  const out = {
    profile, mode, renderer: renderer === 'deck' ? 'deck.gl — the twin client (MapLibre + deck.gl)' : 'CesiumJS (bench page)', started_utc: started, finished_utc: new Date().toISOString(),
    environment: {
      client_host: { cpu: os.cpus()[0].model, logical_cpus: os.cpus().length, memory_gb: +(os.totalmem() / 2 ** 30).toFixed(1), platform: `${os.platform()} ${os.release()}` },
      browser: info, gl: headed ? `hardware (headed Chromium on ${process.env.PE_BENCH_DISPLAY_KIND || 'the machine\'s display'})` : 'software (SwiftShader, headless)', viewport: `${vw}x${vh}`, device_scale_factor: 1,
      network: process.env.PE_BENCH_NETWORK || 'loopback, unshaped', server: 'DEV: twin API, PostgreSQL and the web server on the client host (not SRV-REF)',
      web_client: state.web_build || 'vite dev server (NOT the shipped bundle)',
      client_path: CLIENT_OPTIONS ? { measured: 'the bench build with measures of 14 §14 switched off (PE_BENCH_CLIENT)', options: CLIENT_OPTIONS } : { measured: 'as shipped: every measure of 14 §14 on' },
      cache: 'cold: a fresh browser context per observation / run; the API sends no-store',
      node: process.version, rig_cpu_steadiness: rig,
    },
    dataset: state.twin3d_pilot || { synthetic: state.twin3d }, locations: locations.map((l) => ({ key: l.key, center: l.center, what: l.what })), git: arg('git', null),
    ...result,
  };
  fs.writeFileSync(arg('out'), JSON.stringify(out, null, 1) + '\n');
  console.log(`${mode} ${renderer} ${profile}: written ${arg('out')}`);
  if (result.summary_ms) console.log(JSON.stringify(result.summary_ms));
  if (result.p08) console.log(JSON.stringify(result.p08), JSON.stringify({ ...result.p09, measure_user_agent_specific_memory_mb: undefined }));
})().catch((e) => { console.error(e); process.exit(1); });
