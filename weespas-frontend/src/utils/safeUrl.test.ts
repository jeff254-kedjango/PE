import { describe, it, expect, vi, afterEach } from 'vitest';
import { directionsUrl, openDirections, safeHttpUrl } from './safeUrl';
import { UNSAFE_URLS } from '../test-utils/xssPayloads';

afterEach(() => {
  vi.resetAllMocks(); vi.restoreAllMocks();
});

describe('safeHttpUrl', () => {
  it.each([
    ['https://www.google.com/maps/dir/?api=1&destination=-1.2921,36.8219'],
    ['http://127.0.0.1:8000/uploads/properties/a/thumb.webp'],
    ['HTTPS://Example.com/a b'],
  ])('accepts %s', (url) => {
    expect(safeHttpUrl(url)).toMatch(/^https?:\/\//);
  });

  it('returns the URL unchanged when it is already normal', () => {
    const url = 'https://www.google.com/maps/dir/?api=1&destination=-1.2921,36.8219';
    expect(safeHttpUrl(url)).toBe(url);
  });

  it.each(UNSAFE_URLS)('refuses %j', (url) => {
    expect(safeHttpUrl(url)).toBeUndefined();
  });

  it.each([
    ['a relative path', '/uploads/a.png'],
    ['a protocol-relative URL', '//evil.example/a.png'],
    ['an empty string', ''],
    ['whitespace', '   '],
    ['a mailto link', 'mailto:a@b.co'],
    ['a tel link', 'tel:+254700000000'],
    ['an intent link', 'intent://scan/#Intent;scheme=zxing;end'],
    ['null', null],
    ['undefined', undefined],
    ['a number', 42],
    ['an object that stringifies to a URL', { toString: () => 'https://example.com' }],
  ])('refuses %s', (_label, value) => {
    expect(safeHttpUrl(value)).toBeUndefined();
  });
});

describe('directionsUrl', () => {
  const coords = { latitude: -1.2921, longitude: 36.8219 };
  const FALLBACK = 'https://www.google.com/maps/dir/?api=1&destination=-1.2921,36.8219';

  it("uses the server's link when it is http(s)", () => {
    const url = 'https://www.google.com/maps/dir/?api=1&destination=-1.3,36.8';
    expect(directionsUrl({ ...coords, directions_url: url })).toBe(url);
  });

  it.each(UNSAFE_URLS)('never returns the unsafe link %j — rebuilds from the coordinates', (bad) => {
    expect(directionsUrl({ ...coords, directions_url: bad })).toBe(FALLBACK);
  });

  it('rebuilds from the coordinates when the link is missing', () => {
    expect(directionsUrl(coords)).toBe(FALLBACK);
  });

  it.each([
    ['a string latitude', { latitude: '-1.2921&evil=1', longitude: 36.8 }],
    ['a script in longitude', { latitude: -1.29, longitude: 'javascript:alert(1)' }],
    ['NaN', { latitude: Number.NaN, longitude: 36.8 }],
    ['Infinity', { latitude: -1.29, longitude: Number.POSITIVE_INFINITY }],
    ['out of range', { latitude: 123, longitude: 36.8 }],
    ['nothing at all', {}],
  ])('gives no link for %s rather than building one from it', (_label, target) => {
    expect(directionsUrl({ ...target, directions_url: 'javascript:window.__xss=1' })).toBeUndefined();
  });
});

describe('openDirections', () => {
  it('opens the safe link in a new tab, isolated from this page', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const url = 'https://www.google.com/maps/dir/?api=1&destination=-1.3,36.8';
    expect(openDirections({ directions_url: url, latitude: -1.3, longitude: 36.8 })).toBe(true);
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith(url, '_blank', 'noopener,noreferrer');
  });

  it.each(UNSAFE_URLS)('never passes %j to window.open', (bad) => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    openDirections({ directions_url: bad, latitude: -1.3, longitude: 36.8 });
    for (const [opened] of open.mock.calls) {
      expect(String(opened)).toBe('https://www.google.com/maps/dir/?api=1&destination=-1.3,36.8');
    }
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('opens nothing and says so when there is no safe link at all', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    expect(openDirections({ directions_url: 'javascript:window.__xss=1' })).toBe(false);
    expect(open).not.toHaveBeenCalled();
  });
});
