// WCAG 2.2 AA contrast, COMPUTED from the token files for every declared foreground / background
// role pair in both themes. Nothing here trusts a quoted number: the relative-luminance formula is
// implemented in test-utils/themeCss.ts and translucent colours are composited over the surface
// they are drawn on.
//
//   normal text ............................................ >= 4.5
//   large text, and non-text UI that carries meaning
//   (focus ring, indicators, control edges, icons) ......... >= 3
//
// Where one of the Owner's seven colours fails in a particular pairing, the colour keeps its brand
// role and that one use gets a derived treatment; each such case is asserted twice below — that the
// raw pairing really fails (so the treatment is needed), and that the treatment passes.
//
// Light is asserted as it IS: its values are not to change, so the pairs that already failed AA
// before this work are listed in LIGHT_KNOWN_FAILURES and pinned (they are reported to the Owner,
// not silently fixed and not silently ignored).
import { describe, it, expect } from 'vitest';
import { parseRules, readText, renderedContrast, resolveValue, tokensOf } from '../test-utils/themeCss';

const light = tokensOf(parseRules(readText('src/styles/variables.css')), ':root');
const sunsetRules = parseRules(readText('src/styles/theme-sunset.css'));
const SUNSET = ':root[data-theme="sunset"]';
const sunsetRoot = { ...light, ...tokensOf(sunsetRules, SUNSET) };
const scope = (kind: string) => ({ ...sunsetRoot, ...tokensOf(sunsetRules, `${SUNSET} .theme-scope-${kind}`) });

type Tokens = Record<string, string>;
/** A token name (resolved in `tokens`) or a literal colour. */
const colour = (tokens: Tokens, ref: string) => (ref.startsWith('--') ? resolveValue(tokens[ref] ?? `var(${ref})`, tokens) : ref);
const ratio = (tokens: Tokens, fg: string, bg: string, backdrop: string) =>
  renderedContrast(colour(tokens, fg), colour(tokens, bg), colour(tokens, backdrop));

const TEXT = 4.5;
const UI = 3;

/** Roles drawn as running text on a surface. */
const TEXT_ROLES = [
  '--color-text', '--color-text-primary', '--color-text-strong', '--color-text-secondary', '--color-text-muted',
  '--color-muted', '--color-text-tertiary', '--color-primary-text', '--color-primary-text-hover',
  '--color-primary-text-strong', '--color-emerald-deep', '--color-accent-text', '--color-accent-text-hover',
  '--color-danger', '--color-danger-strong', '--color-error', '--color-success', '--color-success-fg',
  '--color-warning', '--color-warn', '--color-warning-dark', '--color-info', '--color-primary-strong',
  '--gray-400', '--gray-500', '--gray-600', '--gray-700', '--gray-800', '--gray-900',
  '--slate-400', '--slate-500', '--slate-600', '--slate-700', '--slate-800', '--slate-900',
  '--text', '--text-muted', '--danger', '--success',
];
/** Roles drawn as meaningful non-text UI on a surface. */
const UI_ROLES = [
  '--color-indicator', '--color-accent-border', '--color-primary-border', '--color-primary-border-hover',
  '--focus-ring-color', '--color-border-strong', '--loader-ring', '--loader-beam', '--color-heart',
];
/** Wells / tints a surface can contain; text on them must still pass. */
const WELLS = ['--color-bg', '--color-surface-alt', '--color-surface-sunken', '--color-surface-hover', '--color-bg-subtle', '--color-bg-elevated', '--gray-50', '--gray-100'];

interface Surface {
  name: string;
  tokens: Tokens;
  /** The opaque colour this surface paints. */
  paint: string;
}

const SUNSET_SURFACES: Surface[] = [
  { name: 'navy page (#003049)', tokens: scope('page'), paint: '--sunset-bg-main' },
  { name: 'cream surface (#fdf0d5)', tokens: scope('surface'), paint: '--sunset-cream' },
  { name: 'blue promo surface (#669bbc)', tokens: scope('promo'), paint: '--sunset-accent-blue' },
  // The brand bundle paints the footer, which is the accent blue since the Owner's 2026-12 change.
  { name: 'blue footer surface (#669bbc)', tokens: scope('brand'), paint: '--footer-bg' },
];

describe('Sunset — the Owner pairings that fail, and their derived treatments', () => {
  const t = sunsetRoot;
  it('red #c1121f as text on navy fails (so links / errors on navy use cream or coral, never red)', () => {
    expect(ratio(t, '--sunset-brand-red', '--sunset-bg-main', '--sunset-bg-main')).toBeLessThan(UI);
    expect(ratio(t, '--sunset-cream', '--sunset-bg-main', '--sunset-bg-main')).toBeGreaterThanOrEqual(TEXT);
    expect(ratio(t, '--sunset-coral', '--sunset-bg-main', '--sunset-bg-main')).toBeGreaterThanOrEqual(TEXT);
    expect(colour(scope('page'), '--color-error').toLowerCase()).toBe('#ff9d94');
  });

  it('white and cream on blue #669bbc fail (so blue surfaces carry navy text)', () => {
    expect(ratio(t, '#ffffff', '--sunset-accent-blue', '--sunset-accent-blue')).toBeLessThan(TEXT);
    expect(ratio(t, '--sunset-cream', '--sunset-accent-blue', '--sunset-accent-blue')).toBeLessThan(TEXT);
    expect(ratio(t, '--sunset-bg-main', '--sunset-accent-blue', '--sunset-accent-blue')).toBeGreaterThanOrEqual(TEXT);
    expect(ratio(t, '--sunset-navy-deep', '--sunset-accent-blue', '--sunset-accent-blue')).toBeGreaterThanOrEqual(TEXT);
    expect(colour(scope('promo'), '--color-text').toLowerCase()).toBe('#001d2d');
  });

  it('blue #669bbc on cream fails even for UI (so accents on cream are red, and blue text uses a deeper blue)', () => {
    expect(ratio(t, '--sunset-accent-blue', '--sunset-cream', '--sunset-cream')).toBeLessThan(UI);
    expect(ratio(t, '--sunset-brand-red', '--sunset-cream', '--sunset-cream')).toBeGreaterThanOrEqual(TEXT);
    expect(ratio(t, '--sunset-blue-deep', '--sunset-cream', '--sunset-cream')).toBeGreaterThanOrEqual(TEXT);
    expect(colour(scope('surface'), '--color-indicator').toLowerCase()).toBe('#c1121f');
  });

  it('blue #669bbc as text on navy passes only narrowly, so text uses the lighter derived blue', () => {
    expect(ratio(t, '--sunset-accent-blue', '--sunset-bg-main', '--sunset-bg-main')).toBeGreaterThanOrEqual(TEXT);
    expect(ratio(t, '--sunset-blue-light', '--sunset-bg-main', '--sunset-bg-main')).toBeGreaterThan(6);
  });

  it('white and cream on red #c1121f pass, at both ends of every red gradient', () => {
    for (const bg of ['--sunset-brand-red', '--sunset-gradient-deep', '--sunset-red-hover', '--sunset-red-active', '#a80f1b']) {
      expect(ratio(t, '#ffffff', bg, bg), `white on ${bg}`).toBeGreaterThanOrEqual(TEXT);
      expect(ratio(t, '--sunset-cream', bg, bg), `cream on ${bg}`).toBeGreaterThanOrEqual(TEXT);
    }
  });

  it('the navbar logo: the cream wordmark and the cream crosshair both pass on the navy bar', () => {
    // Owner, 2026-12: wordmark and crosshair are both #fdf0d5 (the red mark on navy, 2.2:1, is gone).
    const bar = colour(t, '--navbar-bg');
    expect(colour(t, '--brand-wordmark-color').toLowerCase()).toBe('#fdf0d5');
    expect(colour(t, '--brand-mark-color').toLowerCase()).toBe('#fdf0d5');
    expect(renderedContrast(colour(t, '--brand-wordmark-color'), bar, colour(t, '--sunset-bg-main'))).toBeGreaterThanOrEqual(TEXT);
    expect(renderedContrast(colour(t, '--brand-mark-color'), bar, colour(t, '--sunset-bg-main'))).toBeGreaterThanOrEqual(UI);
  });
});

describe.each(SUNSET_SURFACES)('Sunset — $name', ({ tokens, paint }) => {
  it.each(TEXT_ROLES)('text role %s >= 4.5', (role) => {
    expect(ratio(tokens, role, paint, paint)).toBeGreaterThanOrEqual(TEXT);
  });

  it.each(WELLS)('body + secondary text stays >= 4.5 on the well %s', (well) => {
    for (const role of ['--color-text', '--color-text-secondary', '--color-text-tertiary', '--color-primary-text', '--color-accent-text', '--color-danger']) {
      expect(ratio(tokens, role, well, paint), `${role} on ${well}`).toBeGreaterThanOrEqual(TEXT);
    }
  });

  it.each(UI_ROLES)('non-text role %s >= 3', (role) => {
    expect(ratio(tokens, role, paint, paint)).toBeGreaterThanOrEqual(UI);
  });

  it('filled roles: each foreground on its own fill >= 4.5 (hover and pressed included)', () => {
    const pairs: Array<[string, string]> = [
      ['--action-fg', '--action-bg'], ['--action-fg', '--action-bg-hover'], ['--action-fg', '--action-bg-active'],
      ['--cta-fg', '--cta-bg'], ['--cta-fg', '--cta-bg-hover'],
      ['--selected-fg', '--selected-bg'], ['--selected-fg', '--selected-bg-hover'],
      ['--fill-strong-fg', '--fill-strong'],
    ];
    for (const [fg, bg] of pairs) expect(ratio(tokens, fg, bg, paint), `${fg} on ${bg}`).toBeGreaterThanOrEqual(TEXT);
    // the accent glyph on a strong fill is an icon
    expect(ratio(tokens, '--fill-strong-accent', '--fill-strong', paint)).toBeGreaterThanOrEqual(UI);
  });

  it('a strong fill, and the selected state, can be told from the surface (>= 3, by fill or by its ring)', () => {
    expect(ratio(tokens, '--fill-strong', paint, paint)).toBeGreaterThanOrEqual(UI);
    const byFill = ratio(tokens, '--selected-bg', paint, paint);
    const ring = colour(tokens, '--selected-ring');
    const byRing = ring === 'transparent' ? 0 : ratio(tokens, '--selected-ring', paint, paint);
    expect(Math.max(byFill, byRing)).toBeGreaterThanOrEqual(UI);
  });

  it('the focus ring halo is the surface itself, so the ring never floats on a clashing band', () => {
    expect(ratio(tokens, '--focus-ring-color', '--focus-ring-halo', paint)).toBeGreaterThanOrEqual(UI);
  });
});

describe('Sunset — shell, footer, media', () => {
  const page = scope('page');
  const brand = scope('brand');

  it('navbar and drawer controls on the navy shell', () => {
    for (const fg of ['--color-text', '--color-text-secondary', '--color-primary-text']) {
      expect(ratio(page, fg, '--navbar-bg', '--sunset-bg-main'), fg).toBeGreaterThanOrEqual(TEXT);
      expect(ratio(page, fg, '--drawer-bg', '--sunset-bg-main'), fg).toBeGreaterThanOrEqual(TEXT);
      expect(ratio(page, fg, '--nav-shell-bg', '--sunset-bg-main'), fg).toBeGreaterThanOrEqual(TEXT);
    }
    expect(ratio(page, '--color-indicator', '--navbar-bg', '--sunset-bg-main')).toBeGreaterThanOrEqual(UI);
  });

  it.each([
    '--footer-heading', '--footer-text', '--footer-text-muted', '--footer-link', '--footer-link-hover',
    '--footer-icon', '--footer-text-faint-strong', '--footer-text-faint', '--footer-success', '--footer-error',
  ])('footer %s >= 4.5 on the blue footer (#669bbc)', (role) => {
    expect(colour(brand, '--footer-bg').toLowerCase()).toBe('#669bbc');
    expect(ratio(brand, role, '--footer-bg', '--footer-bg')).toBeGreaterThanOrEqual(TEXT);
  });

  it('footer form: typed text, placeholder and the field edge on the field fill', () => {
    for (const fill of ['--footer-field-bg', '--footer-field-bg-focus', '--footer-chip-bg']) {
      expect(ratio(brand, '--footer-heading', fill, '--footer-bg'), fill).toBeGreaterThanOrEqual(TEXT);
      expect(ratio(brand, '--footer-placeholder', fill, '--footer-bg'), fill).toBeGreaterThanOrEqual(TEXT);
      expect(ratio(brand, '--footer-icon', fill, '--footer-bg'), fill).toBeGreaterThanOrEqual(TEXT);
    }
    expect(ratio(brand, '--footer-field-border', '--footer-bg', '--footer-bg')).toBeGreaterThanOrEqual(UI);
  });

  it('footer hover / focus states and filled actions stay legible on the blue footer', () => {
    for (const role of ['--footer-link-hover', '--color-accent-text', '--color-text']) {
      expect(ratio(brand, role, '--footer-bg', '--footer-bg'), role).toBeGreaterThanOrEqual(TEXT);
    }
    for (const role of ['--focus-ring-color', '--color-accent-border']) {
      expect(ratio(brand, role, '--footer-bg', '--footer-bg'), role).toBeGreaterThanOrEqual(UI);
    }
    expect(ratio(brand, '--action-fg', '--action-bg', '--footer-bg')).toBeGreaterThanOrEqual(TEXT);
    expect(ratio(brand, '--cta-fg', '--cta-bg', '--footer-bg')).toBeGreaterThanOrEqual(TEXT);
  });

  // Owner-directed exception, pinned so a change shows up: the footer LOGO (decorative brand art,
  // not running text) is cream #fdf0d5 on the #669bbc footer by instruction — 2.6:1.
  it('pins the Owner-directed cream footer logo on the blue footer (~2.6:1)', () => {
    const value = ratio(brand, '--sunset-cream', '--footer-bg', '--footer-bg');
    expect(Math.abs(value - 2.6)).toBeLessThan(0.15);
  });

  it('white text on media placeholders, the letterbox and the red hero gradient', () => {
    for (const bg of ['--media-placeholder-from', '--media-placeholder-to', '--media-backdrop', '--hero-gradient-from', '--hero-gradient-to']) {
      expect(ratio(sunsetRoot, '--color-text-inverse', bg, bg), bg).toBeGreaterThanOrEqual(TEXT);
      expect(ratio(scope('media'), '--color-accent-text', bg, bg), bg).toBeGreaterThanOrEqual(TEXT);
    }
  });

  it('the loader is cream-led on navy and red-led on cream, and visible on both', () => {
    expect(colour(page, '--loader-ring').toLowerCase()).toBe('#fdf0d5');
    expect(colour(scope('surface'), '--loader-ring').toLowerCase()).toBe('#c1121f');
    expect(ratio(scope('surface'), '--loader-core', '--sunset-cream', '--sunset-cream')).toBeGreaterThanOrEqual(UI);
  });
});

describe('Light — computed as it is (values unchanged)', () => {
  const white = '--color-bg-white';
  const pairs: Array<[string, string, string, number]> = [
    // fg, bg, backdrop, minimum
    ['--color-text', '--color-bg', '--color-bg', TEXT],
    ['--color-text', white, white, TEXT],
    ['--color-text-secondary', white, white, TEXT],
    ['--color-text-primary', white, white, TEXT],
    ['--color-text-strong', white, white, TEXT],
    ['--color-text-muted', white, white, TEXT],
    ['--color-primary-text', white, white, TEXT],
    ['--color-primary-text', '--color-bg', '--color-bg', TEXT],
    ['--color-primary-text-hover', white, white, TEXT],
    ['--brand-wordmark-color', '--navbar-bg', white, TEXT],
    ['--action-fg', '--action-bg', white, TEXT],
    ['--action-fg', '--action-bg-hover', white, TEXT],
    ['--cta-fg', '--cta-bg', white, TEXT],
    ['--cta-fg', '--cta-bg-hover', white, TEXT],
    ['--selected-fg', '--selected-bg', white, TEXT],
    ['--fill-strong-fg', '--fill-strong', white, TEXT],
    ['--fill-strong-accent', '--fill-strong', white, TEXT],
    ['--color-accent-text', '--nav-shell-bg', white, TEXT],
    ['--footer-heading', '--footer-bg', '--footer-bg', TEXT],
    ['--color-emerald-deep', white, white, TEXT],
    ['--color-success-fg', white, white, TEXT],
    ['--focus-ring-color', white, white, UI],
    ['--focus-ring-color', '--color-bg', '--color-bg', UI],
    ['--focus-ring-color', '--footer-bg', '--footer-bg', UI],
    ['--loader-ring', white, white, UI],
    ['--gray-500', white, white, TEXT],
    ['--gray-600', white, white, TEXT],
    ['--gray-900', white, white, TEXT],
  ];
  it.each(pairs)('%s on %s passes', (fg, bg, backdrop, minimum) => {
    expect(ratio(light, fg, bg, backdrop)).toBeGreaterThanOrEqual(minimum);
  });

  // Pre-existing Light failures. NOT fixed here (the Owner asked for Light's values to stay); pinned
  // to one decimal so a later Light change shows up, and listed in the hand-over report.
  const LIGHT_KNOWN_FAILURES: Array<[string, string, string, number, number]> = [
    // fg, bg, backdrop, required, actual
    ['--color-text-secondary', '--color-bg', '--color-bg', TEXT, 4.4],
    ['--color-text-tertiary', white, white, TEXT, 2.5],
    ['--color-text-tertiary', '--color-bg', '--color-bg', TEXT, 2.3],
    ['--color-accent-text', white, white, TEXT, 1.2],
    ['--color-success', white, white, TEXT, 2.5],
    ['--color-error', white, white, TEXT, 3.8],
    ['--color-warning', white, white, TEXT, 2.1],
    ['--color-info', white, white, TEXT, 3.7],
    ['--footer-text', '--footer-bg', '--footer-bg', TEXT, 3.65],
    ['--footer-text-muted', '--footer-bg', '--footer-bg', TEXT, 2.7],
    ['--footer-link', '--footer-bg', '--footer-bg', TEXT, 2.5],
    ['--footer-text-faint', '--footer-bg', '--footer-bg', TEXT, 2.0],
    ['--footer-placeholder', '--footer-field-bg', '--footer-bg', TEXT, 1.7],
  ];
  it.each(LIGHT_KNOWN_FAILURES)('known failure, pinned: %s on %s over %s (needs %s, is ~%s)', (fg, bg, backdrop, required, actual) => {
    const value = ratio(light, fg, bg, backdrop);
    expect(value).toBeLessThan(required);
    expect(Math.abs(value - actual)).toBeLessThan(0.15);
  });
});
