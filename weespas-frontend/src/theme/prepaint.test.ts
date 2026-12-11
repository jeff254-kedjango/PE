// The inline pre-paint script in index.html. It runs before React, the stylesheets' theme
// selectors depend on what it writes, and a mistake in it is a flash of the wrong theme on every
// load — so the script text itself is extracted from index.html and executed here.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readText } from '../test-utils/themeCss';
import { THEME_CHROME_COLORS, THEME_STORAGE_KEY } from './theme';

const indexHtml = readText('index.html');
const match = /<script id="theme-prepaint">([\s\S]*?)<\/script>/.exec(indexHtml);
const script = match ? match[1] : '';
const run = () => new Function(script)();

const html = () => document.documentElement;

beforeEach(() => {
  localStorage.clear();
  html().removeAttribute('data-theme');
  const meta = document.createElement('meta');
  meta.setAttribute('name', 'theme-color');
  meta.setAttribute('content', '#ffffff');
  document.head.appendChild(meta);
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  html().removeAttribute('data-theme');
  document.head.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.remove());
});

describe('index.html pre-paint theme script', () => {
  it('exists, inline, in <head>, before the application module', () => {
    expect(script.trim().length).toBeGreaterThan(0);
    const head = indexHtml.slice(indexHtml.indexOf('<head>'), indexHtml.indexOf('</head>'));
    expect(head).toContain('id="theme-prepaint"');
    expect(indexHtml.indexOf('id="theme-prepaint"')).toBeLessThan(indexHtml.indexOf('src="/src/main.tsx"'));
    // and after the theme-color meta it updates
    expect(indexHtml.indexOf('name="theme-color"')).toBeLessThan(indexHtml.indexOf('id="theme-prepaint"'));
  });

  it('carries no loopback string (the build artifact is checked for them) and no network call', () => {
    expect(indexHtml).not.toMatch(/localhost|127\.0\.0\.1/);
    expect(script).not.toMatch(/fetch|XMLHttpRequest|import\(|src=/);
  });

  it('uses the same storage key and values as the runtime module', () => {
    expect(script).toContain(`'${THEME_STORAGE_KEY}'`);
    expect(script).toContain("'sunset'");
    expect(script).toContain(`'${THEME_CHROME_COLORS.sunset}'`);
    expect(indexHtml).toContain(`<meta name="theme-color" content="${THEME_CHROME_COLORS.light}" />`);
  });

  it('never consults the OS colour scheme', () => {
    expect(script).not.toMatch(/matchMedia|prefers-color-scheme/);
  });

  it('first visit → Light', () => {
    run();
    expect(html().getAttribute('data-theme')).toBe('light');
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#ffffff');
  });

  it('saved "sunset" → Sunset, and the browser chrome goes navy', () => {
    localStorage.setItem(THEME_STORAGE_KEY, 'sunset');
    run();
    expect(html().getAttribute('data-theme')).toBe('sunset');
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#003049');
  });

  it.each(['dark', 'Sunset', '', 'undefined', '1'])('invalid stored value %j → Light', (stored) => {
    localStorage.setItem(THEME_STORAGE_KEY, stored);
    run();
    expect(html().getAttribute('data-theme')).toBe('light');
  });

  it('storage that throws → Light, and the script does not throw', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    expect(run).not.toThrow();
    expect(html().getAttribute('data-theme')).toBe('light');
  });

  it('does not throw when the theme-color meta is missing', () => {
    document.head.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.remove());
    localStorage.setItem(THEME_STORAGE_KEY, 'sunset');
    expect(run).not.toThrow();
    expect(html().getAttribute('data-theme')).toBe('sunset');
  });
});
