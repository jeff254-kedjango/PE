// Theme selection — client-side only. No backend field, no schema change.
//
// The source of truth at runtime is the `data-theme` attribute on <html>: the pre-paint script in
// index.html sets it before the first frame, every stylesheet reads it, and modals that portal to
// document.body inherit it. This module is the only writer after boot.
//
// Rules the Owner set, encoded here:
//   - two themes, Light (the default for anyone without a saved choice) and Sunset (Dark);
//   - the OS `prefers-color-scheme` is NEVER consulted — nothing here reads matchMedia;
//   - the choice persists in localStorage under `weespas_theme` and survives logout (the auth
//     cleanup removes only its own two keys);
//   - an unknown stored value, or storage that throws, means Light.
import { useCallback, useSyncExternalStore } from 'react';

export const THEME_STORAGE_KEY = 'weespas_theme';
export const THEME_ATTRIBUTE = 'data-theme';
/** Present on <html> only for the frame(s) in which a theme switch repaints. */
export const THEME_SWITCHING_ATTRIBUTE = 'data-theme-switching';
export const THEMES = ['light', 'sunset'] as const;
export type ThemeName = (typeof THEMES)[number];
export const DEFAULT_THEME: ThemeName = 'light';

/** The labels every control shows. */
export const THEME_LABELS: Record<ThemeName, string> = {
  light: 'Light',
  sunset: 'Sunset (Dark)',
};

/** Browser chrome colour (`<meta name="theme-color">`) per theme: the navigation bar's colour. */
export const THEME_CHROME_COLORS: Record<ThemeName, string> = {
  light: '#ffffff',
  sunset: '#003049',
};

export function parseTheme(value: unknown): ThemeName {
  return value === 'sunset' ? 'sunset' : DEFAULT_THEME;
}

export function readStoredTheme(): ThemeName {
  try {
    return parseTheme(window.localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return DEFAULT_THEME; // storage disabled / blocked
  }
}

/** Returns false when the browser refused the write; the theme still applies for this page. */
export function writeStoredTheme(theme: ThemeName): boolean {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    return true;
  } catch {
    return false;
  }
}

const listeners = new Set<() => void>();

function currentTheme(): ThemeName {
  return parseTheme(document.documentElement.getAttribute(THEME_ATTRIBUTE));
}

/** Writes the theme onto <html> (and the browser-chrome colour) and notifies subscribers.
 *  It touches attributes only: no reload, no remount, no navigation. */
export function applyTheme(theme: ThemeName): void {
  const root = document.documentElement;
  const previous = root.getAttribute(THEME_ATTRIBUTE);
  if (previous !== theme) {
    // A real switch (not the first paint): suspend CSS transitions for the frame in which every
    // colour changes, so the whole page flips at once instead of some elements cross-fading
    // (anything with `transition: all`) while the rest snap. See styles/interactions.css.
    const switching = previous !== null;
    if (switching) root.setAttribute(THEME_SWITCHING_ATTRIBUTE, '');
    root.setAttribute(THEME_ATTRIBUTE, theme);
    if (switching) {
      const release = () => root.removeAttribute(THEME_SWITCHING_ATTRIBUTE);
      if (typeof window.requestAnimationFrame === 'function') {
        window.requestAnimationFrame(() => window.requestAnimationFrame(release));
      } else {
        window.setTimeout(release, 0);
      }
    }
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta && meta.getAttribute('content') !== THEME_CHROME_COLORS[theme]) {
    meta.setAttribute('content', THEME_CHROME_COLORS[theme]);
  }
  listeners.forEach((notify) => notify());
}

/** Applies AND persists. The one entry point for a user's choice. */
export function selectTheme(theme: ThemeName): void {
  writeStoredTheme(theme);
  applyTheme(theme);
}

function subscribe(notify: () => void): () => void {
  listeners.add(notify);
  return () => {
    listeners.delete(notify);
  };
}

const serverTheme = (): ThemeName => DEFAULT_THEME;

export interface ThemeApi {
  theme: ThemeName;
  setTheme: (theme: ThemeName) => void;
  toggleTheme: () => void;
}

/** Current theme + setters. Works anywhere in the tree; <ThemeProvider> at the root is what keeps
 *  it in step with storage (boot, other tabs). */
export function useTheme(): ThemeApi {
  const theme = useSyncExternalStore(subscribe, currentTheme, serverTheme);
  const setTheme = useCallback((next: ThemeName) => selectTheme(parseTheme(next)), []);
  const toggleTheme = useCallback(() => selectTheme(currentTheme() === 'sunset' ? 'light' : 'sunset'), []);
  return { theme, setTheme, toggleTheme };
}
