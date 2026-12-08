// OpenStatus: the server's evaluation, shown — nothing is computed from the schedule or the device clock.
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { openingStatus } from '../../../test-utils/shopOpsHarness';
import OpenStatus from './OpenStatus';

describe('OpenStatus', () => {
  it('open: “Open now” and when it closes, in the shop’s own clock and timezone', () => {
    render(<OpenStatus status={openingStatus()} />);
    const status = screen.getByTestId('open-status');
    expect(status).toHaveAttribute('data-state', 'open');
    expect(status).toHaveTextContent('Open now');
    expect(screen.getByTestId('open-status-next')).toHaveTextContent('closes 2026-12-07 18:00 (Africa/Nairobi)');
    expect(status).toHaveTextContent('As reported by the service at');
  });

  it('closed: “Closed now” and when it opens', () => {
    render(<OpenStatus status={openingStatus({ state: 'closed', open_now: false, next_change_at: '2026-12-08T05:00:00Z',
      next_change_local: '2026-12-08T08:00:00+03:00' })} />);
    const status = screen.getByTestId('open-status');
    expect(status).toHaveAttribute('data-state', 'closed');
    expect(status).toHaveTextContent('Closed now');
    expect(status).not.toHaveTextContent('Open now');
    expect(screen.getByTestId('open-status-next')).toHaveTextContent('opens 2026-12-08 08:00 (Africa/Nairobi)');
  });

  it('unknown: “Opening hours not set” — never “closed”, no next change', () => {
    render(<OpenStatus status={openingStatus({ state: 'unknown', open_now: null, next_change_at: null, next_change_local: null })} />);
    const status = screen.getByTestId('open-status');
    expect(status).toHaveAttribute('data-state', 'unknown');
    expect(status).toHaveTextContent('Opening hours not set');
    expect(status).not.toHaveTextContent(/closed/i);
    expect(status).not.toHaveTextContent(/open now/i);
    expect(status).not.toHaveTextContent('no change in the next 14 days');
    expect(screen.queryByTestId('open-status-next')).not.toBeInTheDocument();
  });

  it.each([
    ['open', 'Open now'],
    ['closed', 'Closed now'],
  ] as const)('%s with no next change reported: says there is none in the next 14 days', (state, label) => {
    render(<OpenStatus status={openingStatus({ state, open_now: state === 'open', next_change_at: null, next_change_local: null })} />);
    const status = screen.getByTestId('open-status');
    expect(status).toHaveTextContent(label);
    expect(status).toHaveTextContent('no change in the next 14 days');
    expect(screen.queryByTestId('open-status-next')).not.toBeInTheDocument();
  });

  it('the next change is the server’s local text, not converted by this device', () => {
    render(<OpenStatus status={openingStatus({ timezone: 'America/Bogota', next_change_at: '2026-12-08T04:30:00Z',
      next_change_local: '2026-12-07T23:30:00-05:00' })} />);
    expect(screen.getByTestId('open-status-next')).toHaveTextContent('closes 2026-12-07 23:30 (America/Bogota)');
  });

  it('the state is the server’s even when its “next change” is already behind the device clock', () => {
    render(<OpenStatus status={openingStatus({ next_change_at: '2020-01-01T15:00:00Z', next_change_local: '2020-01-01T18:00:00+03:00',
      evaluated_at: '2020-01-01T09:30:00Z' })} />);
    const status = screen.getByTestId('open-status');
    expect(status).toHaveAttribute('data-state', 'open');
    expect(status).toHaveTextContent('Open now');
    expect(screen.getByTestId('open-status-next')).toHaveTextContent('closes 2020-01-01 18:00 (Africa/Nairobi)');
  });
});
