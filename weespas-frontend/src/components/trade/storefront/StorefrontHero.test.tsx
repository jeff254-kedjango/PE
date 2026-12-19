// StorefrontHero — the shop's advert space: the slides of a profile answer (defensively parsed), the media
// origin rule (an untrusted URL is dropped), the cross-fade rotation on its timer, the pause control and the
// reduced-motion still.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import StorefrontHero, { IMAGE_MS, MAX_SLIDES, VIDEO_MAX_MS, heroSlidesOf, type HeroSlide } from './StorefrontHero';

const IMG_A: HeroSlide = { kind: 'image', url: '/uploads/trade/images/a.jpg', alt: 'Fresh mangoes' };
const IMG_B: HeroSlide = { kind: 'image', url: '/uploads/trade/images/b.jpg', alt: null };
const VID: HeroSlide = { kind: 'video', url: '/uploads/trade/videos/c.mp4', alt: 'The shop at dawn' };

const slides = () => screen.queryAllByTestId('storefront-hero-slide');
const activeIndex = () => slides().findIndex((s) => s.getAttribute('data-active') === 'true');

function setReducedMotion(reduce: boolean | null) {
  if (reduce === null) {
    // @ts-expect-error — restoring jsdom's absence of matchMedia
    delete window.matchMedia;
    return;
  }
  window.matchMedia = vi.fn((query: string) => ({
    matches: reduce && query.includes('prefers-reduced-motion'),
    media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}

beforeEach(() => {
  // jsdom does not implement media playback.
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(() => Promise.resolve());
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  setReducedMotion(null);
});

describe('heroSlidesOf', () => {
  it('reads image and video slides in order, alt kept only when it is a string', () => {
    expect(heroSlidesOf({ hero_media: [
      { kind: 'image', url: '/uploads/a.jpg', alt: 'A' },
      { kind: 'video', url: '/uploads/b.mp4' },
      { kind: 'image', url: '/uploads/c.jpg', alt: 42 },
    ] }, '/uploads/banner.jpg')).toEqual([
      { kind: 'image', url: '/uploads/a.jpg', alt: 'A' },
      { kind: 'video', url: '/uploads/b.mp4', alt: null },
      { kind: 'image', url: '/uploads/c.jpg', alt: null },
    ]);
  });

  it('drops malformed entries (unknown kind, missing / empty / non-string url, non-objects)', () => {
    expect(heroSlidesOf({ hero_media: [
      null, 'x', 7, [], { kind: 'audio', url: '/uploads/a.mp3' }, { kind: 'image' }, { kind: 'image', url: '' },
      { kind: 'video', url: 12 }, { url: '/uploads/no-kind.jpg' }, { kind: 'image', url: '/uploads/ok.jpg' },
    ] })).toEqual([{ kind: 'image', url: '/uploads/ok.jpg', alt: null }]);
  });

  it(`keeps at most ${MAX_SLIDES} slides`, () => {
    const many = Array.from({ length: 9 }, (_, i) => ({ kind: 'image', url: `/uploads/${i}.jpg` }));
    const out = heroSlidesOf({ hero_media: many });
    expect(out).toHaveLength(MAX_SLIDES);
    expect(out.map((s) => s.url)).toEqual(many.slice(0, MAX_SLIDES).map((s) => s.url));
  });

  it('an older answer (no hero_media), a non-array, or nothing usable: the banner is the single slide', () => {
    const banner = [{ kind: 'image', url: '/uploads/banner.jpg', alt: null }];
    expect(heroSlidesOf({ shop_id: 's' }, '/uploads/banner.jpg')).toEqual(banner);
    expect(heroSlidesOf({ hero_media: 'nope' }, '/uploads/banner.jpg')).toEqual(banner);
    expect(heroSlidesOf({ hero_media: [{ kind: 'x', url: '/u' }] }, '/uploads/banner.jpg')).toEqual(banner);
    expect(heroSlidesOf(undefined, '/uploads/banner.jpg')).toEqual(banner);
    expect(heroSlidesOf(null, '/uploads/banner.jpg')).toEqual(banner);
  });

  it('slides present: the banner is not added; nothing at all: no slide', () => {
    expect(heroSlidesOf({ hero_media: [{ kind: 'image', url: '/uploads/a.jpg' }] }, '/uploads/banner.jpg')).toHaveLength(1);
    expect(heroSlidesOf({ hero_media: [] }, null)).toEqual([]);
    expect(heroSlidesOf(undefined)).toEqual([]);
  });
});

describe('StorefrontHero — rendering', () => {
  it('no slide: a plain tinted band, the identity still laid over it', () => {
    render(<StorefrontHero slides={[]} tint="var(--x)"><h1>Mama Njeri</h1></StorefrontHero>);
    const hero = screen.getByTestId('storefront-hero');
    expect(hero).toHaveClass('st-hero--plain');
    expect(hero.style.getPropertyValue('--st-hero-tint')).toBe('var(--x)');
    expect(slides()).toHaveLength(0);
    expect(screen.getByRole('heading', { name: 'Mama Njeri' })).toBeInTheDocument();
    expect(screen.queryByTestId('storefront-hero-pause')).not.toBeInTheDocument();
  });

  it('one slide: shown, no carousel controls', () => {
    render(<StorefrontHero slides={[IMG_A]} tint="red" />);
    expect(slides()).toHaveLength(1);
    expect(slides()[0]).toHaveAttribute('data-active', 'true');
    expect(screen.getByRole('img', { name: 'Fresh mangoes' })).toHaveAttribute('src', expect.stringContaining('/uploads/trade/images/a.jpg'));
    expect(screen.queryByTestId('storefront-hero-dot')).not.toBeInTheDocument();
    expect(screen.queryByTestId('storefront-hero-pause')).not.toBeInTheDocument();
  });

  it('an untrusted URL is dropped — no element ever points at it', () => {
    const { container } = render(
      <StorefrontHero tint="red" slides={[
        { kind: 'image', url: 'https://evil.example.com/track.png', alt: 'evil' },
        IMG_A,
        { kind: 'video', url: 'javascript:alert(1)', alt: 'bad video' },
        { kind: 'video', url: 'https://evil.example.com/v.mp4', alt: 'bad video 2' },
      ]} />,
    );
    expect(slides()).toHaveLength(1);
    expect(container.innerHTML).not.toContain('evil.example.com');
    expect(container.innerHTML).not.toContain('javascript:');
    expect(container.querySelector('video')).toBeNull();
  });

  it('a video slide plays muted and inline from a trusted src', () => {
    render(<StorefrontHero slides={[IMG_A, VID]} tint="red" />);
    expect(slides().map((s) => s.getAttribute('data-kind'))).toEqual(['image', 'video']);
    const video = document.querySelector('video')!;
    expect(video).not.toBeNull();
    expect(video.getAttribute('src')).toContain('/uploads/trade/videos/c.mp4');
    expect(video.muted).toBe(true);
    expect(video).toHaveAttribute('playsinline');
    expect(video).toHaveAttribute('aria-label', 'The shop at dawn');
  });
});

describe('StorefrontHero — rotation', () => {
  it(`advances every IMAGE_MS (${IMAGE_MS} ms) and wraps around`, () => {
    vi.useFakeTimers();
    render(<StorefrontHero slides={[IMG_A, IMG_B, { ...IMG_A, url: '/uploads/c.jpg' }]} tint="red" />);
    expect(activeIndex()).toBe(0);
    act(() => { vi.advanceTimersByTime(IMAGE_MS - 1); });
    expect(activeIndex()).toBe(0);
    act(() => { vi.advanceTimersByTime(1); });
    expect(activeIndex()).toBe(1);
    act(() => { vi.advanceTimersByTime(IMAGE_MS); });
    expect(activeIndex()).toBe(2);
    act(() => { vi.advanceTimersByTime(IMAGE_MS); });
    expect(activeIndex()).toBe(0);
    const dots = screen.getAllByTestId('storefront-hero-dot');
    expect(dots.map((d) => d.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false']);
  });

  it('a video slide holds for up to VIDEO_MAX_MS, not IMAGE_MS', () => {
    vi.useFakeTimers();
    render(<StorefrontHero slides={[VID, IMG_A]} tint="red" />);
    expect(activeIndex()).toBe(0);
    act(() => { vi.advanceTimersByTime(IMAGE_MS); });
    expect(activeIndex()).toBe(0);
    act(() => { vi.advanceTimersByTime(VIDEO_MAX_MS - IMAGE_MS); });
    expect(activeIndex()).toBe(1);
  });

  it('a video hands over when it ends', () => {
    vi.useFakeTimers();
    render(<StorefrontHero slides={[VID, IMG_A]} tint="red" />);
    fireEvent.ended(document.querySelector('video')!);
    expect(activeIndex()).toBe(1);
  });

  it('the pause button stops the rotation; pressing it again resumes', () => {
    vi.useFakeTimers();
    render(<StorefrontHero slides={[IMG_A, IMG_B]} tint="red" />);
    const pause = screen.getByTestId('storefront-hero-pause');
    expect(pause).toHaveAttribute('aria-pressed', 'false');
    expect(pause).toHaveAccessibleName('Pause the showcase');
    fireEvent.click(pause);
    expect(pause).toHaveAttribute('aria-pressed', 'true');
    expect(pause).toHaveAccessibleName('Play the showcase');
    act(() => { vi.advanceTimersByTime(IMAGE_MS * 5); });
    expect(activeIndex()).toBe(0);
    fireEvent.click(pause);
    act(() => { vi.advanceTimersByTime(IMAGE_MS); });
    expect(activeIndex()).toBe(1);
  });

  it('a dot chooses its slide', () => {
    render(<StorefrontHero slides={[IMG_A, IMG_B, VID]} tint="red" />);
    const dots = screen.getAllByTestId('storefront-hero-dot');
    expect(dots[2]).toHaveAccessibleName('Slide 3 (video)');
    fireEvent.click(dots[1]);
    expect(activeIndex()).toBe(1);
  });

  it('the pointer over the hero holds the slide', () => {
    vi.useFakeTimers();
    render(<StorefrontHero slides={[IMG_A, IMG_B]} tint="red" />);
    fireEvent.pointerEnter(screen.getByTestId('storefront-hero'));
    act(() => { vi.advanceTimersByTime(IMAGE_MS * 3); });
    expect(activeIndex()).toBe(0);
    fireEvent.pointerLeave(screen.getByTestId('storefront-hero'));
    act(() => { vi.advanceTimersByTime(IMAGE_MS); });
    expect(activeIndex()).toBe(1);
  });

  it('prefers-reduced-motion: the first slide is shown still — no rotation, no pause control, no video played', () => {
    setReducedMotion(true);
    vi.useFakeTimers();
    const play = vi.mocked(HTMLMediaElement.prototype.play);
    render(<StorefrontHero slides={[VID, IMG_A, IMG_B]} tint="red" />);
    expect(activeIndex()).toBe(0);
    act(() => { vi.advanceTimersByTime(VIDEO_MAX_MS * 3); });
    expect(activeIndex()).toBe(0);
    expect(screen.queryByTestId('storefront-hero-pause')).not.toBeInTheDocument();
    expect(play).not.toHaveBeenCalled();
  });
});
