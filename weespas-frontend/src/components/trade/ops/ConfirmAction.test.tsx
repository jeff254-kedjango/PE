import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import ConfirmAction from './ConfirmAction';

describe('ConfirmAction', () => {
  it('asks before it runs: the first press sends nothing, Keep backs out, the confirm button runs it once', () => {
    const onConfirm = vi.fn();
    render(<ConfirmAction prompt="End this offer now?" confirmLabel="End now" onConfirm={onConfirm} testId="offer-end">End now<span> X</span></ConfirmAction>);
    const first = screen.getByTestId('offer-end');
    expect(first).toHaveClass('seller-btn--danger');
    fireEvent.click(first);
    expect(onConfirm).not.toHaveBeenCalled();
    expect(screen.getByRole('group', { name: 'End this offer now?' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Keep' })).toHaveFocus();
    fireEvent.click(screen.getByRole('button', { name: 'Keep' }));
    expect(onConfirm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('offer-end'));
    fireEvent.click(screen.getByTestId('offer-end-confirm'));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('offer-end')).toBeInTheDocument();
  });

  it('is not offered while disabled', () => {
    render(<ConfirmAction prompt="Remove?" confirmLabel="Remove" onConfirm={() => undefined} disabled testId="x">Remove</ConfirmAction>);
    expect(screen.getByTestId('x')).toBeDisabled();
  });
});
