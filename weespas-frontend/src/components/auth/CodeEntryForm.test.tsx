import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CodeEntryForm from './CodeEntryForm';
import { deferred } from '../../test-utils/authHarness';

type Props = React.ComponentProps<typeof CodeEntryForm>;

function setup(overrides: Partial<Props> = {}) {
  const props: Props = {
    sentTo: '+254•••••678',
    onVerify: vi.fn().mockResolvedValue(undefined),
    onResend: vi.fn().mockResolvedValue({ expiresIn: 300, resendAfter: 60 }),
    expiresIn: 300,
    resendAfter: 60,
    busy: false,
    error: '',
    submitLabel: 'Verify',
    busyLabel: 'Please wait…',
    ...overrides,
  };
  const utils = render(<CodeEntryForm {...props} />);
  return { props, ...utils };
}

const codeField = () => screen.getByLabelText('Verification code') as HTMLInputElement;

afterEach(() => {
  vi.useRealTimers();
});

describe('CodeEntryForm', () => {
  it('is a labelled, numeric, one-time-code field that takes focus', () => {
    setup();
    const input = codeField();
    expect(input).toHaveFocus();
    expect(input).toHaveAttribute('autocomplete', 'one-time-code');
    expect(input).toHaveAttribute('inputmode', 'numeric');
    expect(input).toHaveAttribute('maxlength', '6');
    expect(input).toHaveAccessibleDescription(/6-digit code we sent to \+254•••••678/);
  });

  it('accepts digits only and submits the 6-digit code', async () => {
    const user = userEvent.setup();
    const { props } = setup();
    await user.type(codeField(), '12a3-45x6789');
    expect(codeField()).toHaveValue('123456');
    await user.click(screen.getByRole('button', { name: 'Verify' }));
    expect(props.onVerify).toHaveBeenCalledWith('123456');
  });

  it('can be completed with the keyboard alone (type, Enter)', async () => {
    const user = userEvent.setup();
    const { props } = setup();
    await user.keyboard('654321{Enter}');
    expect(props.onVerify).toHaveBeenCalledWith('654321');
  });

  it('refuses an incomplete code locally, with an announced error tied to the field', async () => {
    const user = userEvent.setup();
    const { props } = setup();
    await user.type(codeField(), '123');
    await user.click(screen.getByRole('button', { name: 'Verify' }));
    expect(props.onVerify).not.toHaveBeenCalled();
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Enter the full 6-digit code.');
    expect(codeField()).toHaveAttribute('aria-invalid', 'true');
    expect(codeField().getAttribute('aria-describedby')).toContain(alert.id);
    expect(codeField()).toHaveFocus();
  });

  it('shows a server error as an alert, clears the field and keeps focus for a retry', async () => {
    const user = userEvent.setup();
    const onVerify = vi.fn().mockRejectedValue(new Error('nope'));
    const { rerender, props } = setup({ onVerify });
    await user.type(codeField(), '111111');
    await user.click(screen.getByRole('button', { name: 'Verify' }));
    rerender(<CodeEntryForm {...props} error="That code is incorrect or has expired. Check the code, or request a new one." />);
    expect(screen.getByRole('alert')).toHaveTextContent(/incorrect or has expired/);
    expect(codeField()).toHaveValue('');
    expect(codeField()).toHaveFocus();
  });

  it('prevents a duplicate submission while a verification is in flight', async () => {
    const user = userEvent.setup();
    const gate = deferred<void>();
    const onVerify = vi.fn(() => gate.promise);
    setup({ onVerify });
    await user.type(codeField(), '123456');

    const form = codeField().closest('form')!;
    fireEvent.submit(form);
    fireEvent.submit(form); // a second submit in the same tick
    expect(onVerify).toHaveBeenCalledTimes(1);

    const button = await screen.findByRole('button', { name: 'Please wait…' });
    expect(button).toBeDisabled();
    expect(codeField()).toBeDisabled();
    expect(form).toHaveAttribute('aria-busy', 'true');
    await act(async () => gate.resolve());
  });

  it('disables everything while the parent reports a request in flight', () => {
    setup({ busy: true });
    expect(screen.getByRole('button', { name: 'Please wait…' })).toBeDisabled();
    expect(screen.getByRole('button', { name: /new code/i })).toBeDisabled();
  });

  it('keeps "send a new code" disabled for the cooldown, then enables it', async () => {
    vi.useFakeTimers();
    const { props } = setup({ resendAfter: 3 });
    const resend = () => screen.getByRole('button', { name: /new code/i });
    expect(resend()).toBeDisabled();
    expect(resend()).toHaveTextContent('Send a new code in 3s');

    fireEvent.click(resend());
    expect(props.onResend).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(resend()).toBeEnabled();
    expect(resend()).toHaveTextContent("Didn't get it? Send a new code");
  });

  it('requests a new code once, restarts the timers and announces it', async () => {
    vi.useFakeTimers();
    const onResend = vi.fn().mockResolvedValue({ expiresIn: 300, resendAfter: 60 });
    setup({ resendAfter: 0, onResend });
    const resend = () => screen.getByRole('button', { name: /new code/i });

    await act(async () => {
      fireEvent.click(resend());
      fireEvent.click(resend());
    });
    expect(onResend).toHaveBeenCalledTimes(1);
    expect(resend()).toBeDisabled();
    expect(resend()).toHaveTextContent('Send a new code in 60s');
    expect(screen.getByRole('status')).toHaveTextContent('We sent a new code. The previous code no longer works.');
  });

  it('a resend mid-tick keeps the button disabled for the WHOLE cooldown the server announced', async () => {
    // The countdown used to tick from mount: a resend answered 900 ms into a second had its first
    // "second" taken off 100 ms later, so the button came back ~1 s before the server's cooldown
    // ended and an early click got a 429 "cooldown" (seen in the browser suite on the mobile run).
    vi.useFakeTimers();
    const onResend = vi.fn().mockResolvedValue({ expiresIn: 300, resendAfter: 3 });
    setup({ resendAfter: 0, onResend });
    const resend = () => screen.getByRole('button', { name: /new code/i });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(900);
      fireEvent.click(resend());
    });
    expect(onResend).toHaveBeenCalledTimes(1);
    expect(resend()).toHaveTextContent('Send a new code in 3s');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2999);   // 1 ms short of the server's 3 s
    });
    expect(resend()).toBeDisabled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1001);   // past it (the next display tick)
    });
    expect(resend()).toBeEnabled();
  });

  it('extends the wait when the server answers a resend with "try again in N seconds"', () => {
    const { rerender, props } = setup({ resendAfter: 0 });
    rerender(<CodeEntryForm {...props} error="Please wait 42 seconds before requesting another code." retryAfter={42} />);
    const resend = screen.getByRole('button', { name: /new code/i });
    expect(resend).toBeDisabled();
    expect(resend).toHaveTextContent('Send a new code in 42s');
    expect(screen.getByRole('alert')).toHaveTextContent('Please wait 42 seconds');
  });

  it('says in words when the code has expired, blocks verify and leaves resend available', async () => {
    vi.useFakeTimers();
    const { props } = setup({ expiresIn: 2, resendAfter: 0 });
    expect(screen.getByText(/Code expires in 0:02/)).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.getByRole('status')).toHaveTextContent('This code has expired. Request a new one to continue.');
    expect(screen.queryByText(/Code expires in/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Verify' })).toBeDisabled();
    expect(screen.getByRole('button', { name: /new code/i })).toBeEnabled();
    expect(props.onVerify).not.toHaveBeenCalled();
  });

  it('never renders a code it was not typed', () => {
    const { container } = setup();
    expect(container.textContent).not.toMatch(/\d{6}/);
    expect(screen.queryByText(/DEV/i)).not.toBeInTheDocument();
  });

  it('offers a way back when one is provided', async () => {
    const user = userEvent.setup();
    const onBack = vi.fn();
    setup({ onBack, backLabel: 'Use a different number' });
    await user.click(screen.getByRole('button', { name: 'Use a different number' }));
    expect(onBack).toHaveBeenCalled();
  });
});
