import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, act, fireEvent } from '@testing-library/react';
import MobileAdvertStack from './MobileAdvertStack';
import { AUTOPLAY_MS, SWIPE_PX } from './mobileAdvert';
import type { Property } from '../../types/propertyApi';

function listings(n: number): Property[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `P${i + 1}`,
    title: `Listing ${i + 1}`,
    price: 85_000 + i,
    currency: 'KES',
    listing_type: 'rent',
    category: 'Apartment',
    location_name: 'Kilimani',
    address: { city: 'Nairobi' },
    main_image: { id: `i${i}`, url: `/uploads/p${i + 1}.jpg`, thumbnail_url: null },
  })) as unknown as Property[];
}

// matchMedia: only prefers-reduced-motion is asked; `reduce` decides its answer.
let reduce = false;
function stubMatchMedia() {
  window.matchMedia = ((query: string) => ({
    matches: query.includes('reduce') ? reduce : false,
    media: query,
    addEventListener() { return undefined; },
    removeEventListener() { return undefined; },
  })) as unknown as typeof window.matchMedia;
}

// IntersectionObserver: tests drive it by hand.
let ioCallback: ((entries: Array<{ isIntersecting: boolean }>) => void) | null = null;
class FakeIO {
  constructor(cb: (entries: Array<{ isIntersecting: boolean }>) => void) { ioCallback = cb; }
  observe() { return undefined; }
  disconnect() { return undefined; }
}

const current = () => document.querySelector('.mad__card--current .mad__title')?.textContent;
const pendingTimers = () => vi.getTimerCount();

beforeEach(() => {
  reduce = false;
  stubMatchMedia();
  ioCallback = null;
  vi.stubGlobal('IntersectionObserver', FakeIO);
  vi.useFakeTimers();
});
afterEach(() => {
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
});

function setup(n = 4, props: Partial<React.ComponentProps<typeof MobileAdvertStack>> = {}) {
  const onOpen = vi.fn();
  const utils = render(
    <MobileAdvertStack items={listings(n)} onOpen={onOpen} detailsOpen={false} eyebrow="Featured listings" {...props} />,
  );
  return { onOpen, ...utils };
}

function swipe(dx: number) {
  const stage = document.querySelector('.mad__stage') as HTMLElement;
  fireEvent.touchStart(stage, { touches: [{ clientX: 200, clientY: 300 }] });
  fireEvent.touchMove(stage, { touches: [{ clientX: 200 + dx / 2, clientY: 302 }] });
  fireEvent.touchMove(stage, { touches: [{ clientX: 200 + dx, clientY: 303 }] });
  fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 200 + dx, clientY: 303 }] });
}

describe('MobileAdvertStack', () => {
  it('shows one current card with title, location, category, price and a More info affordance, and the next card behind it', () => {
    setup();
    const card = document.querySelector('.mad__card--current') as HTMLElement;
    expect(card).toHaveTextContent('Listing 1');
    expect(card).toHaveTextContent('Kilimani, Nairobi');
    expect(card).toHaveTextContent('Apartment');
    expect(card).toHaveTextContent('KES');
    expect(card).toHaveTextContent('More info');
    expect(card).toHaveTextContent('1 of 4');
    const next = document.querySelector('.mad__card--next') as HTMLElement;
    expect(next).toHaveTextContent('Listing 2');
    expect(next).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByText(/Swipe left for the next listing/)).toBeInTheDocument();
    expect(screen.getByText(/Swipe right for details/)).toBeInTheDocument();
  });

  it('auto-advances to the next card after the interval, one timer at a time', () => {
    setup();
    expect(document.querySelector('.mad')).toHaveAttribute('data-autoplay', 'on');
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS); });
    expect(current()).toBe('Listing 2');
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS); });
    expect(current()).toBe('Listing 3');
  });

  it('swipe left = next; swipe right = open the current card; tap = open; a swipe is never also a tap', () => {
    const { onOpen } = setup();
    act(() => { swipe(-(SWIPE_PX + 10)); });
    expect(current()).toBe('Listing 2');
    act(() => { swipe(SWIPE_PX + 10); });
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen.mock.calls[0][0].id).toBe('P2');
    expect(current()).toBe('Listing 2');
    act(() => { vi.advanceTimersByTime(400); }); // the leave animation's clean-up (not a full autoplay interval)
    expect(current()).toBe('Listing 2');
    onOpen.mockClear();
    fireEvent.click(screen.getByRole('button', { name: /Open details:[\s\S]*Listing 2/ }));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen.mock.calls[0][0].id).toBe('P2');
  });

  it('a short drag does nothing', () => {
    const { onOpen } = setup();
    act(() => { swipe(SWIPE_PX - 20); });
    expect(current()).toBe('Listing 1');
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('keeps its position while details are open and after they close, and holds autoplay meanwhile', () => {
    const { rerender, onOpen } = setup();
    act(() => { swipe(-(SWIPE_PX + 10)); });
    expect(current()).toBe('Listing 2');
    rerender(<MobileAdvertStack items={listings(4)} onOpen={onOpen} detailsOpen eyebrow="Featured listings" />);
    expect(document.querySelector('.mad')).toHaveAttribute('data-autoplay', 'off');
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS * 3); });
    expect(current()).toBe('Listing 2');
    rerender(<MobileAdvertStack items={listings(4)} onOpen={onOpen} detailsOpen={false} eyebrow="Featured listings" />);
    expect(current()).toBe('Listing 2');
  });

  it('the pause / play control stops and restarts autoplay', () => {
    setup();
    fireEvent.click(screen.getByRole('button', { name: 'Pause featured listings' }));
    expect(document.querySelector('.mad')).toHaveAttribute('data-autoplay', 'off');
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS * 2); });
    expect(current()).toBe('Listing 1');
    fireEvent.click(screen.getByRole('button', { name: 'Play featured listings' }));
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS); });
    expect(current()).toBe('Listing 2');
  });

  it('holds autoplay while a finger is on the card', () => {
    setup();
    const stage = document.querySelector('.mad__stage') as HTMLElement;
    fireEvent.touchStart(stage, { touches: [{ clientX: 100, clientY: 100 }] });
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS * 2); });
    expect(current()).toBe('Listing 1');
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 100, clientY: 100 }] });
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS); });
    expect(current()).toBe('Listing 2');
  });

  it('prefers-reduced-motion: no autoplay and no leave animation', () => {
    reduce = true;
    stubMatchMedia();
    setup();
    expect(document.querySelector('.mad')).toHaveAttribute('data-autoplay', 'off');
    expect(screen.getByRole('button', { name: 'Play featured listings' })).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(AUTOPLAY_MS * 3); });
    expect(current()).toBe('Listing 1');
    fireEvent.click(screen.getByRole('button', { name: 'Next featured listing' }));
    expect(current()).toBe('Listing 2');
    expect(document.querySelector('.mad__card--leaving')).toBeNull();
  });

  it('off screen: no pending timer at all, and nothing moves', () => {
    setup();
    expect(pendingTimers()).toBe(1);
    act(() => { ioCallback?.([{ isIntersecting: false }]); });
    expect(pendingTimers()).toBe(0);
    expect(document.querySelector('.mad')).toHaveAttribute('data-autoplay', 'off');
    act(() => { ioCallback?.([{ isIntersecting: true }]); });
    expect(pendingTimers()).toBe(1);
  });

  it('hidden tab: no pending timer until the tab is visible again', () => {
    setup();
    act(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(pendingTimers()).toBe(0);
    act(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(pendingTimers()).toBe(1);
  });

  it('a listing whose image the media policy refuses shows the honest unavailable state', () => {
    const items = listings(2);
    (items[0].main_image as { url: string }).url = 'https://images.unsplash.com/photo-1';
    render(<MobileAdvertStack items={items} onOpen={() => undefined} detailsOpen={false} eyebrow="Featured listings" />);
    const card = document.querySelector('.mad__card--current') as HTMLElement;
    expect(card.querySelector('img')).toBeNull();
    expect(card.querySelector('.media-unavailable')).not.toBeNull();
  });

  it('a single listing: no autoplay, no controls, tap still opens', () => {
    const { onOpen } = setup(1);
    expect(screen.queryByRole('button', { name: /featured listings/ })).toBeNull();
    expect(pendingTimers()).toBe(0);
    fireEvent.click(screen.getByRole('button', { name: /Open details/ }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });
});
