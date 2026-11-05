// Account security through the real profile screens: phone change (step-up + code from the
// test outbox), password change, "sign out other devices", and a session revoked elsewhere.
//
// Each journey checks three things the backend alone cannot: what the person SEES, which token
// the page holds afterwards, and that the revoked token is never sent again by the page. The
// server's verdict on each token is read with direct API calls (GET /auth/me), so "revoked"
// means the real backend refused it — not a page-side guess.
const { test, expect } = require('@playwright/test');
const {
  newPerson, signUpViaApi, nextCode, codesFor, clearCooldowns, apiContext, storedToken,
  passwordLoginViaUi, PASSWORD,
} = require('./helpers.cjs');

/** Status of GET /auth/me for a token, plus the error code on a 401. */
async function meWith(token) {
  const api = await apiContext(token);
  const res = await api.get('auth/me');
  const body = await res.json().catch(() => ({}));
  await api.dispose();
  return { status: res.status(), code: body?.detail?.code ?? null, user: res.ok() ? body : null };
}

/** Every bearer token the page sends to the Weespas API from now on. */
function recordBearers(page) {
  const seen = [];
  page.on('request', (req) => {
    const auth = req.headers().authorization;
    if (auth && auth.startsWith('Bearer ') && req.url().includes('/api/v1/')) seen.push({ url: req.url(), token: auth.slice(7) });
  });
  return seen;
}

async function signInViaUi(page, person) {
  await passwordLoginViaUi(page, person.email, person.password);
  await expect.poll(() => storedToken(page)).not.toBeNull();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
  return storedToken(page);
}

async function openEditProfile(page) {
  await page.goto('/profile');
  await page.getByRole('button', { name: 'Edit Profile' }).click();
  return page.getByRole('dialog', { name: 'Edit profile' });
}

const section = (dialog, title) => dialog.locator('section.edit-section', { has: dialog.page().getByRole('heading', { name: title, exact: true }) });

test.describe('phone change', () => {
  test('step-up, code to the new number, fresh token adopted, revoked token never reused', async ({ page }) => {
    const person = await signUpViaApi(newPerson('phonechg'));
    const oldToken = await signInViaUi(page, person);
    const dialog = await openEditProfile(page);
    const phone = section(dialog, 'Phone');
    await expect(phone.getByTestId('profile-phone')).toHaveText(person.phone);

    // Wrong current password: refused (403 — step-up), a readable error, still signed in.
    await phone.getByRole('button', { name: 'Change' }).click();
    const target = newPerson('target');
    await phone.getByLabel('New phone number').fill(`0${target.local}`);
    await phone.getByLabel('Current password').fill('definitely-not-it');
    await phone.getByRole('button', { name: 'Send code' }).click();
    await expect(phone.getByRole('alert')).toContainText(/current password/i);
    expect(await storedToken(page)).toBe(oldToken);
    expect((await meWith(oldToken)).status).toBe(200);

    // Correct password → a code to the NEW number (from the test outbox, never a real SMS).
    clearCooldowns();
    const seen = codesFor(target.phone).length;
    await phone.getByLabel('Current password').fill(PASSWORD);
    await phone.getByRole('button', { name: 'Send code' }).click();
    await expect(phone.getByRole('status')).toContainText('OTP sent to the new number');
    const code = await nextCode(target.phone, seen);

    const bearers = recordBearers(page);
    await phone.getByLabel('Code sent to your new number').fill(code);
    const [confirm] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/me/phone/confirm')),
      phone.getByRole('button', { name: 'Confirm' }).click(),
    ]);
    expect(confirm.status()).toBe(200);

    // What the person sees: success, and the new number.
    await expect(phone.getByRole('status')).toHaveText('Phone number updated.');
    await expect(phone.getByTestId('profile-phone')).toHaveText(target.phone);

    // The page now holds the fresh token from the response; the server revoked the old one.
    const fresh = await storedToken(page);
    expect(fresh).toBe((await confirm.json()).token);
    expect(fresh).not.toBe(oldToken);
    expect(await meWith(oldToken)).toMatchObject({ status: 401, code: 'session_revoked' });
    expect((await meWith(fresh)).user.phone).toBe(target.phone);

    // Navigating on (and reloading) stays signed in, and the revoked token is never sent again.
    await page.goto('/profile');
    await expect(page.getByRole('button', { name: 'Edit Profile' })).toBeVisible();
    expect(new URL(page.url()).pathname).toBe('/profile');
    const afterConfirm = bearers.filter((b) => !b.url.endsWith('/me/phone/confirm'));
    expect(afterConfirm.length).toBeGreaterThan(0);
    expect(afterConfirm.filter((b) => b.token === oldToken)).toEqual([]);
  });
});

test.describe('password change', () => {
  test('a wrong old password keeps the session; a real change rotates the token', async ({ page }) => {
    const person = await signUpViaApi(newPerson('pwchg'));
    const oldToken = await signInViaUi(page, person);
    const dialog = await openEditProfile(page);
    const pw = section(dialog, 'Password');
    await pw.getByRole('button', { name: 'Change' }).click();

    // A typo in the current password must NOT sign the person out (the backend answers 401).
    await pw.getByLabel('Current password').fill('not-my-password');
    await pw.getByLabel('New password').fill('a-brand-new-password');
    await pw.getByRole('button', { name: 'Update password' }).click();
    await expect(pw.getByRole('alert')).toHaveText('Your current password is incorrect.');
    expect(new URL(page.url()).pathname).toBe('/profile');
    expect(await storedToken(page)).toBe(oldToken);
    expect((await meWith(oldToken)).status).toBe(200);

    // The real change.
    const bearers = recordBearers(page);
    await pw.getByLabel('Current password').fill(PASSWORD);
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/auth/change-password')),
      pw.getByRole('button', { name: 'Update password' }).click(),
    ]);
    expect(res.status()).toBe(200);
    await expect(pw.getByRole('status')).toHaveText('Password updated. Other devices have been signed out everywhere.');
    const fresh = await storedToken(page);
    expect(fresh).toBe((await res.json()).token);
    expect(await meWith(oldToken)).toMatchObject({ status: 401, code: 'session_revoked' });
    expect((await meWith(fresh)).status).toBe(200);

    await page.goto('/profile');
    await expect(page.getByRole('button', { name: 'Edit Profile' })).toBeVisible();
    expect(bearers.filter((b) => b.token === oldToken && !b.url.endsWith('/auth/change-password'))).toEqual([]);

    // The new password is the one that works now.
    const api = await apiContext();
    expect((await api.post('auth/login', { data: { email: person.email, password: 'a-brand-new-password' } })).status()).toBe(200);
    expect((await api.post('auth/login', { data: { email: person.email, password: PASSWORD } })).status()).toBe(401);
    await api.dispose();
  });
});

test.describe('sign out other devices', () => {
  test('ends the other device, keeps this one signed in with a fresh token', async ({ page }) => {
    const person = await signUpViaApi(newPerson('signout'));
    const otherDevice = person.token;           // the sign-up session: "another device"
    const thisDevice = await signInViaUi(page, person);
    expect((await meWith(otherDevice)).status).toBe(200);

    await page.goto('/profile');
    await page.getByRole('button', { name: 'Preferences' }).click();
    const prefs = page.getByRole('dialog', { name: 'Preferences' });
    await prefs.getByRole('button', { name: 'Sign out of all other devices' }).click();
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/me/sessions') && r.request().method() === 'DELETE'),
      prefs.getByRole('button', { name: 'Confirm' }).click(),
    ]);
    expect(res.status()).toBe(200);

    await expect(prefs.getByRole('status')).toHaveText('Signed out of every other device on every service. This device is still signed in.');
    // The device list refreshes with the fresh token, and this device is NOT sent to sign in.
    await expect(prefs.getByText('Current', { exact: true })).toBeVisible();
    await page.waitForTimeout(1000);
    expect(new URL(page.url()).pathname).toBe('/profile');

    const fresh = await storedToken(page);
    expect(fresh).toBe((await res.json()).token);
    expect(await meWith(otherDevice)).toMatchObject({ status: 401, code: 'session_revoked' });
    expect(await meWith(thisDevice)).toMatchObject({ status: 401, code: 'session_revoked' });
    expect((await meWith(fresh)).status).toBe(200);

    await page.reload();
    await expect(page.getByRole('dialog', { name: 'Preferences' }).or(page.getByRole('button', { name: 'Preferences' }))).toBeVisible();
    expect(new URL(page.url()).pathname).toBe('/profile');
  });
});

test.describe('a session revoked elsewhere', () => {
  test('is dropped once, without a redirect loop, and signing in again restores access', async ({ page }) => {
    const person = await signUpViaApi(newPerson('revoked'));
    const browserToken = await signInViaUi(page, person);
    await page.goto('/profile');
    await expect(page.getByRole('button', { name: 'Preferences' })).toBeVisible();

    // Another device changes the password: every earlier token — this browser's too — ends.
    const other = await apiContext(person.token);
    const changed = await other.post('auth/change-password', { data: { old_password: PASSWORD, new_password: 'changed-elsewhere-1' } });
    expect(changed.status()).toBe(200);
    await other.dispose();
    expect(await meWith(browserToken)).toMatchObject({ status: 401, code: 'session_revoked' });

    // The next authenticated request the page makes is refused → signed out, sent to sign in ONCE.
    // Count real page loads of /login (document requests), not same-document history updates.
    const loginNavigations = [];
    page.on('request', (r) => {
      if (r.isNavigationRequest() && r.frame() === page.mainFrame() && new URL(r.url()).pathname === '/login') {
        loginNavigations.push(r.url());
      }
    });
    await page.getByRole('button', { name: 'Preferences' }).click();
    await page.waitForURL('**/login');
    await page.waitForTimeout(2000);
    expect(loginNavigations).toHaveLength(1);
    expect(await storedToken(page)).toBeNull();
    expect(await page.evaluate(() => localStorage.getItem('weespas_user'))).toBeNull();

    // A direct visit to a signed-in page is not shown as signed in either.
    await page.goto('/profile');
    await expect(page.getByRole('button', { name: 'Edit Profile' })).toHaveCount(0);

    // Fresh sign-in with the new password restores access, with no loop.
    await passwordLoginViaUi(page, person.email, 'changed-elsewhere-1');
    await expect.poll(() => storedToken(page)).not.toBeNull();
    const fresh = await storedToken(page);
    expect((await meWith(fresh)).status).toBe(200);
    await page.goto('/profile');
    await expect(page.getByRole('button', { name: 'Edit Profile' })).toBeVisible();
  });
});
