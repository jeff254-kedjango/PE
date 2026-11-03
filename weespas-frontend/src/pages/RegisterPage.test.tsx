// Sign-up page: real AuthProvider + real page, only fetch is replaced.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import RegisterPage from './RegisterPage';
import { VERIFIED_USER, deferred, mockApi, rateLimited, renderWithAuth } from '../test-utils/authHarness';

const PENDING = {
  status: 202,
  body: {
    verification_required: true,
    registration_id: 'reg-abc-123',
    phone_hint: '+254•••••678',
    message: 'We sent a 6-digit code to your phone. Enter it to finish creating your account.',
    expires_in: 300,
    resend_after: 60,
  },
};

const UNAVAILABLE = {
  status: 409,
  body: {
    detail: {
      code: 'registration_unavailable',
      message: "We couldn't create an account with these details. If you already have an account, sign in instead; otherwise contact support.",
    },
  },
};

function renderRegister() {
  return renderWithAuth(<RegisterPage />, { route: '/register', path: '/register' });
}

async function fillForm(user: ReturnType<typeof userEvent.setup>, phone = '712345678') {
  await user.type(screen.getByLabelText('Full Name'), 'Amina Otieno');
  await user.type(screen.getByLabelText('Phone Number'), phone);
  await user.type(screen.getByLabelText('Email'), 'amina@example.com');
  await user.type(screen.getByLabelText('Password'), 'correct-horse-battery');
  await user.click(screen.getByRole('checkbox'));
}

async function submitForm(user: ReturnType<typeof userEvent.setup>, phone?: string) {
  await fillForm(user, phone);
  await user.click(screen.getByRole('button', { name: 'Create Account' }));
}

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('RegisterPage', () => {
  it('submitting the form asks for the phone code — it does NOT sign the user in', async () => {
    const user = userEvent.setup();
    const api = mockApi({ 'POST /auth/register': () => PENDING });
    const { container } = renderRegister();
    await submitForm(user);

    expect(await screen.findByRole('heading', { name: 'Verify your phone' })).toBeInTheDocument();
    expect(screen.getByLabelText('Verification code')).toHaveFocus();
    expect(screen.getByText(/code we sent to/i)).toHaveTextContent('+254•••••678');
    // not signed in, not navigated, nothing stored
    expect(screen.getByTestId('location')).toHaveTextContent('/register');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    expect(localStorage.getItem('weespas_user')).toBeNull();
    expect(screen.queryByText('Account created!')).not.toBeInTheDocument();
    expect(container.textContent).not.toMatch(/\d{6}/); // no code on screen

    expect(api.callsTo('POST /auth/register')[0].body).toEqual({
      name: 'Amina Otieno',
      phone: '+254712345678',
      email: 'amina@example.com',
      password: 'correct-horse-battery',
    });
  });

  it('accepts the local 07… format (it used to be sent as an invalid 13-digit number)', async () => {
    const user = userEvent.setup();
    const api = mockApi({ 'POST /auth/register': () => PENDING });
    renderRegister();
    await submitForm(user, '0712345678');
    await screen.findByLabelText('Verification code');
    expect(api.callsTo('POST /auth/register')[0].body.phone).toBe('+254712345678');
  });

  it('a pasted international number is sent intact', async () => {
    const user = userEvent.setup();
    const api = mockApi({ 'POST /auth/register': () => PENDING });
    renderRegister();
    await user.type(screen.getByLabelText('Full Name'), 'Amina Otieno');
    await user.click(screen.getByLabelText('Phone Number'));
    await user.paste('+254 712 345 678');
    await user.type(screen.getByLabelText('Email'), 'amina@example.com');
    await user.type(screen.getByLabelText('Password'), 'correct-horse-battery');
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'Create Account' }));
    await screen.findByLabelText('Verification code');
    expect(api.callsTo('POST /auth/register')[0].body.phone).toBe('+254712345678');
  });

  it('rejects a number that is not a Kenyan mobile before calling the server', async () => {
    const user = userEvent.setup();
    const api = mockApi({});
    renderRegister();
    await fillForm(user, '254712345'); // nine digits, but not a 7xx / 1xx mobile
    expect(screen.getByRole('button', { name: 'Create Account' })).toBeDisabled();
    expect(api.calls).toHaveLength(0);
  });

  it('a valid code creates the account, signs in and leaves the page', async () => {
    const user = userEvent.setup();
    const api = mockApi({
      'POST /auth/register': () => PENDING,
      'POST /auth/register/verify': () => ({ status: 201, body: { token: 'tok-new', user: VERIFIED_USER } }),
    });
    renderRegister();
    await submitForm(user);
    await user.type(await screen.findByLabelText('Verification code'), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & create account' }));

    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/'));
    expect(api.callsTo('POST /auth/register/verify')[0].body).toEqual({ registration_id: 'reg-abc-123', otp: '123456' });
    expect(localStorage.getItem('weespas_token')).toBe('tok-new');
  });

  it('a wrong code shows an alert and the account is still not created', async () => {
    const user = userEvent.setup();
    mockApi({
      'POST /auth/register': () => PENDING,
      'POST /auth/register/verify': () => ({
        status: 401,
        body: { detail: { code: 'invalid_code', message: 'That code is incorrect or has expired. Check the code, or request a new one.' } },
      }),
    });
    renderRegister();
    await submitForm(user);
    await user.type(await screen.findByLabelText('Verification code'), '000000');
    await user.click(screen.getByRole('button', { name: 'Verify & create account' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That code is incorrect or has expired.');
    expect(screen.getByTestId('location')).toHaveTextContent('/register');
    expect(localStorage.getItem('weespas_token')).toBeNull();
    await waitFor(() => expect(screen.getByLabelText('Verification code')).toHaveFocus());
  });

  it('too many wrong codes shows the wait and blocks asking for another', async () => {
    const user = userEvent.setup();
    mockApi({
      'POST /auth/register': () => PENDING,
      'POST /auth/register/verify': () =>
        rateLimited('locked', 900, 'Too many incorrect codes. For your security, please wait 15 minutes before trying again.'),
    });
    renderRegister();
    await submitForm(user);
    await user.type(await screen.findByLabelText('Verification code'), '000000');
    await user.click(screen.getByRole('button', { name: 'Verify & create account' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('please wait 15 minutes');
    await waitFor(() => expect(screen.getByRole('button', { name: /new code/i })).toBeDisabled());
  });

  it('an expired sign-up returns to the form with the details intact and says why', async () => {
    const user = userEvent.setup();
    mockApi({
      'POST /auth/register': () => PENDING,
      'POST /auth/register/verify': () => ({
        status: 410,
        body: { detail: { code: 'registration_expired', message: 'Your sign-up session has expired. Please start again.' } },
      }),
    });
    renderRegister();
    await submitForm(user);
    await user.type(await screen.findByLabelText('Verification code'), '123456');
    await user.click(screen.getByRole('button', { name: 'Verify & create account' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Your sign-up session has expired. Please start again.');
    expect(screen.getByLabelText('Full Name')).toHaveValue('Amina Otieno');
    expect(screen.getByLabelText('Email')).toHaveValue('amina@example.com');
    expect(screen.getByLabelText('Phone Number')).toHaveValue('712345678');
    expect(screen.getByRole('button', { name: 'Create Account' })).toBeEnabled();
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });

  it('resend goes through the server, which may refuse it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const api = mockApi({
      'POST /auth/register': () => ({ ...PENDING, body: { ...PENDING.body, resend_after: 2 } }),
      'POST /auth/register/resend': () =>
        rateLimited('send_limit', 600, 'You have requested too many codes. Please wait 10 minutes and try again.'),
    });
    renderRegister();
    await submitForm(user);
    await screen.findByLabelText('Verification code');
    const resend = () => screen.getByRole('button', { name: /new code/i });
    expect(resend()).toBeDisabled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    await user.click(resend());
    expect(await screen.findByRole('alert')).toHaveTextContent('You have requested too many codes.');
    expect(api.callsTo('POST /auth/register/resend')[0].body).toEqual({ registration_id: 'reg-abc-123' });
    await waitFor(() => expect(resend()).toBeDisabled());
  });

  it('an unavailable phone/email gets one generic message and a way to sign in', async () => {
    const user = userEvent.setup();
    mockApi({ 'POST /auth/register': () => UNAVAILABLE });
    renderRegister();
    await submitForm(user);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent("We couldn't create an account with these details.");
    expect(alert).not.toHaveTextContent(/deactivat|already registered|email already|phone number already/i);
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login');
    expect(screen.queryByLabelText('Verification code')).not.toBeInTheDocument();
    expect(localStorage.getItem('weespas_token')).toBeNull();
  });

  it('shows field errors next to their fields, announced and linked', async () => {
    const user = userEvent.setup();
    const api = mockApi({});
    renderRegister();
    await user.type(screen.getByLabelText('Full Name'), 'Amina');
    await user.type(screen.getByLabelText('Phone Number'), '7123');
    await user.type(screen.getByLabelText('Email'), 'amina@example.com');
    await user.type(screen.getByLabelText('Password'), 'correct-horse-battery');
    await user.click(screen.getByRole('checkbox'));
    // The submit button stays disabled for an incomplete form…
    expect(screen.getByRole('button', { name: 'Create Account' })).toBeDisabled();
    // …and a keyboard submit is validated rather than sent.
    fireEvent.submit(screen.getByLabelText('Full Name').closest('form')!);

    const phone = screen.getByLabelText('Phone Number');
    expect(phone).toHaveAttribute('aria-invalid', 'true');
    expect(phone).toHaveAccessibleDescription(/valid Kenyan phone number/i);
    expect(api.calls).toHaveLength(0);
  });

  it('disables the button while the request is in flight and ignores a double submit', async () => {
    const user = userEvent.setup();
    const gate = deferred<{ status: number; body: unknown }>();
    const api = mockApi({ 'POST /auth/register': () => gate.promise });
    renderRegister();
    await fillForm(user);

    const form = screen.getByLabelText('Full Name').closest('form')!;
    fireEvent.submit(form);
    fireEvent.submit(form);

    const busy = await screen.findByRole('button', { name: /Sending code/ });
    expect(busy).toBeDisabled();
    expect(api.callsTo('POST /auth/register')).toHaveLength(1);
    await act(async () => gate.resolve(PENDING));
    expect(await screen.findByLabelText('Verification code')).toBeInTheDocument();
  });

  it('lets the user go back and edit their details', async () => {
    const user = userEvent.setup();
    mockApi({ 'POST /auth/register': () => PENDING });
    renderRegister();
    await submitForm(user);
    await screen.findByLabelText('Verification code');
    await user.click(screen.getByRole('button', { name: 'Edit my details' }));
    expect(screen.getByLabelText('Email')).toHaveValue('amina@example.com');
  });
});
