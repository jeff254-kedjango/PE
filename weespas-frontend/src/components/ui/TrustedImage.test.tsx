// TrustedImage is the application's only <img>: whatever URL it is given, the browser is only
// ever asked to load one that is on an origin this application serves media from.
import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render } from '@testing-library/react';
import TrustedImage from './TrustedImage';
import { API_BASE_URL } from '../../api/config';
import { UNSAFE_URLS } from '../../test-utils/xssPayloads';

const BACKEND = new URL(API_BASE_URL, window.location.href).origin;
const PAGE = window.location.origin;

const UNTRUSTED: ReadonlyArray<readonly [label: string, url: string]> = [
  ['an external https host', 'https://tracker.evil.example/pixel.png'],
  ['an external http host', 'http://tracker.evil.example/pixel.png'],
  ['a protocol-relative external host', '//tracker.evil.example/pixel.png'],
  ['the backend host as a subdomain label', `${BACKEND}.evil.example/uploads/a.webp`],
  ['the backend host as a path segment', `https://evil.example/${new URL(BACKEND).host}/a.webp`],
  ['the backend host as a user name', `https://${new URL(BACKEND).host}@evil.example/a.webp`],
  ['credentials on the backend', `${BACKEND.replace('://', '://user:pw@')}/uploads/a.webp`],
  ['the seed data\'s image host', 'https://images.unsplash.com/photo-1?w=500'],
  ['a data: image', 'data:image/png;base64,iVBORw0KGgo='],
  ['a blob: URL', 'blob:https://evil.example/1234'],
  ['a javascript: URL', 'javascript:window.__xss=1'],
  ['a file: URL', 'file:///etc/passwd'],
  ['a malformed URL', 'https://'],
];

afterEach(cleanup);

describe('TrustedImage', () => {
  it('renders a relative upload path against the backend, with no referrer', () => {
    const { container } = render(<TrustedImage src="/uploads/images/a.webp" alt="A flat" className="x" loading="lazy" />);
    const img = container.querySelector('img')!;
    expect(img.getAttribute('src')).toBe(`${BACKEND}/uploads/images/a.webp`);
    expect(img.getAttribute('referrerpolicy')).toBe('no-referrer');
    expect(img.getAttribute('alt')).toBe('A flat');
    expect(img.className).toBe('x');
    expect(img.getAttribute('loading')).toBe('lazy');
    expect(img.hasAttribute('srcset')).toBe(false);
  });

  it('renders absolute URLs on the backend and on the page\'s own origin', () => {
    const { container } = render(
      <>
        <TrustedImage src={`${BACKEND}/uploads/a.webp`} alt="" />
        <TrustedImage src={`${PAGE}/assets/logo.png`} alt="" />
      </>,
    );
    expect(Array.from(container.querySelectorAll('img')).map((i) => i.getAttribute('src'))).toEqual([
      `${BACKEND}/uploads/a.webp`,
      `${PAGE}/assets/logo.png`,
    ]);
  });

  it.each(UNTRUSTED)('%s: renders the fallback and nothing that could request it', (_label, url) => {
    const { container } = render(
      <div>
        <TrustedImage src={url} alt="x" fallback={<span data-testid="fallback">F</span>} />
      </div>,
    );
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('[data-testid="fallback"]')).not.toBeNull();
    expect(container.innerHTML).not.toContain('evil.example');
    expect(container.innerHTML).not.toContain('unsplash');
    expect(container.querySelectorAll('[src], [srcset], [style], [href]').length).toBe(0);
  });

  it.each(UNSAFE_URLS)('never renders an off-origin or non-http(s) src for %j', (url) => {
    const { container } = render(<TrustedImage src={url} alt="" />);
    for (const img of Array.from(container.querySelectorAll('img'))) {
      const parsed = new URL(img.getAttribute('src')!);
      expect(['http:', 'https:']).toContain(parsed.protocol);
      expect([BACKEND, PAGE]).toContain(parsed.origin);
      expect(Array.from(img.attributes).map((a) => a.name).sort()).toEqual(['alt', 'referrerpolicy', 'src']);
    }
  });

  it.each([null, undefined, '', '   ', 0, 42, {}, [], { toString: () => '/uploads/a.webp' }])(
    'renders the fallback (default: nothing) for the non-URL value %j',
    (value) => {
      const { container } = render(<div><TrustedImage src={value} alt="" /></div>);
      expect(container.firstElementChild!.childNodes.length).toBe(0);
      cleanup();
      const withFallback = render(<TrustedImage src={value} alt="" fallback={<i>none</i>} />);
      expect(withFallback.container.innerHTML).toBe('<i>none</i>');
    },
  );

  it('checks every srcSet candidate on its own and drops the refused ones', () => {
    const { container } = render(
      <TrustedImage
        src="/uploads/full.webp"
        alt=""
        sizes="100vw"
        srcSet={[
          { src: '/uploads/thumb.webp', descriptor: '200w' },
          { src: 'https://tracker.evil.example/600.png', descriptor: '600w' },
          { src: '//tracker.evil.example/800.png', descriptor: '800w' },
          { src: '/uploads/full.webp', descriptor: '1200w' },
          { src: '/uploads/odd.webp', descriptor: '1x, https://tracker.evil.example/x.png 2x' },
          { src: 'data:image/png;base64,AAAA', descriptor: '3x' },
        ]}
      />,
    );
    const img = container.querySelector('img')!;
    expect(img.getAttribute('srcset')).toBe(`${BACKEND}/uploads/thumb.webp 200w, ${BACKEND}/uploads/full.webp 1200w`);
    expect(img.getAttribute('sizes')).toBe('100vw');
    expect(container.innerHTML).not.toContain('evil.example');
  });

  it('renders no srcset at all when every candidate is refused, and no image when src is refused', () => {
    const only = render(<TrustedImage src="/uploads/a.webp" alt="" srcSet={[{ src: 'https://evil.example/a.png', descriptor: '2x' }]} />);
    expect(only.container.querySelector('img')!.hasAttribute('srcset')).toBe(false);
    cleanup();
    const none = render(<TrustedImage src="https://evil.example/a.png" alt="" srcSet={[{ src: '/uploads/a.webp', descriptor: '2x' }]} />);
    expect(none.container.querySelector('img')).toBeNull();
  });

  it('accepts a blob: preview only where localPreview is set', () => {
    const blob = 'blob:http://localhost:3000/4f1c-22';
    expect(render(<TrustedImage src={blob} alt="" />).container.querySelector('img')).toBeNull();
    cleanup();
    const preview = render(<TrustedImage src={blob} localPreview alt="Preview 1" />);
    expect(preview.container.querySelector('img')!.getAttribute('src')).toBe(blob);
    cleanup();
    // localPreview widens the rule by blob: only — it is not a way to load anything else.
    for (const [, url] of UNTRUSTED.filter(([label]) => label !== 'a blob: URL')) {
      const { container } = render(<TrustedImage src={url} localPreview alt="" />);
      expect(container.querySelector('img'), url).toBeNull();
      cleanup();
    }
    // …and it still shows a normal upload (the avatar editor shows either).
    const upload = render(<TrustedImage src="/uploads/avatars/u.webp" localPreview alt="" />);
    expect(upload.container.querySelector('img')!.getAttribute('src')).toBe(`${BACKEND}/uploads/avatars/u.webp`);
  });

  it('passes handlers, data attributes and a ref through to the <img>', () => {
    const onLoad = vi.fn();
    const onError = vi.fn();
    const ref = React.createRef<HTMLImageElement>();
    const { container } = render(
      <TrustedImage ref={ref} src="/uploads/a.webp" alt="" data-testid="pic" aria-hidden="true" draggable={false} onLoad={onLoad} onError={onError} />,
    );
    const img = container.querySelector('img')!;
    expect(ref.current).toBe(img);
    expect(img.getAttribute('data-testid')).toBe('pic');
    expect(img.getAttribute('aria-hidden')).toBe('true');
    fireEvent.load(img);
    fireEvent.error(img);
    expect(onLoad).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it('cannot be handed a raw src or srcSet string through spread props', () => {
    const hostile = { src: 'https://evil.example/a.png', srcSet: 'https://evil.example/b.png 2x' } as unknown as { src: string };
    const { container } = render(<TrustedImage alt="" {...hostile} />);
    expect(container.innerHTML).not.toContain('evil.example');
    cleanup();
    // A trusted src with a raw srcset STRING: the image renders, the string is ignored.
    const mixed = { src: '/uploads/a.webp', srcSet: 'https://evil.example/b.png 2x' } as unknown as { src: string };
    const second = render(<TrustedImage alt="" {...mixed} />);
    expect(second.container.querySelector('img')!.hasAttribute('srcset')).toBe(false);
    expect(second.container.innerHTML).not.toContain('evil.example');
  });
});
