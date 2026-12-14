// The Owner's 2026-12 colour instructions, resolved from the stylesheets themselves (vitest does not
// apply CSS, so — as in themeTokens.test.ts — the rules are read from disk and their var() chains
// resolved against the theme's tokens). The browser-computed values are checked separately with
// Chromium; this pins the source so a later edit cannot drift them.
//
//   - Sunset footer background #669bbc (Light unchanged).
//   - Sunset navbar wordmark, crosshair mark and footer logo #fdf0d5 (Light unchanged).
//   - Sunset page scrollbar: navy track (theme navy tokens), cream thumb; vertical only.
//   - Landing hero: pointer body #669bbc in both themes; Sunset signals along its path #c1121f.
import { describe, it, expect, beforeAll } from 'vitest';
import { render } from '@testing-library/react';
import React from 'react';
import { parseRules, readText, resolveValue, tokensOf } from '../test-utils/themeCss';
import HeroAnimation from '../components/layout/HeroAnimation';

const SUNSET = ':root[data-theme="sunset"]';
const light = tokensOf(parseRules(readText('src/styles/variables.css')), ':root');
const sunsetRules = parseRules(readText('src/styles/theme-sunset.css'));
const sunset = { ...light, ...tokensOf(sunsetRules, SUNSET) };

/** The resolved value of `prop` in the (unconditional) Sunset rule for `selector`. */
function sunsetDecl(selector: string, prop: string): string {
  const rule = sunsetRules.find((r) => r.selector === `${SUNSET}${selector}` && r.at.length === 0 && r.decls.some((d) => d.prop === prop));
  if (!rule) throw new Error(`no Sunset rule ${selector} { ${prop} }`);
  const value = rule.decls.filter((d) => d.prop === prop).pop()?.value ?? '';
  return resolveValue(value, sunset).toLowerCase();
}

describe('C — footer background', () => {
  it('is #669bbc in Sunset and has no gradient image over it', () => {
    expect(resolveValue(sunset['--footer-bg'], sunset).toLowerCase()).toBe('#669bbc');
    const footerImage = sunsetRules.filter((r) => r.selector === `${SUNSET} .footer` && r.decls.some((d) => d.prop.startsWith('background')));
    expect(footerImage).toEqual([]);
  });

  it('is unchanged in Light', () => {
    expect(light['--footer-bg']).toBe('#31806E');
  });
});

describe('E — logos and crosshair', () => {
  it('Sunset: navbar wordmark and crosshair resolve to #fdf0d5', () => {
    expect(resolveValue(sunset['--brand-wordmark-color'], sunset).toLowerCase()).toBe('#fdf0d5');
    expect(resolveValue(sunset['--brand-mark-color'], sunset).toLowerCase()).toBe('#fdf0d5');
  });

  it('Sunset: the footer logo is #fdf0d5 and its crosshair follows it', () => {
    expect(sunsetDecl(' .footer__logo', 'color')).toBe('#fdf0d5');
    expect(tokensOf(sunsetRules, `${SUNSET} .theme-scope-brand`)['--brand-mark-color']).toBe('currentColor');
  });

  it('Light: unchanged (emerald wordmark, the mark follows it, white footer heading)', () => {
    expect(light['--brand-wordmark-color']).toBe('#022C22');
    expect(light['--brand-mark-color']).toBe('currentColor');
    expect(light['--footer-heading'].toUpperCase()).toBe('#FFF');
  });
});

describe('F — page scrollbar (Sunset only)', () => {
  const NAVY = ['#003049', '#001d2d', '#0b4264'];

  it('the thumb is #fdf0d5, with distinct hover and active states', () => {
    expect(sunsetDecl('::-webkit-scrollbar-thumb:vertical', 'background')).toBe('#fdf0d5 padding-box');
    expect(sunsetDecl('::-webkit-scrollbar-thumb:vertical:hover', 'background')).not.toContain('#fdf0d5');
    expect(sunsetDecl('::-webkit-scrollbar-thumb:vertical:active', 'background')).not.toContain('#fdf0d5');
  });

  it('the track is a gradient of the theme navy tokens only', () => {
    const track = sunsetDecl('::-webkit-scrollbar-track:vertical', 'background');
    const colours = track.match(/#[0-9a-f]{6}/g) ?? [];
    expect(colours.length).toBeGreaterThan(1);
    for (const c of colours) expect(NAVY).toContain(c);
  });

  it('styles the root scroller only, and nothing horizontal', () => {
    const scrollbarRules = sunsetRules.filter((r) => r.selector.includes('scrollbar'));
    for (const r of scrollbarRules) {
      expect(r.selector.startsWith(`${SUNSET}::-webkit-scrollbar`) || r.selector === SUNSET, r.selector).toBe(true);
      expect(r.selector).not.toContain('horizontal');
    }
  });

  it('Light declares no scrollbar styling', () => {
    expect(readText('src/styles/variables.css')).not.toContain('scrollbar');
  });
});

describe('G — landing hero pointer and signals', () => {
  beforeAll(() => {
    // jsdom has no matchMedia; the animation only asks it for prefers-reduced-motion.
    window.matchMedia ??= ((query: string) => ({ matches: true, media: query, addEventListener() { return undefined; }, removeEventListener() { return undefined; } })) as unknown as typeof window.matchMedia;
  });

  it('the pointer body is #669bbc in both themes (an SVG attribute no theme rule overrides)', () => {
    const { container } = render(React.createElement(HeroAnimation));
    const pointer = container.querySelector('.hero-map__pointer');
    expect(pointer?.tagName.toLowerCase()).toBe('polygon');
    expect(pointer?.getAttribute('fill')).toBe('#669bbc');
    expect(sunsetRules.some((r) => r.selector.includes('hero-map__pointer'))).toBe(false);
    expect(readText('src/components/layout/HeroAnimation.css')).not.toContain('hero-map__pointer');
  });

  it('Sunset: every location signal along the path is #c1121f (fill, and the pulse ring)', () => {
    const { container } = render(React.createElement(HeroAnimation));
    expect(container.querySelectorAll('.hero-map__signal')).toHaveLength(6);
    expect(container.querySelectorAll('.hero-map__signal-ring')).toHaveLength(3);
    expect(sunsetDecl(' .hero-map__signal', 'fill')).toBe('#c1121f');
    expect(sunsetDecl(' .hero-map__signal-ring', 'stroke')).toBe('#c1121f');
  });
});
