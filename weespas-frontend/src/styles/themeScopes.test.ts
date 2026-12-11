// The Sunset theme's surface scopes are GENERATED from the component stylesheets
// (scripts/theme-scopes.mjs → src/styles/theme-sunset.scopes.css). These tests fail when the
// checked-in file no longer matches the sources — e.g. a new card was added with
// `background: var(--color-bg-white)` and the generator was not re-run — and pin the properties
// the mechanism depends on.
import { describe, it, expect } from 'vitest';
import {
  EMIT_ORDER,
  SURFACE_KINDS,
  THEME_SELECTOR,
  buildFromDisk,
  bundles,
  directiveScopes,
  generate,
  kindOfBackground,
} from '../../scripts/theme-scopes.mjs';
import { parseRules, readText } from '../test-utils/themeCss';

declare const process: { cwd(): string };

const built = buildFromDisk(process.cwd());
const scopesCss = built.actual ?? '';
const themeCss = readText('src/styles/theme-sunset.css');

describe('Sunset surface scopes — generated file', () => {
  it('is up to date with the component stylesheets (run: node scripts/theme-scopes.mjs)', () => {
    expect(built.actual).not.toBeNull();
    expect(built.actual).toBe(built.expected);
  });

  it('covers every surface kind the detector knows, and each kind has a token bundle', () => {
    const declared = bundles(themeCss);
    for (const kind of new Set(SURFACE_KINDS.map((k) => k.kind))) {
      expect(EMIT_ORDER).toContain(kind);
      expect(declared[kind]?.length ?? 0, `bundle .theme-scope-${kind}`).toBeGreaterThan(0);
      expect(built.scopes.get(kind)?.size ?? 0, `selectors painting "${kind}"`).toBeGreaterThan(0);
    }
  });

  // Parsed once: the generated sheet is large, and these checks collect offenders instead of
  // asserting per rule so they stay fast on a loaded machine.
  const generatedRules = parseRules(scopesCss);

  it('touches nothing outside the Sunset theme', () => {
    expect(generatedRules.length).toBeGreaterThan(300);
    const unscoped = generatedRules
      .filter((rule) => !rule.selector.startsWith(`${THEME_SELECTOR} `) && !rule.selector.startsWith(`:where(${THEME_SELECTOR}) `))
      .map((rule) => rule.selector);
    expect(unscoped).toEqual([]);
  });

  it('sets `color` only at zero / element specificity, so a component colour always wins', () => {
    const offenders: string[] = [];
    for (const rule of generatedRules) {
      if (rule.selector.startsWith(`${THEME_SELECTOR} `)) {
        // Normal specificity: custom properties only (plus color-scheme for native controls).
        for (const d of rule.decls) {
          if (!d.prop.startsWith('--') && d.prop !== 'color-scheme') offenders.push(`${rule.selector} { ${d.prop} }`);
        }
      } else if (!rule.decls.some((d) => d.prop === 'color') || !/^:where\(:root\[data-theme="sunset"\]\) :where\(/.test(rule.selector)) {
        offenders.push(rule.selector);
      }
    }
    expect(offenders).toEqual([]);
  });

  it('never scopes a pseudo-element (it cannot have descendants)', () => {
    for (const byAt of built.scopes.values()) {
      for (const selectors of byAt.values()) {
        for (const selector of selectors) expect(selector).not.toContain('::');
      }
    }
  });
});

describe('Sunset surface scopes — detection', () => {
  it.each([
    ['var(--color-bg-white)', 'surface'],
    ['var(--color-surface, #fff)', 'surface'],
    ['var(--surface, #fff)', 'surface'],
    ['rgba(var(--surface-rgb), 0.92)', 'surface'],
    ['color-mix(in srgb, var(--cat-color) 18%, var(--color-bg-white))', 'surface'],
    ['var(--color-surface-promo)', 'promo'],
    ['var(--footer-bg)', 'brand'],
    ['var(--action-bg-hover)', 'on-action'],
    ['var(--cta-bg)', 'on-cta'],
    ['var(--selected-bg, #2d7ff9)', 'on-selected'],
    ['var(--fill-strong)', 'on-fill'],
    ['linear-gradient(135deg, var(--media-placeholder-from), var(--media-placeholder-to))', 'media'],
    ['rgba(0, 0, 0, 0.6)', 'media'],
    ['linear-gradient(to top, rgba(0, 0, 0, 0.72) 0%, transparent 100%)', 'media'],
    ['var(--glass-bg-dark, rgba(0, 0, 0, 0.4))', 'media'],
    ['var(--navbar-bg)', 'page'],
    ['var(--drawer-bg)', 'page'],
  ])('%s paints a "%s" surface', (value, kind) => {
    expect(kindOfBackground(value)).toBe(kind);
  });

  it.each([
    'var(--color-bg)', // the page / a well: inherits the surrounding scope, never starts one
    'var(--color-surface-alt, #f3f4f6)',
    'rgba(var(--ink-rgb), 0.06)',
    'transparent',
    '#25d366',
    'rgba(0, 0, 0, 0.06)', // a faint tint is not a dark media chip
    'rgba(var(--scrim-rgb), 0.45)', // dialog backdrop
  ])('%s starts no scope', (value) => {
    expect(kindOfBackground(value)).toBeNull();
  });

  it('follows a new component rule, keeps its @media wrapper and its state specificity', () => {
    const theme = `${THEME_SELECTOR} .theme-scope-surface { --color-text: #003049; --focus-ring-color: #003049; }
${THEME_SELECTOR} .theme-scope-on-action { --color-text: var(--action-fg); }`;
    const css = generate(
      {
        'src/x/New.css': `
          .new-card, .new-card::before { background: var(--color-bg-white); }
          .new-card__go:hover:not(:disabled) { background: var(--action-bg-hover); }
          @media (max-width: 600px) { .new-sheet { background-color: var(--color-surface); } }
          @keyframes k { from { background: var(--color-surface); } }
        `,
      },
      theme,
    );
    expect(css).toContain(`${THEME_SELECTOR} .new-card {`);
    expect(css).not.toContain('.new-card::before');
    expect(css).toContain(`${THEME_SELECTOR} .new-card__go:hover:not(:disabled) {`);
    expect(css).toMatch(/@media \(max-width: 600px\) \{\n\s+:root\[data-theme="sunset"\] \.new-sheet \{/);
    expect(css).not.toContain('from');
    // the bundle is copied onto the surface, the colour goes through :where()
    expect(css).toContain('--color-text: #003049;');
    // …except the focus tokens, which go to the surface's children: a ring is drawn outside its
    // control, on the surface the control sits on
    expect(css).toMatch(/:root\[data-theme="sunset"\] \.new-card \{\n\s+--color-text: #003049;\n\}/);
    expect(css).toMatch(/:root\[data-theme="sunset"\] :is\(\n\s+\.new-card\n\) > \* \{\n\s+--focus-ring-color: #003049;/);
    expect(css).toMatch(/:where\(:root\[data-theme="sunset"\]\) :where\(\n\s+\.new-card\n\) \{\n\s+color: var\(--color-text\);/);
  });

  it('opts extra selectors in through an @scope directive in theme-sunset.css', () => {
    expect(directiveScopes('/* @scope surface: .a, .b:hover */ /* @scope promo: .c */')).toEqual([
      { kind: 'surface', selector: '.a' },
      { kind: 'surface', selector: '.b:hover' },
      { kind: 'promo', selector: '.c' },
    ]);
  });

  it('refuses a surface kind that has no bundle rather than emitting an empty scope', () => {
    expect(() => generate({ 'src/a.css': '.a { background: var(--footer-bg); }' }, '')).toThrow(/no bundle/);
  });
});
