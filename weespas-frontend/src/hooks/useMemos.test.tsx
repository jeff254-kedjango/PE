import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const auth = vi.hoisted(() => ({ token: 'tok' as string | null, isAuthenticated: true }));
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ token: auth.token, isAuthenticated: auth.isAuthenticated }),
}));
vi.mock('../api/memos', () => ({
  listMemos: vi.fn(),
  dismissMemo: vi.fn(),
}));

import { dismissMemo, listMemos, type Memo } from '../api/memos';
import { MEMOS_REFETCH_MS, useMemos } from './useMemos';

const mockList = vi.mocked(listMemos);
const mockDismiss = vi.mocked(dismissMemo);

const memo = (id: string, placement: Memo['placement'] = 'everywhere'): Memo => ({
  id, title: `Memo ${id}`, body: 'b', severity: 'info', placement,
  link_url: null, link_label: null, starts_at: '2026-12-19T00:00:00Z', ends_at: null,
});

function setup(placement: Memo['placement'] = 'everywhere') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  return { qc, ...renderHook(() => useMemos(placement), { wrapper }) };
}

beforeEach(() => {
  vi.resetAllMocks();
  auth.token = 'tok';
  auth.isAuthenticated = true;
});

describe('useMemos', () => {
  it('loads the active memos for the placement', async () => {
    mockList.mockResolvedValue([memo('A', 'workspace')]);
    const { result } = setup('workspace');
    expect(result.current.isLoading).toBe(true);
    await waitFor(() => expect(result.current.memos.map((m) => m.id)).toEqual(['A']));
    expect(result.current.isLoading).toBe(false);
    expect(mockList).toHaveBeenCalledWith('tok', 'workspace');
  });

  it('is disabled while signed out', async () => {
    auth.token = null;
    auth.isAuthenticated = false;
    const { result } = setup();
    expect(result.current.memos).toEqual([]);
    expect(result.current.isLoading).toBe(false);
    act(() => result.current.dismiss('A'));
    expect(mockList).not.toHaveBeenCalled();
    expect(mockDismiss).not.toHaveBeenCalled();
  });

  it('removes a dismissed memo at once (optimistic) and tells the server', async () => {
    mockList.mockResolvedValue([memo('A'), memo('B')]);
    let resolve: () => void = () => {};
    mockDismiss.mockImplementation(() => new Promise<void>((r) => { resolve = r; }));
    const { result } = setup();
    await waitFor(() => expect(result.current.memos).toHaveLength(2));
    act(() => result.current.dismiss('A'));
    await waitFor(() => expect(result.current.memos.map((m) => m.id)).toEqual(['B']));
    expect(mockDismiss).toHaveBeenCalledWith('tok', 'A');
    await act(async () => { resolve(); });
    expect(result.current.memos.map((m) => m.id)).toEqual(['B']);
  });

  it('brings the memo back when the dismiss fails', async () => {
    mockList.mockResolvedValue([memo('A'), memo('B')]);
    mockDismiss.mockRejectedValue(new Error('Request failed: 503'));
    const { result } = setup();
    await waitFor(() => expect(result.current.memos).toHaveLength(2));
    act(() => result.current.dismiss('A'));
    await waitFor(() => expect(mockDismiss).toHaveBeenCalled());
    await waitFor(() => expect(result.current.memos.map((m) => m.id)).toEqual(['A', 'B']));
  });

  it('refetches every 5 minutes', async () => {
    expect(MEMOS_REFETCH_MS).toBe(300_000);
    mockList.mockResolvedValue([]);
    const { qc } = setup();
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(1));
    const q = qc.getQueryCache().find({ queryKey: ['memos', 'everywhere'] });
    expect((q?.options as { refetchInterval?: number }).refetchInterval).toBe(300_000);
  });
});
