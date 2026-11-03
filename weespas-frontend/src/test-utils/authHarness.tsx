// Test harness for the authentication screens: the REAL AuthProvider, router, query client and
// toast provider around the component under test, with only `fetch` replaced. Tests therefore
// exercise page + context + error parsing together, and assert on what a person would see.
import React from 'react';
import { render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { vi } from 'vitest';
import { AuthProvider } from '../context/AuthContext';
import { ToastProvider } from '../context/ToastContext';

export interface FakeReply {
  status?: number;
  body?: unknown;
  headers?: Record<string, string>;
}

export interface RecordedCall {
  method: string;
  path: string;
  body: any;
  headers: Record<string, string>;
}

type Handler = (call: RecordedCall) => FakeReply | Promise<FakeReply>;

/** Replace global fetch with a router keyed by "METHOD /path" (path is relative to /api/v1). */
export function mockApi(handlers: Record<string, Handler>) {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    const path = url.replace(/^https?:\/\/[^/]+/, '').replace(/^\/api\/v1/, '');
    const method = (init?.method ?? 'GET').toUpperCase();
    const call: RecordedCall = {
      method,
      path,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
      headers: (init?.headers ?? {}) as Record<string, string>,
    };
    calls.push(call);
    const handler = handlers[`${method} ${path}`];
    if (!handler) {
      throw new TypeError(`Failed to fetch (no handler for ${method} ${path})`);
    }
    const reply = await handler(call);
    const status = reply.status ?? 200;
    return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), {
      status,
      headers: { 'Content-Type': 'application/json', ...(reply.headers ?? {}) },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return {
    calls,
    fetchMock,
    callsTo: (key: string) => calls.filter((c) => `${c.method} ${c.path}` === key),
  };
}

/** A promise the test resolves by hand — for holding a request "in flight". */
export function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

const LocationProbe: React.FC = () => {
  const location = useLocation();
  return <div data-testid="location">{location.pathname + location.search}</div>;
};

export function renderWithAuth(
  ui: React.ReactElement,
  { route = '/', path = '*', extraRoutes }: { route?: string; path?: string; extraRoutes?: React.ReactNode } = {},
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        <AuthProvider>
          <ToastProvider>
            <Routes>
              <Route path={path} element={ui} />
              {extraRoutes}
            </Routes>
            <LocationProbe />
          </ToastProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

export const VERIFIED_USER = {
  id: 'u-1',
  name: 'Amina Otieno',
  email: 'amina@example.com',
  phone: '+254712345678',
  role: 'user',
  roles: ['user'],
  phone_verified: true,
  created_at: '2026-01-01T00:00:00Z',
};

export const CODE_SENT = {
  otp_sent: true,
  message: "If that number has a Weespas account, we've sent it a 6-digit code.",
  expires_in: 300,
  resend_after: 60,
};

export function rateLimited(reason: string, retryAfter: number, message: string): FakeReply {
  return {
    status: 429,
    headers: { 'Retry-After': String(retryAfter) },
    body: { detail: { code: 'rate_limited', reason, retry_after: retryAfter, message } },
  };
}
