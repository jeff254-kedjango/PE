// The router behaviour the application's routing relies on, pinned against the installed
// react-router. Written for the 6 → 7 upgrade: every assertion here held on 6.30.3 and holds on
// 7.18.7, except the one marked GHSA-x8j4-g9rr-8j87, which 6.30.3 fails (that is the advisory).
//
// App.tsx is declarative-mode routing (<BrowserRouter> + <Routes>): no data router, no loaders,
// no redirect(). These tests use the same route shapes as App.tsx and the pages:
//   * the catch-all `*` → <Navigate to="/" replace />;
//   * `/properties/:id` is the home element, read with useMatch (query string ignored);
//   * `/shop/:key` with an "@handle" key, and the canonical <Navigate … replace /> redirect;
//   * setSearchParams(…, { replace: true }) keeps the pathname (hooks/useFilterParams.ts);
//   * useNavigate('/') after sign-in (hooks/useAfterAuthRedirect.ts).
import { describe, it, expect } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import {
  MemoryRouter, Routes, Route, Navigate, Link, useLocation, useMatch, useNavigate, useParams, useSearchParams,
} from 'react-router';

let nav: ReturnType<typeof useNavigate>;
let setParams: ReturnType<typeof useSearchParams>[1];

function Probe({ name }: { name: string }) {
  const location = useLocation();
  const params = useParams();
  const deepLink = useMatch('/properties/:id');
  nav = useNavigate();
  [, setParams] = useSearchParams();
  return (
    <div>
      <span data-testid="route">{name}</span>
      <span data-testid="url">{location.pathname + location.search + location.hash}</span>
      <span data-testid="params">{JSON.stringify(params)}</span>
      <span data-testid="deep-link">{deepLink?.params.id ?? 'none'}</span>
    </div>
  );
}

function ShopRedirect() {
  const { key = '' } = useParams<{ key: string }>();
  if (key.startsWith('@')) return <Probe name="shop" />;
  return <Navigate to={`/shop/@${encodeURIComponent('mama mboga')}`} replace />;
}

function renderAt(...entries: string[]) {
  return render(
    <MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}>
      <Routes>
        <Route path="/" element={<Probe name="home" />} />
        <Route path="/properties/:id" element={<Probe name="home" />} />
        <Route path="/login" element={<Probe name="login" />} />
        <Route path="/agents" element={<Probe name="agents" />} />
        <Route path="/agents/:agentId" element={<Probe name="agent" />} />
        <Route path="/trade/sellers/:sellerId" element={<Probe name="trade" />} />
        <Route path="/shop/:key" element={<ShopRedirect />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </MemoryRouter>,
  );
}

const route = () => screen.getByTestId('route').textContent;
const url = () => screen.getByTestId('url').textContent;
const params = () => JSON.parse(screen.getByTestId('params').textContent ?? '{}');

describe('route matching', () => {
  it('matches each static and parameterised route, with or without a trailing slash', () => {
    for (const [path, name] of [
      ['/', 'home'], ['/login', 'login'], ['/login/', 'login'], ['/agents', 'agents'], ['/agents/', 'agents'],
      ['/agents/a-17', 'agent'], ['/agents/a-17/', 'agent'], ['/trade/sellers/s-9', 'trade'],
    ] as const) {
      const { unmount } = renderAt(path);
      expect(route(), path).toBe(name);
      unmount();
    }
  });

  it('decodes a route parameter once', () => {
    renderAt('/agents/jane%20doe%2Fkiambu');
    expect(params()).toEqual({ agentId: 'jane doe/kiambu' });
  });

  it('sends an unknown path — however deep, however odd — to the home page, replacing the entry', () => {
    for (const path of ['/nope', '/agents/a/b/c', '/properties', '/shop', '/LOGIN/x', '/a//b', '/%2e%2e/admin']) {
      const { unmount } = renderAt('/login', path);
      expect(route(), path).toBe('home');
      expect(url(), path).toBe('/');
      // `replace`: back goes to where the visitor came from, not round the redirect again.
      act(() => { void nav(-1); });
      expect(url(), path).toBe('/login');
      unmount();
    }
  });

  it('stays responsive on a long run of slashes (GHSA-x8j4-g9rr-8j87: trailing-slash matching)', () => {
    const started = performance.now();
    renderAt(`/agents/${'/'.repeat(20_000)}x`);
    expect(route()).toBe('home'); // not a route: the catch-all
    expect(performance.now() - started).toBeLessThan(2_000);
  });
});

describe('the property deep link', () => {
  it('is the home element, and useMatch reads the id whatever the query string', () => {
    renderAt('/properties/prop-42?confirm=1');
    expect(route()).toBe('home');
    expect(screen.getByTestId('deep-link').textContent).toBe('prop-42');
    expect(url()).toBe('/properties/prop-42?confirm=1');
  });

  it('does not match on any other page', () => {
    renderAt('/agents');
    expect(screen.getByTestId('deep-link').textContent).toBe('none');
  });

  it('closing it navigates to /, as a new history entry', () => {
    renderAt('/properties/prop-42?confirm=1');
    act(() => { void nav('/'); });
    expect(url()).toBe('/');
    expect(screen.getByTestId('deep-link').textContent).toBe('none');
    act(() => { void nav(-1); });
    expect(url()).toBe('/properties/prop-42?confirm=1');
  });
});

describe('the shop route', () => {
  it('keeps an @handle key as it is', () => {
    renderAt('/shop/@mama-mboga');
    expect(route()).toBe('shop');
    expect(params()).toEqual({ key: '@mama-mboga' });
  });

  it('redirects a legacy key to the canonical, encoded handle URL — replacing the entry', () => {
    renderAt('/agents', '/shop/seller-123');
    expect(route()).toBe('shop');
    expect(url()).toBe('/shop/@mama%20mboga');
    expect(params()).toEqual({ key: '@mama mboga' });
    act(() => { void nav(-1); });
    expect(url()).toBe('/agents');
  });
});

describe('search parameters', () => {
  it('setSearchParams with replace keeps the pathname and adds no history entry', () => {
    renderAt('/login', '/properties/prop-42?confirm=1');
    act(() => { setParams(new URLSearchParams({ confirm: '1', q: 'two bedroom' }), { replace: true }); });
    expect(url()).toBe('/properties/prop-42?confirm=1&q=two+bedroom');
    expect(screen.getByTestId('deep-link').textContent).toBe('prop-42');
    act(() => { void nav(-1); });
    expect(url()).toBe('/login');
  });
});

describe('links', () => {
  it('render the href they were given, and an encoded `next` survives', () => {
    render(
      <MemoryRouter initialEntries={['/markets/s-1']}>
        <Link to={`/login?next=markets/${encodeURIComponent('s 1/x')}`}>Sign in</Link>
        <Link to="/agents/a-17">Agent</Link>
      </MemoryRouter>,
    );
    expect(screen.getByRole('link', { name: 'Sign in' }).getAttribute('href')).toBe('/login?next=markets/s%201%2Fx');
    expect(screen.getByRole('link', { name: 'Agent' }).getAttribute('href')).toBe('/agents/a-17');
  });
});
