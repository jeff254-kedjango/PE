// Shared helpers for auth.e2e.js. Everything here talks to the THROWAWAY stack started by
// run-auth-e2e.sh — never to a real database, Redis or SMS provider.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const { expect, request } = require('@playwright/test');

const WEB = process.env.E2E_WEB_URL;
const API = process.env.E2E_API_URL;
const OUTBOX = process.env.E2E_OUTBOX;
const REDIS_PORT = process.env.E2E_REDIS_PORT;
const PYTHON = process.env.E2E_PYTHON || 'python3';
const OUTPUT_ROOT = process.env.E2E_OUTPUT_DIR || path.join(require('os').tmpdir(), 'weespas-auth-e2e-results');
const ADMIN_FILE = path.join(OUTPUT_ROOT, 'admin.json');
const PASSWORD = 'correct-horse-battery';

for (const [name, value] of Object.entries({ E2E_WEB_URL: WEB, E2E_API_URL: API, E2E_OUTBOX: OUTBOX })) {
  if (!value) throw new Error(`${name} is not set — run these tests through run-auth-e2e.sh`);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** A fresh fictitious person per call. `local` is what a user types after the +254 prefix. */
function newPerson(tag = 'user') {
  const local = '7' + String(crypto.randomInt(0, 1e8)).padStart(8, '0');
  const id = crypto.randomBytes(4).toString('hex');
  return {
    name: `E2E ${tag} ${id}`,
    email: `e2e-${tag}-${id}@authtest.example`,
    local,
    phone: `+254${local}`,
    password: PASSWORD,
  };
}

/** Every message the test-only SMS outbox has received: [{to, code, message, at}]. */
function readOutbox() {
  if (!fs.existsSync(OUTBOX)) return [];
  return fs
    .readFileSync(OUTBOX, 'utf8')
    .split('\n')
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

function codesFor(phone) {
  return readOutbox().filter((m) => m.to === phone).map((m) => m.code);
}

/** Wait until `phone` has received more than `seen` codes; return the newest. */
async function nextCode(phone, seen = 0, timeoutMs = 10_000) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const codes = codesFor(phone);
    if (codes.length > seen) return codes[codes.length - 1];
    if (Date.now() > deadline) {
      throw new Error(`no new code was delivered to the test outbox for ${phone} (have ${codes.length})`);
    }
    await sleep(100);
  }
}

/** A 6-digit code that is definitely not `code`. */
function wrongCode(code) {
  return String((Number(code) + 1) % 1_000_000).padStart(6, '0');
}

async function apiContext(token) {
  return request.newContext({
    baseURL: API.endsWith('/') ? API : `${API}/`,
    extraHTTPHeaders: token ? { Authorization: `Bearer ${token}` } : {},
  });
}

/** Create a real, verified account through the public API (sign-up + the code from the outbox). */
async function signUpViaApi(person = newPerson()) {
  const api = await apiContext();
  const seen = codesFor(person.phone).length;
  const start = await api.post('auth/register', {
    data: { name: person.name, email: person.email, phone: person.phone, password: person.password },
  });
  expect(start.status(), await start.text()).toBe(202);
  const { registration_id: registrationId } = await start.json();
  const code = await nextCode(person.phone, seen);
  const done = await api.post('auth/register/verify', { data: { registration_id: registrationId, otp: code } });
  expect(done.status(), await done.text()).toBe(201);
  const body = await done.json();
  await api.dispose();
  // Signing up texts the phone, which starts its resend cooldown; scenarios that immediately
  // ask for a login code for the same number would otherwise be told to wait.
  clearCooldowns();
  return { ...person, token: body.token, id: body.user.id };
}

function redis(...args) {
  return execFileSync('redis-cli', ['-p', String(REDIS_PORT), ...args], { encoding: 'utf8' });
}

/** Test-harness shortcut past the per-phone resend cooldown (the cooldown itself is asserted in
 *  its own scenario). Touches only the private Redis of this run. */
function clearCooldowns() {
  const keys = redis('--scan', '--pattern', 'otp:cooldown:*').split('\n').filter(Boolean);
  if (keys.length) redis('del', ...keys);
}

/** Let every active code reach its Redis TTL for real (shortened to 300 ms), i.e. EXPIRE. */
async function expireActiveCodes() {
  const keys = redis('--scan', '--pattern', 'otp:code:*').split('\n').filter(Boolean);
  for (const key of keys) redis('pexpire', key, '300');
  await sleep(700);
  return keys.length;
}

function runPython(args) {
  try {
    const stdout = execFileSync(PYTHON, args, { encoding: 'utf8', env: process.env, stdio: ['ignore', 'pipe', 'pipe'] });
    return { status: 0, stdout, stderr: '' };
  } catch (err) {
    return { status: err.status ?? 1, stdout: String(err.stdout || ''), stderr: String(err.stderr || '') };
  }
}

function loadAdmin() {
  return JSON.parse(fs.readFileSync(ADMIN_FILE, 'utf8'));
}

async function adminApi() {
  const admin = loadAdmin();
  const api = await apiContext();
  const login = await api.post('auth/login', { data: { email: admin.email, password: admin.password } });
  expect(login.status(), await login.text()).toBe(200);
  const { token } = await login.json();
  await api.dispose();
  return apiContext(token);
}

// ---- page helpers -----------------------------------------------------------

async function storedToken(page) {
  return page.evaluate(() => window.localStorage.getItem('weespas_token'));
}

/** The sign-in / sign-up card. Everything is located INSIDE it: the site footer carries its
 *  own "Full Name / Email / Phone Number" contact form on every page. */
const card = (page) => page.locator('.login-card, .register-card');

async function fillSignUpForm(page, person) {
  const c = card(page);
  await c.getByLabel('Full Name').fill(person.name);
  await c.getByLabel('Phone Number').fill(person.local);
  await c.getByLabel('Email').fill(person.email);
  await c.getByLabel('Password', { exact: true }).fill(person.password);
  await c.getByRole('checkbox').check();
}

/** Drive the sign-up form to the "Verify your phone" step; returns the /auth/register response. */
async function startSignUpViaUi(page, person) {
  await page.goto('/register');
  await fillSignUpForm(page, person);
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/auth/register') && r.request().method() === 'POST'),
    card(page).getByRole('button', { name: 'Create Account' }).click(),
  ]);
  return response;
}

async function requestLoginCodeViaUi(page, person) {
  await page.goto('/login');
  await card(page).getByLabel('Phone number').fill(person.local);
  await card(page).getByRole('button', { name: 'Send code' }).click();
}

async function passwordLoginViaUi(page, email, password) {
  await page.goto('/login');
  const c = card(page);
  await c.getByRole('button', { name: 'Email', exact: true }).click();
  await c.getByLabel('Email').fill(email);
  await c.getByLabel('Password', { exact: true }).fill(password);
  await c.getByRole('button', { name: 'Sign In', exact: true }).click();
}

const codeField = (page) => card(page).getByLabel('Verification code');

/** Record the body of every /auth/* response the page receives (for the no-code-in-responses check). */
function recordAuthResponses(page) {
  const bodies = [];
  page.on('response', async (response) => {
    if (!/\/api\/v1\/(auth|me)\//.test(response.url())) return;
    try {
      bodies.push(`${response.url()} ${response.status()} ${JSON.stringify(response.headers())} ${await response.text()}`);
    } catch {
      /* body unavailable (navigation) */
    }
  });
  return bodies;
}

module.exports = {
  WEB, API, PASSWORD, ADMIN_FILE, OUTPUT_ROOT,
  sleep, newPerson, readOutbox, codesFor, nextCode, wrongCode, apiContext, signUpViaApi,
  clearCooldowns, expireActiveCodes, runPython, loadAdmin, adminApi,
  storedToken, fillSignUpForm, startSignUpViaUi, requestLoginCodeViaUi, passwordLoginViaUi,
  codeField, card, recordAuthResponses,
};
