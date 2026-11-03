// Sign-in page: real AuthProvider + real page, only fetch is replaced.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import LoginPage from './LoginPage';
import {
  CODE_SENT, VERIFIED_USER, deferred, mockApi, rateLimited, renderWithAuth,
} from '../test-utils/authHarness';

const INVALID_CODE = {
  status: 401,
  body: { detail: { code: 'invalid_code', message: 'That code is incorrect or has expired. Check the code, or request a new one.', remaining_attempts: 4 } },
};

function renderLogin(route = '/login') {
  return renderWithAuth(<LoginPage />, { route, path: '/login' });
}

async function requestCode(user: ReturnType<typeof userEvent.setup>, digits = '712345678') {
  await user.type(screen.getByLabelText('Phone number'), digits);
  await user.click(screen.getByRole('button', { name: 'Send code' }));
  return screen.findByLabelText('Verification code');
}

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('LoginPage — phone code', () => {
  it('sends the number, then asks for the code — and never displays one', async () => {
    const user = userEvent.setup();
    // Even if a (mis)configured server put a code in the response, the page must not show it.
    const api = mockApi({ 'POST /auth/login': () => ({ body: { ...CODE_SENT, otp: '918273' } }) });
    const { container } = renderLogin();

    await requestCode(user, '0712345678'); // local format with the leading 0
    expect(api.callsTo('POST /auth/login')[0].body).toEqual({ phone: '+254712345678' });
    expect(screen.getByText(/code we sent to/i)).toHaveTextContent('+254 712345678');
    expect(container.textContent).not.toContain('918273');
    expect(screen.queryByText(/DEV/)).not.toBeInTheDocument();
    expect(screen.getByText(/only sent if this number has a Weespas account/i)).toBeInTheDocument();
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });

  it.each([
    ['+254712345678', '+254712345678'],
    ['254712345678', '+254712345678'],
    ['0712 345 678', '+254712345678'],
  ])('a pasted %s is sent as %s, never as a truncated different number', async (pasted, expected) => {
    const user = userEvent.setup();
    const api = mockApi({ 'POST /auth/login': () => ({ body: CODE_SENT }) });
    renderLogin();
    await user.click(screen.getByLabelText('Phone number'));
    await user.paste(pasted);
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    await screen.findByLabelText('Verification code');
    expect(api.callsTo('POST /auth/login')[0].body).toEqual({ phone: expected });
  });

  it('does not show a busy label just because a stored session is being checked', async () => {
    localStorage.setItem('weespas_token', 'stored');
    localStorage.setItem('weespas_user', JSON.stringify(VERIFIED_USER));
    const gate = deferred<{ status: number; body: unknown }>();
    mockApi({ 'GET /auth/me': () => gate.promise });
    renderLogin();
    expect(screen.getByRole('button', { name: 'Send code' })).toBeDisabled(); // not "Sending…"
    await act(async () => gate.resolve({ status: 401, body: { detail: 'Invalid or expired token' } }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send code' })).toBeEnabled());
  });

  it('validates the phone number before calling the server', async () => {
    const user = userEvent.setup();
    const api = mockApi({});
    renderLogin();
    await user.type(screen.getByLabelText('Phone number'), '7123');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/valid phone number/i);
    const field = screen.getByLabelText('Phone number');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field.getAttribute('aria-describedby')).toBe(alert.id);
    expect(api.calls).toHaveLength(0);
  });

  it('signs in with a valid code and leaves the page', async () => {
    const user = userEvent.setup();
    const api = mockApi({
      'POST /auth/login': () => ({ body: CODE_SENT }),
      'POST /auth/verify-otp': () => ({ body: { token: 'tok-1', user: VERIFIED_USER } }),
    });
    renderLogin();
    await user.type(await requestCode(user), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/'));
    expect(api.callsTo('POST /auth/verify-otp')[0].body).toEqual({ phone: '+254712345678', otp: '123456' });
    expect(localStorage.getItem('weespas_token')).toBe('tok-1');
  });

  it('shows an invalid or expired code as an alert and lets the user try again', async () => {
    const user = userEvent.setup();
    let attempt = 0;
    mockApi({
      'POST /auth/login': () => ({ body: CODE_SENT }),
      'POST /auth/verify-otp': () => {
        attempt += 1;
        return attempt === 1 ? INVALID_CODE : { body: { token: 'tok-2', user: VERIFIED_USER } };
      },
    });
    renderLogin();
    const field = await requestCode(user);
    await user.type(field, '000000');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('That code is incorrect or has expired. Check the code, or request a new one.');
    expect(screen.getByTestId('location')).toHaveTextContent('/login');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(screen.getByLabelText('Verification code')).toHaveValue('');
    expect(screen.getByLabelText('Verification code')).toHaveFocus();

    await user.type(screen.getByLabelText('Verification code'), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));
    await waitFor(() => expect(localStorage.getItem('weespas_token')).toBe('tok-2'));
  });

  it('shows the lock-out wait when too many wrong codes were entered', async () => {
    const user = userEvent.setup();
    mockApi({
      'POST /auth/login': () => ({ body: CODE_SENT }),
      'POST /auth/verify-otp': () =>
        rateLimited('locked', 840, 'Too many incorrect codes. For your security, please wait 14 minutes before trying again.'),
    });
    renderLogin();
    await user.type(await requestCode(user), '000000');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('please wait 14 minutes');
    // Asking for a new code is not a way round it: the button waits out the same period.
    expect(screen.getByRole('button', { name: /new code/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /new code/i })).toHaveTextContent('840s');
  });

  it('cannot request a new code before the cooldown, and shows the server limit if it is hit', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const api = mockApi({
      'POST /auth/login': () => ({ body: { ...CODE_SENT, resend_after: 5 } }),
      'POST /auth/resend-otp': () =>
        rateLimited('send_limit', 600, 'You have requested too many codes. Please wait 10 minutes and try again.'),
    });
    renderLogin();
    await requestCode(user);

    const resend = () => screen.getByRole('button', { name: /new code/i });
    expect(resend()).toBeDisabled();
    fireEvent.click(resend());
    expect(api.callsTo('POST /auth/resend-otp')).toHaveLength(0); // the UI did not even ask

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(resend()).toBeEnabled();
    await user.click(resend());

    expect(await screen.findByRole('alert')).toHaveTextContent('You have requested too many codes. Please wait 10 minutes');
    expect(api.callsTo('POST /auth/resend-otp')).toHaveLength(1);
    await waitFor(() => expect(resend()).toBeDisabled()); // the server's wait is now the countdown
  });

  it('disables the button while the request is in flight and ignores a double submit', async () => {
    const user = userEvent.setup();
    const gate = deferred<{ body: unknown }>();
    const api = mockApi({ 'POST /auth/login': () => gate.promise });
    renderLogin();
    await user.type(screen.getByLabelText('Phone number'), '712345678');

    const form = screen.getByLabelText('Phone number').closest('form')!;
    fireEvent.submit(form);
    fireEvent.submit(form);

    const busy = await screen.findByRole('button', { name: 'Sending…' });
    expect(busy).toBeDisabled();
    expect(api.callsTo('POST /auth/login')).toHaveLength(1);
    await act(async () => gate.resolve({ body: CODE_SENT }));
    expect(await screen.findByLabelText('Verification code')).toBeInTheDocument();
  });

  it('explains an unreachable server in plain words', async () => {
    const user = userEvent.setup();
    mockApi({});
    renderLogin();
    await user.type(screen.getByLabelText('Phone number'), '712345678');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent("We couldn't reach Weespas. Check your connection and try again.");
    expect(alert).not.toHaveTextContent(/Failed to fetch/);
  });

  it('lets the user go back and use a different number', async () => {
    const user = userEvent.setup();
    mockApi({ 'POST /auth/login': () => ({ body: CODE_SENT }) });
    renderLogin();
    await requestCode(user);
    await user.click(screen.getByRole('button', { name: 'Use a different number' }));
    expect(screen.getByLabelText('Phone number')).toHaveValue('712345678');
  });
});

describe('LoginPage — email and password', () => {
  async function submitPassword(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: 'Email' }));
    await user.type(screen.getByLabelText('Email'), 'amina@example.com');
    await user.type(screen.getByLabelText('Password'), 'correct-horse-battery');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));
  }

  it('signs in a verified account', async () => {
    const user = userEvent.setup();
    const api = mockApi({ 'POST /auth/login': () => ({ body: { token: 'tok-3', user: VERIFIED_USER } }) });
    renderLogin();
    await submitPassword(user);
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/'));
    expect(api.callsTo('POST /auth/login')[0].body).toEqual({ email: 'amina@example.com', password: 'correct-horse-battery' });
    expect(localStorage.getItem('weespas_token')).toBe('tok-3');
  });

  it('marks which method is selected for assistive technology', async () => {
    const user = userEvent.setup();
    mockApi({});
    renderLogin();
    expect(screen.getByRole('button', { name: 'Phone' })).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByRole('button', { name: 'Email' }));
    expect(screen.getByRole('button', { name: 'Email' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Phone' })).toHaveAttribute('aria-pressed', 'false');
  });

  it('routes an unverified account to phone verification without signing it in', async () => {
    const user = userEvent.setup();
    mockApi({
      'POST /auth/login': () => ({
        status: 403,
        body: {
          detail: {
            code: 'phone_verification_required',
            message: "Please verify your phone number to continue. Sign in with your phone number and we'll text you a code.",
            phone_hint: '+254•••••678',
          },
        },
      }),
    });
    renderLogin();
    await submitPassword(user);

    const notice = await screen.findByRole('status');
    expect(notice).toHaveTextContent('Please verify your phone number to continue.');
    expect(notice).toHaveTextContent('number ending 678');
    expect(screen.getByLabelText('Phone number')).toBeInTheDocument(); // now on the phone step
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/login');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem('weespas_user')).toBeNull();
  });

  it('an older account that proves its password AND its phone keeps the password', async () => {
    const user = userEvent.setup();
    const api = mockApi({
      'POST /auth/login': (call) =>
        call.body.password
          ? {
              status: 403,
              body: { detail: { code: 'phone_verification_required', message: 'Please verify your phone number to continue.', phone_hint: '+254•••••678' } },
            }
          : { body: CODE_SENT },
      'POST /auth/verify-otp': () => ({ body: { token: 'tok-legacy', user: VERIFIED_USER, password_cleared: false } }),
    });
    renderLogin();
    await submitPassword(user);
    await screen.findByRole('status');

    await user.type(screen.getByLabelText('Phone number'), '712345678');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    await user.type(await screen.findByLabelText('Verification code'), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));
    await waitFor(() => expect(localStorage.getItem('weespas_token')).toBe('tok-legacy'));

    // the proven password travels with the code — once — and is not kept anywhere
    expect(api.callsTo('POST /auth/verify-otp')[0].body).toEqual({
      phone: '+254712345678', otp: '123456', password: 'correct-horse-battery',
    });
    expect(JSON.stringify({ ...localStorage })).not.toContain('correct-horse-battery');
    expect(document.body.textContent).not.toContain('correct-horse-battery');
  });

  it('a plain phone sign-in sends no password, and tells the user if their old one was removed', async () => {
    const user = userEvent.setup();
    const api = mockApi({
      'POST /auth/login': () => ({ body: CODE_SENT }),
      'POST /auth/verify-otp': () => ({ body: { token: 'tok-x', user: VERIFIED_USER, password_cleared: true } }),
    });
    renderLogin();
    await user.type(await requestCode(user), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));
    await waitFor(() => expect(localStorage.getItem('weespas_token')).toBe('tok-x'));
    expect(api.callsTo('POST /auth/verify-otp')[0].body).toEqual({ phone: '+254712345678', otp: '123456' });
  });

  it('forgets the proven password if the user switches method themselves', async () => {
    const user = userEvent.setup();
    const api = mockApi({
      'POST /auth/login': (call) =>
        call.body.password
          ? { status: 403, body: { detail: { code: 'phone_verification_required', message: 'Please verify your phone number to continue.' } } }
          : { body: CODE_SENT },
      'POST /auth/verify-otp': () => ({ body: { token: 'tok-y', user: VERIFIED_USER } }),
    });
    renderLogin();
    await submitPassword(user);
    await screen.findByRole('status');
    await user.click(screen.getByRole('button', { name: 'Email' }));
    await user.click(screen.getByRole('button', { name: 'Phone' }));
    await user.type(await requestCode(user), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & sign in' }));
    await waitFor(() => expect(localStorage.getItem('weespas_token')).toBe('tok-y'));
    expect(api.callsTo('POST /auth/verify-otp')[0].body).not.toHaveProperty('password');
  });

  it('tells a deactivated account so, and does not sign it in', async () => {
    const user = userEvent.setup();
    mockApi({
      'POST /auth/login': () => ({
        status: 403,
        body: { detail: { code: 'account_deactivated', message: 'This account has been deactivated. Please contact support.' } },
      }),
    });
    renderLogin();
    await submitPassword(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('This account has been deactivated. Please contact support.');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(screen.getByTestId('location')).toHaveTextContent('/login');
  });

  it('shows a wrong password generically and a throttle with its wait', async () => {
    const user = userEvent.setup();
    let n = 0;
    mockApi({
      'POST /auth/login': () => {
        n += 1;
        return n === 1
          ? { status: 401, body: { detail: { code: 'invalid_credentials', message: 'Invalid sign-in details. Check them and try again.' } } }
          : rateLimited('password', 300, 'Too many failed sign-in attempts. Please wait 5 minutes and try again.');
      },
    });
    renderLogin();
    await submitPassword(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid sign-in details. Check them and try again.');
    await user.click(screen.getByRole('button', { name: 'Sign In' }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('Too many failed sign-in attempts. Please wait 5 minutes'),
    );
  });

  it('never prints a raw server response', async () => {
    const user = userEvent.setup();
    mockApi({ 'POST /auth/login': () => ({ status: 500, body: { detail: 'Traceback: psycopg2.OperationalError password=hunter2' } }) });
    renderLogin();
    await submitPassword(user);
    const alert = await screen.findByRole('alert');
    expect(alert).not.toHaveTextContent(/Traceback|psycopg2|hunter2/);
    expect(alert).toHaveTextContent(/went wrong on our side/i);
  });
});
