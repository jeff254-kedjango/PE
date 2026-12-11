// The interaction system's stylesheet contract (styles/interactions.css), checked from the file on
// disk: hooks rather than blanket selectors, compositor-only motion, nothing looping, hover gated
// to hover-capable pointers, and an explicit reduced-motion rule for everything it introduces.
import { describe, it, expect } from 'vitest';
import { parseRules, readText, stripComments } from '../test-utils/themeCss';

declare function require(id: string): { readdirSync(p: string, o: { recursive: boolean }): string[] };

const css = readText('src/styles/interactions.css');
const rules = parseRules(css);
const top = rules.filter((r) => r.at.length === 0);
const inMedia = (query: string) => rules.filter((r) => r.at.some((a) => a.replace(/\s+/g, ' ') === query));
const reduced = inMedia('@media (prefers-reduced-motion: reduce)');
const hoverCapable = inMedia('@media (hover: hover)');
const keyframes = rules.filter((r) => r.at.some((a) => a.startsWith('@keyframes')));

describe('interactions.css — loaded globally, after the reset', () => {
  it('is imported by main.tsx after the base styles and before the theme layer', () => {
    const main = readText('src/main.tsx');
    const order = ['variables.css', 'reset.css', 'animations.css', 'interactions.css', 'theme-sunset.css', 'theme-sunset.scopes.css'].map((f) =>
      main.indexOf(`./styles/${f}'`),
    );
    expect(order.every((i) => i > 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
  });
});

describe('interactions.css — hooks, not blanket selectors', () => {
  it('has no bare element rule (button {}, a {}, svg {} …)', () => {
    for (const rule of rules) {
      if (rule.at.some((a) => a.startsWith('@keyframes'))) continue;
      expect(rule.selector, rule.selector).not.toMatch(/^(button|a|svg|input|select|textarea|\*)(:[\w-]+)*$/);
    }
  });

  it('exposes the documented hooks', () => {
    const selectors = rules.map((r) => r.selector).join('\n');
    for (const hook of ['.ui-press', '.ui-focus:focus-visible', '[data-feedback="success"]', '[aria-busy="true"]', '[data-icon-motion="bell"]', '[data-icon-motion="search"]', '[data-icon-motion="share"]', '[data-icon-motion="cart"]', '[data-icon-motion="close"]', '[data-icon-motion="menu"]']) {
      expect(selectors, hook).toContain(hook);
    }
  });

  it('applies press feedback to the shared button families', () => {
    const press = top.find((r) => r.selector.includes(':active') && r.decls.some((d) => d.prop === 'scale'));
    expect(press).toBeDefined();
    const selector = press?.selector ?? '';
    for (const family of ['.btn', '.secondary-button', '.primary-button', '.navbar__icon-btn', '.drawer__link', '.bottom-nav__tab', '.login-submit', '.register-submit', '.footer__submit', '.save-search-btn', '.favorite-btn', '.product-card__action', '.quick-buy-card__cart', '.flash-sale-card__buy', '.storefront__follow', '.seller-btn', '.profile-btn', '.confirm-dialog__delete']) {
      expect(selector, family).toContain(family);
    }
    // never while disabled or busy; the family list is inside :where(), so naming a class here
    // adds no specificity beyond the state pseudo-classes
    expect(selector).toContain(':active:not(:disabled, [aria-disabled="true"], [aria-busy="true"])');
    expect(selector.startsWith(':where(')).toBe(true);
    expect(press?.decls).toEqual([{ prop: 'scale', value: 'var(--press-scale)' }]);
  });
});

describe('interactions.css — focus ring', () => {
  const focus = top.find((r) => r.selector.startsWith(':where(') && r.selector.endsWith('):focus-visible'));

  it('is one token-driven, two-tone ring at zero specificity', () => {
    expect(focus).toBeDefined();
    const decl = (prop: string) => focus?.decls.find((d) => d.prop === prop)?.value ?? '';
    expect(decl('outline')).toBe('var(--focus-ring-width) solid var(--focus-ring-color)');
    expect(decl('outline-offset')).toBe('var(--focus-ring-offset)');
    expect(decl('box-shadow')).toContain('var(--focus-ring-halo)');
  });

  it('is never suppressed without a replacement anywhere in the app', () => {
    const files = require('fs')
      .readdirSync('src', { recursive: true })
      .filter((f) => f.endsWith('.css'));
    expect(files.length).toBeGreaterThan(100);
    // A :focus-visible rule may drop the outline only if the same rule draws another indicator.
    const KNOWN = new Map([
      // the avatar inside the trigger carries the ring (ProfileMenu.css, the rule just above it)
      ['.profile-menu__trigger:focus-visible', 'ring drawn on .navbar__avatar'],
    ]);
    const offenders: string[] = [];
    for (const file of files) {
      for (const rule of parseRules(readText(`src/${file}`))) {
        if (!rule.selector.includes(':focus-visible')) continue;
        const drops = rule.decls.some((d) => d.prop === 'outline' && /^(none|0)$/.test(d.value));
        if (!drops) continue;
        const replaced = rule.decls.some((d) => /^(box-shadow|border|border-color|background|background-color)$/.test(d.prop) && !/^(none|0)$/.test(d.value));
        if (!replaced && !KNOWN.has(rule.selector)) offenders.push(`${file}: ${rule.selector}`);
      }
    }
    expect(offenders).toEqual([]);
  });
});

describe('interactions.css — motion rules', () => {
  it('animates only transform / opacity in its keyframes (no layout, no paint-heavy properties)', () => {
    expect(keyframes.length).toBeGreaterThan(0);
    for (const frame of keyframes) {
      for (const d of frame.decls) expect(['transform', 'opacity', 'scale', 'rotate', 'translate'], `${frame.at.join(' ')} ${d.prop}`).toContain(d.prop);
    }
  });

  it('transitions only compositor properties', () => {
    for (const rule of rules) {
      for (const d of rule.decls) {
        if (d.prop !== 'transition') continue;
        if (/^none\b/.test(d.value)) continue;
        expect(d.value, rule.selector).toMatch(/^(scale|transform|opacity)\b/);
        expect(d.value).not.toMatch(/\ball\b/);
      }
    }
  });

  it('never loops and adds no filter or blur', () => {
    const text = stripComments(css);
    expect(text).not.toMatch(/infinite/);
    expect(text).not.toMatch(/\bfilter\s*:|backdrop-filter|blur\(/);
    for (const rule of rules) {
      for (const d of rule.decls) {
        if (d.prop === 'animation' && d.value !== 'none') expect(d.value, rule.selector).toMatch(/\s1$/);
      }
    }
  });

  it('keeps hover-only effects behind (hover: hover), so they cannot stick on touch', () => {
    const hoverOutside = top.filter((r) => r.selector.includes(':hover'));
    expect(hoverOutside.map((r) => r.selector)).toEqual([]);
    expect(hoverCapable.length).toBeGreaterThan(0);
    expect(hoverCapable.every((r) => r.selector.includes(':hover'))).toBe(true);
  });

  it('has an explicit reduced-motion rule for every motion it introduces', () => {
    const selectors = reduced.map((r) => r.selector);
    const off = (selector: string, prop: string, value: string) => {
      const rule = reduced.find((r) => r.selector === selector);
      expect(rule, selector).toBeDefined();
      expect(rule?.decls, selector).toContainEqual({ prop, value });
    };
    // must carry the press rule's own pseudo-classes, or the press rule out-ranks it
    off(':where(.ui-press, [class]):active:not(:disabled, [aria-disabled="true"], [aria-busy="true"])', 'scale', 'none');
    off('[data-feedback="success"]', 'animation', 'none');
    off('[data-icon-motion="bell"]:hover svg', 'animation', 'none');
    off('[data-icon-motion="bell"]:focus-visible svg', 'animation', 'none');
    off('[data-icon-motion]:hover svg', 'transform', 'none');
    off('[data-icon-motion]:active svg', 'transform', 'none');
    off('[data-icon-motion] svg', 'transition', 'none');
    expect(selectors.length).toBeGreaterThanOrEqual(8);
  });

  it('the global reduced-motion guard in reset.css is still in place', () => {
    const reset = parseRules(readText('src/styles/reset.css')).filter((r) => r.at.includes('@media (prefers-reduced-motion: reduce)'));
    const all = reset.find((r) => r.selector === '*');
    expect(all?.decls).toContainEqual({ prop: 'animation-duration', value: '0.01ms !important' });
    expect(all?.decls).toContainEqual({ prop: 'animation-iteration-count', value: '1 !important' });
    expect(all?.decls).toContainEqual({ prop: 'transition-duration', value: '0.01ms !important' });
  });

  it('the notification badge pulses a few times and rests (no continuous motion in the navbar)', () => {
    const bell = parseRules(readText('src/components/layout/NotificationBell.css'));
    const badge = bell.find((r) => r.selector === '.notif__badge' && r.at.length === 0);
    expect(badge?.decls.find((d) => d.prop === 'animation')?.value).toBe('notif-badge-pulse 1.6s ease-in-out 3');
    const reducedBell = bell.filter((r) => r.at.includes('@media (prefers-reduced-motion: reduce)'));
    expect(reducedBell.find((r) => r.selector === '.notif__badge')?.decls).toContainEqual({ prop: 'animation', value: 'none' });
  });
});

describe('interactions.css — theme switch', () => {
  it('suspends transitions only while <html> carries data-theme-switching', () => {
    const rule = top.find((r) => r.selector === ':root[data-theme-switching] *');
    expect(rule?.decls).toEqual([{ prop: 'transition', value: 'none !important' }]);
    // and never unconditionally
    expect(rules.some((r) => r.selector === '*' && r.at.length === 0)).toBe(false);
  });
});

describe('interactions.css — disabled and busy', () => {
  it('gives disabled controls and busy controls one look each, at zero specificity', () => {
    const disabled = top.find((r) => r.selector === ':where(button):disabled');
    expect(disabled?.decls).toContainEqual({ prop: 'opacity', value: 'var(--disabled-opacity)' });
    const busy = top.find((r) => r.selector === ':where(button, a, [role="button"])[aria-busy="true"]');
    expect(busy?.decls).toContainEqual({ prop: 'cursor', value: 'progress' });
    expect(busy?.decls).toContainEqual({ prop: 'opacity', value: 'var(--busy-opacity)' });
    // aria-busy on a REGION (a loading panel, the RadarLoader status) is not restyled
    expect(rules.some((r) => r.selector === '[aria-busy="true"]')).toBe(false);
  });
});
