// PropertyMap popups with hostile listing data, on REAL Leaflet (not a mock): what matters is
// what Leaflet does with the content we hand it. Leaflet assigns a string to innerHTML, so the
// popup used to be an HTML-injection sink for anything an agent typed into a listing.
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render } from '@testing-library/react';
import PropertyMap from './PropertyMap';
import type { Property } from '../../types/propertyApi';
import { UNSAFE_URLS, XSS_PAYLOADS, expectInert } from '../../test-utils/xssPayloads';

const POPUP_SHAPE = {
  allowedTags: ['div', 'img', 'h4', 'p', 'span', 'button'],
  allowedAttributes: ['class', 'data-property-id', 'src', 'alt', 'type', 'referrerpolicy'],
};

function listing(overrides: Partial<Property> = {}): Property {
  return {
    id: 'listing-1',
    title: 'Two-bedroom flat in Kilimani',
    price: 45000,
    currency: 'KES',
    listing_type: 'rent',
    latitude: -1.29,
    longitude: 36.79,
    ...overrides,
  } as Property;
}

function openPopup(
  properties: Property[],
  handlers: { onSelect?: (p: Property) => void; onGetDirections?: (p: Property) => void } = {},
) {
  const onSelect = handlers.onSelect ?? vi.fn();
  const view = render(
    <PropertyMap
      properties={properties}
      onSelect={onSelect}
      loading={false}
      onGetDirections={handlers.onGetDirections}
    />,
  );
  const marker = view.container.querySelector('.leaflet-marker-icon');
  if (!marker) throw new Error('no marker was drawn');
  fireEvent.click(marker);
  const popup = view.container.querySelector('.leaflet-popup-content .map-popup');
  if (!popup) throw new Error('the popup did not open');
  return { ...view, popup: popup as HTMLElement, onSelect };
}

afterEach(() => {
  cleanup();
  delete (globalThis as { __xss?: unknown }).__xss;
});

describe('PropertyMap popup — normal listing (behaviour is unchanged)', () => {
  it('shows title, price, distance and both actions in the existing layout', () => {
    const onGetDirections = vi.fn();
    const property = listing({
      distance: 2.345,
      main_image: { thumbnail_url: '/uploads/properties/a/thumb.webp' } as Property['main_image'],
    });
    const { popup, onSelect } = openPopup([property], { onGetDirections });

    expect(popup.dataset.propertyId).toBe('listing-1');
    expect(popup.querySelector('.map-popup__title')).toHaveTextContent('Two-bedroom flat in Kilimani');
    expect(popup.querySelector('.map-popup__price')).toHaveTextContent('KES 45K/mo');
    expect(popup.querySelector('.map-popup__distance')).toHaveTextContent('2.3 km away');

    const img = popup.querySelector('img.map-popup__image') as HTMLImageElement;
    expect(img.getAttribute('src')).toMatch(/^https?:\/\/.+\/uploads\/properties\/a\/thumb\.webp$/);
    expect(img.getAttribute('alt')).toBe('Two-bedroom flat in Kilimani');

    // Structure the stylesheet depends on: image, then body { title, price, distance, actions }.
    expect(Array.from(popup.children).map((c) => c.className)).toEqual(['map-popup__image', 'map-popup__body']);
    expect(Array.from(popup.querySelector('.map-popup__body')!.children).map((c) => c.className)).toEqual([
      'map-popup__title', 'map-popup__price', 'map-popup__distance', 'map-popup__actions',
    ]);

    fireEvent.click(popup.querySelector('.map-popup__cta')!);
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith(property);
    fireEvent.click(popup.querySelector('.map-popup__directions')!);
    expect(onGetDirections).toHaveBeenCalledTimes(1);
    expect(onGetDirections).toHaveBeenCalledWith(property);
  });

  it('shows a placeholder initial without an image, and no directions button without a handler', () => {
    const { popup } = openPopup([listing({ price: undefined })]);
    const placeholder = popup.querySelector('.map-popup__image--placeholder')!;
    expect(placeholder.tagName).toBe('DIV');
    expect(placeholder).toHaveTextContent('T');
    expect(popup.querySelector('img')).toBeNull();
    expect(popup.querySelector('.map-popup__price')).toHaveTextContent('Price on request');
    expect(popup.querySelector('.map-popup__distance')).toBeNull();
    expect(popup.querySelector('.map-popup__cta')).toHaveTextContent('View Details');
    expect(popup.querySelector('.map-popup__directions')).toBeNull();
  });

  it('does not stack click handlers when a popup is closed and reopened', () => {
    const { container, onSelect } = openPopup([listing()]);
    fireEvent.click(container.querySelector('.leaflet-popup-close-button')!);
    fireEvent.click(container.querySelector('.leaflet-marker-icon')!);
    fireEvent.click(container.querySelector('.leaflet-popup-content .map-popup__cta')!);
    expect(onSelect).toHaveBeenCalledTimes(1);
  });
});

describe('PropertyMap popup — hostile listing data is shown as text, never parsed as HTML', () => {
  it.each(XSS_PAYLOADS)('title: %s', (_label, payload) => {
    const { popup } = openPopup([listing({ title: payload })], { onGetDirections: vi.fn() });
    const title = popup.querySelector('.map-popup__title')!;
    expect(title.textContent).toBe(payload); // visible, verbatim
    expect(title.children).toHaveLength(0); // …and it created no elements
    expectInert(popup, POPUP_SHAPE);
  });

  it.each(XSS_PAYLOADS)('title used as the image alt text: %s', (_label, payload) => {
    const { popup } = openPopup([
      listing({ title: payload, main_image: { thumbnail_url: '/uploads/t.webp' } as Property['main_image'] }),
    ]);
    const images = popup.querySelectorAll('img');
    expect(images).toHaveLength(1); // only OUR image — the payload added none
    expect(images[0].getAttribute('alt')).toBe(payload); // whole payload stayed inside alt
    expect(Array.from(images[0].attributes).map((a) => a.name).sort()).toEqual(['alt', 'class', 'referrerpolicy', 'src']);
    expectInert(popup, POPUP_SHAPE);
  });

  it.each(XSS_PAYLOADS)('currency (flows into the price line): %s', (_label, payload) => {
    const { popup } = openPopup([listing({ currency: payload })]);
    const price = popup.querySelector('.map-popup__price')!;
    expect(price.textContent).toContain(payload);
    expect(price.children).toHaveLength(0);
    expectInert(popup, POPUP_SHAPE);
  });

  it.each(XSS_PAYLOADS)('listing id (flows into a data attribute): %s', (_label, payload) => {
    const { popup } = openPopup([listing({ id: payload })]);
    expect(popup.dataset.propertyId).toBe(payload);
    expectInert(popup, POPUP_SHAPE);
  });

  it('values of the wrong type from the API are rendered as text too', () => {
    const hostile = '<img src=x onerror="window.__xss=1">';
    const { popup } = openPopup([
      listing({
        price: hostile as unknown as number,
        distance: hostile as unknown as number,
        listing_type: hostile as unknown as Property['listing_type'],
      }),
    ]);
    expect(popup.querySelector('.map-popup__price')!.children).toHaveLength(0);
    expect(popup.querySelector('.map-popup__distance')).toBeNull(); // not a number → not shown
    expectInert(popup, POPUP_SHAPE);
  });

  it.each(UNSAFE_URLS)('unsafe image URL %j never becomes a dangerous src or extra attributes', (url) => {
    const { popup } = openPopup([
      listing({ main_image: { thumbnail_url: url } as Property['main_image'] }),
    ]);
    for (const img of Array.from(popup.querySelectorAll('img'))) {
      expect(img.getAttribute('src')).toMatch(/^https?:\/\//);
      expect(img.getAttribute('src')!.toLowerCase()).not.toMatch(/^(javascript|data|vbscript|blob|file):/);
    }
    expectInert(popup, POPUP_SHAPE);
  });

  it.each([
    ['an external host', 'https://tracker.evil.example/pixel.png'],
    ['a protocol-relative external host', '//tracker.evil.example/pixel.png'],
    ['a lookalike of the backend', 'http://127.0.0.1.evil.example:8000/uploads/a.webp'],
    ['credentials in the URL', 'https://user:pw@tracker.evil.example/pixel.png'],
  ])('image on %s: the opened popup shows the placeholder and loads nothing', (_label, url) => {
    const onGetDirections = vi.fn();
    const property = listing({ main_image: { url, thumbnail_url: url } as Property['main_image'] });
    const { container, popup, onSelect } = openPopup([property], { onGetDirections });

    // Leaflet's own marker images are bundled assets; nothing in the whole map points at the
    // listing's host.
    expect(popup.querySelector('img')).toBeNull();
    expect(container.innerHTML).not.toContain('evil.example');
    expect(popup.querySelector('.map-popup__image--placeholder')).toHaveTextContent('T');

    fireEvent.click(popup.querySelector('.map-popup__cta')!);
    expect(onSelect).toHaveBeenCalledWith(property);
    fireEvent.click(popup.querySelector('.map-popup__directions')!);
    expect(onGetDirections).toHaveBeenCalledWith(property);
    expectInert(popup, POPUP_SHAPE);
  });

  it('every listing on the map is covered, not just the first', () => {
    const properties = XSS_PAYLOADS.map(([, payload], i) =>
      listing({ id: `p-${i}`, title: payload, latitude: -1.29 + i * 0.01, longitude: 36.79 + i * 0.01 }),
    );
    const { container } = render(<PropertyMap properties={properties} onSelect={vi.fn()} loading={false} />);
    const markers = container.querySelectorAll('.leaflet-marker-icon');
    expect(markers).toHaveLength(properties.length);
    markers.forEach((marker) => {
      fireEvent.click(marker);
      const popup = container.querySelector('.leaflet-popup-content .map-popup')!;
      expect(popup.querySelector('.map-popup__title')!.children).toHaveLength(0);
      expectInert(popup, POPUP_SHAPE);
    });
  });
});
