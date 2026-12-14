// Browser end-to-end tests: an image URL in API data must not make a viewer's browser contact
// a host this application did not approve.
//
// An image is requested as soon as it is rendered, so whoever supplies its URL would choose
// which server learns each viewer's IP address. Two independent layers stop that:
//
//   1. the page — every image goes through TrustedImage / trustedMediaUrl, which only passes a
//      URL on the page's origin, the API origin or a configured media origin; and
//   2. the browser — an `img-src` Content-Security-Policy built from the same configuration,
//      which also covers what the page cannot see: an approved URL that REDIRECTS elsewhere.
//
// How "no request" is measured, so that a pass means something:
//   * an UNTRUSTED image server (media-servers.cjs) records every request that reaches it —
//     the answer comes from the receiving side, not from inspecting the page;
//   * every request the browser starts is recorded too (`page.on('request')`);
//   * every surface also carries a legitimate image in the SAME response, and the test waits
//     for it to load — so the response was used and images were being fetched;
//   * each "blocked" case is paired with a CONTROL in a context where the policy is bypassed
//     (Playwright `bypassCSP`), in which the very same request DOES arrive at the untrusted
//     server. A test that could not see a leak would fail its control.
//
// Hostile URLs are planted by tampering with real API responses in transit (the backend only
// stores image paths it wrote itself), which also models a legacy row or a compromised API.
// Nothing here contacts a public host: map tiles and web fonts are answered locally.
const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');
const { test, expect } = require('@playwright/test');
const h = require('./helpers.cjs');
const { stageHostileListings } = require('./listing-fixture.cjs');
const { PIXEL_PNG, startMediaServers } = require('./media-servers.cjs');

const WEB_ORIGIN = new URL(h.WEB).origin;
const API_ORIGIN = new URL(h.API).origin;
const MEDIA = new URL(process.env.E2E_MEDIA_URL).origin;
const UNTRUSTED = new URL(process.env.E2E_UNTRUSTED_URL).origin;
const UNTRUSTED_PORT = new URL(UNTRUSTED).port;
// A reserved name (RFC 2606) for hosts that only need to LOOK like ours: it cannot resolve, and
// every request to it is recorded and aborted before it leaves the browser.
const LOOKALIKE = 'untrusted-images.example';

const TILES = ['a', 'b', 'c'].map((s) => `https://${s}.tile.openstreetmap.org`);
const EXPECTED_POLICY = `img-src 'self' ${API_ORIGIN} ${MEDIA} ${TILES.join(' ')} data: blob:`;

// A fictitious commerce service: the Trade pages talk to whatever base the session bridge
// returns, so the bridge response is replaced and this origin is answered entirely by routes.
const COMMERCE = 'http://commerce.e2e.invalid';

let servers;
let victim;
let listings;

/** Untrusted image URLs of every shape, each tagged so a stray request can be attributed. */
function untrustedUrls(tag) {
  return [
    `${UNTRUSTED}/planted/${tag}-direct.png`,
    `//127.0.0.1:${UNTRUSTED_PORT}/planted/${tag}-protocol-relative.png`,
    `http://${new URL(API_ORIGIN).host}@127.0.0.1:${UNTRUSTED_PORT}/planted/${tag}-credentials.png`,
    `http://${new URL(API_ORIGIN).hostname}.${LOOKALIKE}:${new URL(API_ORIGIN).port}/uploads/${tag}-lookalike.png`,
    `https://${LOOKALIKE}/planted/${tag}-https.png`,
    `data:image/png;base64,${PIXEL_PNG.toString('base64')}`,
  ];
}

const isUntrusted = (url) => {
  try {
    const parsed = new URL(url);
    return parsed.origin === UNTRUSTED || parsed.hostname === LOOKALIKE || parsed.hostname.endsWith(`.${LOOKALIKE}`);
  } catch {
    return false;
  }
};

/** Record everything a page does that matters here. Returns the recorders. */
async function instrument(page) {
  const seen = { requests: [], pageErrors: [] };
  page.on('request', (request) => seen.requests.push({ url: request.url(), type: request.resourceType() }));
  page.on('pageerror', (err) => seen.pageErrors.push(String(err && err.message ? err.message : err)));

  // Policy violations, as the browser reports them to the document.
  await page.addInitScript(() => {
    window.__cspViolations = [];
    document.addEventListener('securitypolicyviolation', (event) => {
      window.__cspViolations.push({
        directive: event.effectiveDirective,
        blocked: event.blockedURI,
        disposition: event.disposition,
      });
    });
  });

  const context = page.context();
  // Lookalike hosts: recorded by the request listener above, never allowed out.
  await context.route((url) => url.hostname === LOOKALIKE || url.hostname.endsWith(`.${LOOKALIKE}`), (route) => route.abort());
  // Third parties the application itself chose are answered locally, so no test run depends
  // on (or talks to) a public host. The policy still has to ALLOW them for these to load.
  await context.route(/^https:\/\/[abc]\.tile\.openstreetmap\.org\//, (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: PIXEL_PNG }));
  await context.route(/^https:\/\/fonts\.(googleapis|gstatic)\.com\//, (route) =>
    route.fulfill({ status: 200, contentType: 'text/css', body: '' }));
  // Legitimate uploads that do not exist on the throwaway backend: a real image, from the API origin.
  await context.route((url) => url.origin === API_ORIGIN && url.pathname.startsWith('/uploads/e2e/'), (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: PIXEL_PNG }));

  return {
    seen,
    /** Requests the BROWSER started towards an untrusted host (whether or not they got out). */
    untrustedRequests: () => seen.requests.filter((r) => isUntrusted(r.url)).map((r) => r.url),
    violations: () => page.evaluate(() => window.__cspViolations),
    /** Resolve once the page has made no new request for `ms`. */
    async quiet(ms = 600) {
      for (let count = -1, since = Date.now(); Date.now() - since < ms; ) {
        if (seen.requests.length !== count) { count = seen.requests.length; since = Date.now(); }
        await page.waitForTimeout(100);
      }
    },
  };
}

/** How an <img> ended up: 'decoded' (real pixels), 'broken' (no image data), or 'pending'. */
const imageState = (image) =>
  image.evaluate((el) => (el.complete && el.currentSrc !== '' ? el.decode().then(() => 'decoded', () => 'broken') : 'pending'));

/** The image a locator points at has finished loading and has real pixels. (Not `naturalWidth`:
 *  that is density-corrected, and rounds to 0 for a 1×1 test image chosen from a srcset.) */
async function expectLoaded(image, message) {
  await expect.poll(() => imageState(image), { message }).toBe('decoded');
}

/** Nothing reached the untrusted server, nothing was even attempted, and the policy never had to step in. */
async function expectNoContact(track, what) {
  await track.quiet();
  expect(servers.untrustedPaths(), `${what}: requests RECEIVED by the untrusted server`).toEqual([]);
  expect(track.untrustedRequests(), `${what}: requests the browser started towards an untrusted host`).toEqual([]);
  // The page-side check dropped these URLs itself: the policy had nothing to block.
  expect(await track.violations(), `${what}: policy violations`).toEqual([]);
  expect(track.seen.pageErrors, `${what}: uncaught exceptions`).toEqual([]);
}

async function signIn(page, who = victim) {
  await h.passwordLoginViaUi(page, who.email, who.password);
  await expect(page).toHaveURL(/\/$/);
}

/** Tamper with the real list response: give listing `i` the image `images[i]`. */
async function plantListImages(page, images, served) {
  await page.route(/\/api\/v1\/properties(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.items = body.items.map((item, i) => {
      const url = images[i % images.length];
      served.push(url);
      // Every image field carries the URL: no surface may read any of them unchecked.
      return { ...item, main_image: { id: `img-${i}`, url, image_url: url, thumbnail_url: url, is_main: true, order: 0 } };
    });
    await route.fulfill({ response, json: body });
  });
}

const realCards = (page) => page.locator('.property-card:not(.property-card--skeleton)');

test.beforeAll(async () => {
  servers = await startMediaServers();
  ({ victim, listings } = await stageHostileListings());
});

test.afterAll(async () => {
  await servers.close();
});

test.beforeEach(async () => {
  servers.reset();
});

// ─────────────────────────────────────────────────────────────────────────────
// The policy is delivered, and it is the policy the build declares
// ─────────────────────────────────────────────────────────────────────────────

test('the img-src policy is sent as a response header and declared in the document, identically', async ({ page, request }) => {
  // As a header, on the entry point and on client-side routes (the SPA fallback) alike.
  for (const path of ['/', '/properties/some-listing', '/shop/@someone', '/login']) {
    const response = await request.get(`${h.WEB}${path}`);
    expect(response.status(), path).toBe(200);
    expect(response.headers()['content-security-policy'], `header on ${path}`).toBe(EXPECTED_POLICY);
  }

  // In the document itself (what a static host serves even with no header configured), first in <head>.
  const navigation = await page.goto('/');
  expect(navigation.headers()['content-security-policy']).toBe(EXPECTED_POLICY);
  const meta = page.locator('meta[http-equiv="Content-Security-Policy"]');
  await expect(meta).toHaveCount(1);
  expect(await meta.getAttribute('content')).toBe(EXPECTED_POLICY);
  expect(await page.evaluate(() => document.head.firstElementChild.getAttribute('http-equiv'))).toBe('Content-Security-Policy');

  // What it allows, spelled out: this page, the API, the one configured media origin, the
  // map tiles, and the two schemes that cannot make a request. Nothing else — in particular
  // not the untrusted server, not the seed data's image host, no wildcard.
  const sources = EXPECTED_POLICY.replace(/^img-src /, '').split(' ');
  expect(sources).toEqual(["'self'", API_ORIGIN, MEDIA, ...TILES, 'data:', 'blob:']);
  expect(EXPECTED_POLICY).not.toContain(UNTRUSTED);
  expect(EXPECTED_POLICY).not.toContain('unsplash');
  expect(EXPECTED_POLICY).not.toContain('*');
  // Only images are restricted: no other directive is declared.
  expect(EXPECTED_POLICY).not.toContain(';');
});

test('the deployment check (image-csp.mjs verify) agrees with the running server, and catches a host config that differs', async () => {
  // The same command a deployment runs (deploy/weespas-frontend.conf, steps 4 and 5), pointed at
  // the artifact this run built and at the server actually serving it. `--allow-loopback`
  // because this artifact is, deliberately, for this machine.
  const tool = path.join(__dirname, '..', 'scripts', 'image-csp.mjs');
  const dist = process.env.E2E_DIST;
  expect(dist, 'E2E_DIST is exported by run-auth-e2e.sh').toBeTruthy();
  const verify = (...args) => spawnSync(process.execPath, [tool, 'verify', '--dist', dist, ...args], { encoding: 'utf8' });

  // The artifact declares what this build was configured with…
  const live = verify('--allow-loopback', '--expect-api-origin', API_ORIGIN, '--expect-media-origins', MEDIA,
    '--url', `${h.WEB}/`, '--url', `${h.WEB}/properties/some-listing`);
  expect(live.status, live.stderr).toBe(0);
  expect(live.stdout).toContain(`    ${EXPECTED_POLICY}`);
  // …and the header the server really sends is that policy, on the entry point and on a client route.
  expect(live.stdout).toContain(`ok    response header matches the build: ${h.WEB}/ (HTTP 200)`);
  expect(live.stdout).toContain(`ok    response header matches the build: ${h.WEB}/properties/some-listing (HTTP 200)`);

  // Without the flag the same artifact is refused: a build for this machine is not deployable.
  const asDeployable = verify('--url', `${h.WEB}/`);
  expect(asDeployable.status).toBe(1);
  expect(asDeployable.stderr).toContain(`development-only (loopback) origin: ${API_ORIGIN}`);

  // A host config written for some other API host — the mismatch this check exists for.
  const stale = path.join(path.dirname(process.env.E2E_OUTBOX), `stale-image-csp-${process.pid}.conf`);
  fs.writeFileSync(stale, `add_header Content-Security-Policy "${EXPECTED_POLICY.replace(API_ORIGIN, 'https://api.other-host.example')}" always;\n`);
  const mismatch = verify('--allow-loopback', '--deployed', stale);
  expect(mismatch.status).toBe(1);
  expect(mismatch.stderr).toContain('sets a DIFFERENT policy than the build');
  expect(mismatch.stderr).toContain(`only in the build:      ${API_ORIGIN}`);
  expect(mismatch.stderr).toContain('only in deployment: https://api.other-host.example');

  // A server that does not send the header at all (the API: it serves no frontend) is a failure, not a pass.
  const noHeader = verify('--allow-loopback', '--url', `${API_ORIGIN}/health`);
  expect(noHeader.status).toBe(1);
  expect(noHeader.stderr).toContain('sent no Content-Security-Policy header');
});

// ─────────────────────────────────────────────────────────────────────────────
// The policy is enforced by the browser
// ─────────────────────────────────────────────────────────────────────────────

/** Load `url` as an image in the page; resolves 'loaded' or 'error'. */
const loadImage = (page, url) =>
  page.evaluate((src) => new Promise((resolve) => {
    const image = new Image();
    image.onload = () => resolve('loaded');
    image.onerror = () => resolve('error');
    image.src = src;
  }), url);

test('the browser refuses an image from an unapproved host — and the same request gets through without the policy (control)', async ({ page, browser, contextOptions }) => {
  const track = await instrument(page);
  await page.goto('/');
  await expect(realCards(page).first()).toBeVisible();

  // An <img> created behind the page-side check's back, as a future bug or an injected script would.
  expect(await loadImage(page, `${UNTRUSTED}/direct/enforced.png`)).toBe('error');
  // …and a CSS image, which no <img> check would ever see.
  await page.evaluate((src) => { document.body.style.backgroundImage = `url("${src}")`; }, `${UNTRUSTED}/direct/css.png`);
  await track.quiet();
  expect(servers.untrustedPaths(), 'requests RECEIVED by the untrusted server').toEqual([]);
  const violations = await track.violations();
  expect(violations.length).toBeGreaterThanOrEqual(2);
  for (const violation of violations) {
    expect(violation.directive).toBe('img-src');
    expect(violation.disposition).toBe('enforce');
    expect(violation.blocked.startsWith(UNTRUSTED), violation.blocked).toBe(true);
  }

  // Approved origins still load through the same path: the API, the configured media origin, same-origin.
  expect(await loadImage(page, `${MEDIA}/ok/enforced.png`)).toBe('loaded');
  expect(await loadImage(page, `${API_ORIGIN}/uploads/e2e/enforced.png`)).toBe('loaded');
  expect(await loadImage(page, `${WEB_ORIGIN}/favicon.svg`)).toBe('loaded');
  expect(servers.mediaPaths('/ok/enforced.png')).toHaveLength(1);
  expect((await track.violations()).length).toBe(violations.length); // no new violations

  // CONTROL: the same page with the policy bypassed. The identical request now ARRIVES — so the
  // empty log above is the policy at work, not a request that was never made or a blind recorder.
  const bypass = await browser.newContext({ ...contextOptions, bypassCSP: true });
  try {
    const control = await bypass.newPage();
    await control.goto(`${h.WEB}/`);
    await expect(realCards(control).first()).toBeVisible();
    expect(await loadImage(control, `${UNTRUSTED}/direct/control.png`)).toBe('loaded');
    expect(servers.untrustedPaths('/direct/control.png')).toEqual(['/direct/control.png']);
  } finally {
    await bypass.close();
  }
});

test('an approved image URL that redirects to an unapproved host is stopped at the redirect', async ({ page, browser, contextOptions }) => {
  // The page-side check cannot see this: the URL IS on an approved origin. Only the browser,
  // applying the policy to every hop, can refuse the destination.
  const images = [
    `${MEDIA}/redirect/card.png`, // approved origin → 302 → untrusted host
    `${MEDIA}/ok/card.png`, // approved origin, no redirect (positive control)
    '/uploads/e2e/card.png', // legitimate relative upload (positive control)
  ];
  const track = await instrument(page);
  const served = [];
  await plantListImages(page, images, served);

  await page.goto('/');
  await expect(realCards(page)).toHaveCount(Object.keys(listings).length);
  await track.quiet();
  expect(served).toContain(images[0]);

  // The planted URL WAS requested (so this is not a request that never happened)…
  expect(servers.mediaPaths('/redirect/card.png').length, 'the approved origin received the request').toBeGreaterThan(0);
  // …the approved origin answered with its redirect, and the destination received NOTHING.
  expect(servers.untrustedPaths(), 'requests RECEIVED by the untrusted server').toEqual([]);
  // The browser says why: the image policy blocked it.
  const violations = await track.violations();
  expect(violations.length).toBeGreaterThan(0);
  for (const violation of violations) {
    expect(violation.directive).toBe('img-src');
    expect(violation.disposition).toBe('enforce');
  }
  // The redirected cards have no pixels; the legitimate cards do. Since TrustedImage handles a failed image (749af00),
  // the failed <img> is REPLACED once its error is handled — on a property card by the card's own fallback (the
  // listing's initial), elsewhere by the "Image unavailable" placeholder — so it is gone, or for the instant before,
  // broken. It never decodes. plantListImages gives item i the image images[i % 3]: ceil(cards / 3) cards carry the
  // redirected URL, and exactly those cards end with no <img>.
  const redirected = page.locator(`.property-card__image img[src="${images[0]}"]`);
  await expect.poll(async () => {
    const states = await Promise.all((await redirected.all()).map((img) => imageState(img).catch(() => 'replaced')));
    return states.every((state) => state === 'broken' || state === 'replaced') ? 'no pixels' : states.join(',');
  }, { message: 'the redirected image has no pixels' }).toBe('no pixels');
  const cards = await realCards(page).count();
  await expect(page.locator('.property-card__image:not(:has(img))'),
    'exactly the cards given the redirected URL show their fallback instead of an image').toHaveCount(Math.ceil(cards / 3));
  await expectLoaded(page.locator(`.property-card__image img[src="${images[1]}"]`).first(), 'configured media origin');
  await expectLoaded(page.locator(`.property-card__image img[src="${API_ORIGIN}${images[2]}"]`).first(), 'relative upload');

  // CONTROL: the same listing response with the policy bypassed. The redirect is followed and
  // the untrusted server DOES receive the request — this is the leak the policy closes.
  servers.reset();
  const bypass = await browser.newContext({ ...contextOptions, bypassCSP: true });
  try {
    const control = await bypass.newPage();
    await instrument(control);
    await plantListImages(control, images, []);
    await control.goto(`${h.WEB}/`);
    await expect(realCards(control)).toHaveCount(Object.keys(listings).length);
    await expect.poll(() => servers.untrustedPaths('/landed/card.png').length, { message: 'control: the redirect reaches the untrusted server' }).toBeGreaterThan(0);
  } finally {
    await bypass.close();
  }
});

// ─────────────────────────────────────────────────────────────────────────────
// Untrusted image URLs planted in each kind of surface: nothing is requested
// ─────────────────────────────────────────────────────────────────────────────

test('listing cards and the featured gallery: untrusted images are never requested; legitimate ones load', async ({ page }) => {
  const track = await instrument(page);
  const hostile = untrustedUrls('card');
  // Five listings: three untrusted shapes, one relative upload, one configured media origin.
  const cardImages = [hostile[0], hostile[1], '/uploads/e2e/card-ok.png', hostile[3], `${MEDIA}/ok/card-ok.png`];
  const served = [];
  await plantListImages(page, cardImages, served);

  // The featured gallery (hero + thumbnail strip, with srcset): no listing is featured in this
  // database, so the featured response is built from the real listings.
  const galleryHostile = untrustedUrls('gallery');
  let featuredServed = 0;
  await page.route(/\/api\/v1\/properties\/featured(\?|$)/, async (route) => {
    const list = await (await page.request.get(`${h.API}/properties?skip=0&limit=12`)).json();
    const featured = list.items.slice(0, 3).map((item, i) => ({
      ...item,
      main_image: [
        // src untrusted + srcset candidate untrusted
        { id: 'g0', url: galleryHostile[0], thumbnail_url: galleryHostile[1], is_main: true, order: 0 },
        // full-size legitimate, thumbnail (the srcset candidate) untrusted
        { id: 'g1', url: '/uploads/e2e/gallery-full.png', thumbnail_url: galleryHostile[4], is_main: true, order: 0 },
        // both legitimate: a real srcset
        { id: 'g2', url: '/uploads/e2e/gallery-full-2.png', thumbnail_url: '/uploads/e2e/gallery-thumb-2.png', is_main: true, order: 0 },
      ][i],
    }));
    featuredServed = featured.length;
    await route.fulfill({ status: 200, json: featured });
  });

  await page.goto('/');
  const cards = realCards(page);
  await expect(cards).toHaveCount(cardImages.length);
  await track.quiet();
  expect(served.length, 'the tampered list response was used').toBeGreaterThanOrEqual(cardImages.length);
  expect(featuredServed, 'the featured response was used').toBe(3);

  // Cards: two images (the legitimate ones), three initial-letter placeholders.
  await expect(page.locator('.property-card__image img')).toHaveCount(2);
  await expectLoaded(page.locator(`.property-card__image img[src="${API_ORIGIN}/uploads/e2e/card-ok.png"]`), 'relative upload on a card');
  await expectLoaded(page.locator(`.property-card__image img[src="${MEDIA}/ok/card-ok.png"]`), 'configured media origin on a card');
  expect(servers.mediaPaths('/ok/card-ok.png').length).toBeGreaterThan(0);

  // Gallery: the strip shows a letter tile for the first listing and images for the other two.
  const strip = page.locator('.carousel-item:not([aria-hidden="true"])');
  await expect(strip).toHaveCount(3);
  await expect(strip.nth(0).locator('img')).toHaveCount(0);
  await expect(strip.nth(0).locator('.thumbnail-visual__letter')).toBeVisible();
  expect(await strip.nth(1).locator('img').getAttribute('src')).toBe(`${API_ORIGIN}/uploads/e2e/gallery-full.png`);
  expect(await strip.nth(1).locator('img').getAttribute('srcset')).toBeNull(); // the untrusted candidate was dropped
  expect(await strip.nth(2).locator('img').getAttribute('srcset')).toBe(
    `${API_ORIGIN}/uploads/e2e/gallery-thumb-2.png 200w, ${API_ORIGIN}/uploads/e2e/gallery-full-2.png 600w`,
  );
  await expectLoaded(strip.nth(2).locator('img'), 'gallery image with srcset');

  // Every <img> on the page points at an approved origin, and none carries a referrer.
  const images = await page.locator('img').evaluateAll((els) => els.map((el) => ({ src: el.currentSrc || el.src, policy: el.referrerPolicy })));
  expect(images.length).toBeGreaterThan(3);
  for (const image of images) {
    expect([WEB_ORIGIN, API_ORIGIN, MEDIA], image.src).toContain(new URL(image.src).origin);
    expect(image.policy, image.src).toBe('no-referrer');
  }

  await expectNoContact(track, 'listing cards + featured gallery');

  // The list still behaves: a card whose image was refused opens its listing.
  await cards.nth(0).click();
  await expect(page.locator('.pd-header__title')).toBeVisible();
});

test('listing details and the photo lightbox: untrusted photos, video thumbnail and agent photo are never requested', async ({ page }) => {
  const track = await instrument(page);
  const target = listings['javascript-link'];
  const hostile = untrustedUrls('detail');
  let detailServed = false;
  await page.route(new RegExp(`/api/v1/properties/${target.id}(\\?|$)`), async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.images = [
      { id: 'e2e-1', url: hostile[0], thumbnail_url: hostile[0], is_main: true, order: 0 },
      { id: 'e2e-2', url: '/uploads/e2e/detail-ok.png', thumbnail_url: '/uploads/e2e/detail-ok-thumb.png', is_main: false, order: 1 },
      { id: 'e2e-3', url: hostile[1], thumbnail_url: hostile[2], is_main: false, order: 2 },
      { id: 'e2e-4', url: hostile[3], thumbnail_url: hostile[4], is_main: false, order: 3 },
    ];
    body.main_image = body.images[0];
    body.videos = [{ id: 'e2e-v', url: '/uploads/e2e/tour.mp4', thumbnail_url: `${UNTRUSTED}/planted/detail-video-thumb.png`, title: 'Tour' }];
    body.agent = { ...(body.agent || { id: 'e2e-agent', agent_name: 'E2E Agent', agent_phone_number: '+254700000000' }), agent_profile_picture: `${UNTRUSTED}/planted/detail-agent.png` };
    detailServed = true;
    await route.fulfill({ response, json: body });
  });

  await page.goto(`/properties/${target.id}`);
  const slides = page.locator('.pd-carousel__slide');
  await expect(slides).toHaveCount(4);
  expect(detailServed).toBe(true);

  // The carousel keeps all four slides; only the legitimate one is an image.
  await expect(page.locator('.pd-carousel__slide img')).toHaveCount(1);
  await expect(page.locator('.pd-carousel__placeholder')).toHaveCount(3);
  await expectLoaded(slides.nth(1).locator('img'), 'legitimate photo in the details carousel');
  // Video thumbnail and agent photo fall back; the video button and the agent block remain.
  await expect(page.locator('.pd-video-tour__thumb img')).toHaveCount(0);
  await expect(page.locator('.pd-video-tour__thumb-fallback')).toBeVisible();
  await expect(page.locator('img.pd-agent__photo')).toHaveCount(0);
  await expect(page.locator('.pd-agent__photo--placeholder')).toBeVisible();
  await expect(page.locator('.pd-header__title')).toHaveText(target.title);

  // The lightbox (a second gallery component) opens from the carousel and still navigates.
  await slides.nth(0).click();
  const lightboxSlides = page.locator('.ig-slide');
  await expect(lightboxSlides).toHaveCount(4);
  await expect(page.locator('.ig-slide img')).toHaveCount(1);
  await expect(page.locator('.ig-slide__unavailable')).toHaveCount(3);
  await expect(page.locator('.ig-thumb')).toHaveCount(4);
  await expect(page.locator('.ig-thumb img')).toHaveCount(1);
  await page.keyboard.press('ArrowRight');
  await expectLoaded(lightboxSlides.nth(1).locator('img'), 'legitimate photo in the lightbox');
  await expectLoaded(page.locator('.ig-thumb img'), 'legitimate thumbnail in the lightbox');

  await expectNoContact(track, 'listing details + lightbox');
});

test('avatars: an untrusted agent picture and profile avatar are never requested', async ({ page }) => {
  const track = await instrument(page);
  const hostile = untrustedUrls('avatar');

  // Agent directory: every agent the API returns, plus two fabricated ones, so both branches
  // (refused → initial, legitimate → picture) are on the page whatever the database holds.
  let agentsServed = 0;
  await page.route(/\/api\/v1\/agents\/public(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const template = { is_verified: false, property_count: 0, email: null, bio: null };
    body.items = [
      ...body.items.map((agent, i) => ({ ...agent, agent_profile_picture: hostile[i % hostile.length] })),
      { ...template, id: 'e2e-agent-bad', agent_name: 'Zed Untrusted', agent_phone_number: '+254700000001', agent_profile_picture: hostile[0] },
      { ...template, id: 'e2e-agent-ok', agent_name: 'Amina Legit', agent_phone_number: '+254700000002', agent_profile_picture: '/uploads/e2e/avatar-ok.png' },
    ];
    body.total = body.items.length;
    agentsServed = body.items.length;
    await route.fulfill({ response, json: body });
  });

  await signIn(page);
  await page.goto('/agents');
  const cards = page.locator('.cc-agent-card');
  await expect(cards.filter({ hasText: 'Amina Legit' })).toHaveCount(1);
  expect(agentsServed).toBeGreaterThanOrEqual(2);
  const legit = cards.filter({ hasText: 'Amina Legit' }).locator('.cc-agent-card__avatar img');
  expect(await legit.getAttribute('src')).toBe(`${API_ORIGIN}/uploads/e2e/avatar-ok.png`);
  await expectLoaded(legit, 'legitimate agent picture');
  const refused = cards.filter({ hasText: 'Zed Untrusted' });
  await expect(refused.locator('img')).toHaveCount(0);
  await expect(refused.locator('.cc-agent-card__initial')).toHaveText('Z');
  // No agent card anywhere shows an image from another origin.
  await expect(page.locator('.cc-agent-card__avatar img')).toHaveCount(1);
  await expectNoContact(track, 'agent directory');

  // The signed-in user's own profile: the API reports an avatar on an untrusted host.
  let meServed = false;
  await page.route(/\/api\/v1\/auth\/me(\?|$)/, async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    meServed = true;
    await route.fulfill({ response, json: { ...body, avatar: hostile[1] } });
  });
  await page.goto('/profile');
  await expect(page.locator('.profile-identity__name')).toBeVisible();
  await expect.poll(() => meServed).toBe(true);
  await track.quiet();
  await expect(page.locator('.profile-avatar img')).toHaveCount(0);
  await expect(page.locator('.profile-avatar__initials')).toBeVisible();
  await expectNoContact(track, 'profile avatar');
});

test('trade: an untrusted shop banner, shop picture and listing covers are never requested', async ({ page }) => {
  const track = await instrument(page);
  const hostile = untrustedUrls('trade');
  const cors = { 'access-control-allow-origin': WEB_ORIGIN, 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' };
  const listing = (id, title, media_urls) => ({
    id, shop_id: 'shop1', seller_id: 'sel1', property_uuid: null, title, description: null,
    price_cents: 5000, currency: 'KES', media_urls, pricing_mode: 'fixed', post_kind: 'product',
    created_at: '2026-06-29T00:00:00Z',
  });
  const storefront = {
    seller_id: 'sel1', display_name: 'Njeri', rating: 4.5, review_count: 0,
    shops: [{
      shop: { id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', handle: null, property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z' },
      listings: [
        listing('l1', 'Tomatoes (external cover)', [hostile[0]]),
        listing('l2', 'Onions (protocol-relative cover)', [hostile[1], '/uploads/e2e/trade-second.png']),
        listing('l3', 'Kale (legitimate cover)', ['/uploads/e2e/trade-ok.png']),
        listing('l4', 'Beans (lookalike cover)', [hostile[3]]),
        listing('l5', 'Maize (configured media origin)', [`${MEDIA}/ok/trade-ok.png`]),
      ],
    }],
  };
  const profile = {
    shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', avatar_url: hostile[4], banner_url: hostile[0],
    description: null, contact: null, category: 'greengrocer', property_uuid: null,
    follower_count: 4, following: false, rating: 4.5, review_count: 0,
  };
  const answered = [];

  // The session bridge is real (weespas mints the token); only the commerce base it returns is replaced.
  await page.route(/\/api\/v1\/commerce\/session-token(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = response.ok() ? await response.json() : { token: 'e2e' };
    await route.fulfill({ status: 200, json: { ...body, commerce_url: COMMERCE } });
  });
  await page.route((url) => url.origin === COMMERCE, async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (request.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: cors });
    answered.push(pathname);
    if (/\/sellers\/sel1\/storefront$/.test(pathname)) return route.fulfill({ status: 200, headers: cors, json: storefront });
    if (/\/shops\/shop1\/profile$/.test(pathname)) return route.fulfill({ status: 200, headers: cors, json: profile });
    if (/\/sellers\/sel1\/reviews$/.test(pathname)) {
      return route.fulfill({ status: 200, headers: cors, json: { summary: { average: null, count: 0 }, items: [], next_cursor: null } });
    }
    if (/\/heartbeat$/.test(pathname)) return route.fulfill({ status: 200, headers: cors, json: { ok: true, live_count: 1 } });
    return route.fulfill({ status: 404, headers: cors, json: { detail: 'not mocked' } });
  });

  await signIn(page);
  await page.goto('/shop/sel1');
  await expect(page.getByTestId('storefront-name')).toHaveText('Mama Njeri Groceries');
  const cards = page.locator('.storefront__card');
  await expect(cards).toHaveCount(5);
  await expect.poll(() => answered.some((p) => p.endsWith('/shops/shop1/profile'))).toBe(true);
  await track.quiet();

  // Banner and shop picture: refused → empty banner band and initials.
  await expect(page.locator('img.storefront__banner-img')).toHaveCount(0);
  await expect(page.locator('.storefront__banner--empty')).toHaveCount(1);
  await expect(page.locator('.storefront [data-testid="shop-avatar-img"]')).toHaveCount(0);
  await expect(page.locator('.storefront [data-testid="shop-avatar-initial"]')).toHaveText('M');

  // Covers: only the two legitimate listings show an image, and both load.
  await expect(page.locator('.storefront__card-media img')).toHaveCount(2);
  await expect(page.locator('.storefront__card-media--empty')).toHaveCount(3);
  const kale = cards.filter({ hasText: 'Kale' }).locator('img');
  expect(await kale.getAttribute('src')).toBe(`${API_ORIGIN}/uploads/e2e/trade-ok.png`);
  await expectLoaded(kale, 'legitimate trade cover (relative upload)');
  await expectLoaded(cards.filter({ hasText: 'Maize' }).locator('img'), 'trade cover on the configured media origin');
  for (const title of ['Tomatoes', 'Onions', 'Beans']) {
    await expect(cards.filter({ hasText: title }).locator('img')).toHaveCount(0);
    await expect(cards.filter({ hasText: title }).locator('.storefront__card-price')).toContainText('KES');
  }

  await expectNoContact(track, 'shop page');
});

// ─────────────────────────────────────────────────────────────────────────────
// Legitimate images keep working under the policy
// ─────────────────────────────────────────────────────────────────────────────

test('a real upload — stored by the API, returned as a relative /uploads path — is displayed', async ({ page }) => {
  // No route here answers for the upload: the file goes through the real endpoint and is
  // served by the real API's /uploads mount, from the API origin, under the policy.
  const person = await h.signUpViaApi(h.newPerson('avatar'));
  const api = await h.apiContext(person.token);
  const upload = await api.post('me/avatar', {
    multipart: { file: { name: 'me.png', mimeType: 'image/png', buffer: PIXEL_PNG } },
  });
  expect(upload.ok(), await upload.text()).toBe(true);
  const { url } = await upload.json();
  expect(url).toMatch(/^\/uploads\/avatars\/[^/]+\.png$/);
  // The frontend then PATCHes that path back — exactly what the write-time check must accept…
  const patched = await api.patch('auth/me', { data: { avatar: url } });
  expect(patched.status(), await patched.text()).toBe(200);
  // …while an external URL is refused by the API and changes nothing.
  const refused = await api.patch('auth/me', { data: { avatar: `${UNTRUSTED}/planted/stored-avatar.png` } });
  expect(refused.status()).toBe(422);
  expect((await (await api.get('auth/me')).json()).avatar).toBe(url);
  await api.dispose();

  const track = await instrument(page);
  await signIn(page, person);
  await page.goto('/profile');
  const avatar = page.locator('img.profile-avatar__img');
  await expect(avatar).toHaveCount(1);
  expect(await avatar.getAttribute('src')).toBe(`${API_ORIGIN}${url}`);
  await expectLoaded(avatar, 'the uploaded avatar');
  expect(track.seen.requests.some((r) => r.url === `${API_ORIGIN}${url}` && r.type === 'image')).toBe(true);
  await expectNoContact(track, 'profile with a real uploaded avatar');
});

test('the map still works under the policy: tiles and marker icons load, popups open', async ({ page }) => {
  const track = await instrument(page);
  await page.goto('/');
  await expect(realCards(page).first()).toBeVisible();
  await page.locator('.view-toggle [role="tab"]').nth(1).click();
  const markers = page.locator('.property-map__container .leaflet-marker-icon');
  await expect(markers).toHaveCount(Object.keys(listings).length);

  // Tiles come from the map provider's origins (answered locally here) and are allowed.
  const tile = page.locator('.property-map__container img.leaflet-tile').first();
  await expect(tile).toBeVisible();
  await expectLoaded(tile, 'a map tile');
  const tileOrigins = [...new Set(track.seen.requests.filter((r) => /tile\.openstreetmap\.org/.test(r.url)).map((r) => new URL(r.url).origin))];
  expect(tileOrigins.length).toBeGreaterThan(0);
  for (const origin of tileOrigins) expect(TILES).toContain(origin);

  // Marker icons are bundled assets (same-origin files or inlined data: URIs) and load.
  await expectLoaded(markers.first(), 'a marker icon');

  // Zooming makes Leaflet abandon tile loads, which it does by swapping in a 1×1 data: image —
  // one of the two reasons the policy allows data:.
  await page.locator('.property-map__container .leaflet-control-zoom-in').click();
  await page.locator('.property-map__container .leaflet-control-zoom-out').click();
  await track.quiet();

  // A popup opens and its actions work.
  await markers.first().dispatchEvent('click');
  const popup = page.locator('.leaflet-popup-content .map-popup');
  await expect(popup.getByRole('button', { name: 'View Details' })).toBeVisible();
  await expect(popup.getByRole('button', { name: 'Get directions' })).toBeVisible();
  await popup.getByRole('button', { name: 'View Details' }).click();
  await expect(page.locator('.pd-header__title')).toBeVisible();
  await track.quiet();
  expect(await track.violations(), 'policy violations on the map').toEqual([]);
  expect(track.seen.pageErrors).toEqual([]);
});
