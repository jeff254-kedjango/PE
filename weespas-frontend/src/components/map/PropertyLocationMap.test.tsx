// The small "where is it" map on the listing details panel opens its address popup AUTOMATICALLY,
// so anything dangerous in an address would run for every visitor of that listing. Real Leaflet.
import { describe, it, expect, afterEach } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import PropertyLocationMap from './PropertyLocationMap';
import { XSS_PAYLOADS, expectInert } from '../../test-utils/xssPayloads';

const POPUP_SHAPE = { allowedTags: ['div', 'strong'], allowedAttributes: ['class', 'style'] };

function popupFor(address: string) {
  const { container } = render(<PropertyLocationMap latitude={-1.29} longitude={36.79} address={address} />);
  const content = container.querySelector('.leaflet-popup-content');
  if (!content) throw new Error('the address popup did not open');
  return content as HTMLElement;
}

afterEach(() => {
  cleanup();
  delete (globalThis as { __xss?: unknown }).__xss;
});

describe('PropertyLocationMap address popup', () => {
  it('opens on its own and shows the address in bold, as before', () => {
    const content = popupFor('Argwings Kodhek Rd, Kilimani, Nairobi');
    expect(content.children).toHaveLength(1);
    expect(content.firstElementChild!.tagName).toBe('STRONG');
    expect(content).toHaveTextContent('Argwings Kodhek Rd, Kilimani, Nairobi');
  });

  it.each(XSS_PAYLOADS)('shows a hostile address as text: %s', (_label, payload) => {
    const address = `${payload}, Nairobi`;
    const content = popupFor(address);
    const strong = content.querySelector('strong')!;
    expect(strong.textContent).toBe(address);
    expect(strong.children).toHaveLength(0);
    expectInert(content, POPUP_SHAPE);
  });
});
