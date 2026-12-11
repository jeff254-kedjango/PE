#!/usr/bin/env node
// Surface-scope generator for the Sunset theme.
//
// Sunset puts cream cards on a navy page (and blue / red surfaces on both), so the correct text,
// hairline and focus colours depend on the surface an element sits on. Rather than hand-writing an
// override per component, every component rule that PAINTS a themed surface is found here, from the
// CSS sources, and given the token bundle for that surface kind:
//
//   - which rule paints which kind is decided by the role token in its `background`
//     (SURFACE_KINDS below) — e.g. `background: var(--color-bg-white)` is a cream surface;
//   - the bundle for each kind is the body of `:root[data-theme="sunset"] .theme-scope-<kind>`
//     in src/styles/theme-sunset.css (the page bundle is the `:root[data-theme="sunset"]` block);
//   - extra selectors can be opted in from theme-sunset.css with a directive comment:
//       /* @scope surface: .some-literal-white-panel, .another */
//
// Output: src/styles/theme-sunset.scopes.css (checked in). `node scripts/theme-scopes.mjs` rewrites
// it; `--check` exits 1 when it is stale; src/styles/themeScopes.test.ts runs the same comparison.
//
// Focus tokens are the one exception to "the bundle goes on the surface": they go on its CHILDREN
// (`<selector> > *`), because a control's ring is drawn outside it, on the surface it sits on.
//
// Specificity: the custom-property bundle is emitted on `:root[data-theme="sunset"] <selector>`,
// so a state rule (`.btn:hover`) still outranks its base rule exactly as in the component CSS. The
// `color` declaration is emitted inside :where() — zero specificity — so any colour a component
// sets explicitly wins; a second copy at element specificity re-asserts it only against the reset's
// `button, a, input { color: inherit }`.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const THEME_SELECTOR = ':root[data-theme="sunset"]';
export const OUTPUT_FILE = 'src/styles/theme-sunset.scopes.css';
export const THEME_FILE = 'src/styles/theme-sunset.css';

/** Order matters twice: detection takes the FIRST kind whose pattern matches a background value, and
 *  emission follows EMIT_ORDER so that, at equal specificity, a filled state wins over a surface. */
export const SURFACE_KINDS = [
  { kind: 'promo', pattern: /var\(\s*--color-surface-promo\s*[,)]/ },
  { kind: 'brand', pattern: /var\(\s*--footer-bg\s*[,)]/ },
  { kind: 'on-action', pattern: /var\(\s*--action-bg(-hover|-active)?\s*[,)]/ },
  { kind: 'on-cta', pattern: /var\(\s*--cta-bg(-hover)?\s*[,)]/ },
  { kind: 'on-selected', pattern: /var\(\s*--selected-bg(-hover)?\s*[,)]/ },
  { kind: 'on-fill', pattern: /var\(\s*--fill-strong\s*[,)]/ },
  { kind: 'media', pattern: /var\(\s*--(media-placeholder-(from|to)|media-backdrop|hero-gradient-(from|to)|glass-bg-dark)\s*[,)]/ },
  // A dark chip / gradient drawn over a photo or video (close buttons, counters, caption strips).
  // Dialog backdrops are not matched: they use rgba(var(--scrim-rgb), a).
  { kind: 'media', pattern: /rgba\(\s*0\s*,\s*0\s*,\s*0\s*,\s*(0?\.[4-9]\d*|1(\.0+)?)\s*\)/ },
  { kind: 'page', pattern: /var\(\s*--(navbar-bg|nav-shell-bg|drawer-bg|color-section-bg)\s*[,)]/ },
  { kind: 'surface', pattern: /var\(\s*--(color-bg-white|color-surface|surface)\s*[,)]|rgba\(\s*var\(\s*--surface-rgb\s*\)/ },
];
export const EMIT_ORDER = ['page', 'surface', 'media', 'on-fill', 'promo', 'brand', 'on-selected', 'on-cta', 'on-action'];

/** Files that are never scanned: the theme layer itself, and the loader shared byte-for-byte with InSAR. */
const SKIP = /(^|\/)styles\/(theme-|interactions\.css)|RadarLoader\.css$/;

export function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

/** Minimal CSS walker: yields { selector, body, at } for every style rule, where `at` is the chain of
 *  enclosing conditional at-rules. Keyframes / font-face bodies are skipped. */
export function walkRules(css, visit, at = []) {
  let i = 0;
  const n = css.length;
  while (i < n) {
    const open = css.indexOf('{', i);
    if (open === -1) break;
    const semi = css.indexOf(';', i);
    if (semi !== -1 && semi < open && css.slice(i, semi).trim().startsWith('@')) {
      i = semi + 1; // statement at-rule (@import, @charset)
      continue;
    }
    const prelude = css.slice(i, open).trim();
    let depth = 1;
    let j = open + 1;
    for (; j < n && depth > 0; j++) {
      if (css[j] === '{') depth++;
      else if (css[j] === '}') depth--;
    }
    const body = css.slice(open + 1, j - 1);
    if (prelude.startsWith('@')) {
      if (/^@(media|supports|container|layer)\b/.test(prelude)) walkRules(body, visit, [...at, prelude.replace(/\s+/g, ' ')]);
    } else if (prelude) {
      visit({ selector: prelude, body, at });
    }
    i = j;
  }
}

/** Split on a separator at parenthesis depth 0. */
export function splitTop(text, sep) {
  const out = [];
  let depth = 0;
  let start = 0;
  for (let k = 0; k < text.length; k++) {
    const c = text[k];
    if (c === '(') depth++;
    else if (c === ')') depth--;
    else if (c === sep && depth === 0) {
      out.push(text.slice(start, k));
      start = k + 1;
    }
  }
  out.push(text.slice(start));
  return out.map((s) => s.trim()).filter(Boolean);
}

export function declarations(body) {
  return splitTop(body, ';').map((d) => {
    const c = d.indexOf(':');
    return c === -1 ? null : { prop: d.slice(0, c).trim().toLowerCase(), value: d.slice(c + 1).trim() };
  }).filter(Boolean);
}

export function kindOfBackground(value) {
  for (const { kind, pattern } of SURFACE_KINDS) if (pattern.test(value)) return kind;
  return null;
}

/** Selectors (per kind, per at-rule chain) of every rule that paints a themed surface. */
export function collectScopes(sources) {
  /** @type {Map<string, Map<string, string[]>>} kind -> at-chain -> selectors */
  const found = new Map();
  const add = (kind, at, selector) => {
    if (!found.has(kind)) found.set(kind, new Map());
    const byAt = found.get(kind);
    if (!byAt.has(at)) byAt.set(at, []);
    const list = byAt.get(at);
    if (!list.includes(selector)) list.push(selector);
  };
  for (const file of Object.keys(sources).sort()) {
    if (SKIP.test(file)) continue;
    walkRules(stripComments(sources[file]), ({ selector, body, at }) => {
      let kind = null;
      for (const { prop, value } of declarations(body)) {
        if (prop === 'background' || prop === 'background-color') kind = kindOfBackground(value) ?? kind;
      }
      if (!kind) return;
      for (const sel of splitTop(selector, ',')) {
        // A pseudo-element cannot have descendants; it inherits its originating element's scope.
        if (sel.includes('::')) continue;
        add(kind, at.join(' && '), sel.replace(/\s+/g, ' '));
      }
    });
  }
  return found;
}

/** `/* @scope <kind>: <selector list> *​/` directives in theme-sunset.css. */
export function directiveScopes(themeCss) {
  const out = [];
  const re = /\/\*\s*@scope\s+([\w-]+)\s*:\s*([\s\S]*?)\*\//g;
  let m;
  while ((m = re.exec(themeCss))) {
    for (const sel of splitTop(m[2], ',')) out.push({ kind: m[1], selector: sel.replace(/\s+/g, ' ') });
  }
  return out;
}

/** kind -> declaration text, from the `.theme-scope-<kind>` rules of theme-sunset.css. */
export function bundles(themeCss) {
  /** @type {Record<string, string[]>} */
  const out = {};
  walkRules(stripComments(themeCss), ({ selector, body, at }) => {
    if (at.length) return;
    for (const sel of splitTop(selector, ',')) {
      const m = /^:root\[data-theme="sunset"\] \.theme-scope-([\w-]+)$/.exec(sel.replace(/\s+/g, ' '));
      if (!m) continue;
      (out[m[1]] ||= []).push(...declarations(body).map((d) => `${d.prop}: ${d.value};`));
    }
  });
  return out;
}

export function generate(sources, themeCss) {
  const found = collectScopes(sources);
  for (const { kind, selector } of directiveScopes(themeCss)) {
    if (!found.has(kind)) found.set(kind, new Map());
    const byAt = found.get(kind);
    if (!byAt.has('')) byAt.set('', []);
    if (!byAt.get('').includes(selector)) byAt.get('').push(selector);
  }
  const decls = bundles(themeCss);
  const lines = [
    '/* GENERATED by scripts/theme-scopes.mjs — do not edit by hand.',
    '   Regenerate with `node scripts/theme-scopes.mjs`; src/styles/themeScopes.test.ts fails when stale.',
    '   Each block applies the token bundle of one surface kind (declared in theme-sunset.css as',
    '   .theme-scope-<kind>) to every component rule that paints that surface. */',
    '',
  ];
  for (const kind of EMIT_ORDER) {
    const byAt = found.get(kind);
    if (!byAt) continue;
    const bundle = decls[kind];
    if (!bundle || bundle.length === 0) throw new Error(`theme-sunset.css declares no bundle for surface kind "${kind}"`);
    for (const [at, selectors] of byAt) {
      const chain = at ? at.split(' && ') : [];
      const pad = '  '.repeat(chain.length);
      lines.push(`/* ── ${kind}${at ? ` · ${at}` : ''} — ${selectors.length} selector${selectors.length === 1 ? '' : 's'} ── */`);
      chain.forEach((a, idx) => lines.push(`${'  '.repeat(idx)}${a} {`));
      // The focus ring is drawn OUTSIDE a control, i.e. on the surface the control sits on — so a
      // surface hands its focus tokens to its children, and itself keeps the ring of its parent.
      const own = bundle.filter((d) => !d.startsWith('--focus-ring-'));
      const forChildren = bundle.filter((d) => d.startsWith('--focus-ring-'));
      lines.push(selectors.map((s) => `${pad}${THEME_SELECTOR} ${s}`).join(',\n') + ' {');
      for (const d of own) lines.push(`${pad}  ${d}`);
      lines.push(`${pad}}`);
      if (forChildren.length) {
        lines.push(`${pad}${THEME_SELECTOR} :is(\n${selectors.map((s) => `${pad}  ${s}`).join(',\n')}\n${pad}) > * {`);
        for (const d of forChildren) lines.push(`${pad}  ${d}`);
        lines.push(`${pad}}`);
      }
      const where = `${pad}:where(${THEME_SELECTOR}) :where(\n${selectors.map((s) => `${pad}  ${s}`).join(',\n')}\n${pad})`;
      // Zero specificity: any colour the component sets itself still wins.
      lines.push(`${where} {`);
      lines.push(`${pad}  color: var(--color-text);`);
      if (kind === 'on-selected') lines.push(`${pad}  box-shadow: inset 0 0 0 1.5px var(--selected-ring);`);
      lines.push(`${pad}}`);
      // Element specificity: only enough to beat the reset's `color: inherit` on form controls and links.
      lines.push(`${where}:is(a, button, input, select, textarea) {`);
      lines.push(`${pad}  color: var(--color-text);`);
      lines.push(`${pad}}`);
      for (let idx = chain.length - 1; idx >= 0; idx--) lines.push(`${'  '.repeat(idx)}}`);
      lines.push('');
    }
  }
  return lines.join('\n');
}

function cssFiles(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) cssFiles(p, out);
    else if (entry.name.endsWith('.css')) out.push(p);
  }
  return out;
}

/** Reads the sources under <projectRoot>/src and returns what the output file should contain, and what it does. */
export function buildFromDisk(projectRoot) {
  const srcDir = path.join(projectRoot, 'src');
  const sources = {};
  for (const file of cssFiles(srcDir)) {
    const rel = path.relative(projectRoot, file).split(path.sep).join('/');
    if (rel === OUTPUT_FILE) continue;
    sources[rel] = fs.readFileSync(file, 'utf8');
  }
  const expected = generate(sources, sources[THEME_FILE] ?? '');
  const outPath = path.join(projectRoot, OUTPUT_FILE);
  const actual = fs.existsSync(outPath) ? fs.readFileSync(outPath, 'utf8') : null;
  return { expected, actual, outPath, scopes: collectScopes(sources) };
}

const isCli = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isCli) {
  const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
  const { expected, actual, outPath, scopes } = buildFromDisk(projectRoot);
  if (process.argv.includes('--check')) {
    if (expected !== actual) {
      console.error(`${OUTPUT_FILE} is stale — run: node scripts/theme-scopes.mjs`);
      process.exit(1);
    }
    console.log(`${OUTPUT_FILE} is up to date`);
  } else {
    fs.writeFileSync(outPath, expected);
    const summary = [...scopes].map(([kind, byAt]) => `${kind}=${[...byAt.values()].reduce((a, l) => a + l.length, 0)}`).join(' ');
    console.log(`wrote ${OUTPUT_FILE} (${summary})`);
  }
}
