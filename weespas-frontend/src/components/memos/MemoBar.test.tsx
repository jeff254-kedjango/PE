// MemoBar — Weespas memos as open items until the reader closes them. The data comes from useMemos (mocked
// here; the hook has its own tests): the bar renders what it returns, Close asks the hook to dismiss, a link is
// followed only when it is an in-app path or https, and a critical memo is announced as an alert.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';

vi.mock('../../hooks/useMemos', () => ({ useMemos: vi.fn() }));

import { useMemos } from '../../hooks/useMemos';
import type { Memo } from '../../api/memos';
import MemoBar from './MemoBar';

const mockUseMemos = vi.mocked(useMemos);
const dismiss = vi.fn();

function memo(over: Partial<Memo> = {}): Memo {
  return {
    id: 'memo-1', title: 'Stock-take on Friday', body: 'Count the shelves before 10:00.', severity: 'info',
    placement: 'workspace', link_url: null, link_label: null, starts_at: '2026-12-18T00:00:00Z', ends_at: null, ...over,
  };
}

function given(memos: Memo[]) {
  mockUseMemos.mockReturnValue({ memos, dismiss, isLoading: false });
}

function renderBar(placement: 'workspace' | 'everywhere' = 'workspace') {
  return render(<MemoryRouter><MemoBar placement={placement} /></MemoryRouter>);
}

const memoById = (id: string) => {
  const found = screen.getAllByTestId('memo').find((m) => m.getAttribute('data-memo-id') === id);
  if (!found) throw new Error(`no memo ${id}`);
  return found;
};

beforeEach(() => {
  vi.resetAllMocks();
  given([]);
});

describe('MemoBar', () => {
  it('asks for the memos of its own placement', () => {
    renderBar('everywhere');
    expect(mockUseMemos).toHaveBeenCalledWith('everywhere');
    renderBar('workspace');
    expect(mockUseMemos).toHaveBeenLastCalledWith('workspace');
  });

  it('no memo: nothing is rendered', () => {
    const { container } = renderBar();
    expect(screen.queryByTestId('memo-bar-workspace')).not.toBeInTheDocument();
    expect(container).toBeEmptyDOMElement();
  });

  it('renders each memo with its title, body and severity eyebrow, in the order returned', () => {
    given([memo(), memo({ id: 'memo-2', title: 'New fees', body: '', severity: 'important' })]);
    renderBar();
    const bar = screen.getByTestId('memo-bar-workspace');
    expect(bar).toHaveAccessibleName('Memos from Weespas');
    expect(within(bar).getAllByTestId('memo').map((m) => m.getAttribute('data-memo-id'))).toEqual(['memo-1', 'memo-2']);
    const first = memoById('memo-1');
    expect(within(first).getByRole('heading', { name: 'Stock-take on Friday' })).toBeInTheDocument();
    expect(first).toHaveTextContent('Count the shelves before 10:00.');
    expect(first).toHaveTextContent('Memo · from Weespas');
    expect(first).toHaveAttribute('role', 'status');
    const second = memoById('memo-2');
    expect(second).toHaveTextContent('Important · from Weespas');
    expect(second.querySelector('.memo__body')).toBeNull();
  });

  it('a memo’s text is rendered as text, never as markup', () => {
    given([memo({ title: '<img src=x onerror=alert(1)>', body: '<b>bold</b>' })]);
    renderBar();
    const m = memoById('memo-1');
    expect(m.querySelector('img')).toBeNull();
    expect(m.querySelector('b')).toBeNull();
    expect(m).toHaveTextContent('<b>bold</b>');
  });

  it('a critical memo is announced as an alert', () => {
    given([memo({ severity: 'critical', title: 'Update your till' })]);
    renderBar();
    const m = memoById('memo-1');
    expect(m).toHaveAttribute('role', 'alert');
    expect(screen.getByRole('alert')).toHaveTextContent('Action needed · from Weespas');
  });

  it('Close asks the hook to dismiss THAT memo', () => {
    given([memo(), memo({ id: 'memo-2', title: 'New fees' })]);
    renderBar();
    fireEvent.click(within(memoById('memo-2')).getByRole('button', { name: 'Close the memo: New fees' }));
    expect(dismiss).toHaveBeenCalledTimes(1);
    expect(dismiss).toHaveBeenCalledWith('memo-2');
  });

  it('an in-app path is a router link with its label (default “Open”)', () => {
    given([
      memo({ link_url: '/trade/sell/shops/s-1/orders', link_label: 'See orders' }),
      memo({ id: 'memo-2', link_url: '/help', link_label: null }),
    ]);
    renderBar();
    const a = within(memoById('memo-1')).getByTestId('memo-link');
    expect(a).toHaveAttribute('href', '/trade/sell/shops/s-1/orders');
    expect(a).toHaveTextContent('See orders');
    expect(a).not.toHaveAttribute('target');
    expect(within(memoById('memo-2')).getByTestId('memo-link')).toHaveTextContent('Open');
  });

  it('an https URL opens in a new tab without an opener', () => {
    given([memo({ link_url: 'https://weespas.example/notice', link_label: 'Read' })]);
    renderBar();
    const a = within(memoById('memo-1')).getByTestId('memo-link');
    expect(a).toHaveAttribute('href', 'https://weespas.example/notice');
    expect(a).toHaveAttribute('target', '_blank');
    expect(a).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it.each([
    'http://weespas.example/notice',
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    '//evil.example.com/x',
    'evil.example.com',
    'mailto:a@b.c',
    '',
  ])('“%s” is not rendered as a link', (url) => {
    given([memo({ link_url: url, link_label: 'Click' })]);
    const { container } = renderBar();
    expect(within(memoById('memo-1')).queryByTestId('memo-link')).not.toBeInTheDocument();
    expect(container.querySelector('a')).toBeNull();
    expect(memoById('memo-1')).toHaveTextContent('Stock-take on Friday');
  });
});
