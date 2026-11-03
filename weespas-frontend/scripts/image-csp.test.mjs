// @vitest-environment node
//
// The image Content-Security-Policy, from build to deployment — with the REAL build.
//
// What this guards against: a production-mode build that quietly carried the development API
// origin (http://127.0.0.1:8000) in its policy, next to a host config that named a different,
// hand-typed origin. Neither was wrong on its own terms and nothing compared them. Here:
//
//   * `vite build` runs with this repository's vite.config.ts, in a child process, against
//     isolated environment directories — once per configuration that matters;
//   * the policy in the artifact is compared, character for character, with what the central
//     implementation (src/utils/mediaPolicy.ts) produces for that configuration;
//   * builds with no configuration, or a development one, must FAIL;
//   * `scripts/image-csp.mjs verify` must pass a deployment policy rendered from the build and
//     must fail — saying why — for one that differs.
//
// No real host is involved: every origin is a fixture under the reserved `.example` TLD, and
// the only network traffic is to servers these tests start on 127.0.0.1.
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { isLoopbackHostname as isLoopbackHostnameInBuild } from '../src/utils/buildImagePolicy';
import { DEFAULT_API_BASE_URL, contentSecurityPolicy } from '../src/utils/mediaPolicy';
import { deployedPolicies, isLoopbackHostname as isLoopbackHostnameInTool, normalise } from './image-csp.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND = path.resolve(HERE, '..');
const CONFIG = path.join(FRONTEND, 'vite.config.ts');
const TOOL = path.join(HERE, 'image-csp.mjs');
const VITE_RUN = path.join(HERE, 'test-support', 'vite-run.mjs');
const REFERENCE_NGINX = path.resolve(FRONTEND, '..', 'deploy', 'weespas-frontend.conf');

// Fixture origins. `.example` is reserved (RFC 2606): none of these is, or stands for, a real
// deployment. FIXTURE_* is what the test builds are configured with; DOC_EXAMPLE_API is the
// placeholder host the documentation uses, which must never turn up in a build by itself.
const FIXTURE_API = 'https://api.weespas-fixture.example/api/v1';
const FIXTURE_API_ORIGIN = 'https://api.weespas-fixture.example';
const FIXTURE_MEDIA = 'https://cdn.weespas-fixture.example, https://media.weespas-fixture.example:8443';
const FIXTURE_MEDIA_ORIGINS = ['https://cdn.weespas-fixture.example', 'https://media.weespas-fixture.example:8443'];
const DOC_EXAMPLE_API = 'https://api.weespas.example';

const LOOPBACK = /localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0/;

let scratch; // one private temp directory for everything these tests write

/** A new empty directory inside the scratch area. */
function dir(name) {
  const created = fs.mkdtempSync(path.join(scratch, `${name}-`));
  return created;
}

/** A directory holding the given env files, e.g. { '.env.production': 'VITE_…=…\n' }. */
function envDir(files = {}) {
  const created = dir('env');
  for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(created, name), text);
  return created;
}

/** Run a node script; never rejects. Resolves { code, stdout, stderr }. */
function node(args, { env = {} } = {}) {
  // A clean environment: nothing from the test runner (NODE_ENV=test, VITEST…) and no VITE_*
  // or opt-in variable from whoever launched the tests.
  const base = Object.fromEntries(
    Object.entries(process.env).filter(([key]) => !/^(VITE_|VITEST|NODE_ENV$|WEESPAS_)/.test(key) && key !== 'TEST'),
  );
  return new Promise((resolve) => {
    execFile(process.execPath, args, { cwd: FRONTEND, env: { ...base, ...env }, maxBuffer: 32 * 1024 * 1024 }, (error, stdout, stderr) => {
      resolve({ code: error ? (typeof error.code === 'number' ? error.code : 1) : 0, stdout, stderr });
    });
  });
}

/** `vite build` with the real config. Resolves { code, stderr, outDir, policy }. */
async function viteBuild({ files = {}, env = {} } = {}) {
  const outDir = dir('dist');
  const result = await node([VITE_RUN, 'build', CONFIG, envDir(files), outDir], { env });
  return { ...result, outDir, built: fs.existsSync(path.join(outDir, 'index.html')) };
}

const tool = (...args) => node([TOOL, ...args]);

/** The single policy <meta> of an artifact, read independently of the tool under test. */
function metaPolicies(outDir) {
  const html = fs.readFileSync(path.join(outDir, 'index.html'), 'utf8');
  return [...html.matchAll(/<meta http-equiv="Content-Security-Policy" content="([^"]*)">/g)].map((m) => m[1]);
}

/** Every file of an artifact, as text. */
function artifactText(outDir) {
  const out = [];
  const walk = (d) => {
    for (const entry of fs.readdirSync(d, { withFileTypes: true })) {
      const p = path.join(d, entry.name);
      if (entry.isDirectory()) walk(p);
      else if (/\.(html|js|css|json|map|txt)$/.test(entry.name)) out.push([p, fs.readFileSync(p, 'utf8')]);
    }
  };
  walk(outDir);
  return out;
}

function write(name, text) {
  const file = path.join(dir('deploy'), name);
  fs.writeFileSync(file, text);
  return file;
}

// The three builds every later test looks at, made once (in parallel).
let production; // configured through .env.production, the documented way
let sameOrigin; // API behind the frontend's own origin
let localTest; // explicitly allowed loopback build (what the browser tests use)

beforeAll(async () => {
  scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'weespas-image-csp-test-'));
  [production, sameOrigin, localTest] = await Promise.all([
    viteBuild({ files: { '.env.production': `VITE_API_BASE_URL=${FIXTURE_API}\nVITE_MEDIA_ORIGINS=${FIXTURE_MEDIA}\n` } }),
    viteBuild({ env: { VITE_API_BASE_URL: '/api/v1' } }),
    viteBuild({
      env: { VITE_API_BASE_URL: 'http://127.0.0.1:18010/api/v1', VITE_MEDIA_ORIGINS: 'http://127.0.0.1:15190', WEESPAS_ALLOW_LOOPBACK_BUILD: '1' },
    }),
  ]);
}, 240_000);

afterAll(() => {
  // Only ever the directory this file created, and only if it is where we made it.
  if (scratch && fs.realpathSync(scratch).startsWith(fs.realpathSync(os.tmpdir()) + path.sep)) {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
});

// ─────────────────────────────────────────────────────────────────────────────
// A production-configured build
// ─────────────────────────────────────────────────────────────────────────────

describe('a production-configured build', () => {
  it('succeeds and declares exactly the policy the central implementation gives for its configuration', () => {
    expect(production.stderr).toBe('');
    expect(production.code).toBe(0);
    const expected = contentSecurityPolicy({ apiBaseUrl: FIXTURE_API, mediaOrigins: FIXTURE_MEDIA });
    expect(metaPolicies(production.outDir)).toEqual([expected]);
    expect(expected).toBe(
      `img-src 'self' ${FIXTURE_API_ORIGIN} ${FIXTURE_MEDIA_ORIGINS.join(' ')} https://a.tile.openstreetmap.org https://b.tile.openstreetmap.org https://c.tile.openstreetmap.org data: blob:`,
    );
  });

  it('contains the configured API origin and every configured media origin — and nothing from development', () => {
    const [policy] = metaPolicies(production.outDir);
    const sources = policy.replace(/^img-src /, '').split(' ');
    expect(sources).toContain(FIXTURE_API_ORIGIN);
    for (const origin of FIXTURE_MEDIA_ORIGINS) expect(sources).toContain(origin);
    expect(policy).not.toMatch(LOOPBACK);
    expect(policy).not.toContain(new URL(DEFAULT_API_BASE_URL).host);
    expect(policy).not.toContain(DOC_EXAMPLE_API); // the docs' placeholder is not a default either
    expect(policy).not.toContain('*');
  });

  it('carries no loopback URL anywhere in the artifact: the app itself was built for the configured API', () => {
    const files = artifactText(production.outDir);
    expect(files.length).toBeGreaterThan(20); // the whole application was built, not a stub
    const offenders = files
      .filter(([, text]) => /(https?:)?\/\/(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)\b/.test(text))
      .map(([file]) => path.relative(production.outDir, file));
    expect(offenders).toEqual([]);
    // …and the configured API base is what the bundle calls.
    expect(files.some(([, text]) => text.includes(FIXTURE_API))).toBe(true);
  });

  it('puts the policy first in <head>, once', () => {
    const html = fs.readFileSync(path.join(production.outDir, 'index.html'), 'utf8');
    expect(html.match(/http-equiv="Content-Security-Policy"/g)).toHaveLength(1);
    expect(html.slice(html.indexOf('<head>') + '<head>'.length).trimStart().startsWith('<meta http-equiv="Content-Security-Policy"')).toBe(true);
  });

  it('with the API on the frontend\'s own origin, needs no API origin in the policy', () => {
    expect(sameOrigin.stderr).toBe('');
    expect(sameOrigin.code).toBe(0);
    const [policy] = metaPolicies(sameOrigin.outDir);
    expect(policy).toBe(contentSecurityPolicy({ apiBaseUrl: '/api/v1' }));
    expect(policy).toBe("img-src 'self' https://a.tile.openstreetmap.org https://b.tile.openstreetmap.org https://c.tile.openstreetmap.org data: blob:");
    expect(policy).not.toMatch(LOOPBACK);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Builds that must not be made
// ─────────────────────────────────────────────────────────────────────────────

describe('a build without a deployable configuration is refused', () => {
  const REFUSED = [
    ['nothing configured at all', {}, /VITE_API_BASE_URL is not set/],
    ['VITE_API_BASE_URL blank', { env: { VITE_API_BASE_URL: '  ' } }, /VITE_API_BASE_URL is not set/],
    [
      'the development template copied to .env (what `cp .env.example .env` gives)',
      { files: { '.env': 'VITE_API_BASE_URL=http://localhost:8000/api/v1\n' } },
      /loopback origin: VITE_API_BASE_URL=http:\/\/localhost:8000\/api\/v1/,
    ],
    ['the development default itself', { env: { VITE_API_BASE_URL: DEFAULT_API_BASE_URL } }, /loopback origin/],
    ['an IPv6 loopback API', { env: { VITE_API_BASE_URL: 'http://[::1]:8000/api/v1' } }, /loopback origin/],
    [
      'a loopback media origin beside a real API',
      { env: { VITE_API_BASE_URL: FIXTURE_API, VITE_MEDIA_ORIGINS: 'http://127.0.0.1:9000' } },
      /loopback origin: VITE_MEDIA_ORIGINS entry http:\/\/127\.0\.0\.1:9000/,
    ],
    ['permission for loopback, but still no API', { env: { WEESPAS_ALLOW_LOOPBACK_BUILD: '1' } }, /VITE_API_BASE_URL is not set/],
    ['an API base with no scheme', { env: { VITE_API_BASE_URL: 'api.weespas-fixture.example/api/v1' } }, /neither an absolute http\(s\) URL nor a path/],
    [
      'a wildcard media origin',
      { env: { VITE_API_BASE_URL: FIXTURE_API, VITE_MEDIA_ORIGINS: 'https://*.weespas-fixture.example' } },
      /not a bare origin/,
    ],
    [
      'a production file overridden by a loopback value in the environment',
      { files: { '.env.production': `VITE_API_BASE_URL=${FIXTURE_API}\n` }, env: { VITE_API_BASE_URL: 'http://127.0.0.1:8000/api/v1' } },
      /loopback origin/,
    ],
  ];

  it('fails, says why, and writes no artifact — for every such configuration', async () => {
    const results = await Promise.all(REFUSED.map(([, options]) => viteBuild(options)));
    results.forEach((result, i) => {
      const [label, , message] = REFUSED[i];
      expect(result.code, label).not.toBe(0);
      expect(result.stderr, label).toMatch(/ImagePolicyConfigError/);
      expect(result.stderr, label).toMatch(message);
      expect(result.built, `${label}: no index.html may be produced`).toBe(false);
    });
  }, 120_000);

  it('a loopback build is made only when asked for by name — and is then not deployable', async () => {
    expect(localTest.stderr).toBe('');
    expect(localTest.code).toBe(0);
    const [policy] = metaPolicies(localTest.outDir);
    expect(policy).toBe(contentSecurityPolicy({ apiBaseUrl: 'http://127.0.0.1:18010/api/v1', mediaOrigins: 'http://127.0.0.1:15190' }));

    const verify = await tool('verify', '--dist', localTest.outDir);
    expect(verify.code).toBe(1);
    expect(verify.stderr).toMatch(/development-only \(loopback\) origin: http:\/\/127\.0\.0\.1:18010/);
    expect(verify.stderr).toMatch(/development-only \(loopback\) origin: http:\/\/127\.0\.0\.1:15190/);
    const render = await tool('render', '--dist', localTest.outDir);
    expect(render.code).toBe(1);
    expect(render.stdout).toBe(''); // no deployment snippet can be made from it

    // The browser tests check their own local artifact with the explicit flag.
    const local = await tool('verify', '--dist', localTest.outDir, '--allow-loopback', '--expect-api-origin', 'http://127.0.0.1:18010', '--expect-media-origins', 'http://127.0.0.1:15190');
    expect(local.stderr).toBe('');
    expect(local.code).toBe(0);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Development keeps working
// ─────────────────────────────────────────────────────────────────────────────

describe('the dev server', () => {
  it('still uses the local default with nothing configured, as header and in the page', async () => {
    const result = await node([VITE_RUN, 'dev-index', CONFIG, envDir(), dir('vite-cache')]);
    // (stderr is not asserted empty: stopping the server cancels esbuild's dependency scan, which it reports there.)
    expect(result.stderr).not.toMatch(/ImagePolicyConfigError/);
    expect(result.code).toBe(0);
    const { header, html } = JSON.parse(result.stdout);
    const expected = contentSecurityPolicy({ apiBaseUrl: DEFAULT_API_BASE_URL });
    expect(expected).toContain('http://127.0.0.1:8000');
    expect(header).toBe(expected);
    expect(html).toContain(`<meta http-equiv="Content-Security-Policy" content="${expected}">`);
  }, 120_000);

  it('uses a developer\'s own .env (a local API on another port) without complaint', async () => {
    const result = await node([VITE_RUN, 'dev-index', CONFIG, envDir({ '.env': 'VITE_API_BASE_URL=http://localhost:8123/api/v1\n' }), dir('vite-cache')]);
    expect(result.code).toBe(0);
    expect(JSON.parse(result.stdout).header).toBe(contentSecurityPolicy({ apiBaseUrl: 'http://localhost:8123/api/v1' }));
  }, 120_000);
});

// ─────────────────────────────────────────────────────────────────────────────
// The build's policy versus the policy intended for deployment
// ─────────────────────────────────────────────────────────────────────────────

describe('verify: the deployment policy must be exactly the build\'s', () => {
  const builtPolicy = () => metaPolicies(production.outDir)[0];
  const envFile = () => write('.env.production', `VITE_API_BASE_URL=${FIXTURE_API}\nVITE_MEDIA_ORIGINS=${FIXTURE_MEDIA}\n`);

  it('print gives the artifact\'s policy', async () => {
    const result = await tool('print', '--dist', production.outDir);
    expect(result.code).toBe(0);
    expect(result.stdout).toBe(`${builtPolicy()}\n`);
  });

  it('PASSES for a host snippet rendered from the build (nginx), with the configured origins confirmed', async () => {
    const rendered = await tool('render', '--dist', production.outDir, '--format', 'nginx');
    expect(rendered.code).toBe(0);
    expect(rendered.stdout).toContain(`add_header Content-Security-Policy "${builtPolicy()}" always;`);
    const snippet = write('weespas-image-csp.conf', rendered.stdout);
    expect(deployedPolicies(snippet)).toEqual([builtPolicy()]);

    const result = await tool('verify', '--dist', production.outDir, '--env-file', envFile(), '--deployed', snippet);
    expect(result.stderr).toBe('');
    expect(result.code).toBe(0);
    expect(result.stdout).toContain(`ok    API origin present: ${FIXTURE_API_ORIGIN}`);
    for (const origin of FIXTURE_MEDIA_ORIGINS) expect(result.stdout).toContain(`ok    media origin present: ${origin}`);
    expect(result.stdout).toContain('ok    deployment config matches the build');
    expect(result.stdout.trimEnd().endsWith('PASS')).toBe(true);
  });

  it('PASSES for the other rendered formats too (`_headers` style, plain)', async () => {
    for (const format of ['headers', 'plain']) {
      const rendered = await tool('render', '--dist', production.outDir, '--format', format);
      expect(rendered.code, format).toBe(0);
      const file = write(format === 'headers' ? '_headers' : 'policy.txt', rendered.stdout);
      const result = await tool('verify', '--dist', production.outDir, '--deployed', file);
      expect(result.code, `${format}: ${result.stderr}`).toBe(0);
    }
  });

  it('FAILS, naming the difference, for a host config typed for another API host (the original mismatch)', async () => {
    // What deploy/weespas-frontend.conf used to contain: a policy for the documentation's
    // example host, next to a build made for a different one.
    const stale = `img-src 'self' ${DOC_EXAMPLE_API} https://a.tile.openstreetmap.org https://b.tile.openstreetmap.org https://c.tile.openstreetmap.org data: blob:`;
    const conf = write(
      'weespas-frontend.conf',
      ['server {', `    add_header Content-Security-Policy "${stale}" always;`, '    location / {', `        add_header Content-Security-Policy "${stale}" always;`, '    }', '}', ''].join('\n'),
    );
    const result = await tool('verify', '--dist', production.outDir, '--deployed', conf);
    expect(result.code).toBe(1);
    expect(result.stdout).not.toContain('PASS');
    expect(result.stderr).toContain('sets a DIFFERENT policy than the build');
    expect(result.stderr).toContain(`build:      ${builtPolicy()}`);
    expect(result.stderr).toContain(`deployment: ${stale}`);
    expect(result.stderr).toMatch(new RegExp(`only in the build:\\s+${FIXTURE_API_ORIGIN} ${FIXTURE_MEDIA_ORIGINS.join(' ')}`));
    expect(result.stderr).toContain(`only in deployment: ${DOC_EXAMPLE_API}`);
    expect(result.stderr).toContain('The image policy is NOT verified.');
  });

  it('FAILS when only ONE of several header lines is stale', async () => {
    const good = builtPolicy();
    const conf = write(
      'mixed.conf',
      [`add_header Content-Security-Policy "${good}" always;`, `add_header Content-Security-Policy "${good.replace(' data:', '')}" always;`, `add_header Content-Security-Policy "${good}" always;`, ''].join('\n'),
    );
    const result = await tool('verify', '--dist', production.outDir, '--deployed', conf);
    expect(result.code).toBe(1);
    expect(result.stdout).toContain('(2 of 3 occurrences)');
    expect(result.stderr).toContain('(1 of 3 occurrences) sets a DIFFERENT policy');
    expect(result.stderr).toMatch(/only in the build:\s+data:/);
  });

  it.each([
    ['a missing media origin', (p) => p.replace(` ${FIXTURE_MEDIA_ORIGINS[1]}`, ''), /only in the build:\s+https:\/\/media\.weespas-fixture\.example:8443/],
    ['an extra, unapproved host', (p) => p.replace(' data:', ' https://images.unsplash.com data:'), /only in deployment: https:\/\/images\.unsplash\.com/],
    ['a wildcard in place of the API origin', (p) => p.replace(FIXTURE_API_ORIGIN, 'https:'), /only in deployment: https:/],
    ['the http form of the API origin', (p) => p.replace(FIXTURE_API_ORIGIN, FIXTURE_API_ORIGIN.replace('https:', 'http:')), /only in deployment: http:\/\/api\.weespas-fixture\.example/],
    ['an extra directive', (p) => `${p}; script-src 'self'`, /script-src: only in deployment: 'self'/],
    ['the same sources in another order', (p) => p.replace("'self' ", '').replace('img-src ', "img-src ") + " 'self'", /same sources, different order/],
  ])('FAILS for a deployment policy with %s', async (_label, change, message) => {
    const file = write('policy.txt', `${change(builtPolicy())}\n`);
    const result = await tool('verify', '--dist', production.outDir, '--deployed', file);
    expect(result.code).toBe(1);
    expect(result.stderr).toMatch(message);
  });

  it('FAILS — rather than passing vacuously — for a host config that sets no policy at all', async () => {
    const conf = write('no-policy.conf', 'server {\n    include snippets/weespas-image-csp.conf;\n    # add_header Content-Security-Policy "img-src *" always;\n}\n');
    const result = await tool('verify', '--dist', production.outDir, '--deployed', conf);
    expect(result.code).toBe(1);
    expect(result.stderr).toMatch(/no Content-Security-Policy found/);
  });

  it('FAILS when the build was not made for the configuration that is about to be deployed', async () => {
    const otherEnv = write('.env.production', `VITE_API_BASE_URL=https://api.other-fixture.example/api/v1\nVITE_MEDIA_ORIGINS=https://cdn.other-fixture.example\n`);
    const byFile = await tool('verify', '--dist', production.outDir, '--env-file', otherEnv);
    expect(byFile.code).toBe(1);
    expect(byFile.stderr).toContain('does not contain the expected API origin https://api.other-fixture.example');
    expect(byFile.stderr).toContain('does not contain the expected media origin https://cdn.other-fixture.example');

    const byFlag = await tool('verify', '--dist', production.outDir, '--expect-api-origin', DOC_EXAMPLE_API);
    expect(byFlag.code).toBe(1);
    expect(byFlag.stderr).toContain(`does not contain the expected API origin ${DOC_EXAMPLE_API}`);

    const noApiInFile = await tool('verify', '--dist', production.outDir, '--env-file', write('.env.production', '# nothing set\n'));
    expect(noApiInFile.code).toBe(1);
    expect(noApiInFile.stderr).toContain('does not set VITE_API_BASE_URL');
  });

  it('confirms a same-origin API from the env file', async () => {
    const result = await tool('verify', '--dist', sameOrigin.outDir, '--env-file', write('.env.production', 'VITE_API_BASE_URL=/api/v1\n'));
    expect(result.code).toBe(0);
    expect(result.stdout).toContain("ok    API is same-origin: covered by 'self'");
  });

  it('says so when nothing was compared, instead of implying a deployment check', async () => {
    const result = await tool('verify', '--dist', production.outDir);
    expect(result.code).toBe(0);
    expect(result.stdout).toContain('the DEPLOYMENT policy was NOT CHECKED');
    expect(result.stdout).toContain('presence NOT CHECKED');
  });

  it('exits 2 — "could not check" — for a missing artifact, a missing file or bad usage', async () => {
    expect((await tool('verify', '--dist', path.join(scratch, 'no-such-dist'))).code).toBe(2);
    expect((await tool('verify', '--dist', production.outDir, '--deployed', path.join(scratch, 'no-such.conf'))).code).toBe(2);
    expect((await tool('verify', '--dist', production.outDir, '--bogus')).code).toBe(2);
    expect((await tool()).code).toBe(2);
  });

  it('rejects an artifact whose policy is missing, duplicated, not first, or wider than exact origins', async () => {
    const shell = (head) => `<!DOCTYPE html>\n<html><head>${head}</head><body></body></html>\n`;
    const meta = (policy) => `<meta http-equiv="Content-Security-Policy" content="${policy}">`;
    const cases = [
      ['no policy', shell('<title>x</title>'), /declares no Content-Security-Policy/],
      ['two policies', shell(meta("img-src 'self'") + meta("img-src 'self' data:")), /declares 2 Content-Security-Policy/],
      ['policy after other elements', shell(`<link rel="icon" href="/favicon.svg">${meta("img-src 'self'")}`), /not the first element of <head>/],
      ['no img-src', shell(meta("script-src 'self'")), /no img-src directive/],
      ['a wildcard', shell(meta("img-src 'self' https://*.tile.openstreetmap.org")), /wildcard source: https:\/\/\*\.tile\.openstreetmap\.org/],
      ['a bare *', shell(meta('img-src *')), /wildcard source: \*/],
      ['a whole scheme', shell(meta("img-src 'self' https:")), /allows a whole scheme: https:/],
      ['a source with a path', shell(meta("img-src 'self' https://cdn.weespas-fixture.example/images/")), /not an exact http\(s\) origin/],
      ['a bare host name', shell(meta("img-src 'self' cdn.weespas-fixture.example")), /not an exact http\(s\) origin/],
    ];
    for (const [label, html, message] of cases) {
      const outDir = dir('handmade');
      fs.writeFileSync(path.join(outDir, 'index.html'), html);
      const result = await tool('verify', '--dist', outDir);
      expect(result.code, label).toBe(1);
      expect(result.stderr, label).toMatch(message);
    }
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// The header a running server actually sends (local servers only)
// ─────────────────────────────────────────────────────────────────────────────

describe('verify --url: the response header of a running server', () => {
  let server;
  let base;
  let headerFor; // path → header value | undefined

  beforeAll(async () => {
    headerFor = {};
    server = http.createServer((req, res) => {
      const value = headerFor[req.url];
      res.writeHead(200, { 'content-type': 'text/html', ...(value === undefined ? {} : { 'content-security-policy': value }) });
      res.end('<!DOCTYPE html><title>fixture</title>');
    });
    await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
    base = `http://127.0.0.1:${server.address().port}`;
  });
  afterAll(() => new Promise((resolve) => server.close(resolve)));

  it('PASSES when the server sends the build\'s policy', async () => {
    headerFor['/same'] = metaPolicies(production.outDir)[0];
    const result = await tool('verify', '--dist', production.outDir, '--url', `${base}/same`);
    expect(result.stderr).toBe('');
    expect(result.code).toBe(0);
    expect(result.stdout).toContain(`ok    response header matches the build: ${base}/same (HTTP 200)`);
  });

  it('FAILS when the server sends a different policy, a development policy, or none', async () => {
    headerFor['/stale'] = metaPolicies(production.outDir)[0].replace(FIXTURE_API_ORIGIN, DOC_EXAMPLE_API);
    headerFor['/dev'] = contentSecurityPolicy({ apiBaseUrl: DEFAULT_API_BASE_URL });
    const result = await tool('verify', '--dist', production.outDir, '--url', `${base}/stale`, '--url', `${base}/dev`, '--url', `${base}/none`);
    expect(result.code).toBe(1);
    expect(result.stderr).toContain(`${base}/stale (HTTP 200) sent a DIFFERENT policy than the build`);
    expect(result.stderr).toContain(`only in response: ${DOC_EXAMPLE_API}`);
    expect(result.stderr).toContain(`${base}/dev (HTTP 200) sent a DIFFERENT policy than the build`);
    expect(result.stderr).toContain('only in response: http://127.0.0.1:8000');
    expect(result.stderr).toContain(`${base}/none (HTTP 200) sent no Content-Security-Policy header`);
  });

  it('exits 2 — not "pass" and not "mismatch" — when the server cannot be reached', async () => {
    const closed = http.createServer();
    await new Promise((resolve) => closed.listen(0, '127.0.0.1', resolve));
    const { port } = closed.address();
    await new Promise((resolve) => closed.close(resolve));
    const result = await tool('verify', '--dist', production.outDir, '--url', `http://127.0.0.1:${port}/`);
    expect(result.code).toBe(2);
    expect(result.stderr).toMatch(/could not reach/);
    expect(result.stdout).not.toContain('PASS');
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Things that must stay true for the above to mean anything
// ─────────────────────────────────────────────────────────────────────────────

describe('supporting invariants', () => {
  it('the reference nginx config carries no policy of its own — it includes the generated snippet', () => {
    const conf = fs.readFileSync(REFERENCE_NGINX, 'utf8');
    const live = conf.split('\n').filter((line) => !line.trim().startsWith('#')).join('\n');
    expect(live).not.toMatch(/Content-Security-Policy/i);
    expect(live).not.toMatch(/img-src/);
    expect(live.match(/include snippets\/weespas-image-csp\.conf;/g)).toHaveLength(3); // server + both locations
    expect(deployedPolicies(REFERENCE_NGINX)).toEqual([]);
    // No API origin — example or otherwise — is written into it.
    expect(live).not.toMatch(/api\.weespas/);
  });

  it('the tool and the build agree on what a loopback host is', () => {
    const hosts = ['localhost', 'LOCALHOST', 'localhost.', 'a.localhost', '127.0.0.1', '127.9.9.9', '0.0.0.0', '[::1]', '[::]', '[::ffff:7f00:1]',
      'api.weespas-fixture.example', 'localhost.weespas-fixture.example', 'notlocalhost', '128.0.0.1', '192.168.1.10', '10.0.0.1', '[2001:db8::1]', ''];
    for (const host of hosts) expect(isLoopbackHostnameInTool(host), host).toBe(isLoopbackHostnameInBuild(host));
    expect(hosts.filter(isLoopbackHostnameInTool)).toHaveLength(10);
  });

  it('comparison normalises whitespace only', () => {
    expect(normalise("  img-src   'self'  data: ;  ")).toBe("img-src 'self' data:");
    expect(normalise("img-src 'self' data:")).not.toBe(normalise("img-src data: 'self'"));
    expect(normalise("img-src 'self'")).not.toBe(normalise("img-src 'SELF'"));
  });
});
