import { describe, it, expect, vi, afterEach } from 'vitest';
import { buildPropertyPopup, popupImageUrl, textElement } from './popupContent';
import type { Property } from '../../types/propertyApi';
import { API_BASE_URL } from '../../api/config';
import { UNSAFE_URLS, XSS_PAYLOADS, expectInert } from '../../test-utils/xssPayloads';

const POPUP_SHAPE = {
  allowedTags: ['div', 'img', 'h4', 'p', 'span', 'button'],
  allowedAttributes: ['class', 'data-property-id', 'src', 'alt', 'type', 'referrerpolicy'],
};

// Where this build's API — and therefore its /uploads — lives.
const BACKEND = new URL(API_BASE_URL, window.location.href).origin;
const TRUSTED_ORIGINS = [BACKEND, window.location.origin];

// Image URLs a hostile listing could carry: each points at, or imitates, a host that is not
// ours. None may ever be requested when the popup opens.
const UNTRUSTED_IMAGE_URLS: ReadonlyArray<readonly [label: string, url: string]> = [
  ['an external https host', 'https://tracker.evil.example/pixel.png?listing=1'],
  ['an external http host', 'http://tracker.evil.example/pixel.png'],
  ['a protocol-relative external host', '//tracker.evil.example/pixel.png'],
  ['a backslash protocol-relative host', '\\\\tracker.evil.example\\pixel.png'],
  ['the backend host as a subdomain label', `${BACKEND}.evil.example/uploads/a.webp`],
  ['the backend host as a path segment', `https://evil.example/${new URL(BACKEND).host}/uploads/a.webp`],
  ['the backend host as a user name', `https://${new URL(BACKEND).host}@evil.example/uploads/a.webp`],
  ['the backend on another port', `${new URL(BACKEND).protocol}//${new URL(BACKEND).hostname}:1/uploads/a.webp`],
  ['credentials on the backend', BACKEND.replace('://', '://user:pw@') + '/uploads/a.webp'],
  ['an unconfigured CDN', 'https://cdn.example.com/t.webp'],
  ['a data: image', 'data:image/png;base64,iVBORw0KGgo='],
  ['a javascript: URL', 'javascript:window.__xss=1'],
  ['a blob: URL', 'blob:https://evil.example/1234'],
  ['a malformed URL', 'https://'],
];

const listing = (overrides: Partial<Property> = {}): Property =>
  ({ id: 'p1', title: 'Flat', price: 45000, currency: 'KES', listing_type: 'rent', ...overrides }) as Property;

afterEach(() => {
  delete (globalThis as { __xss?: unknown }).__xss;
});

describe('textElement', () => {
  it.each(XSS_PAYLOADS)('keeps %s as text', (_label, payload) => {
    const el = textElement('strong', payload, 'x');
    expect(el.textContent).toBe(payload);
    expect(el.childElementCount).toBe(0);
    expect(el.className).toBe('x');
    // Serialised back to markup, every angle bracket of the payload is escaped.
    expect(el.innerHTML).not.toMatch(/<[a-z/]/i);
  });

  it.each([
    [null, ''],
    [undefined, ''],
    [42, '42'],
    [{ toString: () => '<b>x</b>' }, '<b>x</b>'],
  ])('renders %j as the text %j', (value, expected) => {
    const el = textElement('span', value);
    expect(el.textContent).toBe(expected);
    expect(el.childElementCount).toBe(0);
  });
});

describe('popupImageUrl', () => {
  it('resolves a relative upload path against the backend', () => {
    expect(popupImageUrl('/uploads/a/thumb.webp')).toBe(`${BACKEND}/uploads/a/thumb.webp`);
    expect(popupImageUrl('uploads/a/thumb.webp')).toBe(`${BACKEND}/uploads/a/thumb.webp`);
  });

  it('keeps an absolute URL on the backend or on this page\'s own origin', () => {
    expect(popupImageUrl(`${BACKEND}/uploads/a/thumb.webp`)).toBe(`${BACKEND}/uploads/a/thumb.webp`);
    expect(popupImageUrl(`${window.location.origin}/assets/t.webp`)).toBe(`${window.location.origin}/assets/t.webp`);
  });

  it.each(UNTRUSTED_IMAGE_URLS)('gives no image for %s', (_label, url) => {
    expect(popupImageUrl(url)).toBeUndefined();
  });

  it.each(UNSAFE_URLS)('never yields a non-http(s) or off-origin URL for %j', (url) => {
    const result = popupImageUrl(url);
    if (result !== undefined) {
      const parsed = new URL(result); // must be a real, parseable URL…
      expect(['http:', 'https:']).toContain(parsed.protocol); // …with a web scheme
      expect(TRUSTED_ORIGINS).toContain(parsed.origin); // …on an origin we serve media from
      expect(result).not.toContain('"'); // …and nothing left that could close an attribute
      expect(result).not.toContain('<');
    }
  });

  it.each(['javascript:alert(1)', 'JAVASCRIPT:alert(1)', ' data:text/html,x', 'vbscript:x', 'blob:https://a/b', 'file:///etc/passwd'])(
    'treats the explicit scheme %j as "no image"',
    (url) => {
      expect(popupImageUrl(url)).toBeUndefined();
    },
  );

  it.each([null, undefined, '', '   ', 7, {}])('treats %j as "no image"', (value) => {
    expect(popupImageUrl(value)).toBeUndefined();
  });
});

describe('buildPropertyPopup', () => {
  it('wires the buttons to the callbacks with the listing', () => {
    const onSelect = vi.fn();
    const onGetDirections = vi.fn();
    const property = listing();
    const popup = buildPropertyPopup(property, { onSelect, onGetDirections });

    (popup.querySelector('.map-popup__cta') as HTMLButtonElement).click();
    (popup.querySelector('.map-popup__directions') as HTMLButtonElement).click();
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith(property);
    expect(onGetDirections).toHaveBeenCalledTimes(1);
    expect(onGetDirections).toHaveBeenCalledWith(property);
    for (const button of Array.from(popup.querySelectorAll('button'))) {
      expect(button.getAttribute('type')).toBe('button');
    }
  });

  it('keeps the placeholder rules of the old markup', () => {
    expect(buildPropertyPopup(listing({ title: 'Öl' }), { onSelect: vi.fn() })
      .querySelector('.map-popup__image--placeholder')).toHaveTextContent('Ö');
    expect(buildPropertyPopup(listing({ title: undefined as unknown as string }), { onSelect: vi.fn() })
      .querySelector('.map-popup__image--placeholder')).toHaveTextContent('W');
  });

  it('falls back to the placeholder when the image URL is refused', () => {
    const popup = buildPropertyPopup(
      listing({ main_image: { thumbnail_url: 'javascript:window.__xss=1' } as Property['main_image'] }),
      { onSelect: vi.fn() },
    );
    expect(popup.querySelector('img')).toBeNull();
    expect(popup.querySelector('.map-popup__image--placeholder')).toHaveTextContent('F');
  });

  it('shows a listing photo from the backend, without sending a referrer', () => {
    const popup = buildPropertyPopup(
      listing({ main_image: { thumbnail_url: '/uploads/images/a_thumb.webp' } as Property['main_image'] }),
      { onSelect: vi.fn() },
    );
    const img = popup.querySelector('img.map-popup__image') as HTMLImageElement;
    expect(img.getAttribute('src')).toBe(`${BACKEND}/uploads/images/a_thumb.webp`);
    expect(img.getAttribute('referrerpolicy')).toBe('no-referrer');
    expect(img.getAttribute('alt')).toBe('Flat');
    expect(popup.querySelector('.map-popup__image--placeholder')).toBeNull();
    expect(popup.firstElementChild).toBe(img); // same slot the placeholder would take
  });

  it.each(UNTRUSTED_IMAGE_URLS)(
    'a listing whose image is %s gets the placeholder, and the popup holds no reference to that URL',
    (_label, url) => {
      const onSelect = vi.fn();
      const onGetDirections = vi.fn();
      const property = listing({
        // Every image field carries the URL, to show the popup reads none of them unchecked.
        main_image: { id: 'i1', url, thumbnail_url: url, alt_text: url } as unknown as Property['main_image'],
        images: [{ id: 'i1', url, thumbnail_url: url }] as unknown as Property['images'],
      });
      const popup = buildPropertyPopup(property, { onSelect, onGetDirections });

      // No image element of any kind — nothing here can start a request.
      expect(popup.querySelectorAll('img, picture, source, video, audio, iframe, object, embed, link').length).toBe(0);
      for (const el of [popup, ...Array.from(popup.querySelectorAll<HTMLElement>('*'))]) {
        expect(Array.from(el.attributes).map((a) => a.name)).not.toEqual(
          expect.arrayContaining([expect.stringMatching(/^(src|srcset|href|style|background|poster)$/)]),
        );
      }
      expect(popup.outerHTML).not.toContain('evil.example');
      expect(popup.outerHTML).not.toContain('cdn.example.com');

      // …and the rest of the popup is exactly what it was.
      const placeholder = popup.firstElementChild!;
      expect(placeholder.className).toBe('map-popup__image map-popup__image--placeholder');
      expect(placeholder).toHaveTextContent('F');
      expect(popup.querySelector('.map-popup__title')).toHaveTextContent('Flat');
      expect(popup.querySelector('.map-popup__price')).toHaveTextContent('KES');
      (popup.querySelector('.map-popup__cta') as HTMLButtonElement).click();
      (popup.querySelector('.map-popup__directions') as HTMLButtonElement).click();
      expect(onSelect).toHaveBeenCalledWith(property);
      expect(onGetDirections).toHaveBeenCalledWith(property);
      expectInert(popup, POPUP_SHAPE);
    },
  );

  it('reads the image from the thumbnail only: an external full-size URL is not a way around the check', () => {
    const popup = buildPropertyPopup(
      listing({ main_image: { url: 'https://tracker.evil.example/full.png' } as Property['main_image'] }),
      { onSelect: vi.fn() },
    );
    expect(popup.querySelector('img')).toBeNull();
    expect(popup.outerHTML).not.toContain('evil.example');
  });

  it.each(XSS_PAYLOADS)('a listing made entirely of "%s" payloads yields only the popup\'s own elements', (_label, payload) => {
    const popup = buildPropertyPopup(
      listing({
        id: payload,
        title: payload,
        currency: payload,
        listing_type: payload as unknown as Property['listing_type'],
        price: payload as unknown as number,
        distance: payload as unknown as number,
        main_image: { thumbnail_url: payload } as Property['main_image'],
      }),
      { onSelect: vi.fn(), onGetDirections: vi.fn() },
    );
    expect(popup.querySelector('.map-popup__title')!.textContent).toBe(payload);
    expect(popup.querySelectorAll('img').length).toBeLessThanOrEqual(1);
    expect(popup.querySelectorAll('button')).toHaveLength(2);
    expectInert(popup, POPUP_SHAPE);
  });

  it('does not throw on a listing with almost nothing in it', () => {
    const popup = buildPropertyPopup({ id: 1 } as unknown as Property, { onSelect: vi.fn() });
    expect(popup.dataset.propertyId).toBe('1');
    expect(popup.querySelector('.map-popup__title')).toHaveTextContent('');
    expect(popup.querySelector('.map-popup__price')).toHaveTextContent('Price on request');
  });
});
