// The theme control is in the navbar — desktop cluster and mobile drawer — for EVERY visitor,
// including an anonymous one on /login and /register, and the logo keeps its structure so the
// mark and the wordmark can be coloured independently.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import Navbar from './Navbar';
import { mockApi, renderWithAuth } from '../../test-utils/authHarness';

const html = () => document.documentElement;

beforeEach(() => {
  localStorage.clear();
  html().removeAttribute('data-theme');
  mockApi({});
});
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  html().removeAttribute('data-theme');
});

describe.each(['/login', '/register', '/'])('Navbar theme control — anonymous visitor on %s', (route) => {
  it('is reachable in the desktop cluster, between the nav items and Login / Sign Up', async () => {
    renderWithAuth(<Navbar />, { route });
    const trigger = screen.getByRole('button', { name: 'Theme: Light' });
    expect(trigger).toHaveClass('navbar__icon-btn');
    expect(trigger.closest('.navbar__links')).not.toBeNull();
    expect(screen.getAllByRole('link', { name: 'Login' }).length).toBeGreaterThan(0); // anonymous

    await userEvent.click(trigger);
    const menu = screen.getByRole('menu', { name: 'Theme' });
    expect(within(menu).getAllByRole('menuitemradio').map((i) => i.textContent)).toEqual(['Light', 'Sunset (Dark)']);
    await userEvent.click(within(menu).getByRole('menuitemradio', { name: 'Sunset (Dark)' }));
    expect(html().getAttribute('data-theme')).toBe('sunset');
    expect(screen.getByRole('button', { name: 'Theme: Sunset (Dark)' })).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(route); // still on the same page
  });

  it('is reachable in the mobile drawer as a labelled radio group', async () => {
    renderWithAuth(<Navbar />, { route });
    const drawer = screen.getByRole('dialog');
    const group = within(drawer).getByRole('radiogroup', { name: 'Theme' });
    const sunset = within(group).getByRole('radio', { name: 'Sunset (Dark)' });
    expect(within(group).getByRole('radio', { name: 'Light' })).toHaveAttribute('aria-checked', 'true');
    await userEvent.click(sunset);
    expect(html().getAttribute('data-theme')).toBe('sunset');
    expect(sunset).toHaveAttribute('aria-checked', 'true');
  });
});

describe('Navbar — logo and icon controls', () => {
  it('keeps "weespas" + a separate .brand-mark glyph, so mark and wordmark take separate colours', () => {
    renderWithAuth(<Navbar />);
    const logo = screen.getByRole('link', { name: 'weespas — home' });
    expect(logo).toHaveClass('navbar__logo');
    expect(logo.textContent).toBe('weespas');
    const mark = logo.querySelector('.brand-mark');
    expect(mark).not.toBeNull();
    expect(mark?.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('marks the hamburger, search and close controls with their motion hooks and state', async () => {
    renderWithAuth(<Navbar />);
    const menu = screen.getByRole('button', { name: 'Open menu' });
    expect(menu).toHaveAttribute('data-icon-motion', 'menu');
    expect(menu).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByRole('button', { name: 'Search' })).toHaveAttribute('data-icon-motion', 'search');
    expect(screen.getByRole('button', { name: 'Close menu' })).toHaveAttribute('data-icon-motion', 'close');
    await userEvent.click(menu);
    expect(menu).toHaveAttribute('aria-expanded', 'true');
  });
});
