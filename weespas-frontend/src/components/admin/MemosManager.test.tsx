import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ToastProvider } from '../../context/ToastContext';
import MemosManager, { isAllowedMemoLink } from './MemosManager';

vi.mock('../../api/memos', () => ({
  createMemo: vi.fn(),
  listAllMemos: vi.fn(),
  withdrawMemo: vi.fn(),
}));

import { createMemo, listAllMemos, withdrawMemo, type AdminMemo } from '../../api/memos';

const mockCreate = vi.mocked(createMemo);
const mockList = vi.mocked(listAllMemos);
const mockWithdraw = vi.mocked(withdrawMemo);

const adminMemo = (over: Partial<AdminMemo> = {}): AdminMemo => ({
  id: 'M1', title: 'Maintenance tonight', body: 'b', severity: 'important', placement: 'workspace',
  link_url: null, link_label: null, starts_at: '2026-12-19T08:00:00Z', ends_at: null,
  created_by: 'staff-1', created_at: '2026-12-19T08:00:00Z', withdrawn_at: null, status: 'active', ...over,
});

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemosManager token="tok" />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const field = (label: RegExp) => screen.getByLabelText(label) as HTMLInputElement;

beforeEach(() => {
  mockList.mockResolvedValue([]);
  mockCreate.mockResolvedValue(adminMemo());
  mockWithdraw.mockResolvedValue(adminMemo({ status: 'withdrawn' }));
});
afterEach(() => { vi.clearAllMocks(); });

describe('isAllowedMemoLink', () => {
  it.each([
    ['/shops/1/operations', true], ['https://weespas.example/help', true],
    ['//evil.example', false], ['http://x.example', false], ['javascript:alert(1)', false],
    ['relative', false], ['/with space', false],
  ])('%s → %s', (url, ok) => expect(isAllowedMemoLink(url)).toBe(ok));
});

describe('MemosManager', () => {
  it('lists memos with their state and withdraws an active one', async () => {
    mockList.mockResolvedValue([
      adminMemo(),
      adminMemo({ id: 'M2', title: 'Old news', status: 'withdrawn', withdrawn_at: '2026-12-19T09:00:00Z' }),
    ]);
    renderPanel();
    expect(await screen.findByText('Maintenance tonight')).toBeInTheDocument();
    expect(screen.getByText(/Active · important · Business workspace/)).toBeInTheDocument();
    expect(screen.getByText(/Withdrawn · important/)).toBeInTheDocument();
    // only the active memo can be withdrawn
    expect(screen.queryByRole('button', { name: 'Withdraw Old news' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Withdraw Maintenance tonight' }));
    await waitFor(() => expect(mockWithdraw).toHaveBeenCalledWith('tok', 'M1'));
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
  });

  it('sends a memo with every field', async () => {
    renderPanel();
    fireEvent.change(field(/^Title/), { target: { value: '  Card payments paused ' } });
    fireEvent.change(field(/^Message/), { target: { value: 'Between 01:00 and 02:00.' } });
    fireEvent.change(field(/^Severity/), { target: { value: 'critical' } });
    fireEvent.change(field(/^Show/), { target: { value: 'workspace' } });
    fireEvent.change(field(/^Link \(optional\)/), { target: { value: '/help/payments' } });
    fireEvent.change(field(/^Link label/), { target: { value: 'Details' } });
    fireEvent.change(field(/^Starts/), { target: { value: '2030-01-01T10:00' } });
    fireEvent.change(field(/^Ends/), { target: { value: '2030-01-01T12:00' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send memo' }));
    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1));
    expect(mockCreate).toHaveBeenCalledWith('tok', {
      title: 'Card payments paused',
      body: 'Between 01:00 and 02:00.',
      severity: 'critical',
      placement: 'workspace',
      link_url: '/help/payments',
      link_label: 'Details',
      starts_at: new Date('2030-01-01T10:00').toISOString(),
      ends_at: new Date('2030-01-01T12:00').toISOString(),
    });
    await waitFor(() => expect(field(/^Title/).value).toBe(''));
  });

  it('defaults: everywhere, info, no link, no window', async () => {
    renderPanel();
    fireEvent.change(field(/^Title/), { target: { value: 'Hello' } });
    fireEvent.change(field(/^Message/), { target: { value: 'World' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send memo' }));
    await waitFor(() => expect(mockCreate).toHaveBeenCalledWith('tok', {
      title: 'Hello', body: 'World', severity: 'info', placement: 'everywhere',
      link_url: null, link_label: null, starts_at: null, ends_at: null,
    }));
  });

  it.each([
    [{}, 'A title is required.'],
    [{ title: 'T' }, 'A message is required.'],
    [{ title: 'T', body: 'B', link: 'http://insecure.example' }, 'The link must be a path starting with "/" or an https:// address.'],
    [{ title: 'T', body: 'B', label: 'Open' }, 'A link label needs a link.'],
    [{ title: 'T', body: 'B', start: '2030-01-02T10:00', end: '2030-01-01T10:00' }, 'The end must be later than the start.'],
  ])('refuses an invalid memo before sending it (%o)', async (input, message) => {
    renderPanel();
    const v = input as Record<string, string>;
    if (v.title) fireEvent.change(field(/^Title/), { target: { value: v.title } });
    if (v.body) fireEvent.change(field(/^Message/), { target: { value: v.body } });
    if (v.link) fireEvent.change(field(/^Link \(optional\)/), { target: { value: v.link } });
    if (v.label) fireEvent.change(field(/^Link label/), { target: { value: v.label } });
    if (v.start) fireEvent.change(field(/^Starts/), { target: { value: v.start } });
    if (v.end) fireEvent.change(field(/^Ends/), { target: { value: v.end } });
    fireEvent.click(screen.getByRole('button', { name: 'Send memo' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(mockCreate).not.toHaveBeenCalled();
  });

  it('shows the server refusal', async () => {
    mockCreate.mockRejectedValue(new Error('Request failed: 422'));
    renderPanel();
    fireEvent.change(field(/^Title/), { target: { value: 'T' } });
    fireEvent.change(field(/^Message/), { target: { value: 'B' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send memo' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not send this memo');
  });
});
