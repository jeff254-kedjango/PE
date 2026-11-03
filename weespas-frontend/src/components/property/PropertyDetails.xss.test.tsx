// Listing details with hostile listing text, end to end through the REAL location map
// (PropertyLocationMap + real Leaflet — not stubbed as in the other PropertyDetails tests):
// the address composed here is what lands in the auto-opening map popup. Also pins the fields
// React renders itself (title, description, address line, contact links) as inert text.
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

vi.mock('../../hooks/useListingRisk', () => ({
  useListingRisk: () => ({ data: undefined, isLoading: false, isError: true }),
}));
vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ token: 'tok', user: { id: 'u1', roles: ['user'] } }),
}));
vi.mock('../../context/RevealContext', () => ({
  useReveal: () => ({ requestReveal: vi.fn(), getRevealed: () => null }),
}));
vi.mock('../../hooks/useFavorites', () => ({
  useFavorites: () => ({ isFavorite: () => false, toggleFavorite: vi.fn() }),
}));
vi.mock('react-router-dom', () => ({ useNavigate: () => vi.fn() }));

import { ToastProvider } from '../../context/ToastContext';
import PropertyDetails from './PropertyDetails';
import type { Property } from '../../types/propertyApi';
import { XSS_PAYLOADS, expectInert } from '../../test-utils/xssPayloads';

function renderDetails(property: Property) {
  return render(
    <ToastProvider>
      <PropertyDetails property={property} onClose={() => {}} />
    </ToastProvider>,
  );
}

afterEach(() => {
  cleanup();
  delete (globalThis as { __xss?: unknown }).__xss;
});

describe('PropertyDetails with hostile listing text', () => {
  it.each(XSS_PAYLOADS)('%s', (_label, payload) => {
    const property = {
      id: 'L1',
      title: payload,
      description: payload,
      latitude: -1.28,
      longitude: 36.85,
      images: [],
      verification_status: 'pending',
      address: { street_address: payload, location_name: payload, city: payload, county: payload },
      agent: { id: 'a1', agent_name: payload, agent_phone_number: `+254700000000${payload}`, email: payload },
    } as unknown as Property;
    const { container } = renderDetails(property);
    const composedAddress = [payload, payload, payload, payload].join(', ');

    // The auto-opened map popup: the composed address, as text, inside our <strong> only.
    const popup = container.querySelector('.pd-location__map .leaflet-popup-content') as HTMLElement;
    expect(popup, 'the address popup opened').not.toBeNull();
    expect(popup.querySelector('strong')!.textContent).toBe(composedAddress);
    expectInert(popup, { allowedTags: ['div', 'strong'], allowedAttributes: ['class', 'style'] });

    // React-rendered text: verbatim, and it created no child elements.
    for (const selector of ['.pd-header__title', '.pd-description p', '.pd-location__address']) {
      const el = container.querySelector(selector) as HTMLElement;
      expect(el, selector).not.toBeNull();
      expect(el.childElementCount, selector).toBe(0);
      expect(el.textContent, selector).toContain(payload);
    }
    expect(screen.getByRole('dialog')).toHaveAttribute('aria-label', payload);

    // Nothing from the payload became an element or a handler anywhere in the panel…
    expect(container.querySelectorAll('script, iframe, form, style, link, object, embed').length).toBe(0);
    for (const el of Array.from(container.querySelectorAll('*'))) {
      for (const attr of Array.from(el.attributes)) {
        expect(attr.name.toLowerCase().startsWith('on'), `${el.tagName}[${attr.name}]`).toBe(false);
      }
    }
    // …and every link on the panel has a scheme the app chose, never one from the data
    // ("#close" is Leaflet's own popup close button).
    const hrefs = Array.from(container.querySelectorAll('a[href]')).map((a) => a.getAttribute('href')!);
    expect(hrefs.length).toBeGreaterThanOrEqual(2); // call + WhatsApp are rendered
    for (const href of hrefs) {
      expect(href).toMatch(/^(tel:|https:\/\/wa\.me\/\d+\?text=|\/|#close$)/);
    }
    expect((globalThis as { __xss?: unknown }).__xss).toBeUndefined();
  });
});
