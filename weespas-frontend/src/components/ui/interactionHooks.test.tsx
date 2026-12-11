// Interaction hooks on shared controls: toggle state exposed semantically (aria-pressed), the
// success-feedback hook's contract, and Save search confirming only after the request resolves.
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import FavoriteButton from './FavoriteButton';
import SaveSearchButton from './SaveSearchButton';
import useSuccessFeedback from '../../hooks/useSuccessFeedback';
import { ToastProvider } from '../../context/ToastContext';
import { deferred, mockApi, renderWithAuth, VERIFIED_USER } from '../../test-utils/authHarness';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('useSuccessFeedback', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it('is inert until confirm() is called, then exposes data-feedback for a moment', () => {
    const { result } = renderHook(() => useSuccessFeedback(600));
    expect(result.current.active).toBe(false);
    expect(result.current.feedbackProps).toEqual({});
    act(() => result.current.confirm());
    expect(result.current.active).toBe(true);
    expect(result.current.feedbackProps).toEqual({ 'data-feedback': 'success' });
    act(() => {
      vi.advanceTimersByTime(599);
    });
    expect(result.current.active).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.active).toBe(false); // removed, so it can replay next time
    expect(result.current.feedbackProps).toEqual({});
  });

  it('restarts cleanly on a second confirmation and cleans up on unmount', () => {
    const { result, unmount } = renderHook(() => useSuccessFeedback(600));
    act(() => result.current.confirm());
    act(() => {
      vi.advanceTimersByTime(400);
    });
    act(() => result.current.confirm());
    act(() => {
      vi.advanceTimersByTime(400);
    });
    expect(result.current.active).toBe(true); // the first timer did not end the second window
    unmount();
    expect(() => vi.runAllTimers()).not.toThrow();
  });
});

describe('FavoriteButton', () => {
  const renderButton = (active: boolean, onToggle = vi.fn()) =>
    render(
      <ToastProvider>
        <FavoriteButton active={active} onToggle={onToggle} />
      </ToastProvider>,
    );

  it('is a toggle: aria-pressed mirrors the state, alongside the existing label', () => {
    const first = renderButton(false);
    const off = screen.getByRole('button', { name: 'Add to favorites' });
    expect(off).toHaveAttribute('aria-pressed', 'false');
    expect(off).not.toHaveClass('favorite-btn--active');
    first.unmount();
    renderButton(true);
    const on = screen.getByRole('button', { name: 'Remove from favorites' });
    expect(on).toHaveAttribute('aria-pressed', 'true');
    expect(on).toHaveClass('favorite-btn--active');
  });

  it('shows the state without motion too: the glyph itself changes (outline → filled)', () => {
    const first = renderButton(false);
    const outline = screen.getByRole('button').querySelector('svg')?.innerHTML;
    first.unmount();
    renderButton(true);
    const filled = screen.getByRole('button').querySelector('svg')?.innerHTML;
    expect(outline).toBeTruthy();
    expect(filled).not.toBe(outline);
  });

  it('pops the heart once per tap and marks the control with the success hook', () => {
    vi.useFakeTimers();
    const onToggle = vi.fn();
    renderButton(false, onToggle);
    const button = screen.getByRole('button');
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button).toHaveAttribute('data-feedback-kind', 'heart');
    fireEvent.click(button);
    expect(onToggle).toHaveBeenCalledTimes(1); // local toggle: the state has changed already
    expect(button).toHaveAttribute('data-feedback', 'success');
    expect(button.querySelector('.animate-heart')).not.toBeNull();
    act(() => {
      vi.advanceTimersByTime(400);
    });
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button.querySelector('.animate-heart')).toBeNull();
  });
});

describe('SaveSearchButton', () => {
  const filters = { query: 'karen', bedrooms: 3 };

  function setup() {
    localStorage.setItem('weespas_token', 'tok-1');
    localStorage.setItem('weespas_user', JSON.stringify(VERIFIED_USER));
    const request = deferred<{ status?: number; body?: unknown }>();
    const api = mockApi({
      'GET /auth/me': () => ({ body: VERIFIED_USER }),
      'GET /me/saved-searches': () => ({ body: [] }),
      'POST /me/saved-searches': () => request.promise,
    });
    renderWithAuth(<SaveSearchButton filters={filters} searchApplied />);
    return { api, request };
  }

  it('is busy while saving and confirms only once the request has resolved', async () => {
    const user = userEvent.setup();
    const { api, request } = setup();
    const trigger = await screen.findByRole('button', { name: 'Save current search' });
    expect(trigger).not.toHaveAttribute('data-feedback');
    await user.click(trigger);
    fireEvent.change(screen.getByPlaceholderText(/3-bed in Karen/), { target: { value: 'Karen 3-bed' } });
    const save = within(screen.getByRole('dialog')).getByRole('button', { name: /^Sav(e|ing…)$/ });
    expect(save).not.toHaveAttribute('aria-busy');
    await user.click(save);

    await waitFor(() => expect(api.callsTo('POST /me/saved-searches')).toHaveLength(1));
    await waitFor(() => expect(save).toHaveAttribute('aria-busy', 'true'));
    expect(save).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save current search' })).not.toHaveAttribute('data-feedback');

    await act(async () => {
      request.resolve({ status: 201, body: { id: 's1', name: 'Karen 3-bed', filters } });
    });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save current search' })).toHaveAttribute('data-feedback', 'success'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('does not confirm a failed save', async () => {
    const user = userEvent.setup();
    const { request } = setup();
    await user.click(await screen.findByRole('button', { name: 'Save current search' }));
    fireEvent.change(screen.getByPlaceholderText(/3-bed in Karen/), { target: { value: 'Karen 3-bed' } });
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^Sav(e|ing…)$/ }));
    await act(async () => {
      request.resolve({ status: 500, body: { detail: 'boom' } });
    });
    await waitFor(() => expect(within(screen.getByRole('dialog')).getByRole('button', { name: /^Sav(e|ing…)$/ })).not.toHaveAttribute('aria-busy'));
    expect(screen.getByRole('button', { name: 'Save current search' })).not.toHaveAttribute('data-feedback');
    expect(screen.getByRole('dialog')).toBeInTheDocument(); // still open, so the user can retry
  });
});
