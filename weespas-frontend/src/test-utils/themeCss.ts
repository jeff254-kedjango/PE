// Helpers for tests that read the stylesheets from disk (vitest runs with `css: false`, so an
// imported stylesheet is an empty stub) and reason about the design tokens: a small CSS rule
// reader, custom-property resolution, and the WCAG 2.x contrast computation.
//
// The app's tsconfig ships no @types/node and `tsc` type-checks test files, so the one fs call is
// declared here rather than imported (same approach as styles/surfaceToken.test.ts).
declare function require(id: string): { readFileSync(p: string, enc: string): string };

export const readText = (path: string): string => require('fs').readFileSync(path, 'utf8') as string;

export interface CssRule {
  selector: string;
  /** Enclosing conditional at-rules, outermost first (empty at top level). */
  at: string[];
  decls: Array<{ prop: string; value: string }>;
}

export const stripComments = (css: string): string => css.replace(/\/\*[\s\S]*?\*\//g, '');

function splitTop(text: string, sep: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '(') depth++;
    else if (c === ')') depth--;
    else if (c === sep && depth === 0) {
      out.push(text.slice(start, i));
      start = i + 1;
    }
  }
  out.push(text.slice(start));
  return out.map((s) => s.trim()).filter(Boolean);
}

/** Every style rule in the sheet (keyframes are returned too, with `at` naming them). */
export function parseRules(css: string, at: string[] = []): CssRule[] {
  const text = at.length ? css : stripComments(css);
  const rules: CssRule[] = [];
  let i = 0;
  while (i < text.length) {
    const open = text.indexOf('{', i);
    if (open === -1) break;
    const semi = text.indexOf(';', i);
    if (semi !== -1 && semi < open && text.slice(i, semi).trim().startsWith('@')) {
      i = semi + 1;
      continue;
    }
    const prelude = text.slice(i, open).trim().replace(/\s+/g, ' ');
    let depth = 1;
    let j = open + 1;
    for (; j < text.length && depth > 0; j++) {
      if (text[j] === '{') depth++;
      else if (text[j] === '}') depth--;
    }
    const body = text.slice(open + 1, j - 1);
    if (prelude.startsWith('@') && !prelude.startsWith('@font-face')) {
      rules.push(...parseRules(body, [...at, prelude]));
    } else if (prelude) {
      const decls = splitTop(body, ';')
        .map((d) => {
          const c = d.indexOf(':');
          return c === -1 ? null : { prop: d.slice(0, c).trim(), value: d.slice(c + 1).trim() };
        })
        .filter((d): d is { prop: string; value: string } => d !== null);
      for (const selector of splitTop(prelude, ',')) rules.push({ selector, at, decls });
    }
    i = j;
  }
  return rules;
}

/** Custom properties declared by the top-level rules whose selector is exactly `selector`. Later wins. */
export function tokensOf(rules: CssRule[], selector: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const rule of rules) {
    if (rule.at.length || rule.selector !== selector) continue;
    for (const { prop, value } of rule.decls) if (prop.startsWith('--')) out[prop] = value;
  }
  return out;
}

/** Substitutes var(--x[, fallback]) from `tokens`, recursively. Unknown without fallback → throws. */
export function resolveValue(value: string, tokens: Record<string, string>, depth = 0): string {
  if (depth > 12) throw new Error(`var() cycle while resolving: ${value}`);
  let out = '';
  let i = 0;
  for (;;) {
    const start = value.indexOf('var(', i);
    if (start === -1) {
      out += value.slice(i);
      break;
    }
    out += value.slice(i, start);
    let level = 0;
    let j = start + 3;
    for (; j < value.length; j++) {
      if (value[j] === '(') level++;
      else if (value[j] === ')') {
        level--;
        if (level === 0) break;
      }
    }
    const inner = value.slice(start + 4, j);
    const comma = inner.indexOf(',');
    const name = (comma === -1 ? inner : inner.slice(0, comma)).trim();
    const fallback = comma === -1 ? null : inner.slice(comma + 1).trim();
    if (name in tokens) out += resolveValue(tokens[name], tokens, depth + 1);
    else if (fallback !== null) out += resolveValue(fallback, tokens, depth + 1);
    else throw new Error(`undefined custom property ${name} in "${value}"`);
    i = j + 1;
  }
  return out.trim();
}

export interface Rgba {
  r: number;
  g: number;
  b: number;
  a: number;
}

/** #rgb, #rrggbb, #rrggbbaa, rgb()/rgba() with comma or space syntax. Anything else → null. */
export function parseColor(input: string): Rgba | null {
  const value = input.trim().toLowerCase();
  if (value === 'transparent') return { r: 0, g: 0, b: 0, a: 0 };
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/.exec(value);
  if (hex) {
    let h = hex[1];
    if (h.length === 3) h = h.split('').map((c) => c + c).join('');
    return {
      r: parseInt(h.slice(0, 2), 16),
      g: parseInt(h.slice(2, 4), 16),
      b: parseInt(h.slice(4, 6), 16),
      a: h.length === 8 ? parseInt(h.slice(6, 8), 16) / 255 : 1,
    };
  }
  const fn = /^rgba?\(([^)]+)\)$/.exec(value);
  if (fn) {
    const parts = fn[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    if (parts.length < 3 || parts.some((n) => Number.isNaN(n))) return null;
    return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
  }
  return null;
}

/** `top` drawn over an OPAQUE `bottom`. */
export function composite(top: Rgba, bottom: Rgba): Rgba {
  const a = top.a;
  return {
    r: top.r * a + bottom.r * (1 - a),
    g: top.g * a + bottom.g * (1 - a),
    b: top.b * a + bottom.b * (1 - a),
    a: 1,
  };
}

/** WCAG 2.x relative luminance of an opaque sRGB colour. */
export function relativeLuminance({ r, g, b }: Rgba): number {
  const channel = (v: number) => {
    const s = v / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

/** WCAG contrast ratio of two OPAQUE colours (1–21). */
export function contrastRatio(a: Rgba, b: Rgba): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/**
 * Contrast of `fg` on `bg` as rendered: a translucent background is first composited over
 * `backdrop` (which must be opaque), then a translucent foreground over that.
 */
export function renderedContrast(fg: string, bg: string, backdrop = '#ffffff'): number {
  const f = parseColor(fg);
  const b = parseColor(bg);
  const d = parseColor(backdrop);
  if (!f || !b || !d) throw new Error(`cannot parse colour(s): fg=${fg} bg=${bg} backdrop=${backdrop}`);
  if (d.a !== 1) throw new Error(`backdrop must be opaque: ${backdrop}`);
  const surface = b.a === 1 ? b : composite(b, d);
  const ink = f.a === 1 ? f : composite(f, surface);
  return contrastRatio(ink, surface);
}
