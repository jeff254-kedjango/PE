// Theme selection: default, persistence, cross-tab sync, and — the property that matters most —
// that switching is an attribute change on <html> and nothing else: no remount, no navigation, no
// lost form contents, no lost session.
import React, { useEffect, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ThemeProvider from './ThemeProvider';
import ThemeSwitch from '../components/ui/ThemeSwitch';
import {
  DEFAULT_THEME,
  THEMES,
  THEME_LABELS,
  THEME_STORAGE_KEY,
  parseTheme,
  readStoredTheme,
  useTheme,
} from './theme';
import { AuthProvider, useAuth } from '../context/AuthContext';
import { mockApi } from '../test-utils/authHarness';

const html = () => document.documentElement;
const themeAttr = () => html().getAttribute('data-theme');

function Probe() {
  const { theme, setTheme, toggleTheme } = useTheme();
  return (
    <div>
      <span data-testid="theme">{theme}</span>
      <button type="button" onClick={() => setTheme('sunset')}>go sunset</button>
      <button type="button" onClick={() => setTheme('light')}>go light</button>
      <button type="button" onClick={toggleTheme}>toggle</button>
    </div>
  );
}

function renderProbe() {
  return render(
    <ThemeProvider>
      <Probe />
    </ThemeProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  html().removeAttribute('data-theme');
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  html().removeAttribute('data-theme');
  html().removeAttribute('data-theme-switching');
  document.head.querySelectorAll('meta[name="theme-color"]').forEach((m) => m.remove());
});

describe('theme — defaults', () => {
  it('offers exactly Light and Sunset (Dark), Light first and default', () => {
    expect([...THEMES]).toEqual(['light', 'sunset']);
    expect(DEFAULT_THEME).toBe('light');
    expect(THEME_LABELS).toEqual({ light: 'Light', sunset: 'Sunset (Dark)' });
    expect(THEME_STORAGE_KEY).toBe('weespas_theme');
  });

  it('is Light with no saved preference', () => {
    renderProbe();
    expect(screen.getByTestId('theme')).toHaveTextContent('light');
    expect(themeAttr()).toBe('light');
  });

  it.each(['dark', 'SUNSET', '', 'null', '{"theme":"sunset"}', ' sunset'])('is Light for the invalid stored value %j', (stored) => {
    localStorage.setItem(THEME_STORAGE_KEY, stored);
    renderProbe();
    expect(screen.getByTestId('theme')).toHaveTextContent('light');
    expect(themeAttr()).toBe('light');
    expect(parseTheme(stored)).toBe('light');
  });

  it('is Light when storage is unavailable, and can still switch for this page', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    expect(readStoredTheme()).toBe('light');
    renderProbe();
    expect(themeAttr()).toBe('light');
    fireEvent.click(screen.getByText('go sunset'));
    expect(themeAttr()).toBe('sunset');
    expect(screen.getByTestId('theme')).toHaveTextContent('sunset');
  });

  it('never follows the operating system colour scheme', () => {
    // An OS in dark mode: every prefers-color-scheme query matches "dark".
    const matchMedia = vi.fn((query: string) => ({
      matches: /prefers-color-scheme:\s*dark/.test(query),
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    vi.stubGlobal('matchMedia', matchMedia);
    renderProbe();
    expect(themeAttr()).toBe('light');
    expect(screen.getByTestId('theme')).toHaveTextContent('light');
    // Not merely "ignored the answer": the question is never asked.
    expect(matchMedia).not.toHaveBeenCalled();
  });

  it('works where matchMedia does not exist at all (jsdom)', () => {
    expect(typeof window.matchMedia).not.toBe('function');
    expect(() => renderProbe()).not.toThrow();
  });
});

describe('theme — selecting and persisting', () => {
  it('selects Sunset: attribute, storage and consumers update together', () => {
    renderProbe();
    fireEvent.click(screen.getByText('go sunset'));
    expect(themeAttr()).toBe('sunset');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('sunset');
    expect(screen.getByTestId('theme')).toHaveTextContent('sunset');
    fireEvent.click(screen.getByText('toggle'));
    expect(themeAttr()).toBe('light');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
  });

  it('flips the whole page in one frame: transitions are suspended during the switch only', async () => {
    renderProbe();
    expect(html().hasAttribute('data-theme-switching')).toBe(false); // not on first paint
    fireEvent.click(screen.getByText('go sunset'));
    // synchronously, in the same task as the click: new theme + transitions suspended
    expect(themeAttr()).toBe('sunset');
    expect(html().hasAttribute('data-theme-switching')).toBe(true);
    await waitFor(() => expect(html().hasAttribute('data-theme-switching')).toBe(false));
    expect(themeAttr()).toBe('sunset');
    // choosing the theme that is already active is a no-op
    fireEvent.click(screen.getByText('go sunset'));
    expect(html().hasAttribute('data-theme-switching')).toBe(false);
  });

  it('persists across a full remount (a new page load)', () => {
    const first = renderProbe();
    fireEvent.click(screen.getByText('go sunset'));
    first.unmount();
    html().removeAttribute('data-theme'); // a fresh document
    renderProbe();
    expect(themeAttr()).toBe('sunset');
    expect(screen.getByTestId('theme')).toHaveTextContent('sunset');
  });

  it('updates the browser-chrome colour when a theme-color meta is present', () => {
    const meta = document.createElement('meta');
    meta.setAttribute('name', 'theme-color');
    meta.setAttribute('content', '#ffffff');
    document.head.appendChild(meta);
    renderProbe();
    fireEvent.click(screen.getByText('go sunset'));
    expect(meta.getAttribute('content')).toBe('#003049');
    fireEvent.click(screen.getByText('go light'));
    expect(meta.getAttribute('content')).toBe('#ffffff');
  });

  it('follows a change made in another tab (storage event), and a cleared preference', () => {
    renderProbe();
    act(() => {
      localStorage.setItem(THEME_STORAGE_KEY, 'sunset');
      window.dispatchEvent(new StorageEvent('storage', { key: THEME_STORAGE_KEY, newValue: 'sunset' }));
    });
    expect(themeAttr()).toBe('sunset');
    expect(screen.getByTestId('theme')).toHaveTextContent('sunset');
    // an unrelated key is ignored
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: 'weespas_token', newValue: null }));
    });
    expect(themeAttr()).toBe('sunset');
    // the other tab removed the preference → back to the default
    act(() => {
      localStorage.removeItem(THEME_STORAGE_KEY);
      window.dispatchEvent(new StorageEvent('storage', { key: THEME_STORAGE_KEY, newValue: null }));
    });
    expect(themeAttr()).toBe('light');
    // localStorage.clear() in another tab arrives with key === null
    act(() => {
      localStorage.setItem(THEME_STORAGE_KEY, 'sunset');
      window.dispatchEvent(new StorageEvent('storage', { key: null }));
    });
    expect(themeAttr()).toBe('sunset');
  });

  it('stops listening for other tabs when unmounted', () => {
    const view = renderProbe();
    view.unmount();
    window.dispatchEvent(new StorageEvent('storage', { key: THEME_STORAGE_KEY, newValue: 'sunset' }));
    expect(themeAttr()).toBe('light');
  });
});

describe('theme — switching disturbs nothing', () => {
  let mounts = 0;
  let unmounts = 0;

  function Form() {
    const [value, setValue] = useState('');
    const location = useLocation();
    useEffect(() => {
      mounts += 1;
      return () => {
        unmounts += 1;
      };
    }, []);
    return (
      <form>
        <label>
          Search
          <input value={value} onChange={(e) => setValue(e.target.value)} />
        </label>
        <label>
          Notes
          <textarea defaultValue="" />
        </label>
        <span data-testid="location">{location.pathname + location.search}</span>
      </form>
    );
  }

  function Session() {
    const { isAuthenticated, user, logout } = useAuth();
    return (
      <div>
        <span data-testid="session">{isAuthenticated ? `in:${user?.email}` : 'out'}</span>
        <button type="button" onClick={logout}>log out</button>
      </div>
    );
  }

  beforeEach(() => {
    mounts = 0;
    unmounts = 0;
  });

  it('keeps typed form values, the route and its query, and never remounts the tree', () => {
    render(
      <ThemeProvider>
        <MemoryRouter initialEntries={['/trade?q=sukuma&radius=5']}>
          <ThemeSwitch variant="inline" />
          <Routes>
            <Route path="/trade" element={<Form />} />
          </Routes>
        </MemoryRouter>
      </ThemeProvider>,
    );
    // (change events rather than per-key typing: this test is about what a switch preserves,
    // and per-key userEvent typing is the slowest thing in the suite on a loaded machine)
    const input = screen.getByLabelText('Search');
    const notes = screen.getByLabelText('Notes');
    fireEvent.change(input, { target: { value: '3 bed in Karen' } });
    fireEvent.change(notes, { target: { value: 'call after 5pm' } });

    fireEvent.click(screen.getByRole('radio', { name: 'Sunset (Dark)' }));
    expect(themeAttr()).toBe('sunset');
    fireEvent.click(screen.getByRole('radio', { name: 'Light' }));
    fireEvent.click(screen.getByRole('radio', { name: 'Sunset (Dark)' }));

    expect(themeAttr()).toBe('sunset');
    expect(screen.getByLabelText('Search')).toBe(input); // the same DOM node
    expect(input).toHaveValue('3 bed in Karen');
    expect(screen.getByLabelText('Notes')).toBe(notes);
    expect(notes).toHaveValue('call after 5pm'); // uncontrolled value survives too
    expect(screen.getByTestId('location')).toHaveTextContent('/trade?q=sukuma&radius=5');
    expect(mounts).toBe(1);
    expect(unmounts).toBe(0);
  });

  it('keeps the signed-in session through a switch, and the preference through a logout', async () => {
    localStorage.setItem('weespas_token', 'tok-1');
    localStorage.setItem('weespas_user', JSON.stringify({ id: 'u1', email: 'amina@example.com' }));
    const api = mockApi({
      'GET /auth/me': () => ({ body: { id: 'u1', email: 'amina@example.com', role: 'user', first_name: 'Amina', last_name: 'K' } }),
      'POST /auth/logout': () => ({ status: 204 }),
    });
    render(
      <ThemeProvider>
        <QueryClientProvider client={new QueryClient()}>
          <MemoryRouter>
            <AuthProvider>
              <ThemeSwitch variant="inline" />
              <Session />
            </AuthProvider>
          </MemoryRouter>
        </QueryClientProvider>
      </ThemeProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('in:amina@example.com'));
    const meCalls = api.callsTo('GET /auth/me').length;

    fireEvent.click(screen.getByRole('radio', { name: 'Sunset (Dark)' }));
    expect(themeAttr()).toBe('sunset');
    expect(screen.getByTestId('session')).toHaveTextContent('in:amina@example.com');
    expect(localStorage.getItem('weespas_token')).toBe('tok-1');
    expect(api.callsTo('GET /auth/me')).toHaveLength(meCalls); // no re-boot of the session

    fireEvent.click(screen.getByText('log out'));
    await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('out'));
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('sunset'); // survives logout
    expect(themeAttr()).toBe('sunset');
  });
});

describe('ThemeSwitch — the control', () => {
  it('inline: a labelled radio group with both choices and correct checked state', async () => {
    const user = userEvent.setup();
    render(<ThemeSwitch variant="inline" />);
    const group = screen.getByRole('radiogroup', { name: 'Theme' });
    expect(group).toBeInTheDocument();
    const lightRadio = screen.getByRole('radio', { name: 'Light' });
    const sunsetRadio = screen.getByRole('radio', { name: 'Sunset (Dark)' });
    expect(lightRadio).toHaveAttribute('aria-checked', 'true');
    expect(sunsetRadio).toHaveAttribute('aria-checked', 'false');
    // roving tabindex: one tab stop, arrows move and select
    expect(lightRadio).toHaveAttribute('tabindex', '0');
    expect(sunsetRadio).toHaveAttribute('tabindex', '-1');
    lightRadio.focus();
    await user.keyboard('{ArrowRight}');
    expect(sunsetRadio).toHaveFocus();
    expect(sunsetRadio).toHaveAttribute('aria-checked', 'true');
    expect(themeAttr()).toBe('sunset');
    await user.keyboard('{ArrowRight}'); // wraps
    expect(lightRadio).toHaveFocus();
    expect(themeAttr()).toBe('light');
  });

  it('menu: an accessibly named button that opens a two-item radio menu, by keyboard', async () => {
    const user = userEvent.setup();
    render(<ThemeSwitch variant="menu" triggerClassName="navbar__icon-btn" />);
    const trigger = screen.getByRole('button', { name: 'Theme: Light' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveClass('navbar__icon-btn');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    trigger.focus();
    await user.keyboard('{Enter}');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const menu = screen.getByRole('menu', { name: 'Theme' });
    expect(trigger).toHaveAttribute('aria-controls', menu.id);
    const lightItem = screen.getByRole('menuitemradio', { name: 'Light' });
    const sunsetItem = screen.getByRole('menuitemradio', { name: 'Sunset (Dark)' });
    expect(lightItem).toHaveAttribute('aria-checked', 'true');
    expect(lightItem).toHaveFocus(); // focus lands on the current choice

    await user.keyboard('{ArrowDown}');
    expect(sunsetItem).toHaveFocus();
    expect(themeAttr()).not.toBe('sunset'); // a menu moves focus; it selects on Enter
    await user.keyboard('{Enter}');
    expect(themeAttr()).toBe('sunset');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Theme: Sunset (Dark)' })).toHaveFocus();
  });

  it('menu: Escape and an outside press close it without changing the theme', async () => {
    const user = userEvent.setup();
    render(
      <div>
        <ThemeSwitch variant="menu" />
        <p>elsewhere</p>
      </div>,
    );
    const trigger = screen.getByRole('button', { name: 'Theme: Light' });
    await user.click(trigger);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    fireEvent.mouseDown(screen.getByText('elsewhere'));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(themeAttr()).not.toBe('sunset');
  });

  it('two switches (navbar + settings) always agree', async () => {
    const user = userEvent.setup();
    render(
      <ThemeProvider>
        <ThemeSwitch variant="menu" />
        <ThemeSwitch variant="inline" />
      </ThemeProvider>,
    );
    await user.click(screen.getByRole('radio', { name: 'Sunset (Dark)' }));
    expect(screen.getByRole('button', { name: 'Theme: Sunset (Dark)' })).toBeInTheDocument();
  });
});
