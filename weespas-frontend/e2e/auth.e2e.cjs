// Browser end-to-end tests for sign-up, phone verification, sign-in and account lifecycle.
//
// Real browser → real Vite frontend → real Weespas API (2 workers) → real Postgres + Redis,
// all throwaway (see run-auth-e2e.sh). The only test double is SMS delivery: the API writes
// each code to a local outbox file instead of texting it, and these tests read the code from
// that file exactly as a person would read it from their phone.
//
// Each scenario asserts what a user sees AND what the server did (status codes, response
// bodies, stored session), so a UI that merely *looks* right cannot pass.
const { test, expect } = require('@playwright/test');
const h = require('./helpers.cjs');

const INVALID_CODE_COPY = 'That code is incorrect or has expired. Check the code, or request a new one.';

let authBodies;
let pageErrors;

test.beforeEach(async ({ page }) => {
  authBodies = h.recordAuthResponses(page);
  pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(String(err && err.message ? err.message : err)));
});

// The app must not throw while going through these journeys.
test.afterEach(async () => {
  expect(pageErrors, 'uncaught exception in the page').toEqual([]);
});

// No response the browser received may contain a code that was issued — for ANY phone.
test.afterEach(async () => {
  const everything = authBodies.join('\n');
  for (const { code } of h.readOutbox()) {
    expect(new RegExp(`(?<!\\d)${code}(?!\\d)`).test(everything), 'an issued code appeared in an API response').toBe(false);
  }
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenarios 1–3: sign-up requires the phone code; a valid code completes it
// ─────────────────────────────────────────────────────────────────────────────

test('sign-up: valid details lead to a verification step, and only the code creates the account', async ({ page }) => {
  const card = h.card(page);
  const person = h.newPerson('signup');

  // 1. Navigate to registration the way a visitor would.
  await page.goto('/login');
  await card.getByRole('link', { name: 'Sign Up' }).click();
  await expect(page).toHaveURL(/\/register$/);
  await expect(page.getByRole('heading', { name: 'Create your account' })).toBeVisible();

  // The submit button is not usable until the form is complete.
  await expect(card.getByRole('button', { name: 'Create Account' })).toBeDisabled();
  await h.fillSignUpForm(page, person);
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/register')),
    card.getByRole('button', { name: 'Create Account' }).click(),
  ]);

  // 2. Verification is required: no token, no user, no code in the answer.
  expect(response.status()).toBe(202);
  const pending = await response.json();
  expect(pending.verification_required).toBe(true);
  expect(pending).not.toHaveProperty('token');
  expect(pending).not.toHaveProperty('user');
  expect(pending).not.toHaveProperty('otp');
  expect(JSON.stringify(pending)).not.toContain(person.phone); // only a masked hint

  await expect(page.getByRole('heading', { name: 'Verify your phone' })).toBeVisible();
  await expect(h.codeField(page)).toBeFocused();
  await expect(page).toHaveURL(/\/register$/);
  expect(await h.storedToken(page)).toBeNull();

  const code = await h.nextCode(person.phone);
  expect(JSON.stringify(pending)).not.toContain(code);
  await expect(page.locator('body')).not.toContainText(code); // never shown on screen

  // …and the account does not exist yet: its password cannot sign in.
  const api = await h.apiContext();
  const early = await api.post('auth/login', { data: { email: person.email, password: person.password } });
  expect(early.status()).toBe(401);

  // 3. The code from the phone completes sign-up and signs the user in.
  await h.codeField(page).fill(code);
  const [verify] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/register/verify')),
    card.getByRole('button', { name: 'Verify & create account' }).click(),
  ]);
  expect(verify.status()).toBe(201);
  await expect(page).toHaveURL(/\/$/);
  const token = await h.storedToken(page);
  expect(token).toBeTruthy();

  await page.goto('/profile');
  await expect(page.getByRole('heading', { name: 'My Profile' })).toBeVisible();
  await expect(page.getByRole('heading', { name: person.name })).toBeVisible();

  const me = await api.get('auth/me', { headers: { Authorization: `Bearer ${token}` } });
  expect(me.status()).toBe(200);
  expect((await me.json()).phone_verified).toBe(true);
  await api.dispose();
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenario 4: invalid and expired codes
// ─────────────────────────────────────────────────────────────────────────────

test('sign-up: a wrong code and an expired code are refused with a clear message, and a new code recovers', async ({ page }) => {
  const card = h.card(page);
  const person = h.newPerson('badcode');
  await h.startSignUpViaUi(page, person);
  await expect(page.getByRole('heading', { name: 'Verify your phone' })).toBeVisible();
  const code = await h.nextCode(person.phone);

  // Wrong code.
  await h.codeField(page).fill(h.wrongCode(code));
  const [wrong] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/register/verify')),
    card.getByRole('button', { name: 'Verify & create account' }).click(),
  ]);
  expect(wrong.status()).toBe(401);
  await expect(card.getByRole('alert')).toHaveText(new RegExp(INVALID_CODE_COPY.replace(/[.,]/g, '\\$&')));
  await expect(page.getByRole('heading', { name: 'Verify your phone' })).toBeVisible();
  await expect(h.codeField(page)).toHaveValue('');
  await expect(h.codeField(page)).toBeFocused();
  expect(await h.storedToken(page)).toBeNull();

  // Expired code: let the stored code reach its TTL, then enter the (formerly) right one.
  expect(await h.expireActiveCodes()).toBeGreaterThan(0);
  await h.codeField(page).fill(code);
  const [expired] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/register/verify')),
    card.getByRole('button', { name: 'Verify & create account' }).click(),
  ]);
  expect(expired.status()).toBe(401);
  await expect(card.getByRole('alert')).toContainText('incorrect or has expired');
  expect(await h.storedToken(page)).toBeNull();

  // Recover: request a new code once the cooldown has passed, and finish.
  const resend = card.getByRole('button', { name: /new code/i });
  await expect(resend).toBeEnabled({ timeout: 20_000 });
  await resend.click();
  await expect(card.getByRole('status')).toContainText('We sent a new code');
  const fresh = await h.nextCode(person.phone, 1);
  await h.codeField(page).fill(fresh);
  await card.getByRole('button', { name: 'Verify & create account' }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(await h.storedToken(page)).toBeTruthy();
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenario 5: attempt limit and resend limits are enforced by the server
// ─────────────────────────────────────────────────────────────────────────────

test('sign-in: five wrong codes lock the number — the right code and new codes are then refused', async ({ page }) => {
  const card = h.card(page);
  const person = await h.signUpViaApi(h.newPerson('lock'));
  const seen = h.codesFor(person.phone).length;
  await h.requestLoginCodeViaUi(page, person);
  await expect(h.codeField(page)).toBeFocused();
  const code = await h.nextCode(person.phone, seen);
  const submit = card.getByRole('button', { name: 'Verify & sign in' });

  const statuses = [];
  for (let attempt = 1; attempt <= 5; attempt += 1) {
    await h.codeField(page).fill(h.wrongCode(code));
    const [resp] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/auth/verify-otp')),
      submit.click(),
    ]);
    statuses.push(resp.status());
    await expect(card.getByRole('alert')).toBeVisible();
    await expect(h.codeField(page)).toBeEnabled();
  }
  expect(statuses).toEqual([401, 401, 401, 401, 429]);
  await expect(card.getByRole('alert')).toContainText('Too many incorrect codes');
  await expect(card.getByRole('alert')).toContainText(/wait \d+ (minute|second)/);
  // The UI does not offer a way round it…
  await expect(card.getByRole('button', { name: /new code/i })).toBeDisabled();
  expect(await h.storedToken(page)).toBeNull();

  // …and neither does the API: the CORRECT code and a fresh code request are both refused.
  const api = await h.apiContext();
  const rightCode = await api.post('auth/verify-otp', { data: { phone: person.phone, otp: code } });
  expect(rightCode.status()).toBe(429);
  expect((await rightCode.json()).detail.reason).toBe('locked');
  expect(Number(rightCode.headers()['retry-after'])).toBeGreaterThan(0);
  const before = h.codesFor(person.phone).length;
  expect((await api.post('auth/resend-otp', { data: { phone: person.phone } })).status()).toBe(429);
  expect((await api.post('auth/login', { data: { phone: person.phone } })).status()).toBe(429);
  expect(h.codesFor(person.phone).length).toBe(before); // nothing was texted while locked
  await api.dispose();

  // A fresh page asking for a code is told the same thing.
  await h.requestLoginCodeViaUi(page, person);
  await expect(card.getByRole('alert')).toContainText('Too many incorrect codes');
  await expect(h.codeField(page)).toHaveCount(0);
});

test('sign-in: resending waits out the cooldown, replaces the old code, and is capped per number', async ({ page }) => {
  const card = h.card(page);
  // Sends to this number so far: 1 (the sign-up code). The cap is 3 per 15 minutes.
  const person = await h.signUpViaApi(h.newPerson('resend'));
  let seen = h.codesFor(person.phone).length;
  expect(seen).toBe(1);
  await h.requestLoginCodeViaUi(page, person); // send #2
  const first = await h.nextCode(person.phone, seen);
  seen += 1;

  // During the cooldown the button is disabled and counts down in words…
  const resend = card.getByRole('button', { name: /new code/i });
  await expect(resend).toBeDisabled();
  await expect(resend).toContainText(/Send a new code in \d+s/);
  // …and the server refuses anyway if asked directly (the UI is not the control).
  const api = await h.apiContext();
  const early = await api.post('auth/resend-otp', { data: { phone: person.phone } });
  expect(early.status()).toBe(429);
  expect((await early.json()).detail.reason).toBe('cooldown');
  expect(Number(early.headers()['retry-after'])).toBeGreaterThan(0);
  expect(h.codesFor(person.phone).length).toBe(seen);

  // After the cooldown: a new code is sent (#3) and the old one stops working.
  await expect(resend).toBeEnabled({ timeout: 20_000 });
  await resend.click();
  await expect(card.getByRole('status')).toContainText('We sent a new code. The previous code no longer works.');
  await expect(resend).toBeDisabled(); // the cooldown restarted
  const second = await h.nextCode(person.phone, seen);
  seen += 1;
  if (second !== first) {
    await h.codeField(page).fill(first);
    const [stale] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/auth/verify-otp')),
      card.getByRole('button', { name: 'Verify & sign in' }).click(),
    ]);
    expect(stale.status()).toBe(401);
    await expect(card.getByRole('alert')).toContainText('incorrect or has expired');
  }

  // A fourth send inside the window is refused by the server, and the page says so.
  await expect(resend).toBeEnabled({ timeout: 20_000 });
  const [capped] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/resend-otp')),
    resend.click(),
  ]);
  expect(capped.status()).toBe(429);
  expect((await capped.json()).detail.reason).toBe('send_limit');
  await expect(card.getByRole('alert')).toContainText('You have requested too many codes');
  await expect(resend).toBeDisabled();
  expect(h.codesFor(person.phone).length).toBe(seen); // nothing more was texted

  // The last code that WAS sent still signs the user in.
  await h.codeField(page).fill(second);
  await card.getByRole('button', { name: 'Verify & sign in' }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(await h.storedToken(page)).toBeTruthy();
  await api.dispose();
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenario 6: a verified user signs in (phone code, then email + password)
// ─────────────────────────────────────────────────────────────────────────────

test('a verified user can sign in with a phone code, sign out, and sign in with a password', async ({ page }) => {
  const card = h.card(page);
  const person = await h.signUpViaApi(h.newPerson('login'));
  const seen = h.codesFor(person.phone).length;

  await h.requestLoginCodeViaUi(page, person);
  await expect(card.getByText(/code we sent to/i)).toContainText(`+254 ${person.local}`);
  const code = await h.nextCode(person.phone, seen);
  await h.codeField(page).fill(code);
  await card.getByRole('button', { name: 'Verify & sign in' }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(await h.storedToken(page)).toBeTruthy();

  await page.goto('/profile');
  await expect(page.getByRole('heading', { name: person.name })).toBeVisible();

  // Sign out: the session is gone from the browser and the profile is closed again.
  await page.getByRole('button', { name: 'Sign Out' }).click();
  await page.getByRole('button', { name: 'Sign Out' }).last().click();
  await expect.poll(() => h.storedToken(page)).toBeNull();
  await page.goto('/profile');
  await expect(page.getByRole('heading', { name: 'Your Profile' })).toBeVisible();
  await expect(page.getByRole('heading', { name: person.name })).toHaveCount(0);

  // The used code cannot be replayed.
  const api = await h.apiContext();
  expect((await api.post('auth/verify-otp', { data: { phone: person.phone, otp: code } })).status()).toBe(401);
  await api.dispose();

  // Password sign-in.
  await h.passwordLoginViaUi(page, person.email, person.password);
  await expect(page).toHaveURL(/\/$/);
  await page.goto('/profile');
  await expect(page.getByRole('heading', { name: person.name })).toBeVisible();
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenario 7: a deactivated account cannot come back through public registration
// ─────────────────────────────────────────────────────────────────────────────

test('a deactivated account cannot regain access by registering again, or by any sign-in route', async ({ page }) => {
  const card = h.card(page);
  const person = await h.signUpViaApi(h.newPerson('deactivated'));
  const admin = await h.adminApi();
  const off = await admin.patch(`admin/users/${person.id}/status`, { data: { active: false } });
  expect(off.status()).toBe(200);
  const textsBefore = h.codesFor(person.phone).length;

  // Re-register with the same email + phone and a NEW password.
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/register')),
    (async () => {
      await page.goto('/register');
      await h.fillSignUpForm(page, { ...person, password: 'a-brand-new-password' });
      await card.getByRole('button', { name: 'Create Account' }).click();
    })(),
  ]);
  expect(response.status()).toBe(409);
  const alert = card.getByRole('alert');
  await expect(alert).toContainText("We couldn't create an account with these details.");
  await expect(alert).not.toContainText(/deactivat/i); // does not reveal WHY
  await expect(alert.getByRole('link', { name: 'Sign in' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Verify your phone' })).toHaveCount(0);
  expect(await h.storedToken(page)).toBeNull();
  expect(h.codesFor(person.phone).length).toBe(textsBefore); // no code was sent

  // Server-side truth: still deactivated, same account, nothing replaced.
  const row = await (await admin.get(`admin/users/${person.id}`)).json();
  expect(row.is_active).toBe(false);
  expect(row.email).toBe(person.email);
  expect(row.name).toBe(person.name);
  const api = await h.apiContext();
  expect((await api.post('auth/login', { data: { email: person.email, password: 'a-brand-new-password' } })).status()).toBe(401);

  // Password sign-in: told it is deactivated (the password was proven), no session.
  await h.passwordLoginViaUi(page, person.email, person.password);
  await expect(card.getByRole('alert')).toHaveText('This account has been deactivated. Please contact support.');
  await expect(page).toHaveURL(/\/login$/);
  expect(await h.storedToken(page)).toBeNull();

  // Phone-code sign-in: the page looks the same as for any number, but nothing is texted.
  await h.requestLoginCodeViaUi(page, person);
  await expect(h.codeField(page)).toBeVisible();
  await h.sleep(1500);
  expect(h.codesFor(person.phone).length).toBe(textsBefore);

  // A session token issued BEFORE deactivation is dead: the profile stays closed.
  await page.evaluate(([token, user]) => {
    window.localStorage.setItem('weespas_token', token);
    window.localStorage.setItem('weespas_user', JSON.stringify(user));
  }, [person.token, { id: person.id, name: person.name, email: person.email, phone: person.phone, role: 'user' }]);
  await page.goto('/profile');
  // (lands on the profile sign-in prompt, or on /login if another call with the dead token
  // answered 401 first — either way signed out, with the stored session wiped)
  await expect(page.getByRole('heading', { name: /^(Your Profile|Welcome back)$/ })).toBeVisible();
  await expect(page.getByRole('heading', { name: person.name })).toHaveCount(0);
  await expect.poll(() => h.storedToken(page)).toBeNull();
  expect((await api.get('auth/me', { headers: { Authorization: `Bearer ${person.token}` } })).status()).toBe(401);

  // Only an administrator can bring it back — explicitly.
  expect((await admin.patch(`admin/users/${person.id}/status`, { data: { active: true } })).status()).toBe(200);
  const back = await api.post('auth/login', { data: { email: person.email, password: person.password } });
  expect(back.status()).toBe(200);
  await api.dispose();
  await admin.dispose();
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenario 8: errors, loading indicators and disabled controls
// ─────────────────────────────────────────────────────────────────────────────

test('sign-in shows loading state, blocks duplicate submissions and explains failures', async ({ page }) => {
  const card = h.card(page);
  const person = await h.signUpViaApi(h.newPerson('loading'));

  // Hold the request so the in-flight state can be observed, and count requests.
  let loginRequests = 0;
  await page.route('**/api/v1/auth/login', async (route) => {
    loginRequests += 1;
    await h.sleep(1200);
    await route.continue();
  });
  await page.goto('/login');
  await card.getByLabel('Phone number').fill(person.local);
  const send = card.getByRole('button', { name: 'Send code' });
  await send.dblclick(); // an impatient double tap
  const busy = card.getByRole('button', { name: 'Sending…' });
  await expect(busy).toBeVisible();
  await expect(busy).toBeDisabled();
  await expect(h.codeField(page)).toBeVisible();
  expect(loginRequests).toBe(1);
  await page.unroute('**/api/v1/auth/login');

  // Wrong password: a generic message that does not say which part was wrong.
  await h.passwordLoginViaUi(page, person.email, 'definitely-not-it');
  await expect(card.getByRole('alert')).toHaveText('Invalid sign-in details. Check them and try again.');
  expect(await h.storedToken(page)).toBeNull();

  // Unknown account: the same message.
  await h.passwordLoginViaUi(page, 'nobody-here@authtest.example', 'definitely-not-it');
  await expect(card.getByRole('alert')).toHaveText('Invalid sign-in details. Check them and try again.');

  // Client-side validation happens before any request.
  await page.goto('/login');
  await card.getByLabel('Phone number').fill('7123');
  await card.getByRole('button', { name: 'Send code' }).click();
  await expect(card.getByRole('alert')).toContainText('Enter a valid phone number');

  // The API cannot be reached: plain words, not "Failed to fetch".
  await page.route('**/api/v1/auth/login', (route) => route.abort('connectionrefused'));
  await card.getByLabel('Phone number').fill(person.local);
  await card.getByRole('button', { name: 'Send code' }).click();
  await expect(card.getByRole('alert')).toHaveText("We couldn't reach Weespas. Check your connection and try again.");
  await expect(card.getByRole('button', { name: 'Send code' })).toBeEnabled(); // usable again
});

// ─────────────────────────────────────────────────────────────────────────────
// Scenario 9: protected routes
// ─────────────────────────────────────────────────────────────────────────────

test('protected pages stay closed to anonymous visitors and to stale or forged browser state', async ({ page }) => {
  const card = h.card(page);
  // Record whether the admin screen was EVER painted, even for a frame.
  await page.addInitScript(() => {
    window.__adminSeen = false;
    new MutationObserver(() => {
      if ([...document.querySelectorAll('h1')].some((el) => el.textContent.trim() === 'Admin Panel')) {
        window.__adminSeen = true;
      }
    }).observe(document, { childList: true, subtree: true });
  });

  // Anonymous.
  // (Depending on which of the page's own data calls answers first, an anonymous visitor is
  // sent to the profile sign-in prompt or to /login. Either way: never the page.)
  for (const path of ['/admin', '/staff', '/stats']) {
    await page.goto(path);
    await expect(page).toHaveURL(/\/(profile|login)$/);
    await expect(page.getByRole('heading', { name: /^(Your Profile|Welcome back)$/ })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Admin Panel' })).toHaveCount(0);
  }
  await page.goto('/trade');
  await expect(page.getByText(/Sign in to see what.s selling around you/)).toBeVisible();
  expect(await page.evaluate(() => window.__adminSeen)).toBe(false);

  // Forged state: a made-up token and a stored user claiming to be an admin.
  await page.evaluate(() => {
    window.localStorage.setItem('weespas_token', 'not.a.real.token');
    window.localStorage.setItem('weespas_user', JSON.stringify({
      id: 'x', name: 'Mallory', email: 'm@example.com', phone: '+254700000000', role: 'admin', roles: ['admin'],
    }));
  });
  await page.goto('/admin');
  await expect(page).toHaveURL(/\/(profile|login)$/);
  await expect(page.getByRole('heading', { name: /^(Your Profile|Welcome back)$/ })).toBeVisible();
  expect(await page.evaluate(() => window.__adminSeen)).toBe(false);
  await expect.poll(() => h.storedToken(page)).toBeNull();
  expect(await page.evaluate(() => window.localStorage.getItem('weespas_user'))).toBeNull();

  // A real but ordinary session with an inflated stored role: still not an admin.
  const person = await h.signUpViaApi(h.newPerson('plain'));
  await page.evaluate(([token, user]) => {
    window.localStorage.setItem('weespas_token', token);
    window.localStorage.setItem('weespas_user', JSON.stringify(user));
  }, [person.token, { id: person.id, name: person.name, email: person.email, phone: person.phone, role: 'admin', roles: ['admin'] }]);
  await page.goto('/admin');
  await expect(page).toHaveURL(/\/profile$/);
  await expect(page.getByRole('heading', { name: person.name })).toBeVisible(); // signed in — as themselves
  expect(await page.evaluate(() => window.__adminSeen)).toBe(false);
  const api = await h.apiContext(person.token);
  expect((await api.get('admin/users')).status()).toBe(403);
  await api.dispose();
});

test('a real administrator reaches the admin page, including on a reload (positive control)', async ({ page }) => {
  const card = h.card(page);
  const admin = h.loadAdmin();
  await h.passwordLoginViaUi(page, admin.email, admin.password);
  await expect(page).toHaveURL(/\/$/);
  await page.goto('/admin');
  await expect(page.getByRole('heading', { name: 'Admin Panel' })).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.getByRole('heading', { name: 'Admin Panel' })).toBeVisible();
});

test('an account that never verified its phone gets no session until it does', async ({ page }) => {
  const card = h.card(page);
  const legacy = h.newPerson('legacy');
  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_auth_e2e', 'legacy-unverified', legacy.email, legacy.phone, legacy.password]);
  expect(seeded.status, seeded.stderr).toBe(0);

  // Correct password → no session; the page explains and moves to phone verification.
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/login')),
    h.passwordLoginViaUi(page, legacy.email, legacy.password),
  ]);
  expect(response.status()).toBe(403);
  const detail = (await response.json()).detail;
  expect(detail.code).toBe('phone_verification_required');
  expect(JSON.stringify(detail)).not.toContain(legacy.phone);
  await expect(card.getByRole('status')).toContainText('Please verify your phone number to continue.');
  await expect(card.getByRole('status')).toContainText(`number ending ${legacy.local.slice(-3)}`);
  await expect(card.getByLabel('Phone number')).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);
  expect(await h.storedToken(page)).toBeNull();
  await page.goto('/profile');
  await expect(page.getByRole('heading', { name: 'Your Profile' })).toBeVisible();

  // Back on the sign-in page, which still holds the password just proven (in memory only —
  // a reload forgets it, and the password would then be cleared on verification).
  await h.passwordLoginViaUi(page, legacy.email, legacy.password);
  await expect(card.getByRole('status')).toContainText('Please verify your phone number');

  // Completing a phone-code sign-in ON THE SAME PAGE verifies the number and signs in.
  const seen = h.codesFor(legacy.phone).length;
  await card.getByLabel('Phone number').fill(legacy.local);
  await card.getByRole('button', { name: 'Send code' }).click();
  const code = await h.nextCode(legacy.phone, seen);
  await h.codeField(page).fill(code);
  const [verify] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/verify-otp')),
    card.getByRole('button', { name: 'Verify & sign in' }).click(),
  ]);
  expect(verify.request().postDataJSON()).toHaveProperty('password', legacy.password);
  expect((await verify.json()).password_cleared).toBe(false);
  await expect(page).toHaveURL(/\/$/);
  const token = await h.storedToken(page);
  // the password was only ever in memory: nothing of it is left in the browser's storage
  expect(await page.evaluate(() => JSON.stringify({ ...window.localStorage, ...window.sessionStorage }))).not.toContain(legacy.password);
  const api = await h.apiContext(token);
  expect((await (await api.get('auth/me')).json()).phone_verified).toBe(true);
  // The password was proven on the Email tab and travelled with the code, so it was kept.
  expect((await api.post('auth/login', { data: { email: legacy.email, password: legacy.password } })).status()).toBe(200);
  await api.dispose();
});

test('an older account verified by phone alone loses the password nobody proved', async ({ page }) => {
  const card = h.card(page);
  // e.g. someone registered this number with their own password before sign-up required the code
  const legacy = h.newPerson('squatted');
  expect(h.runPython(['-m', 'PE.weespas.e2e.seed_auth_e2e', 'legacy-unverified', legacy.email, legacy.phone, legacy.password]).status).toBe(0);

  // The phone's owner signs in with a code only.
  const seen = h.codesFor(legacy.phone).length;
  await h.requestLoginCodeViaUi(page, legacy);
  await h.codeField(page).fill(await h.nextCode(legacy.phone, seen));
  const [verify] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/verify-otp')),
    card.getByRole('button', { name: 'Verify & sign in' }).click(),
  ]);
  expect(verify.status()).toBe(200);
  expect((await verify.json()).password_cleared).toBe(true);
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText(/your old password was removed/i)).toBeVisible(); // the user is told
  expect(await h.storedToken(page)).toBeTruthy();

  // Whoever set that password can no longer use it — the account is the phone owner's.
  const api = await h.apiContext();
  const stale = await api.post('auth/login', { data: { email: legacy.email, password: legacy.password } });
  expect(stale.status()).toBe(401);
  await api.dispose();
});

test('the admin bootstrap script refuses once an administrator exists', async () => {
  const person = await h.signUpViaApi(h.newPerson('wannabe'));
  const base = ['-m', 'PE.weespas.scripts.bootstrap_admin', '--email', person.email, '--yes'];
  const result = h.runPython([...base, '--phone-last4', person.phone.slice(-4)]);
  expect(result.status).toBe(2);
  expect(result.stderr).toContain('already exist');
  // …and it will not act on an email alone, or with the wrong phone digits.
  expect(h.runPython(base).status).toBe(2);
  const wrongDigits = person.phone.slice(-4) === '0000' ? '1111' : '0000';
  const mismatch = h.runPython([...base, '--phone-last4', wrongDigits, '--allow-additional']);
  expect(mismatch.status).toBe(2);
  expect(mismatch.stderr).toContain('do not match');
  const api = await h.apiContext(person.token);
  expect((await api.get('admin/users')).status()).toBe(403);
  await api.dispose();
});

// ─────────────────────────────────────────────────────────────────────────────
// Accessibility and responsive behaviour of the affected screens
// ─────────────────────────────────────────────────────────────────────────────

test('sign-up can be completed with the keyboard alone', async ({ page, isMobile }) => {
  const card = h.card(page);
  test.skip(isMobile, 'hardware-keyboard journey; touch layout is covered by the layout test');
  const person = h.newPerson('keyboard');
  await page.goto('/register');
  await expect(card.getByLabel('Full Name')).toBeFocused();
  await page.keyboard.type(person.name);
  await page.keyboard.press('Tab');
  await expect(card.getByLabel('Phone Number')).toBeFocused();
  await page.keyboard.type(person.local);
  await page.keyboard.press('Tab');
  await expect(card.getByLabel('Email')).toBeFocused();
  await page.keyboard.type(person.email);
  await page.keyboard.press('Tab');
  await expect(card.getByLabel('Password', { exact: true })).toBeFocused();
  await page.keyboard.type(person.password);
  await page.keyboard.press('Tab'); // show/hide password toggle
  await page.keyboard.press('Tab');
  await expect(card.getByRole('checkbox')).toBeFocused();
  await page.keyboard.press('Space');
  await page.keyboard.press('Enter');

  await expect(page.getByRole('heading', { name: 'Verify your phone' })).toBeVisible();
  await expect(h.codeField(page)).toBeFocused(); // focus moved to the new step
  // The focused field has a visible focus indicator.
  const outline = await h.codeField(page).evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(outline).not.toBe('none');

  await page.keyboard.type(await h.nextCode(person.phone));
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/\/$/);
  expect(await h.storedToken(page)).toBeTruthy();
});

test('auth screens fit the viewport and expose named, announced controls', async ({ page }) => {
  const card = h.card(page);
  const noSidewaysScroll = async () =>
    page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);

  // Sign-in.
  await page.goto('/login');
  await expect(card.getByRole('group', { name: 'Sign-in method' })).toBeVisible();
  await expect(card.getByRole('button', { name: 'Phone', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(card.getByRole('textbox', { name: 'Phone number' })).toBeVisible();
  expect(await noSidewaysScroll()).toBe(true);
  await expect(card.getByRole('button', { name: 'Send code' })).toBeInViewport();

  // Sign-up form: every input has an accessible name; an error is tied to its field.
  await page.goto('/register');
  for (const name of ['Full Name', 'Phone Number', 'Email']) {
    await expect(card.getByRole('textbox', { name, exact: true })).toBeVisible();
  }
  await expect(card.getByLabel('Password', { exact: true })).toBeVisible();
  expect(await noSidewaysScroll()).toBe(true);

  // Verification step.
  const person = h.newPerson('layout');
  await h.fillSignUpForm(page, person);
  await card.getByRole('button', { name: 'Create Account' }).click();
  const field = h.codeField(page);
  await expect(field).toBeVisible();
  await expect(field).toHaveAttribute('autocomplete', 'one-time-code');
  await expect(field).toHaveAttribute('inputmode', 'numeric');
  expect(await noSidewaysScroll()).toBe(true);
  for (const name of [/Verify & create account/, /new code/i, /Edit my details/]) {
    const box = await card.getByRole('button', { name }).boundingBox();
    expect(box.height, `tap target for ${name}`).toBeGreaterThanOrEqual(44);
    expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize().width);
  }

  // An error is announced (role=alert), described on the field, and not colour-only.
  await field.fill('12');
  await card.getByRole('button', { name: 'Verify & create account' }).click();
  const alert = card.getByRole('alert');
  await expect(alert).toHaveText(/Enter the full 6-digit code\./);
  await expect(field).toHaveAttribute('aria-invalid', 'true');
  const describedBy = await field.getAttribute('aria-describedby');
  expect(describedBy.split(' ')).toContain(await alert.getAttribute('id'));
  expect(await noSidewaysScroll()).toBe(true);
});

test('automated accessibility scan of the sign-in, sign-up and verification screens', async ({ page }) => {
  const card = h.card(page);
  let AxeBuilder;
  try {
    ({ default: AxeBuilder } = require('@axe-core/playwright'));
  } catch {
    test.skip(true, '@axe-core/playwright is not installed in NODE_PATH');
  }
  const scan = async (selector) => {
    // Let the page-transition fade finish first: text measured mid-fade is semi-transparent
    // and fails contrast spuriously.
    await page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished.catch(() => {}))));
    const results = await new AxeBuilder({ page }).include(selector).withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']).analyze();
    return results.violations.map(
      (v) => `${v.id} [${v.impact}]: ${v.nodes.map((n) => `${n.target.join(' ')} — ${n.any?.[0]?.message || n.failureSummary}`).join(' | ')}`,
    );
  };

  await page.goto('/login');
  await expect(card.getByRole('button', { name: 'Send code' })).toBeVisible();
  expect.soft(await scan('.login-card'), 'sign-in (phone)').toEqual([]);
  await card.getByRole('button', { name: 'Email', exact: true }).click();
  expect.soft(await scan('.login-card'), 'sign-in (email)').toEqual([]);

  await page.goto('/register');
  await expect(page.getByRole('heading', { name: 'Create your account' })).toBeVisible();
  expect.soft(await scan('.register-card'), 'sign-up form').toEqual([]);

  await h.fillSignUpForm(page, h.newPerson('axe'));
  expect.soft(await scan('.register-card'), 'sign-up form, filled in').toEqual([]);
  await card.getByRole('button', { name: 'Create Account' }).click();
  await expect(h.codeField(page)).toBeVisible();
  await h.codeField(page).fill('12');
  await card.getByRole('button', { name: 'Verify & create account' }).click();
  await expect(card.getByRole('alert')).toBeVisible();
  expect.soft(await scan('.register-card'), 'verification step with an error showing').toEqual([]);
});
