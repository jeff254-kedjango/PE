// The "Appearance" section of Preferences: the same client-side theme as the navbar control. It
// must not go through the account API (PATCH /auth/me) — the theme is a device preference that
// has to work signed out and before the first paint.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import PreferencesPanel from './PreferencesPanel';
import { VERIFIED_USER, mockApi, renderWithAuth } from '../../test-utils/authHarness';
import { THEME_STORAGE_KEY } from '../../theme/theme';

const html = () => document.documentElement;

beforeEach(() => {
  localStorage.clear();
  html().removeAttribute('data-theme');
  localStorage.setItem('weespas_token', 'h.e30.s');
  localStorage.setItem('weespas_user', JSON.stringify(VERIFIED_USER));
});
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  html().removeAttribute('data-theme');
});

function api() {
  return mockApi({
    'GET /auth/me': () => ({ body: VERIFIED_USER }),
    'GET /me/sessions': () => ({ body: [] }),
    'GET /me/dismissals': () => ({ body: [] }),
    'GET /me/saved-searches': () => ({ body: [] }),
  });
}

describe('Preferences — Appearance', () => {
  it('offers Light and Sunset (Dark) as a labelled radio group, Light selected by default', async () => {
    api();
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    expect(await screen.findByRole('heading', { name: 'Appearance' })).toBeInTheDocument();
    const group = screen.getByRole('radiogroup', { name: 'Theme' });
    const options = within(group).getAllByRole('radio');
    expect(options.map((o) => o.textContent)).toEqual(['Light', 'Sunset (Dark)']);
    expect(options[0]).toHaveAttribute('aria-checked', 'true');
    expect(options[0]).toHaveClass('prefs-chip', 'prefs-chip--on');
    expect(options[1]).toHaveAttribute('aria-checked', 'false');
    expect(options[1]).not.toHaveClass('prefs-chip--on');
  });

  it('switches instantly, saves on this device only, and makes no account request', async () => {
    const calls = api();
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    const sunset = await screen.findByRole('radio', { name: 'Sunset (Dark)' });
    const before = calls.calls.length;
    await userEvent.click(sunset);

    expect(html().getAttribute('data-theme')).toBe('sunset');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('sunset');
    expect(sunset).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('radio', { name: 'Light' })).toHaveAttribute('aria-checked', 'false');
    // no PATCH /auth/me — nothing at all went to the server for this
    expect(calls.calls.slice(before).filter((c) => c.method !== 'GET')).toEqual([]);
    expect(calls.callsTo('PATCH /auth/me')).toHaveLength(0);

    await userEvent.click(screen.getByRole('radio', { name: 'Light' }));
    expect(html().getAttribute('data-theme')).toBe('light');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
  });

  it('reflects a theme already chosen elsewhere (the navbar control)', async () => {
    localStorage.setItem(THEME_STORAGE_KEY, 'sunset');
    html().setAttribute('data-theme', 'sunset');
    api();
    renderWithAuth(<PreferencesPanel onClose={() => undefined} />);
    expect(await screen.findByRole('radio', { name: 'Sunset (Dark)' })).toHaveAttribute('aria-checked', 'true');
  });
});
