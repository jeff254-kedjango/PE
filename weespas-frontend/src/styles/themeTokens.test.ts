// Token parity between the two themes. Reads the stylesheets from disk (vitest stubs CSS imports).
//
//   - Light (variables.css) keeps its brand values: this pins the ones the Owner called "the
//     existing green-and-white design", so a theme change can never drift them.
//   - Sunset (theme-sunset.css) carries the Owner's seven colours verbatim, as named raw tokens.
//   - Every colour token Light defines is either re-pointed by Sunset or listed here, with the
//     reason it is the same in both themes — so adding a token to Light cannot silently leave
//     Sunset rendering a Light colour.
//   - Every surface bundle defines the same roles as the page bundle.
import { describe, it, expect } from 'vitest';
import { parseColor, parseRules, readText, resolveValue, tokensOf } from '../test-utils/themeCss';

const variablesCss = readText('src/styles/variables.css');
const sunsetCss = readText('src/styles/theme-sunset.css');
const light = tokensOf(parseRules(variablesCss), ':root');
const sunsetRules = parseRules(sunsetCss);
const SUNSET = ':root[data-theme="sunset"]';
const sunsetRoot = tokensOf(sunsetRules, SUNSET);
const bundle = (kind: string) => tokensOf(sunsetRules, `${SUNSET} .theme-scope-${kind}`);

describe('Light theme — unchanged brand values', () => {
  it.each([
    ['--color-primary', '#022C22'],
    ['--color-primary-light', '#064E3B'],
    ['--color-primary-dark', '#011A14'],
    ['--color-accent', '#BFFF00'],
    ['--color-accent-hover', '#A8E600'],
    ['--color-bg', '#F5F5F4'],
    ['--color-bg-white', '#FFFFFF'],
    ['--color-surface', '#FFFFFF'],
    ['--color-text', '#1A1A1A'],
    ['--color-text-secondary', '#6B7280'],
    ['--color-text-tertiary', '#9CA3AF'],
    ['--color-text-inverse', '#FFFFFF'],
    ['--color-text-on-accent', '#022C22'],
    ['--footer-bg', '#31806E'],
    ['--navbar-bg', 'rgba(255, 255, 255, 0.95)'],
  ])('%s is %s', (name, value) => {
    expect(light[name]).toBe(value);
  });

  it('gives every role token the brand value it replaced', () => {
    const emerald = ['--color-primary-text', '--color-primary-border', '--action-bg', '--selected-bg', '--fill-strong', '--nav-shell-bg', '--brand-wordmark-color', '--focus-ring-color', '--media-placeholder-from', '--cta-fg'];
    for (const name of emerald) expect(light[name], name).toBe('#022C22');
    const lime = ['--cta-bg', '--color-accent-text', '--color-accent-border', '--color-indicator', '--footer-link-hover'];
    for (const name of lime) expect(light[name], name).toBe('#BFFF00');
    const white = ['--action-fg', '--selected-fg', '--fill-strong-fg', '--color-surface-promo', '--color-section-bg', '--drawer-bg'];
    for (const name of white) expect(light[name], name).toBe('#FFFFFF');
    expect(light['--ink-rgb']).toBe('2, 44, 34');
    expect(light['--brand-mark-color']).toBe('currentColor');
  });

  it('does not define the theme in variables.css (surfaceToken.test.ts reads the last --color-surface there)', () => {
    expect(variablesCss).not.toContain('data-theme');
    expect(variablesCss.match(/--color-surface\s*:/g)).toHaveLength(1);
  });
});

describe('Sunset theme — the seven Owner colours', () => {
  it.each([
    ['--sunset-bg-main', '#003049', 'main background'],
    ['--sunset-logo-mark', '#c1121f', 'mainbar logo mark'],
    ['--sunset-wordmark', '#ffffff', 'wordmark in the mainbar'],
    ['--sunset-cream', '#fdf0d5', 'secondary surfaces and text on dark backgrounds'],
    ['--sunset-brand-red', '#c1121f', 'footer and primary brand actions'],
    ['--sunset-accent-blue', '#669bbc', 'accent, WeesStock and marketing cards'],
    ['--sunset-gradient-deep', '#780000', 'additional gradient colour'],
  ])('%s is %s verbatim (%s)', (name, value) => {
    expect(sunsetRoot[name]).toBe(value);
  });

  const resolved = (name: string, tokens: Record<string, string> = { ...light, ...sunsetRoot }) =>
    resolveValue(tokens[name], tokens).toLowerCase();

  it('builds the brand roles on those seven', () => {
    expect(resolved('--color-bg')).toBe('#003049');
    expect(resolved('--nav-shell-bg')).toBe('#003049');
    expect(resolved('--drawer-bg')).toBe('#003049');
    // Owner, 2026-12: the crosshair mark and the mainbar wordmark are cream.
    expect(resolved('--brand-mark-color')).toBe('#fdf0d5');
    expect(resolved('--brand-wordmark-color')).toBe('#fdf0d5');
    expect(resolved('--color-surface')).toBe('#fdf0d5');
    expect(resolved('--color-bg-white')).toBe('#fdf0d5');
    expect(resolved('--color-text')).toBe('#fdf0d5');
    expect(resolved('--footer-bg')).toBe('#669bbc'); // Owner, 2026-12: the blue footer
    expect(resolved('--action-bg')).toBe('#c1121f');
    expect(resolved('--cta-bg')).toBe('#c1121f');
    expect(resolved('--color-surface-promo')).toBe('#669bbc');
    expect(resolved('--hero-gradient-from')).toBe('#780000');
    expect(resolved('--hero-gradient-to')).toBe('#c1121f');
  });

  it('keeps the mark and the wordmark on separate tokens, so either can be swapped in one line', () => {
    expect(sunsetRoot['--brand-mark-color']).toBe('var(--sunset-cream)');
    expect(sunsetRoot['--brand-wordmark-color']).toBe('var(--sunset-cream)');
    // the footer crosshair follows the footer logo's colour
    expect(bundle('brand')['--brand-mark-color']).toBe('currentColor');
  });

  it('keeps --color-surface opaque (it sits over the translucent dialog scrim)', () => {
    const value = resolved('--color-surface');
    expect(value).toMatch(/^#[0-9a-f]{6}$/);
    expect(parseColor(value)?.a).toBe(1);
  });

  it('declares a dark colour scheme for native controls, and light on cream / blue surfaces', () => {
    const root = sunsetRules.filter((r) => r.selector === SUNSET).flatMap((r) => r.decls);
    expect(root).toContainEqual({ prop: 'color-scheme', value: 'dark' });
    for (const kind of ['surface', 'promo']) {
      const decls = sunsetRules.filter((r) => r.selector === `${SUNSET} .theme-scope-${kind}`).flatMap((r) => r.decls);
      expect(decls).toContainEqual({ prop: 'color-scheme', value: 'light' });
    }
  });

  it('is entirely scoped to the theme attribute — no rule can reach Light', () => {
    for (const rule of sunsetRules) {
      const scoped = rule.selector.startsWith(SUNSET) || rule.selector.startsWith(`:where(${SUNSET}) `);
      expect(scoped, rule.selector).toBe(true);
    }
  });
});

describe('Sunset theme — parity with Light', () => {
  /** Colour tokens that are deliberately identical in both themes. */
  const SAME_IN_BOTH: Record<string, string> = {
    '--color-cyan': 'trade "Ask" toggle hue, drawn on its own tinted chip',
    '--color-rent-bg': 'listing-type badge over a photo',
    '--glass-bg': 'glass chip over a photo',
    '--glass-bg-dark': 'glass chip over a photo',
    '--glass-border': 'glass chip over a photo',
    '--color-accent-rgb': 'success halo channel (a status hue, not a brand colour)',
    '--tint-rgb': 're-pointed per surface bundle',
    '--selected-ring': 're-pointed per surface bundle',
    '--fill-strong-accent': 're-pointed per surface bundle',
  };
  const isColourish = (value: string) =>
    /#[0-9a-f]{3,8}\b|rgba?\(|^\d+\s*,\s*\d+\s*,\s*\d+$|currentcolor|transparent/i.test(value);

  it('re-points every Light colour token, or documents why it is shared', () => {
    const missing: string[] = [];
    for (const [name, value] of Object.entries(light)) {
      if (!isColourish(value)) continue; // sizes, fonts, easings, z-index
      if (name.startsWith('--color-cat-') && !(name in sunsetRoot)) continue; // data hues (shop categories)
      if (name in sunsetRoot || name in SAME_IN_BOTH) continue;
      missing.push(name);
    }
    expect(missing).toEqual([]);
  });

  it('keeps the shared list honest (no stale entries)', () => {
    for (const name of Object.keys(SAME_IN_BOTH)) expect(light[name], name).toBeDefined();
  });

  it.each(['surface', 'promo', 'brand'])('the "%s" bundle defines every role the page bundle defines', (kind) => {
    const page = tokensOf(sunsetRules, `${SUNSET} .theme-scope-page`);
    const tokens = bundle(kind);
    // The profile editor's short-name aliases only matter where that panel can be (cream + page).
    const optional = new Set(kind === 'surface' ? [] : ['--surface', '--accent', '--accent-hover', '--accent-soft']);
    const missing = Object.keys(page).filter((name) => !(name in tokens) && !optional.has(name));
    expect(missing).toEqual([]);
  });

  it('resolves every Sunset token to a concrete value on every surface (no dangling var())', () => {
    const base = { ...light, ...sunsetRoot };
    for (const kind of ['page', 'surface', 'promo', 'brand', 'media', 'on-action', 'on-cta', 'on-selected', 'on-fill']) {
      const tokens = { ...base, ...bundle(kind) };
      for (const [name, value] of Object.entries(bundle(kind))) {
        expect(() => resolveValue(value, tokens), `${kind} ${name}`).not.toThrow();
      }
    }
  });
});
