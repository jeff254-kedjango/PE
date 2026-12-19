import { describe, it, expect, vi, afterEach } from 'vitest';
import { createMemo, dismissMemo, listAllMemos, listMemos, withdrawMemo } from './memos';

function mockFetch(status: number, body: unknown) {
  return vi.fn().mockResolvedValue({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    statusText: String(status),
  } as Response);
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('memos api', () => {
  it('listMemos GETs /memos?placement=… with the bearer token', async () => {
    const f = mockFetch(200, [{ id: 'M1', title: 'T' }]);
    vi.stubGlobal('fetch', f);
    const res = await listMemos('tok', 'workspace');
    expect(res[0].id).toBe('M1');
    const [url, init] = f.mock.calls[0];
    expect(String(url)).toMatch(/\/memos\?placement=workspace$/);
    expect((init as RequestInit).headers).toMatchObject({ Authorization: 'Bearer tok' });
    expect((init as RequestInit).method ?? 'GET').toBe('GET');
  });

  it('dismissMemo POSTs /memos/{id}/dismiss and accepts 204', async () => {
    const f = mockFetch(204, null);
    vi.stubGlobal('fetch', f);
    await expect(dismissMemo('tok', 'a/b')).resolves.toBeUndefined();
    const [url, init] = f.mock.calls[0];
    expect(String(url)).toContain('/memos/a%2Fb/dismiss');
    expect((init as RequestInit).method).toBe('POST');
    expect((init as RequestInit).headers).toMatchObject({ Authorization: 'Bearer tok' });
  });

  it('dismissMemo throws on a refusal', async () => {
    vi.stubGlobal('fetch', mockFetch(404, { detail: 'Memo not found' }));
    await expect(dismissMemo('tok', 'x')).rejects.toThrow(/404/);
  });

  it('createMemo POSTs JSON to /admin/memos', async () => {
    const f = mockFetch(201, { id: 'M2', status: 'active' });
    vi.stubGlobal('fetch', f);
    const payload = { title: 'T', body: 'B', severity: 'critical' as const, placement: 'workspace' as const };
    const res = await createMemo('tok', payload);
    expect(res.id).toBe('M2');
    const [url, init] = f.mock.calls[0];
    expect(String(url)).toMatch(/\/admin\/memos$/);
    expect((init as RequestInit).method).toBe('POST');
    expect((init as RequestInit).headers).toMatchObject({ Authorization: 'Bearer tok', 'Content-Type': 'application/json' });
    expect(JSON.parse((init as RequestInit).body as string)).toEqual(payload);
  });

  it('listAllMemos GETs /admin/memos; withdrawMemo POSTs /admin/memos/{id}/withdraw', async () => {
    const f = mockFetch(200, []);
    vi.stubGlobal('fetch', f);
    await listAllMemos('tok');
    expect(String(f.mock.calls[0][0])).toMatch(/\/admin\/memos$/);
    await withdrawMemo('tok', 'M3');
    expect(String(f.mock.calls[1][0])).toMatch(/\/admin\/memos\/M3\/withdraw$/);
    expect((f.mock.calls[1][1] as RequestInit).method).toBe('POST');
  });
});
