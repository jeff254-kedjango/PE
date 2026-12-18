// @ts-check
// The digital shop floor (Commerce M12 / WP-C12) — ONE real journey, end to end, in real browsers:
//
//   the REAL Weespas API (2 workers, role-separated PostgreSQL with row-level security, verify start-up), the REAL
//   Commerce API (its permission engine decides every member action), the real session authority between them,
//   Redis, a production build of this frontend, and headless Chromium with FAKE media devices
//   (--use-fake-device-for-media-stream --use-fake-ui-for-media-stream: a synthetic tone as the microphone).
//
//   customer opens a shop → presence is visible to THAT shop's authorised member only → the member sends a prompt →
//   the EXPIRY case (gone at 10 s ± 0.5 s; the text is in no Redis key, no table of either database, no API log) and
//   the OPENED case (a persistent conversation, minimised / reopened / used from another page) → chat: text, emoji,
//   an image, an EICAR upload (quarantined, never delivered), location with consent → a voice note recorded,
//   sent and played by the member → a voice call the customer starts, the member accepts, media connects, the
//   customer ends → the customer blocks the shop: the member's next message and prompt are refused.
//
// Accounts and shops are SYNTHETIC development data created through the real APIs (sign-up with the test SMS outbox,
// POST /businesses, /shops, invitations). Runner: scratch e2e-run.sh → weespas-frontend/e2e/run-auth-e2e.sh with
// E2E_DOWNSTREAM=1 E2E_COMMERCE_ONLY=1. Needs initdb + PostGIS (as every downstream spec).
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { test, expect } = require('@playwright/test');
const { apiContext } = require('./helpers.cjs');

/** redis-cli against THIS run's private Redis (every database of it). */
function redis(...args) {
  return execFileSync('redis-cli', ['-p', String(process.env.E2E_REDIS_PORT), ...args], { encoding: 'utf8' });
}
const {
  DOWNSTREAM, makePerson, createBusiness, commerceApi, signInViaUi, newPoint, writeEvidence,
} = require('./shop-ops-helpers.cjs');

test.describe.configure({ mode: 'serial' });
test.use({
  launchOptions: { args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'] },
});

const API_LOG = process.env.E2E_API_LOG;
const PG_PORT = process.env.E2E_PG_PORT;
const ATTACH_DIR = process.env.E2E_SF_ATTACHMENT_DIR;
const CANARY_EXPIRED = `ZQ-EXPIRED-${Date.now().toString(36)}-must-vanish`;
const CANARY_OPENED = `ZQ-OPENED-${Date.now().toString(36)}-must-persist`;
const EICAR = Buffer.from('X5O!P%@AP[4\\PZX54(P^)7CC)7}$' + 'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!' + '$H+H*', 'ascii');
// 1x1 opaque PNG
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC', 'base64');

const S = {};
const record = { steps: [] };
const note = (step, detail) => { record.steps.push({ step, ...detail }); };

function dump(db) {
  // every row of every table, as the provisioning superuser of the disposable cluster
  return execFileSync('pg_dump', ['-h', '127.0.0.1', '-p', String(PG_PORT), '-U', 'weespas_e2e', '--data-only', '--inserts', db],
    { encoding: 'utf8', maxBuffer: 256 * 1024 * 1024 });
}

function redisEverything() {
  const out = [];
  for (const db of ['0', '1', '2', '3']) {
    const keys = redis('-n', db, '--scan').split('\n').filter(Boolean);
    for (const key of keys) {
      const type = redis('-n', db, 'type', key).trim();
      let value = '';
      if (type === 'string') value = redis('-n', db, 'get', key);
      else if (type === 'list') value = redis('-n', db, 'lrange', key, '0', '-1');
      else if (type === 'zset') value = redis('-n', db, 'zrange', key, '0', '-1');
      else if (type === 'hash') value = redis('-n', db, 'hgetall', key);
      else if (type === 'set') value = redis('-n', db, 'smembers', key);
      out.push(`${db}:${key}=${value}`);
    }
  }
  return out;
}

function filesUnder(dir) {
  if (!dir || !fs.existsSync(dir)) return [];
  const out = [];
  const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).forEach((e) => (e.isDirectory() ? walk(path.join(d, e.name)) : out.push(path.join(d, e.name))));
  walk(dir);
  return out;
}

async function weespas(person) { return apiContext(person.token); }

async function inviteManager(owner, business, shopId, person) {
  const api = await commerceApi(owner);
  const res = await api.post(`businesses/${business.id}/invitations`, { data: { invitee_user_uuid: person.uuid, role: 'manager', shop_id: shopId } });
  expect(res.status(), await res.text()).toBe(201);
  const invitation = await res.json();
  await api.dispose();
  const mine = await commerceApi(person);
  const acc = await mine.post(`me/invitations/${invitation.invitation_id}/accept`);
  expect(acc.status(), await acc.text()).toBe(201);
  await mine.dispose();
}

test.beforeAll(async () => {
  test.skip(!DOWNSTREAM, 'needs the downstream stack (E2E_DOWNSTREAM=1)');
  const point = newPoint();
  S.owner = await makePerson('sfown');
  S.member = await makePerson('sfmem');
  S.other = await makePerson('sfoth');
  S.customer = await makePerson('sfcus');
  S.business = await createBusiness(S.owner, 'Floor', 1, point);
  S.shop = S.business.shops[0];
  await inviteManager(S.owner, S.business, S.shop.id, S.member);
  S.otherBusiness = await createBusiness(S.other, 'Elsewhere', 1, { lat: point.lat + 0.01, lng: point.lng + 0.01 });
  S.otherShop = S.otherBusiness.shops[0];
  S.point = point;
});

test.afterAll(async () => {
  writeEvidence('shop-floor-journey.json', record);
  // the two services' logs of this run, kept beside the evidence (they never carry a token or a message body)
  try {
    const out = process.env.E2E_OUTPUT_DIR;
    for (const f of ['api.log', 'commerce.log']) {
      const src = path.join(path.dirname(API_LOG), f);
      if (out && fs.existsSync(src)) fs.copyFileSync(src, path.join(out, `journey-${f}`));
    }
  } catch { /* evidence only */ }
  for (const k of ['customerCtx', 'memberCtx']) if (S[k]) await S[k].close();
});

test('the journey: presence → prompt (expiry, opened) → chat → voice note → call → block', async ({ browser }) => {
  test.setTimeout(420_000);
  const media = { permissions: ['microphone', 'geolocation'], geolocation: { latitude: S.point.lat, longitude: S.point.lng } };
  S.customerCtx = await browser.newContext(media);
  S.memberCtx = await browser.newContext(media);
  // Instrumentation of the PAGE (no application code is changed): count every read of the device location and every
  // request for the microphone, and keep the page's peer connections so their statistics can be read.
  for (const ctx of [S.customerCtx, S.memberCtx]) {
    await ctx.addInitScript(() => {
      window.__sfGeoCalls = 0;
      window.__sfMicCalls = 0;
      window.__sfPeerConnections = [];
      if (navigator.geolocation) {
        const get = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation);
        navigator.geolocation.getCurrentPosition = (...a) => { window.__sfGeoCalls += 1; return get(...a); };
        const watch = navigator.geolocation.watchPosition.bind(navigator.geolocation);
        navigator.geolocation.watchPosition = (...a) => { window.__sfGeoCalls += 1; return watch(...a); };
      }
      if (navigator.mediaDevices) {
        const gum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
        navigator.mediaDevices.getUserMedia = (...a) => { window.__sfMicCalls += 1; return gum(...a); };
      }
      const Native = window.RTCPeerConnection;
      if (Native) {
        const Wrapped = function RTCPeerConnection(...a) { const pc = new Native(...a); window.__sfPeerConnections.push(pc); return pc; };
        Wrapped.prototype = Native.prototype;
        Object.setPrototypeOf(Wrapped, Native);
        window.RTCPeerConnection = Wrapped;
      }
    });
  }
  const customer = await S.customerCtx.newPage();
  const member = await S.memberCtx.newPage();
  const consoleErrors = [];
  for (const [who, page] of [['customer', customer], ['member', member]]) {
    page.on('pageerror', (e) => consoleErrors.push(`${who}: ${e.message}`));
  }

  // ---- 1. the customer opens the shop: presence, visible to THAT shop's authorised member only ----
  // both people sign in FIRST: a sign-in on this offline host can stall an API worker for many seconds (an outbound
  // look-up that cannot resolve), and nothing time-critical must be in flight while that happens
  await signInViaUi(customer, S.customer);
  await signInViaUi(member, S.member);
  const heartbeat = customer.waitForResponse((r) => r.url().includes(`/shopfloor/shops/${S.shop.id}/presence/heartbeat`) && r.status() === 200);
  await customer.goto(`/trade/shops/${S.shop.id}`);
  const hb = await (await heartbeat).json();
  expect(hb.visible_to_shop).toBe(true);
  expect(hb.presence_visibility).toBe('pseudonymous');                  // the interim default (OD-36)
  await expect(customer.getByTestId('sf-chat-launcher')).toBeVisible();

  await member.goto(`/trade/sell/shops/${S.shop.id}/floor`);
  await expect(member.getByTestId('sfc-root')).toBeVisible();
  const entry = member.getByTestId('sfc-presence-entry');
  await expect(entry).toHaveCount(1, { timeout: 40_000 });
  await expect(entry).toContainText(/Visitor [0-9A-F]{4}/);            // a pseudonym …
  await expect(entry).not.toContainText(S.customer.name);              // … never the name
  // the API the console polls carries no identity of the customer at all
  {
    const api = await weespas(S.member);
    const text = await (await api.get(`shopfloor/shops/${S.shop.id}/sync`)).text();
    for (const secret of [S.customer.name, S.customer.email, S.customer.phone, S.customer.id]) expect(text).not.toContain(secret);
    await api.dispose();
  }
  // another shop's Owner: nothing of this shop — by API (uniform 404) and in their own console
  {
    const api = await weespas(S.other);
    for (const p of [`shopfloor/shops/${S.shop.id}/sync`, `shopfloor/shops/${S.shop.id}/presence`]) {
      expect((await api.get(p)).status(), p).toBe(404);
    }
    const own = await (await api.get(`shopfloor/shops/${S.otherShop.id}/sync`)).json();
    expect(own.presence).toEqual([]);
    expect(own.conversations).toEqual([]);
    // … and the customer, who is not a member of anything, cannot read a floor either
    const cust = await weespas(S.customer);
    expect((await cust.get(`shopfloor/shops/${S.shop.id}/sync`)).status()).toBe(404);
    await cust.dispose();
    await api.dispose();
  }
  note('presence', { visible_to_member_of_shop: 1, other_shop_status: 404, label: await entry.first().innerText() });

  // ---- 2. a prompt that is NOT opened: gone at 10 s ± 0.5 s, and its text is stored nowhere ----
  const promptRefusals = [];
  const sendPrompt = async (text) => {
    const attempt = async () => {
      await member.getByTestId('sfc-prompt-input').first().fill(text);
      const [res] = await Promise.all([
        member.waitForResponse((r) => r.url().endsWith(`/shopfloor/shops/${S.shop.id}/prompts`) && r.request().method() === 'POST'),
        member.getByTestId('sfc-prompt-send').first().click(),
      ]);
      return res;
    };
    let res = await attempt();
    if (res.status() === 429) {
      // The shipped per-pair limit (one prompt to the same customer per minute) refuses a second prompt sent sooner.
      // The journey does not raise the limit: it checks the refusal is that limit's, waits it out, and sends again.
      const refusal = (await res.json()).detail;
      expect(refusal.code).toBe('rate-limited');
      expect(refusal.limit).toBe('prompt_pair');
      expect(refusal.retry_after).toBeGreaterThan(0);
      expect(refusal.retry_after).toBeLessThanOrEqual(60);
      promptRefusals.push(refusal);
      await member.waitForTimeout((refusal.retry_after + 1) * 1000);
      res = await attempt();
    }
    expect(res.status(), await res.text()).toBe(201);
    return res.json();
  };
  const p1 = await sendPrompt(`${CANARY_EXPIRED} Karibu! Can I help? 😊`);
  const expiresAt = Date.parse(p1.expires_at);
  expect(expiresAt - Date.parse(p1.created_at)).toBe(10_000);
  const card = customer.getByTestId('sf-prompt');
  await expect(card).toBeVisible({ timeout: 4_000 });
  await expect(customer.getByTestId('sf-prompt-body')).toContainText(CANARY_EXPIRED);
  await expect(customer.getByTestId('sf-prompt-sender')).toContainText(S.member.name);
  await expect(customer.getByTestId('sf-prompt-sender')).toContainText('Manager');
  await expect(customer.getByTestId('sf-prompt-sender')).toContainText(S.shop.name);
  await expect(customer.getByTestId('sf-prompt-countdown')).toBeVisible();
  // the instant the card leaves the customer's screen, measured in the page (performance clock → wall clock)
  const goneAt = await customer.evaluate(() => new Promise((resolve) => {
    const check = () => {
      if (!document.querySelector('[data-testid="sf-prompt"]')) resolve(Date.now());
      else requestAnimationFrame(check);
    };
    check();
  }));
  const drift = goneAt - expiresAt;
  note('prompt-expiry', { expires_at: p1.expires_at, gone_at: new Date(goneAt).toISOString(), drift_ms: drift });
  expect(Math.abs(drift), `the prompt left the screen ${drift} ms from its expiry`).toBeLessThanOrEqual(500);
  await expect(customer.locator('body')).not.toContainText(CANARY_EXPIRED);
  // the member is told what became of it — not its text
  await expect(member.locator('[data-testid="sfc-prompt-status"][data-state="expired"]').first()).toBeVisible({ timeout: 6_000 });
  await expect(member.locator('body')).not.toContainText(CANARY_EXPIRED);
  // THE SWEEP — every Redis key and value of the stack, every row of both databases, the API log
  await customer.waitForTimeout(600);
  const redisAll = redisEverything();
  expect(redisAll.filter((l) => l.includes(CANARY_EXPIRED))).toEqual([]);
  expect(redisAll.filter((l) => /:sf:prompt:/.test(l))).toEqual([]);
  expect(dump('weespas_e2e')).not.toContain(CANARY_EXPIRED);
  expect(dump('commerce_e2e')).not.toContain(CANARY_EXPIRED);
  expect(fs.readFileSync(API_LOG, 'utf8')).not.toContain(CANARY_EXPIRED);
  // nor can the customer's API still produce it
  {
    const api = await weespas(S.customer);
    const sync = await (await api.get('shopfloor/me/sync')).text();
    expect(sync).not.toContain(CANARY_EXPIRED);
    expect((await api.post(`shopfloor/prompts/${p1.id}/open`)).status()).toBe(410);
    expect((await (await api.get('shopfloor/me/conversations')).json()).conversations).toEqual([]);
    await api.dispose();
  }
  note('prompt-sweep', { redis_keys_checked: redisAll.length, weespas_db: 'clean', commerce_db: 'clean', api_log: 'clean' });

  // ---- 3. a prompt that IS opened: a persistent conversation ----
  const p2 = await sendPrompt(`${CANARY_OPENED} New stock arrived today 🎉`);
  await expect(card).toBeVisible({ timeout: 4_000 });
  const [opened] = await Promise.all([
    customer.waitForResponse((r) => r.url().endsWith(`/shopfloor/prompts/${p2.id}/open`)),
    customer.getByTestId('sf-prompt-open').click(),
  ]);
  expect(opened.status(), await opened.text()).toBe(200);
  S.conversationId = (await opened.json()).conversation_id;
  const win = customer.getByTestId('sf-window');
  await expect(win).toBeVisible();
  await expect(win).toHaveAttribute('data-state', 'expanded');
  const first = win.getByTestId('sf-message').first();
  await expect(first).toContainText(CANARY_OPENED);
  await expect(first).toHaveAttribute('data-from', 'shop');
  await expect(first).toContainText(S.member.name);                    // sender name
  await expect(first).toContainText('Manager');                        // title in the shop
  await expect(win).toContainText(S.shop.name);                        // shop context
  await expect(win.getByTestId('sf-privacy-indicator')).toContainText(/visitor/i);
  await expect(win.getByTestId('sf-privacy-indicator')).toContainText(/not shared/i);
  await expect(member.locator('[data-testid="sfc-prompt-status"][data-state="opened"]').first()).toBeVisible({ timeout: 6_000 });
  // past the prompt's 10 seconds it is still there; minimised and reopened it is still there
  await customer.waitForTimeout(Math.max(0, Date.parse(p2.expires_at) - Date.now()) + 800);
  await expect(first).toContainText(CANARY_OPENED);
  await customer.getByTestId('sf-window-minimise').click();
  await expect(win).toHaveAttribute('data-state', 'minimised');
  await customer.getByTestId('sf-window-expand').click();
  await expect(win).toHaveAttribute('data-state', 'expanded');
  await expect(win.getByTestId('sf-message').first()).toContainText(CANARY_OPENED);
  expect(dump('weespas_e2e')).toContain(CANARY_OPENED);                // persisted — as a message
  expect(redisEverything().filter((l) => l.includes(CANARY_OPENED))).toEqual([]);   // … and no longer a prompt

  // ---- 4. chat: text + emoji from ANOTHER page of the app (the window stays usable), keyboard send ----
  await customer.goto('/trade');
  await expect(win).toBeVisible();
  await win.getByTestId('sf-message-input').fill('Asante! Do you have blue kitenge?');
  await win.getByTestId('sf-emoji-toggle').click();
  await win.getByTestId('sf-emoji-option').first().click();
  await win.getByTestId('sf-message-input').press('Enter');
  const mine = win.locator('[data-testid="sf-message"][data-from="customer"]').last();
  await expect(mine).toContainText('blue kitenge');
  // the member opens the conversation in the console and answers
  await member.getByTestId('sfc-conversation').first().click();
  const thread = member.getByTestId('sfc-thread');
  await expect(thread.locator('[data-testid="sf-message"][data-from="customer"]').last()).toContainText('blue kitenge');
  await expect(member.getByTestId('sfc-customer-card')).toContainText(/Visitor [0-9A-F]{4}/);
  await expect(member.getByTestId('sfc-customer-card')).toContainText(/not shared/i);
  await expect(member.getByTestId('sfc-customer-card')).not.toContainText(S.customer.phone);
  await thread.getByTestId('sf-message-input').fill('Ndio, three shades 👍');
  await thread.getByTestId('sf-send').click();
  const reply = win.locator('[data-testid="sf-message"][data-from="shop"]').last();
  await expect(reply).toContainText('three shades');
  await expect(reply).toContainText(S.member.name);
  await expect(reply).toContainText('Manager');
  // delivery state: the customer's message was read by the shop
  await expect(mine).toHaveAttribute('data-status', /delivered|read/, { timeout: 8_000 });

  // an image — released after a clean scan, shown to the member
  await win.getByTestId('sf-image-input').setInputFiles({ name: 'fabric.png', mimeType: 'image/png', buffer: PNG });
  const shown = thread.locator('[data-testid="sf-message"][data-kind="image"]').getByTestId('sf-image');
  await expect(shown).toHaveCount(1, { timeout: 10_000 });
  await expect.poll(() => shown.evaluate((img) => img.complete && img.naturalWidth > 0), { timeout: 10_000 }).toBe(true);
  expect(await shown.getAttribute('src')).toMatch(/^blob:/);            // fetched with the bearer — never a public URL
  // the EICAR test file — quarantined, never delivered
  await win.getByTestId('sf-image-input').setInputFiles({ name: 'eicar.png', mimeType: 'image/png', buffer: EICAR });
  const failed = win.locator('[data-testid="sf-message"][data-status="failed"]');
  await expect(failed).toHaveCount(1, { timeout: 10_000 });
  await expect(failed).toContainText(/not delivered/i);
  await member.waitForTimeout(2_500);                                   // two polls of the member's thread
  await expect(thread.locator('[data-testid="sf-message"][data-kind="image"]')).toHaveCount(1);
  {
    const quarantined = filesUnder(path.join(ATTACH_DIR, 'quarantine'));
    const released = filesUnder(path.join(ATTACH_DIR, 'released'));
    expect(quarantined.length).toBe(1);
    expect(fs.readFileSync(quarantined[0])).toEqual(EICAR);
    expect(released.some((f) => fs.readFileSync(f).includes(EICAR))).toBe(false);
    const api = await weespas(S.member);
    const body = await (await api.get(`shopfloor/shops/${S.shop.id}/conversations/${S.conversationId}/messages`)).text();
    expect(body).not.toContain('EICAR');
    await api.dispose();
    note('eicar', { quarantined: quarantined.length, delivered_to_member: 0 });
  }

  // location — only after consent, with a visible indicator
  const geoCalls = () => customer.evaluate(() => window.__sfGeoCalls || 0);
  const geoBefore = await geoCalls();
  await win.getByTestId('sf-share-location').click();
  await expect(customer.getByTestId('sf-location-consent')).toBeVisible();
  expect(await geoCalls()).toBe(geoBefore);                             // nothing read before consent
  await customer.getByTestId('sf-location-consent-cancel').click();
  await expect(customer.getByTestId('sf-location-consent')).toBeHidden();
  expect(await geoCalls()).toBe(geoBefore);
  await expect(win.locator('[data-testid="sf-message"][data-kind="location"]')).toHaveCount(0);
  await win.getByTestId('sf-share-location').click();                   // asked AGAIN
  await expect(customer.getByTestId('sf-location-consent')).toBeVisible();
  await customer.getByTestId('sf-location-consent-accept').click();
  await expect(win.locator('[data-testid="sf-message"][data-kind="location"]')).toHaveCount(1, { timeout: 10_000 });
  expect(await geoCalls()).toBe(geoBefore + 1);
  await expect(thread.locator('[data-testid="sf-message"][data-kind="location"]')).toContainText(String(S.point.lat).slice(0, 6));

  // ---- 5. a voice note: consent → indicator → record → send → the member plays it ----
  const micCalls = () => customer.evaluate(() => window.__sfMicCalls || 0);
  expect(await micCalls()).toBe(0);                                     // nothing so far has asked for the microphone
  await win.getByTestId('sf-voice-record').click();
  await expect(customer.getByTestId('sf-mic-consent')).toBeVisible();
  expect(await micCalls()).toBe(0);                                     // the microphone is not touched before consent
  await expect(customer.getByTestId('sf-mic-indicator')).toHaveCount(0);
  await customer.getByTestId('sf-mic-consent-accept').click();
  await expect(customer.getByTestId('sf-mic-indicator')).toBeVisible();
  expect(await micCalls()).toBe(1);
  await customer.waitForTimeout(2_000);
  await customer.getByTestId('sf-voice-stop').click();
  const [upload] = await Promise.all([
    customer.waitForResponse((r) => r.url().includes('/attachments') && r.request().method() === 'POST'),
    customer.getByTestId('sf-voice-send').click(),
  ]);
  expect(upload.status(), await upload.text()).toBe(201);
  const voice = await upload.json();
  expect(voice.kind).toBe('voice_note');
  expect(voice.attachment.scan).toBe('clean');
  await expect(customer.getByTestId('sf-mic-indicator')).toHaveCount(0);      // the indicator goes when the tracks stop
  const memberNote = thread.locator('[data-testid="sf-message"][data-kind="voice_note"]');
  await expect(memberNote).toHaveCount(1, { timeout: 10_000 });
  const [audioRes] = await Promise.all([
    member.waitForResponse((r) => r.url().includes(`/attachments/${voice.attachment.id}`)).catch(() => null),
    memberNote.getByTestId('sf-voice-play').click(),
  ]);
  if (audioRes) {
    expect(audioRes.status()).toBe(200);
    expect(audioRes.headers()['content-type']).toMatch(/^audio\//);
  }
  await expect.poll(() => memberNote.locator('audio').evaluate((a) => a.currentTime > 0 || !a.paused || a.ended), { timeout: 10_000 }).toBe(true);
  // LATER, by API: the recipient can fetch it again, byte-identical; another shop's Owner and a stranger cannot
  {
    const api = await weespas(S.member);
    const a = await api.get(`shopfloor/shops/${S.shop.id}/conversations/${S.conversationId}/attachments/${voice.attachment.id}`);
    expect(a.status()).toBe(200);
    expect((await a.body()).length).toBe(voice.attachment.size_bytes);
    await api.dispose();
    const other = await weespas(S.other);
    expect((await other.get(`shopfloor/shops/${S.shop.id}/conversations/${S.conversationId}/attachments/${voice.attachment.id}`)).status()).toBe(404);
    expect((await other.get(`shopfloor/shops/${S.otherShop.id}/conversations/${S.conversationId}/attachments/${voice.attachment.id}`)).status()).toBe(404);
    expect((await other.get(`shopfloor/me/conversations/${S.conversationId}/attachments/${voice.attachment.id}`)).status()).toBe(404);
    await other.dispose();
    note('voice-note', { size_bytes: voice.attachment.size_bytes, content_type: voice.attachment.content_type, playable_by_member: true, other_shop: 404 });
  }

  // ---- 6. a call: the customer starts it, the member accepts, media connects, the customer ends ----
  const filesBefore = filesUnder(ATTACH_DIR).length;
  // a member cannot start one (OD-37 interim): no control in the console, and the API refuses
  await expect(member.getByTestId('sf-call-start')).toHaveCount(0);
  {
    const api = await weespas(S.member);
    const r = await api.post(`shopfloor/shops/${S.shop.id}/conversations/${S.conversationId}/calls`);
    expect(r.status()).toBe(403);
    expect((await r.json()).detail.code).toBe('call-initiation-gated');
    await api.dispose();
  }
  // the microphone consent dialog is asked once per page session: accept it if it comes up (it was given above,
  // for the voice note, unless the page was reloaded since)
  const consentIfAsked = async (page, panel) => {
    const consent = page.getByTestId('sf-mic-consent');
    await Promise.race([
      consent.waitFor({ state: 'visible', timeout: 4_000 }).catch(() => {}),
      panel.waitFor({ state: 'visible', timeout: 4_000 }).catch(() => {}),
    ]);
    if (await consent.isVisible().catch(() => false)) await page.getByTestId('sf-mic-consent-accept').click();
  };
  const cPanel = customer.getByTestId('sf-call-panel');
  await win.getByTestId('sf-call-start').click();
  await consentIfAsked(customer, cPanel);
  await expect(cPanel).toHaveAttribute('data-state', 'ringing', { timeout: 10_000 });
  await expect(member.getByTestId('sfc-call-incoming')).toBeVisible({ timeout: 6_000 });
  const mPanel = member.getByTestId('sf-call-panel');
  await member.getByTestId('sfc-call-accept').click();
  await consentIfAsked(member, mPanel);
  await expect(cPanel).toHaveAttribute('data-state', 'connected', { timeout: 30_000 });
  await expect(mPanel).toHaveAttribute('data-state', 'connected', { timeout: 30_000 });
  await expect(cPanel).toContainText(S.member.name);                    // who answered
  await expect(cPanel).toContainText(/not recorded/i);
  await expect(customer.getByTestId('sf-mic-indicator')).toBeVisible(); // the microphone is live: the indicator shows
  await expect(member.getByTestId('sf-mic-indicator')).toBeVisible();
  // media really flows: each side RECEIVES audio packets from the other (WebRTC statistics of the page's connection)
  const inbound = async (page) => page.evaluate(async () => {
    const pcs = window.__sfPeerConnections || [];
    let bytes = 0;
    for (const pc of pcs) {
      const stats = await pc.getStats();
      stats.forEach((s) => { if (s.type === 'inbound-rtp' && s.kind === 'audio') bytes += s.bytesReceived || 0; });
    }
    return { connections: pcs.length, bytes };
  });
  await customer.waitForTimeout(2_500);
  const cIn = await inbound(customer);
  const mIn = await inbound(member);
  note('call-media', { customer_inbound: cIn, member_inbound: mIn });
  expect(cIn.bytes, 'the customer receives the member\'s audio').toBeGreaterThan(0);
  expect(mIn.bytes, 'the member receives the customer\'s audio').toBeGreaterThan(0);
  // the customer hangs up: ended for both, cleanly
  await customer.getByTestId('sf-call-end').click();
  await expect(customer.getByTestId('sf-mic-indicator')).toHaveCount(0, { timeout: 10_000 });
  await expect(member.getByTestId('sf-mic-indicator')).toHaveCount(0, { timeout: 10_000 });
  await expect(win.locator('[data-testid="sf-message"][data-kind="call"]').last()).toContainText(/Voice call/);
  {
    const api = await weespas(S.customer);
    expect((await (await api.get('shopfloor/me/sync')).json()).calls).toEqual([]);
    await api.dispose();
    const m = await weespas(S.member);
    expect((await (await m.get(`shopfloor/shops/${S.shop.id}/sync`)).json()).calls).toEqual([]);
    await m.dispose();
    // NO RECORDING: no file appeared, no signalling is left, the call row holds metadata only
    expect(filesUnder(ATTACH_DIR).length).toBe(filesBefore);
    expect(redisEverything().filter((l) => /:sf:call:/.test(l))).toEqual([]);
    const calls = dump('weespas_e2e').split('\n').filter((l) => l.startsWith('INSERT INTO public.sf_calls'));
    expect(calls.length).toBe(1);
    expect(calls[0]).not.toMatch(/v=0|a=candidate|m=audio/);
    note('call', { state: 'ended', files_added: 0, signalling_keys_left: 0 });
  }

  // ---- 7. responsive + accessibility of the open window ----
  await customer.setViewportSize({ width: 390, height: 780 });
  const box = await win.boundingBox();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390 + 1);
  note('responsive-390', { window_box: box,
    page_fits: await customer.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1) });
  try {
    const AxeBuilder = require('@axe-core/playwright').default;
    const axe = await new AxeBuilder({ page: customer }).include('[data-testid="sf-window"]').withTags(['wcag2a', 'wcag2aa']).analyze();
    const critical = axe.violations.filter((v) => v.impact === 'critical');
    // every violation is recorded (and reported in the acceptance record); a CRITICAL one fails the journey
    note('axe', { rules_passed: axe.passes.length,
      violations: axe.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length })) });
    expect(critical.map((v) => v.id)).toEqual([]);
  } catch (err) {
    if (/Cannot find module/.test(String(err))) note('axe', { skipped: 'module not installed' }); else throw err;
  }
  await customer.setViewportSize({ width: 1280, height: 800 });

  // ---- 8. block: the member's next message and prompt are refused ----
  await win.getByTestId('sf-menu').click();
  await customer.getByTestId('sf-block').click();
  await expect(customer.getByTestId('sf-block-confirm')).toBeVisible();
  await customer.getByTestId('sf-block-accept').click();
  await expect.poll(async () => {
    const api = await weespas(S.customer);
    const convs = (await (await api.get('shopfloor/me/conversations')).json()).conversations;
    await api.dispose();
    return convs[0]?.blocked;
  }).toBe(true);
  {
    // the member's NEXT message is refused by the server …
    const m = await weespas(S.member);
    const refused = await m.post(`shopfloor/shops/${S.shop.id}/conversations/${S.conversationId}/messages`,
      { data: { kind: 'text', body: 'Please come back' } });
    expect(refused.status()).toBe(403);
    expect((await refused.json()).detail.code).toBe('blocked');
    await m.dispose();
  }
  // … and the console stops offering to write (the composer is switched off or the blocked note is shown)
  await expect.poll(async () => (await thread.getByTestId('sf-blocked-note').count()) > 0
    || !(await thread.getByTestId('sf-message-input').isEnabled().catch(() => false)), { timeout: 10_000 }).toBe(true);
  await customer.goto(`/trade/shops/${S.shop.id}`);                     // even with the shop page open again
  await customer.waitForTimeout(1_500);
  {
    const api = await weespas(S.member);
    const sync = await (await api.get(`shopfloor/shops/${S.shop.id}/sync`)).json();
    expect(sync.presence).toEqual([]);                                  // not on the floor of a blocked shop
    const r = await api.post(`shopfloor/shops/${S.shop.id}/prompts`, { data: { presence_ref: p1.presence_ref, body: 'one more offer' } });
    expect([403, 409]).toContain(r.status());
    expect(['customer-not-accepting-prompts', 'customer-not-present']).toContain((await r.json()).detail.code);
    await api.dispose();
    const cust = await weespas(S.customer);
    expect((await (await cust.get('shopfloor/me/sync')).json()).prompts).toEqual([]);
    const texts = (await (await cust.get(`shopfloor/me/conversations/${S.conversationId}/messages`)).json()).messages.map((x) => x.body);
    expect(texts).not.toContain('Please come back');
    await cust.dispose();
    note('block', { next_message: 403, next_prompt: 'refused' });
  }
  note('uncaught-page-errors', { count: consoleErrors.length, errors: consoleErrors.slice(0, 10) });
});
