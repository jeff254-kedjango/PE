// Types for scripts/theme-scopes.mjs (imported by src/styles/themeScopes.test.ts).
export const THEME_SELECTOR: string;
export const OUTPUT_FILE: string;
export const THEME_FILE: string;
export const EMIT_ORDER: string[];
export const SURFACE_KINDS: Array<{ kind: string; pattern: RegExp }>;
export function kindOfBackground(value: string): string | null;
export function collectScopes(sources: Record<string, string>): Map<string, Map<string, string[]>>;
export function bundles(themeCss: string): Record<string, string[]>;
export function directiveScopes(themeCss: string): Array<{ kind: string; selector: string }>;
export function generate(sources: Record<string, string>, themeCss: string): string;
export function buildFromDisk(projectRoot: string): {
  expected: string;
  actual: string | null;
  outPath: string;
  scopes: Map<string, Map<string, string[]>>;
};
