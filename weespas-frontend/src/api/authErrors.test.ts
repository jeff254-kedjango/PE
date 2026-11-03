import { describe, it, expect } from 'vitest';
import { AuthError, authErrorMessage, networkError, parseAuthError } from './authErrors';

function reply(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(body === undefined ? null : typeof body === 'string' ? body : JSON.stringify(body), {
    status,
    headers,
  });
}

describe('parseAuthError', () => {
  it('reads the structured {code, message} detail the auth endpoints return', async () => {
    const err = await parseAuthError(
      reply(401, { detail: { code: 'invalid_code', message: 'That code is incorrect or has expired.', remaining_attempts: 3 } }),
      'fallback',
    );
    expect(err).toBeInstanceOf(AuthError);
    expect(err.code).toBe('invalid_code');
    expect(err.message).toBe('That code is incorrect or has expired.');
    expect(err.remainingAttempts).toBe(3);
    expect(err.status).toBe(401);
  });

  it('carries the wait time of a 429 from the body, falling back to the Retry-After header', async () => {
    const fromBody = await parseAuthError(
      reply(429, { detail: { code: 'rate_limited', reason: 'cooldown', retry_after: 42, message: 'Please wait 42 seconds.' } }),
      'fallback',
    );
    expect(fromBody.retryAfter).toBe(42);
    expect(fromBody.reason).toBe('cooldown');

    const fromHeader = await parseAuthError(reply(429, { detail: 'slow down' }, { 'Retry-After': '17' }), 'fallback');
    expect(fromHeader.code).toBe('rate_limited');
    expect(fromHeader.retryAfter).toBe(17);
  });

  it('keeps plain string details (legacy endpoints)', async () => {
    const err = await parseAuthError(reply(400, { detail: 'Phone number is unchanged' }), 'fallback');
    expect(err.message).toBe('Phone number is unchanged');
  });

  it('turns a 422 validation list into one readable sentence — never "[object Object]"', async () => {
    const err = await parseAuthError(
      reply(422, { detail: [{ loc: ['body', 'phone'], msg: 'Value error, Invalid phone number format', type: 'value_error' }] }),
      'fallback',
    );
    expect(err.code).toBe('validation');
    expect(err.message).toBe('Invalid phone number format');
    expect(err.message).not.toContain('[object Object]');
  });

  it('never surfaces a raw server body, markup or JSON', async () => {
    const html = await parseAuthError(reply(500, '<html><body>Traceback (most recent call last)…</body></html>'), 'fallback');
    expect(html.message).not.toMatch(/Traceback|<html>/);
    expect(html.message).toMatch(/went wrong on our side/i);

    const jsonString = await parseAuthError(reply(400, { detail: '{"sql": "SELECT * FROM users"}' }), 'Could not sign in.');
    expect(jsonString.message).toBe('Could not sign in.');

    const empty = await parseAuthError(reply(400, undefined), 'Could not sign in.');
    expect(empty.message).toBe('Could not sign in.');
  });

  it('ignores unknown machine codes instead of trusting them', async () => {
    const err = await parseAuthError(reply(400, { detail: { code: 'grant_admin', message: 'No.' } }), 'fallback');
    expect(err.code).toBe('unknown');
  });

  it('passes through a structured 503 so the "temporarily unavailable" copy is shown', async () => {
    const err = await parseAuthError(
      reply(503, { detail: { code: 'verification_unavailable', message: 'Verification is temporarily unavailable. Please try again in a moment.' } }),
      'fallback',
    );
    expect(err.code).toBe('verification_unavailable');
    expect(err.message).toMatch(/temporarily unavailable/);
  });
});

describe('authErrorMessage / networkError', () => {
  it('never shows the browser\'s "Failed to fetch"', () => {
    expect(networkError().message).toMatch(/couldn't reach Weespas/i);
    expect(authErrorMessage(new TypeError('Failed to fetch'), 'Please try again.')).toBe('Please try again.');
  });

  it('uses the AuthError message when there is one', () => {
    expect(authErrorMessage(new AuthError('Nope', { status: 401, code: 'invalid_code' }), 'x')).toBe('Nope');
  });
});
