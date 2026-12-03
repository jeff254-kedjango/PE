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

async function open(browser, _tok, origin, loc) {
  const tok = await freshToken();
  const context = await browser.newContext({ viewport: { width: vw, height: vh }, deviceScaleFactor: 1 });   // a fresh profile: cold cache
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 300)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
  let bytes = 0, requests = 0;
  const cdp = await context.newCDPSession(page);
  await cdp.send('Network.enable');
  cdp.on('Network.loadingFinished', (e) => { bytes += e.encodedDataLength; requests++; });
  const at = `${loc.center[0]},${loc.center[1]},${ZOOM}`;
  if (renderer === 'deck') {
    await page.goto(`${state.web_url}/?view=3d&at=${at}&wt=${encodeURIComponent(tok)}`);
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
        pickAt: (x, y) => e.pickAt(x, y), ground: (c) => e.terrainElevation(c[0], c[1]) };
    });
  }
  return { context, page, cdp, errors, usableMs, net: () => ({ requests, transferred_mb: +(bytes / 1e6).toFixed(2) }) };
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
    const ref = await page.evaluate(([px, py]) => window.__bench.pickAt(px, py), [x, y]);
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
  const result = await (mode === 'p07' ? p07 : mode === 'p10' ? p10 : p08)(browser, tok, origin);
  await browser.close();
  if (cesiumServer) cesiumServer.close();
  const out = {
    profile, mode, renderer: renderer === 'deck' ? 'deck.gl — the twin client (MapLibre + deck.gl)' : 'CesiumJS (bench page)', started_utc: started, finished_utc: new Date().toISOString(),
    environment: {
      client_host: { cpu: os.cpus()[0].model, logical_cpus: os.cpus().length, memory_gb: +(os.totalmem() / 2 ** 30).toFixed(1), platform: `${os.platform()} ${os.release()}` },
      browser: info, gl: headed ? 'hardware (headed Chromium on the WSLg display)' : 'software (SwiftShader, headless)', viewport: `${vw}x${vh}`, device_scale_factor: 1,
      network: process.env.PE_BENCH_NETWORK || 'loopback, unshaped', server: 'DEV: twin API, PostgreSQL and the web server on the client host (not SRV-REF)',
      web_client: state.web_build || 'vite dev server (NOT the shipped bundle)', cache: 'cold: a fresh browser context per observation / run; the API sends no-store',
      node: process.version,
    },
    dataset: state.twin3d_pilot || { synthetic: state.twin3d }, locations: locations.map((l) => ({ key: l.key, center: l.center, what: l.what })), git: arg('git', null),
    ...result,
  };
  fs.writeFileSync(arg('out'), JSON.stringify(out, null, 1) + '\n');
  console.log(`${mode} ${renderer} ${profile}: written ${arg('out')}`);
  if (result.summary_ms) console.log(JSON.stringify(result.summary_ms));
  if (result.p08) console.log(JSON.stringify(result.p08), JSON.stringify({ ...result.p09, measure_user_agent_specific_memory_mb: undefined }));
})().catch((e) => { console.error(e); process.exit(1); });
