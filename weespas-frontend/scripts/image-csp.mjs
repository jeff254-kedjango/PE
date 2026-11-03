#!/usr/bin/env node
// The image Content-Security-Policy of a BUILT frontend: print it, render it for a web host,
// and verify that what will be (or is being) served matches it.
//
// Why this exists. The policy is computed once, at build time, from the build's own
// configuration (src/utils/mediaPolicy.ts via vite.config.ts) and written into
// dist/index.html. A web host that also sends it as a response header needs the SAME string.
// Retyping it — or keeping an example in a config file — is how the two drift apart. So the
// header is never written by hand: it is rendered FROM the artifact, and checked AGAINST it.
//
// This script contains no allow-list of its own. It reads the policy the build produced and
// compares; the only origins it knows are the ones you pass it.
//
//   node scripts/image-csp.mjs print  [--dist dist]
//   node scripts/image-csp.mjs render [--dist dist] [--format nginx|headers|plain] [--allow-loopback]
//   node scripts/image-csp.mjs verify [--dist dist]
//          [--env-file .env.production]                 expect the origins this file configures
//          [--expect-api-origin <origin>|same-origin]   expect this API origin in the policy
//          [--expect-media-origins <o1,o2,…>]           expect these media origins in the policy
//          [--deployed <file>]…                         a host config that sets the header
//          [--url <url>]…                               a URL whose response header to check
//          [--allow-loopback]                           local test artifacts only
//
// `verify` always checks the artifact itself: exactly one policy, first in <head>, with an
// img-src directive, no wildcard or scheme-wide source, and no loopback origin (a development
// build is not deployable). Each `--deployed` file must set exactly the artifact's policy;
// each `--url` must answer with exactly it.
//
// Exit status: 0 = everything checked agrees; 1 = a policy problem or mismatch;
// 2 = could not check (bad usage, unreadable file, unreachable URL).
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { pathToFileURL } from 'node:url';

const HEADER = 'Content-Security-Policy';

class UsageError extends Error {}

// ───────────────────────────── arguments ─────────────────────────────

function parseArgs(argv) {
  const [command, ...rest] = argv;
  const options = { dist: 'dist', format: 'nginx', deployed: [], url: [], allowLoopback: false };
  const takesValue = {
    '--dist': 'dist',
    '--format': 'format',
    '--env-file': 'envFile',
    '--expect-api-origin': 'expectApiOrigin',
    '--expect-media-origins': 'expectMediaOrigins',
  };
  const repeatable = { '--deployed': 'deployed', '--url': 'url' };
  for (let i = 0; i < rest.length; i += 1) {
    const arg = rest[i];
    if (arg === '--allow-loopback') {
      options.allowLoopback = true;
    } else if (arg in takesValue || arg in repeatable) {
      const value = rest[i + 1];
      if (value === undefined || value.startsWith('--')) throw new UsageError(`${arg} needs a value`);
      if (arg in takesValue) options[takesValue[arg]] = value;
      else options[repeatable[arg]].push(value);
      i += 1;
    } else {
      throw new UsageError(`unknown argument: ${arg}`);
    }
  }
  return { command, options };
}

// ───────────────────────────── the artifact ─────────────────────────────

/** `name="value"` attributes of one tag, lower-cased names. */
function attributes(tag) {
  const out = {};
  for (const match of tag.matchAll(/([a-zA-Z-]+)\s*=\s*"([^"]*)"/g)) out[match[1].toLowerCase()] = match[2];
  return out;
}

/** Every Content-Security-Policy <meta> in a built index.html, and whether one leads <head>. */
function readArtifact(dist) {
  const indexHtml = path.join(dist, 'index.html');
  let html;
  try {
    html = fs.readFileSync(indexHtml, 'utf8');
  } catch (error) {
    throw new UsageError(`cannot read ${indexHtml}: ${error.code ?? error.message} — build the frontend first`);
  }
  const metas = [...html.matchAll(/<meta\b[^>]*>/gi)]
    .map((match) => ({ index: match.index, attrs: attributes(match[0]) }))
    .filter((meta) => (meta.attrs['http-equiv'] ?? '').toLowerCase() === HEADER.toLowerCase());
  const head = /<head\b[^>]*>/i.exec(html);
  const firstInHead =
    head !== null && metas.length > 0 && html.slice(head.index + head[0].length, metas[0].index).trim() === '';
  return { indexHtml, policies: metas.map((meta) => meta.attrs.content ?? ''), firstInHead };
}

// ───────────────────────────── policies ─────────────────────────────

/** Collapse whitespace; drop empty directives and a trailing ";". Nothing else is normalised. */
export function normalise(policy) {
  return policy
    .split(';')
    .map((directive) => directive.trim().replace(/\s+/g, ' '))
    .filter((directive) => directive !== '')
    .join('; ');
}

/** directive name → source list. */
function directives(policy) {
  const out = new Map();
  for (const directive of normalise(policy).split('; ')) {
    const [name, ...sources] = directive.split(' ');
    if (name) out.set(name.toLowerCase(), sources);
  }
  return out;
}

/** Mirrors `isLoopbackHostname` in src/utils/buildImagePolicy.ts (a test holds the two together). */
export function isLoopbackHostname(hostname) {
  const host = hostname.toLowerCase().replace(/\.$/, '');
  if (host === 'localhost' || host.endsWith('.localhost')) return true;
  if (/^127(\.\d{1,3}){3}$/.test(host) || host === '0.0.0.0') return true;
  if (host.startsWith('[') && host.endsWith(']')) {
    const v6 = host.slice(1, -1);
    return v6 === '::1' || v6 === '::' || /^::ffff:7f[0-9a-f]{0,2}:[0-9a-f]{1,4}$/.test(v6);
  }
  return false;
}

/** The origin of an http(s) URL / origin string, or undefined. */
function originOf(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.origin : undefined;
  } catch {
    return undefined;
  }
}

/** Problems with the artifact's img-src source list, as sentences. */
function sourceProblems(sources, { allowLoopback }) {
  const problems = [];
  for (const source of sources) {
    if (source.includes('*')) {
      problems.push(`img-src contains a wildcard source: ${source}`);
    } else if (/^'[a-z0-9-]+'$/i.test(source) || ['data:', 'blob:'].includes(source.toLowerCase())) {
      // A keyword ('self'), or one of the two schemes that cannot reach the network.
    } else if (/^[a-z][a-z0-9+.-]*:$/i.test(source)) {
      problems.push(`img-src allows a whole scheme: ${source}`);
    } else if (originOf(source) !== source) {
      problems.push(`img-src source is not an exact http(s) origin: ${source}`);
    } else if (!allowLoopback && isLoopbackHostname(new URL(source).hostname)) {
      problems.push(
        `img-src contains a development-only (loopback) origin: ${source} — this artifact was built for a local machine and must not be deployed`,
      );
    }
  }
  return problems;
}

// ───────────────────────────── expectations ─────────────────────────────

/** KEY=VALUE from an env file ('' if absent). Last assignment wins. */
function readEnvFile(file) {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch (error) {
    throw new UsageError(`cannot read ${file}: ${error.code ?? error.message}`);
  }
  const values = {};
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line === '' || line.startsWith('#') || !line.includes('=')) continue;
    const name = line.slice(0, line.indexOf('=')).replace(/^export\s+/, '').trim();
    values[name] = line.slice(line.indexOf('=') + 1).trim().replace(/^(['"])(.*)\1$/, '$2');
  }
  return values;
}

/** The origins the caller says the policy must contain. `apiOrigin: null` = API is same-origin. */
function expectations(options) {
  let apiOrigin; // undefined = no expectation
  let mediaOrigins = [];
  const problems = [];

  const useApi = (value, from) => {
    if (value === 'same-origin' || /^\/(?![/\\])/.test(value)) {
      apiOrigin = null;
      return;
    }
    const origin = originOf(value);
    if (origin === undefined) problems.push(`${from}: ${JSON.stringify(value)} is not an http(s) URL, "same-origin" or a path`);
    else apiOrigin = origin;
  };
  const useMedia = (value, from) => {
    for (const entry of value.split(',').map((e) => e.trim()).filter(Boolean)) {
      const origin = originOf(entry);
      if (origin === undefined) problems.push(`${from}: ${JSON.stringify(entry)} is not an origin`);
      else mediaOrigins.push(origin);
    }
  };

  if (options.envFile !== undefined) {
    const env = readEnvFile(options.envFile);
    if (!env.VITE_API_BASE_URL) problems.push(`${options.envFile} does not set VITE_API_BASE_URL`);
    else useApi(env.VITE_API_BASE_URL, `${options.envFile} VITE_API_BASE_URL`);
    useMedia(env.VITE_MEDIA_ORIGINS ?? '', `${options.envFile} VITE_MEDIA_ORIGINS`);
  }
  if (options.expectApiOrigin !== undefined) useApi(options.expectApiOrigin, '--expect-api-origin');
  if (options.expectMediaOrigins !== undefined) {
    mediaOrigins = [];
    useMedia(options.expectMediaOrigins, '--expect-media-origins');
  }
  return { apiOrigin, mediaOrigins, problems };
}

// ───────────────────────────── deployment configs ─────────────────────────────

/**
 * Every Content-Security-Policy value a host config file sets. Understands:
 *   nginx        add_header Content-Security-Policy "<value>" always;
 *   _headers     Content-Security-Policy: <value>            (Netlify / Cloudflare Pages style)
 *   plain        a file whose only non-comment line is the policy
 */
export function deployedPolicies(file) {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch (error) {
    throw new UsageError(`cannot read ${file}: ${error.code ?? error.message}`);
  }
  const lines = text.split(/\r?\n/).filter((line) => !line.trim().startsWith('#'));
  const found = [];
  for (const line of lines) {
    const nginx = /add_header\s+Content-Security-Policy\s+"([^"]*)"/i.exec(line) ?? /add_header\s+Content-Security-Policy\s+'([^']*)'/i.exec(line);
    const header = /^\s*Content-Security-Policy\s*:\s*(.+?)\s*$/i.exec(line);
    if (nginx) found.push(nginx[1]);
    else if (header) found.push(header[1]);
  }
  if (found.length === 0) {
    const content = lines.map((line) => line.trim()).filter(Boolean);
    if (content.length === 1 && /^[a-z-]+-src\s/i.test(content[0])) found.push(content[0]);
  }
  return found;
}

/** How two policies differ, for a human. */
function describeDifference(built, other, otherLabel) {
  const lines = [`    build:      ${built}`, `    ${otherLabel.padEnd(11)} ${other}`];
  const a = directives(built);
  const b = directives(other);
  for (const name of new Set([...a.keys(), ...b.keys()])) {
    const inBuild = new Set(a.get(name) ?? []);
    const inOther = new Set(b.get(name) ?? []);
    const onlyBuild = [...inBuild].filter((s) => !inOther.has(s));
    const onlyOther = [...inOther].filter((s) => !inBuild.has(s));
    if (onlyBuild.length > 0) lines.push(`    ${name}: only in the build:      ${onlyBuild.join(' ')}`);
    if (onlyOther.length > 0) lines.push(`    ${name}: only in ${otherLabel.replace(/:$/, '')}: ${onlyOther.join(' ')}`);
    if (onlyBuild.length === 0 && onlyOther.length === 0 && (a.get(name) ?? []).join(' ') !== (b.get(name) ?? []).join(' ')) {
      lines.push(`    ${name}: same sources, different order`);
    }
  }
  return lines.join('\n');
}

// ───────────────────────────── commands ─────────────────────────────

/** The artifact's single policy, or a list of problems. */
function artifactPolicy(dist) {
  const artifact = readArtifact(dist);
  const problems = [];
  if (artifact.policies.length === 0) {
    problems.push(`${artifact.indexHtml} declares no ${HEADER} <meta> — was it built with this repository's vite.config.ts?`);
  } else if (artifact.policies.length > 1) {
    problems.push(`${artifact.indexHtml} declares ${artifact.policies.length} ${HEADER} <meta> elements; expected exactly one`);
  } else if (!artifact.firstInHead) {
    problems.push(`${artifact.indexHtml}: the ${HEADER} <meta> is not the first element of <head> (resources before it are not governed by it)`);
  }
  const policy = artifact.policies.length === 1 ? normalise(artifact.policies[0]) : undefined;
  if (policy !== undefined && !directives(policy).has('img-src')) problems.push(`the build's policy has no img-src directive: ${policy}`);
  return { ...artifact, policy, problems };
}

function requireDeployable(dist, options) {
  const artifact = artifactPolicy(dist);
  const problems = [...artifact.problems];
  if (artifact.policy !== undefined) {
    problems.push(...sourceProblems(directives(artifact.policy).get('img-src') ?? [], options));
  }
  return { ...artifact, problems };
}

function print(options) {
  const artifact = artifactPolicy(options.dist);
  if (artifact.policy === undefined) {
    for (const problem of artifact.problems) console.error(`FAIL  ${problem}`);
    return 1;
  }
  console.log(artifact.policy);
  return 0;
}

function render(options) {
  const artifact = requireDeployable(options.dist, options);
  if (artifact.problems.length > 0 || artifact.policy === undefined) {
    for (const problem of artifact.problems) console.error(`FAIL  ${problem}`);
    console.error('Nothing rendered: fix the build first.');
    return 1;
  }
  // The value is placed inside a double-quoted nginx string / a header line: allow only the
  // characters a source list is made of, so nothing in it can end the string or the directive.
  if (!/^[A-Za-z0-9 :;/.'[\]_-]+$/.test(artifact.policy)) {
    console.error(`FAIL  the build's policy contains characters that are not safe to place in a host config: ${artifact.policy}`);
    return 1;
  }
  if (options.format === 'nginx') {
    console.log(`# Generated by weespas-frontend/scripts/image-csp.mjs from ${artifact.indexHtml} — do not edit by hand.`);
    console.log('# Rebuild the frontend and re-render to change it.');
    console.log(`add_header ${HEADER} "${artifact.policy}" always;`);
  } else if (options.format === 'headers') {
    console.log('/*');
    console.log(`  ${HEADER}: ${artifact.policy}`);
  } else if (options.format === 'plain') {
    console.log(artifact.policy);
  } else {
    throw new UsageError(`unknown --format ${options.format} (nginx, headers, plain)`);
  }
  return 0;
}

async function fetchHeader(url) {
  let response;
  try {
    response = await fetch(url, { redirect: 'manual', signal: AbortSignal.timeout(15000) });
  } catch (error) {
    throw new UsageError(`could not reach ${url}: ${error.cause?.code ?? error.name ?? error.message}`);
  }
  await response.arrayBuffer().catch(() => {});
  return { status: response.status, policy: response.headers.get(HEADER) };
}

async function verify(options) {
  const failures = [];
  const artifact = requireDeployable(options.dist, options);
  failures.push(...artifact.problems);
  const built = artifact.policy;

  if (built !== undefined) {
    console.log(`build policy (${artifact.indexHtml}):`);
    console.log(`    ${built}`);
    const sources = directives(built).get('img-src') ?? [];

    // What the caller says the build was configured with.
    const expected = expectations(options);
    failures.push(...expected.problems);
    if (expected.apiOrigin) {
      if (sources.includes(expected.apiOrigin)) console.log(`ok    API origin present: ${expected.apiOrigin}`);
      else failures.push(`the build's img-src does not contain the expected API origin ${expected.apiOrigin}`);
    } else if (expected.apiOrigin === null) {
      console.log("ok    API is same-origin: covered by 'self'");
      if (!sources.includes("'self'")) failures.push("the build's img-src does not contain 'self'");
    }
    for (const origin of expected.mediaOrigins) {
      if (sources.includes(origin)) console.log(`ok    media origin present: ${origin}`);
      else failures.push(`the build's img-src does not contain the expected media origin ${origin}`);
    }
    if (expected.apiOrigin !== undefined) {
      // Everything else the build allows, so a reviewer sees it: the map-tile hosts and the
      // local schemes come from src/utils/mediaPolicy.ts, not from configuration.
      const accounted = new Set(["'self'", ...(expected.apiOrigin ? [expected.apiOrigin] : []), ...expected.mediaOrigins]);
      const rest = sources.filter((source) => !accounted.has(source));
      console.log(`note  other sources in the build (application-chosen, not configured): ${rest.join(' ') || '(none)'}`);
    } else {
      console.log('note  no expected origins given (--env-file / --expect-api-origin): presence NOT CHECKED');
    }

    // What the web host is configured to send.
    for (const file of options.deployed) {
      const policies = deployedPolicies(file);
      if (policies.length === 0) {
        failures.push(`${file}: no ${HEADER} found (expected an add_header / "${HEADER}:" line, or the policy alone)`);
        continue;
      }
      // A config usually repeats the header (nginx: once per location). Every occurrence must match.
      const counts = new Map();
      for (const policy of policies) counts.set(normalise(policy), (counts.get(normalise(policy)) ?? 0) + 1);
      for (const [policy, count] of counts) {
        const where = `${file} (${count} of ${policies.length} occurrence${policies.length === 1 ? '' : 's'})`;
        if (policy === built) console.log(`ok    deployment config matches the build: ${where}`);
        else failures.push(`${where} sets a DIFFERENT policy than the build:\n${describeDifference(built, policy, 'deployment:')}`);
      }
    }

    // What a running server actually sends.
    for (const url of options.url) {
      const { status, policy } = await fetchHeader(url);
      if (policy === null) failures.push(`${url} (HTTP ${status}) sent no ${HEADER} header`);
      else if (normalise(policy) === built) console.log(`ok    response header matches the build: ${url} (HTTP ${status})`);
      else failures.push(`${url} (HTTP ${status}) sent a DIFFERENT policy than the build:\n${describeDifference(built, normalise(policy), 'response:')}`);
    }

    if (options.deployed.length === 0 && options.url.length === 0) {
      console.log('note  no --deployed file and no --url given: the DEPLOYMENT policy was NOT CHECKED');
    }
  }

  if (failures.length > 0) {
    for (const failure of failures) console.error(`FAIL  ${failure}`);
    console.error(`${failures.length} problem(s). The image policy is NOT verified.`);
    return 1;
  }
  console.log('PASS');
  return 0;
}

const USAGE = `usage:
  node scripts/image-csp.mjs print  [--dist dist]
  node scripts/image-csp.mjs render [--dist dist] [--format nginx|headers|plain] [--allow-loopback]
  node scripts/image-csp.mjs verify [--dist dist] [--env-file F] [--expect-api-origin O|same-origin]
                                    [--expect-media-origins O1,O2] [--deployed FILE]… [--url URL]… [--allow-loopback]`;

async function main() {
  const { command, options } = parseArgs(process.argv.slice(2));
  if (command === 'print') return print(options);
  if (command === 'render') return render(options);
  if (command === 'verify') return verify(options);
  throw new UsageError(command ? `unknown command: ${command}` : 'no command given');
}

// Run only as a program (`node scripts/image-csp.mjs …`), not when imported by a test.
if (process.argv[1] && import.meta.url === pathToFileURL(fs.realpathSync(process.argv[1])).href) {
  main().then(
    (code) => {
      process.exitCode = code;
    },
    (error) => {
      if (error instanceof UsageError) {
        console.error(`image-csp: ${error.message}`);
        if (/unknown|no command|needs a value/.test(error.message)) console.error(USAGE);
      } else {
        console.error(error);
      }
      process.exitCode = 2;
    },
  );
}
