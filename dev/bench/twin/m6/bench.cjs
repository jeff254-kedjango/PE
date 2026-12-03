// M6 renderer comparison driver — deck.gl (the twin client's 3D view) vs CesiumJS on the SAME tiles, terrain,
// session, viewport and scripted camera path (05 P-07 / P-08 / P-09 / P-10 procedures). See README.md.
//
//   NODE_PATH=<repo>/ci/e2e-tools/node_modules node bench.cjs --state <state.json of a running twin e2e stack>
//        [--renderer deck|cesium|both] [--county nairobi|mombasa|nakuru] [--seconds 60] [--runs 1]
//        [--viewport 1366x768] [--profile DEV] [--out results.json]
//
// It measures; it does not judge. A result is acceptance evidence only when the run was made on a reference profile
// (05 §1): the "environment" block of the output says what the run really was.
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { chromium, request } = require('@playwright/test');

const arg = (name, def) => { const i = process.argv.indexOf(`--${name}`); return i > 0 ? process.argv[i + 1] : def; };
const state = JSON.parse(fs.readFileSync(arg('state'), 'utf8'));
const renderers = arg('renderer', 'both') === 'both' ? ['deck', 'cesium'] : [arg('renderer')];
const county = arg('county', 'nairobi');
const seconds = Number(arg('seconds', '60'));
const runs = Number(arg('runs', '1'));
const [vw, vh] = arg('viewport', '1366x768').split('x').map(Number);
const PLACES = { nairobi: [36.8219, -1.2864], mombasa: [39.6682, -4.0547], nakuru: [36.0722, -0.2876] };
const HERE = __dirname;
const CESIUM = path.join(HERE, 'node_modules', 'cesium', 'Build', 'Cesium');
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.wasm': 'application/wasm', '.png': 'image/png', '.svg': 'image/svg+xml' };

/** The Cesium page and its assets, with /twin-api proxied to the twin API (same origin, like the app's dev server). */
function serve() {
  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url, 'http://x');
      if (url.pathname.startsWith('/twin-api/')) {
        const r = await fetch(state.api_url + url.pathname.slice('/twin-api'.length) + url.search, { headers: { authorization: req.headers.authorization || '' } });
        res.writeHead(r.status, { 'content-type': r.headers.get('content-type') || 'application/octet-stream' });
        res.end(Buffer.from(await r.arrayBuffer()));
        return;
      }
      const file = url.pathname === '/' ? path.join(HERE, 'cesium.html') : url.pathname === '/cesium-bench.js' ? path.join(HERE, 'cesium-bench.js')
        : url.pathname.startsWith('/cesium/') ? path.join(CESIUM, path.normalize(url.pathname.slice(8)).replace(/^(\.\.[/\\])+/, '')) : null;
      if (!file || !file.startsWith(HERE) || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); res.end(); return; }
      res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
      fs.createReadStream(file).pipe(res);
    } catch (e) { res.writeHead(502); res.end(String(e)); }
  });
  return new Promise((ok) => server.listen(0, '127.0.0.1', () => ok(server)));
}

/** The scripted camera path of P-08, as a pure function of time: orbit, two fly-tos, zoom (identical for both). */
function pathAt(t, T, c0) {
  const k = 111320, lerp = (a, b, u) => a + (b - a) * u, ease = (u) => u * u * (3 - 2 * u);
  const c1 = [c0[0] + 600 / (k * Math.cos(c0[1] * Math.PI / 180)), c0[1]], c2 = [c0[0], c0[1] + 600 / 110574];
  const u = t / T, z0 = 15.6;
  if (u < 1 / 3) return { center: c0, zoom: z0, pitch: 60, bearing: -20 + 360 * (u * 3) };
  if (u < 8 / 15) { const v = ease((u - 1 / 3) / (1 / 5)); return { center: [lerp(c0[0], c1[0], v), lerp(c0[1], c1[1], v)], zoom: z0 - 0.8 * Math.sin(Math.PI * v), pitch: 60, bearing: -20 }; }
  if (u < 11 / 15) { const v = ease((u - 8 / 15) / (1 / 5)); return { center: [lerp(c1[0], c2[0], v), lerp(c1[1], c2[1], v)], zoom: z0 - 0.8 * Math.sin(Math.PI * v), pitch: 60, bearing: -20 + 40 * v }; }
  const v = (u - 11 / 15) / (4 / 15);
  return { center: c2, zoom: z0 + 1.4 * Math.sin(Math.PI * v), pitch: 60 - 15 * Math.sin(Math.PI * v), bearing: 20 };
}

const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.ceil(p * s.length) - 1)] : null; };

async function run(browser, renderer, origin, tok, n) {
  const context = await browser.newContext({ viewport: { width: vw, height: vh }, deviceScaleFactor: 1 });   // a fresh profile: cold cache
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  const cdp = await context.newCDPSession(page);
  const centre = PLACES[county];
  const start = pathAt(0, seconds, centre);
  const t0 = Date.now();
  if (renderer === 'deck') {
    await page.goto(`${state.web_url}/?view=3d&wt=${encodeURIComponent(tok)}`);
    await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 120000 });
    await page.evaluate(() => {
      const e = window.__twin3dE2E;
      window.__bench = { renderer: 'deck.gl (MapLibre + deck.gl, the twin client)', setCamera: (v) => e.jumpTo(v),
        settled: () => { const s = e.stats(); return s.ready && s.settled && s.drawn > 0 && s.drawn === s.wanted && s.layers === s.drawn && s.mapLoaded; },
        stats: () => { const s = e.stats(); return { tiles_drawn: s.drawn, buildings_in_view: s.buildings, tiles_loaded: s.cached, cpu_side_mb: +(s.cachedBytes / 1e6).toFixed(1), errors: s.error ? [s.error] : [] }; },
        pickAt: (x, y) => e.pickAt(x, y), ground: (c) => e.terrainElevation(c[0], c[1]) };
    });
  } else {
    await page.goto(`${origin}/#wt=${encodeURIComponent(tok)}`);
    await page.waitForFunction(() => !!window.__bench || !!window.__benchError, null, { timeout: 120000 });
    const failed = await page.evaluate(() => window.__benchError || null);
    if (failed) throw new Error(`cesium page: ${failed}`);
  }
  const ground = run.ground ?? 0;
  await page.evaluate(([v, g]) => window.__bench.setCamera(v, g), [start, ground]);
  await page.waitForFunction(() => window.__bench.settled(), null, { timeout: 300000, polling: 100 });
  const readyMs = Date.now() - t0;                                  // navigation -> terrain + buildings of the view drawn
  if (renderer === 'deck' && run.ground === undefined) run.ground = await page.evaluate((c) => window.__bench.ground(c), centre) ?? 0;
  const before = await page.evaluate(() => window.__bench.stats());

  // P-10 (exploratory): clicks on a grid of points; time from the pick to the building reference being known
  const picks = [];
  for (let i = 0; i < 12; i++) {
    const x = Math.round(vw * (0.2 + 0.6 * ((i % 4) / 3))), y = Math.round(vh * (0.35 + 0.4 * (Math.floor(i / 4) / 2)));
    picks.push(await page.evaluate(([px, py]) => { const a = performance.now(); const ref = window.__bench.pickAt(px, py); return { ref, ms: performance.now() - a }; }, [x, y]));
  }

  // P-08: the scripted path, one camera update per animation frame, frame times from requestAnimationFrame
  const deltas = await page.evaluate(async ([fn, T, c0, g]) => {
    const at = new Function(`return (${fn})`)();
    const out = [];
    await new Promise((done) => {
      const start = performance.now();
      let last = start;
      const step = (now) => {
        out.push(now - last); last = now;
        const t = (now - start) / 1000;
        if (t >= T) { done(); return; }
        window.__bench.setCamera(at(t, T, c0), g);
        requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    });
    return out.slice(1);
  }, [pathAt.toString(), seconds, centre, renderer === 'deck' ? ground : ground]);
  const warm = []; let acc = 0;
  for (const d of deltas) { acc += d; if (acc > 5000) warm.push(d); }      // first 5 s excluded (05 P-08)
  const heap = await page.evaluate(() => (performance.memory ? performance.memory.usedJSHeapSize : null));
  let processMb = null;
  try { const m = await cdp.send('Performance.getMetrics'); processMb = +((m.metrics.find((x) => x.name === 'JSHeapUsedSize') || {}).value / 1e6).toFixed(1); } catch { /* not available */ }
  const after = await page.evaluate(() => window.__bench.stats());
  const info = await page.evaluate(() => { const c = document.createElement('canvas').getContext('webgl2'); const d = c && c.getExtension('WEBGL_debug_renderer_info');
    return { renderer: window.__bench.renderer, userAgent: navigator.userAgent, webgl: c ? c.getParameter(d ? d.UNMASKED_RENDERER_WEBGL : c.RENDERER) : null, cores: navigator.hardwareConcurrency, deviceMemory: navigator.deviceMemory || null }; });
  await context.close();
  return { renderer, run: n, engine: info.renderer, browser: info, navigation_to_scene_ready_ms: readyMs, at_start: before, at_end: after,
           path: { seconds, frames_total: deltas.length, frames_after_5s: warm.length, median_ms: warm.length ? +pct(warm, 0.5).toFixed(2) : null, p75_ms: warm.length ? +pct(warm, 0.75).toFixed(2) : null,
                   p95_ms: warm.length ? +pct(warm, 0.95).toFixed(2) : null, p99_ms: warm.length ? +pct(warm, 0.99).toFixed(2) : null,
                   median_fps: warm.length ? +(1000 / pct(warm, 0.5)).toFixed(1) : null, raw_frame_ms: deltas.map((d) => +d.toFixed(1)) },
           picks: { n: picks.length, hit: picks.filter((p) => p.ref).length, median_ms: +pct(picks.map((p) => p.ms), 0.5).toFixed(1), max_ms: +Math.max(...picks.map((p) => p.ms)).toFixed(1),
                    sample_ref: (picks.find((p) => p.ref) || {}).ref || null },
           js_heap_mb: heap === null ? null : +(heap / 1e6).toFixed(1), cdp_js_heap_mb: processMb, errors };
}

(async () => {
  const server = await serve();
  const origin = `http://127.0.0.1:${server.address().port}`;
  const ctx = await request.newContext();
  const tok = (await (await ctx.post(`${state.authority_url}/__test/token`, { data: { sub: 'weespas-user-0007', role: 'user' } })).json()).token;
  await ctx.dispose();
  const browser = await chromium.launch({ args: (arg('gl', 'swiftshader') === 'swiftshader' ? ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] : []).concat(['--ignore-gpu-blocklist', '--enable-webgl', '--enable-precise-memory-info']) });
  const results = [];
  for (let n = 1; n <= runs; n++) for (const r of renderers) { process.stderr.write(`[bench] ${r} run ${n}/${runs}\n`); results.push(await run(browser, r, origin, tok, n)); }
  await browser.close();
  server.close();
  const out = {
    label: `profile ${arg('profile', 'DEV')} — ${arg('profile', 'DEV') === 'DEV' ? 'a developer machine: EXPLORATORY, never acceptance evidence (05 §1.2)' : 'see environment'}`,
    environment: { profile: arg('profile', 'DEV'), host_cpus: os.cpus().length, host_cpu: os.cpus()[0].model, host_mem_gb: +(os.totalmem() / 2 ** 30).toFixed(1), platform: `${os.platform()} ${os.release()}`,
                   node: process.version, gl: arg('gl', 'swiftshader'), viewport: `${vw}x${vh}`, device_scale_factor: 1, network: 'loopback, unthrottled', cache: 'cold (fresh browser context per run)' },
    dataset: state.twin3d_pilot || { synthetic: state.twin3d }, county, camera_path: { seconds, definition: 'bench.cjs pathAt(): orbit 360° (1/3), fly-to 600 m east (1/5), fly-to 600 m north (1/5), zoom in/out with tilt (4/15)' },
    git_sha: arg('git-sha', null), results,
  };
  const file = arg('out', path.join(HERE, 'bench-results.json'));
  fs.writeFileSync(file, JSON.stringify(out, null, 1) + '\n');
  for (const r of results) console.log(`${r.renderer.padEnd(6)} run ${r.run}: ready ${r.navigation_to_scene_ready_ms} ms · ${r.at_end.buildings_in_view} buildings · median ${r.path.median_ms} ms (${r.path.median_fps} fps) · p95 ${r.path.p95_ms} ms · ${r.path.frames_after_5s} frames · picks ${r.picks.hit}/${r.picks.n} · heap ${r.js_heap_mb} MB · errors ${r.errors.length}`);
  console.log(`written ${file}`);
})().catch((e) => { console.error(e); process.exit(1); });
