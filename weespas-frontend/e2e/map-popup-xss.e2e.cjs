// Browser end-to-end tests: hostile listing data must not run as script in the map popups.
//
// Leaflet treats a STRING handed to bindPopup()/bindTooltip() as HTML (it assigns innerHTML).
// The listing map and the listing-details location map used to build their popups as HTML
// strings from fields an agent types (title, location) — a stored XSS that ran in every
// visitor's browser, where the session token sits in localStorage.
//
// Real browser → production build of the frontend → real Weespas API → real Postgres, all
// throwaway (run through ./run-auth-e2e.sh, which starts the stack). The attack is staged the
// way an attacker would stage it: an approved agent creates listings through the public API.
// A second group of scenarios tampers with API responses in transit, to cover values the
// current backend would never store but the frontend must still treat as untrusted.
//
// "Did it execute?" is measured three independent ways, in a real browser:
//   * a sentinel the payloads set          (window.__xss)
//   * a canary request the payloads make   (to http://127.0.0.1:9/, aborted before it leaves)
//   * any dialog the page opens            (alert/confirm/prompt)
// plus a structural check that the popup contains only the elements the app itself builds.
//
// The last section is about privacy rather than script: a listing's image URL must not make
// the viewer's browser call a host the lister chose (which would hand that host the viewer's
// IP address). Measured on the wire — which hosts the browser actually asked for.
const { test, expect } = require('@playwright/test');
const h = require('./helpers.cjs');
// The payloads, and the listings staged from them, are shared with image-privacy.e2e.cjs.
const { FIRE, HOSTILE_LISTINGS, stageHostileListings } = require('./listing-fixture.cjs');

const POPUP_TAGS = ['DIV', 'IMG', 'H4', 'P', 'SPAN', 'BUTTON'];
const POPUP_ATTRS = ['class', 'data-property-id', 'src', 'alt', 'type', 'referrerpolicy'];

let victim;
let listings; // key -> { id, title, location_name, description }

/** Structural facts about a popup, computed in the page. */
function inspect(locator) {
  return locator.evaluate((root) => {
    const all = [root, ...root.querySelectorAll('*')];
    const attrs = all.flatMap((el) => [...el.attributes].map((a) => ({ tag: el.tagName, name: a.name, value: a.value })));
    return {
      tags: [...new Set(all.map((el) => el.tagName))],
      attrNames: [...new Set(attrs.map((a) => a.name))],
      handlers: attrs.filter((a) => a.name.toLowerCase().startsWith('on')).map((a) => `${a.tag}[${a.name}]`),
      urls: attrs.filter((a) => ['src', 'href', 'action', 'formaction', 'srcdoc'].includes(a.name)).map((a) => a.value),
      images: root.querySelectorAll('img').length,
    };
  });
}

/** Attach the three execution detectors to a page. Call `assertNothingRan()` at the end. */
async function watch(page) {
  const seen = { dialogs: [], canary: [], pageErrors: [] };
  page.on('dialog', async (dialog) => {
    seen.dialogs.push(dialog.message());
    await dialog.dismiss().catch(() => {});
  });
  page.on('pageerror', (err) => seen.pageErrors.push(String(err && err.message ? err.message : err)));
  // Only a request TO the canary host counts. (A hostile image URL is also requested — as an
  // inert, percent-encoded path on the backend origin — and that path contains this text.)
  await page.context().route(/^http:\/\/127\.0\.0\.1:9\//, async (route) => {
    seen.canary.push(route.request().url());
    await route.abort();
  });
  return {
    seen,
    async assertNothingRan() {
      // Give a late onerror/onload a moment to fire before concluding it did not.
      await page.waitForTimeout(400);
      expect(await page.evaluate(() => window.__xss), 'a payload set window.__xss').toBeUndefined();
      expect(seen.canary, 'a payload called out (and would have carried the session token)').toEqual([]);
      expect(seen.dialogs, 'a payload opened a dialog').toEqual([]);
      expect(seen.pageErrors, 'uncaught exception in the page').toEqual([]);
    },
  };
}

async function signInAsVictim(page) {
  await h.passwordLoginViaUi(page, victim.email, victim.password);
  await expect(page).toHaveURL(/\/$/);
  expect(await h.storedToken(page)).toBeTruthy(); // there IS a token for a payload to steal
}

async function showMap(page) {
  // Wait for the listings before switching view: PropertyMap only creates its Leaflet map on
  // first mount, so opening the Map tab while the list is still loading leaves a blank map
  // (pre-existing behaviour, unrelated to popups and deliberately not changed here). The
  // loading skeleton is made of `.property-card` elements too, so it has to be a real card.
  await expect(page.locator('.property-card:not(.property-card--skeleton)').first()).toBeVisible();
  // List | Map toggle above the listings. Located by position: at ≤480px its text label is
  // hidden by CSS, which leaves the tab without an accessible name (also pre-existing).
  await page.locator('.view-toggle [role="tab"]').nth(1).click();
  await expect(page.locator('.property-map__container .leaflet-marker-icon').first()).toBeVisible();
}

/** Open the popup of every marker in turn; call `check(popup)` for each. Returns how many. */
async function forEachPopup(page, check) {
  const markers = page.locator('.property-map__container .leaflet-marker-icon');
  const count = await markers.count();
  for (let i = 0; i < count; i += 1) {
    // A DOM click on the icon is what Leaflet listens for; dispatching it avoids a neighbouring
    // pin or an open popup intercepting a positional click.
    await markers.nth(i).dispatchEvent('click');
    const popup = page.locator('.leaflet-popup-content .map-popup');
    await expect(popup).toBeVisible();
    await check(popup);
    await page.locator('.leaflet-popup-close-button').dispatchEvent('click');
    await expect(popup).toHaveCount(0);
  }
  return count;
}

test.beforeAll(async () => {
  ({ victim, listings } = await stageHostileListings());
});

test.beforeEach(async ({ page }) => {
  // Never let a test reach a real third party: record what the app tries to open instead.
  await page.addInitScript(() => {
    window.__opened = [];
    window.open = (url) => {
      window.__opened.push(String(url));
      return null;
    };
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// Stored payloads, created through the API by an agent
// ─────────────────────────────────────────────────────────────────────────────

test('listing map: hostile titles are shown as text in the pin popups and nothing executes', async ({ page }) => {
  const watcher = await watch(page);
  await signInAsVictim(page);
  await page.goto('/');
  await showMap(page);

  const seenTitles = [];
  const opened = await forEachPopup(page, async (popup) => {
    const title = popup.locator('.map-popup__title');
    const text = await title.textContent();
    seenTitles.push(text);
    // The text is there verbatim, as ONE text node: the payload created no elements.
    expect(await title.evaluate((el) => el.children.length)).toBe(0);

    const facts = await inspect(popup);
    expect(facts.tags.filter((t) => !POPUP_TAGS.includes(t)), 'elements injected into the popup').toEqual([]);
    expect(facts.attrNames.filter((a) => !POPUP_ATTRS.includes(a)), 'attributes injected into the popup').toEqual([]);
    expect(facts.handlers, 'event-handler attributes').toEqual([]);
    expect(facts.urls.filter((u) => !/^https?:\/\//i.test(u)), 'non-http(s) URLs').toEqual([]);
    expect(facts.images, 'no listing here has a photo, so no <img> may exist').toBe(0);

    // The popup still works as a popup.
    await expect(popup.locator('.map-popup__price')).toContainText('KES');
    await expect(popup.getByRole('button', { name: 'View Details' })).toBeVisible();
    await expect(popup.getByRole('button', { name: 'Get directions' })).toBeVisible();
  });

  expect(opened).toBe(HOSTILE_LISTINGS.length);
  for (const spec of HOSTILE_LISTINGS) {
    expect(seenTitles, `popup for "${spec.key}" shows its title verbatim`).toContain(spec.title);
  }
  await watcher.assertNothingRan();
});

test('listing map: "View Details" still opens the listing from a hostile popup', async ({ page }) => {
  const watcher = await watch(page);
  await page.goto('/');
  await showMap(page);

  const markers = page.locator('.property-map__container .leaflet-marker-icon');
  await markers.first().dispatchEvent('click');
  const popup = page.locator('.leaflet-popup-content .map-popup');
  const id = await popup.getAttribute('data-property-id');
  expect(Object.values(listings).map((l) => l.id)).toContain(id);
  await popup.getByRole('button', { name: 'View Details' }).click();

  // The details panel for THAT listing opens, with its hostile title rendered as text.
  const expected = Object.values(listings).find((l) => l.id === id);
  const heading = page.locator('.pd-header__title');
  await expect(heading).toHaveText(expected.title);
  expect(await heading.evaluate((el) => el.children.length)).toBe(0);
  await watcher.assertNothingRan();
});

test('listing details: a hostile address in the auto-opening location popup is shown as text', async ({ page }) => {
  const watcher = await watch(page);
  await signInAsVictim(page);
  const target = listings.address;
  await page.goto(`/properties/${target.id}`);

  // The popup opens without any interaction.
  const content = page.locator('.pd-location__map .leaflet-popup-content');
  await expect(content).toBeVisible();
  await expect(content.locator('strong')).toHaveText(target.location_name);
  const facts = await inspect(content);
  expect(facts.tags.sort()).toEqual(['DIV', 'STRONG']);
  expect(facts.handlers).toEqual([]);
  expect(facts.images).toBe(0);

  // The description and address elsewhere on the panel are plain text too (React-rendered).
  const description = page.locator('.pd-description p');
  await expect(description).toHaveText(target.description);
  expect(await description.evaluate((el) => el.children.length)).toBe(0);
  await expect(page.locator('.pd-location__address')).toHaveText(target.location_name);
  await watcher.assertNothingRan();
});

test('"Get directions" from a pin popup still opens the maps link (positive control)', async ({ page }) => {
  const watcher = await watch(page);
  await signInAsVictim(page);
  await page.goto('/');
  await showMap(page);

  await page.locator('.property-map__container .leaflet-marker-icon').first().dispatchEvent('click');
  const [reveal] = await Promise.all([
    page.waitForResponse((r) => /\/api\/v1\/reveal\/[^/]+$/.test(r.url()) && r.request().method() === 'POST'),
    page.locator('.leaflet-popup-content .map-popup').getByRole('button', { name: 'Get directions' }).click(),
  ]);
  expect(reveal.status()).toBe(200); // first reveal is the free one
  const { directions_url: directionsUrl } = await reveal.json();
  expect(directionsUrl).toMatch(/^https:\/\/www\.google\.com\/maps\/dir\//);
  await expect.poll(() => page.evaluate(() => window.__opened)).toEqual([directionsUrl]);
  await watcher.assertNothingRan();
});

// ─────────────────────────────────────────────────────────────────────────────
// Values the backend would not store today — injected into API responses in transit
// ─────────────────────────────────────────────────────────────────────────────

test('listing map: hostile currency, image URLs and ids from the API stay inert', async ({ page }) => {
  const watcher = await watch(page);
  const hostile = `<img src=x onerror="${FIRE}">`;
  const badImages = [
    `javascript:${FIRE}`,
    `x" onerror="${FIRE}`,
    `data:text/html,<script>${FIRE}</script>`,
    '/uploads/properties/ok/thumb.webp',
    `//evil.example/x.png" onload="${FIRE}`,
  ];
  // Tamper with the real list response rather than fabricating one, so its shape stays real.
  await page.route(/\/api\/v1\/properties(\?|$)/, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.items = body.items.map((item, i) => ({
      ...item,
      currency: hostile,
      // (Kept numeric: a non-numeric distance crashes the listing CARDS before the map is
      // reached — a separate, pre-existing robustness gap. The popup's own handling of a
      // non-numeric distance is covered by the unit tests.)
      distance: 1.25,
      main_image: { id: `img-${i}`, image_url: badImages[i % badImages.length], thumbnail_url: badImages[i % badImages.length] },
      id: i === 0 ? `${item.id}" onmouseover="${FIRE}` : item.id,
    }));
    await route.fulfill({ response, json: body });
  });

  await signInAsVictim(page);
  await page.goto('/');
  await showMap(page);

  let sawImage = false;
  const opened = await forEachPopup(page, async (popup) => {
    const facts = await inspect(popup);
    expect(facts.tags.filter((t) => !POPUP_TAGS.includes(t)), 'elements injected into the popup').toEqual([]);
    expect(facts.attrNames.filter((a) => !POPUP_ATTRS.includes(a)), 'attributes injected into the popup').toEqual([]);
    expect(facts.handlers, 'event-handler attributes').toEqual([]);
    expect(facts.urls.filter((u) => !/^https?:\/\//i.test(u)), 'non-http(s) URLs').toEqual([]);
    expect(facts.images).toBeLessThanOrEqual(1);
    sawImage = sawImage || facts.images === 1;

    const price = popup.locator('.map-popup__price');
    await expect(price).toContainText(hostile); // the hostile currency, as text
    expect(await price.evaluate((el) => el.children.length)).toBe(0);
    await expect(popup.locator('.map-popup__distance')).toHaveText('1.3 km away');
  });
  expect(opened).toBe(HOSTILE_LISTINGS.length);
  expect(sawImage, 'the well-formed image URL is still displayed').toBe(true);
  await watcher.assertNothingRan();
});

test('"Get directions" never opens a non-http(s) URL, even if the API returns one', async ({ page }) => {
  const watcher = await watch(page);
  await page.route(/\/api\/v1\/reveal\/[^/]+$/, async (route) => {
    const id = route.request().url().split('/').pop();
    await route.fulfill({
      status: 200,
      json: {
        listing_id: id,
        latitude: -1.2921,
        longitude: 36.8219,
        street_address: null,
        directions_url: `javascript:${FIRE}`,
        remaining: 0,
        newly_charged: false,
      },
    });
  });
  await page.route('**/api/v1/reveal/entitlement/me', (route) => route.fulfill({ status: 200, json: { active: false } }));

  await signInAsVictim(page);
  await page.goto('/');
  await showMap(page);
  await page.locator('.property-map__container .leaflet-marker-icon').first().dispatchEvent('click');
  await page.locator('.leaflet-popup-content .map-popup').getByRole('button', { name: 'Get directions' }).click();

  // The user still gets directions — to the coordinates the same response carried — and the
  // javascript: URL is never handed to window.open.
  await expect.poll(() => page.evaluate(() => window.__opened.length)).toBe(1);
  const opened = await page.evaluate(() => window.__opened);
  expect(opened[0]).toBe('https://www.google.com/maps/dir/?api=1&destination=-1.2921,36.8219');
  await watcher.assertNothingRan();
});

// ─────────────────────────────────────────────────────────────────────────────
// Image privacy: a listing does not get to choose which server the viewer's browser calls
// ─────────────────────────────────────────────────────────────────────────────
//
// The backend only ever stores image URLs it wrote itself ("/uploads/..."), so — as above for
// values it would not store today — the hostile URLs are injected into the list response in
// transit. That also models a compromised API or a row written straight into the database.

const API_ORIGIN = new URL(h.API).origin;
const WEB_ORIGIN = new URL(h.WEB).origin;
const API_HOST = new URL(h.API).hostname;
const API_PORT = new URL(h.API).port;
// A reserved name (RFC 2606): it cannot resolve, and every request to it is aborted before it
// leaves the browser anyway.
const UNTRUSTED = 'untrusted-images.example';
const isUntrustedHost = (hostname) => hostname === UNTRUSTED || hostname.endsWith(`.${UNTRUSTED}`);
// A real 1×1 PNG, served for the trusted uploads below so "the image loaded" can be asserted.
const PIXEL_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
  'base64',
);

// One image URL per listing, in two rounds (there are five listings). `trusted` says whether
// the popup must show it; everything else must fall back to the placeholder.
const IMAGE_ROUNDS = [
  [
    { kind: 'external https host', url: `https://${UNTRUSTED}/pixel.png?who=viewer` },
    { kind: 'protocol-relative external host', url: `//${UNTRUSTED}/protocol-relative.png` },
    { kind: 'lookalike: backend host as a subdomain label', url: `http://${API_HOST}.${UNTRUSTED}:${API_PORT}/uploads/images/a.webp` },
    { kind: 'credentials: backend host:port as user:password', url: `http://${API_HOST}:${API_PORT}@${UNTRUSTED}/uploads/images/a.webp` },
    { kind: 'relative upload path', url: '/uploads/e2e/trusted-relative.png', trusted: true },
  ],
  [
    { kind: 'external http host', url: `http://${UNTRUSTED}/plain-http.png` },
    { kind: 'protocol-relative, written with backslashes', url: `\\\\${UNTRUSTED}\\backslash.png` },
    { kind: 'lookalike: subdomain of the untrusted host named after the backend', url: `https://uploads.${UNTRUSTED}/${API_HOST}:${API_PORT}/uploads/a.webp` },
    { kind: 'data: image', url: `data:image/png;base64,${PIXEL_PNG.toString('base64')}` },
    { kind: 'absolute URL on the backend origin', url: `${API_ORIGIN}/uploads/e2e/trusted-absolute.png`, trusted: true },
  ],
];

for (const [roundIndex, round] of IMAGE_ROUNDS.entries()) {
  test(`listing map: popup images are only requested from the app's own origins (round ${roundIndex + 1})`, async ({ page }) => {
    const watcher = await watch(page);

    // Every request the page makes, in order; and the ones to the untrusted host, aborted.
    const requests = [];
    page.on('request', (request) => requests.push({ url: request.url(), type: request.resourceType(), referer: request.headers().referer }));
    await page.context().route((url) => isUntrustedHost(url.hostname), (route) => route.abort());
    const untrustedSince = (mark) => requests.slice(mark).filter((r) => isUntrustedHost(new URL(r.url).hostname)).map((r) => r.url);
    /** Resolve once the page has made no new request for half a second. */
    const quiet = async () => {
      for (let seen = -1, since = Date.now(); Date.now() - since < 500; ) {
        if (requests.length !== seen) { seen = requests.length; since = Date.now(); }
        await page.waitForTimeout(100);
      }
    };

    // The trusted uploads do not exist on the throwaway backend: answer them with a real image —
    // but only once the map is shown. The list view's cards (out of scope, below) render the SAME
    // thumbnail URL with loading="lazy"; when a card is in the viewport it loads that URL first,
    // and the popup's <img> is then served from the browser's in-memory image cache with no
    // network request at all, so "the popup requested it" could not be observed (viewport- and
    // timing-dependent). An aborted (errored) load is not reused from that cache, so the popup's
    // own request is always a real, observable one.
    let serveUploads = false;
    await page.route((url) => url.origin === API_ORIGIN && url.pathname.startsWith('/uploads/e2e/'), (route) =>
      serveUploads ? route.fulfill({ status: 200, contentType: 'image/png', body: PIXEL_PNG }) : route.abort());

    const assigned = {}; // listing id -> spec
    await page.route(/\/api\/v1\/properties(\?|$)/, async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      body.items = body.items.map((item, i) => {
        const spec = round[i % round.length];
        assigned[item.id] = spec;
        // Every image field carries the URL: the popup must not read any of them unchecked.
        return { ...item, main_image: { id: `img-${i}`, url: spec.url, image_url: spec.url, thumbnail_url: spec.url } };
      });
      await route.fulfill({ response, json: body });
    });

    await page.goto('/');
    await showMap(page);

    // The list view's cards are a different image path, which this spec does not measure: they
    // load listing images through utils/media.ts `resolveMediaUrl`, unchanged here (SECURITY.md
    // §12, "Still open"). The list is unmounted while the map is shown, and a pin's popup is
    // only built when the pin is opened — so once the list is gone and the network is quiet,
    // anything asked of the untrusted host from here on can only have come from a popup.
    await expect(page.locator('.property-card')).toHaveCount(0);
    await quiet();
    test.info().annotations.push({
      type: 'out-of-scope',
      description: `list-view cards requested ${untrustedSince(0).length} untrusted image URL(s) before the map was measured`,
    });
    const trustedHref = new URL(round.find((spec) => spec.trusted).url, API_ORIGIN).href;
    test.info().annotations.push({
      type: 'out-of-scope',
      description: `list-view cards requested the trusted upload ${requests.filter((r) => r.url === trustedHref).length} time(s) before the map was measured`,
    });
    serveUploads = true;
    const mapShown = requests.length;

    const kindsSeen = [];
    let refusedPopupId = null;
    const opened = await forEachPopup(page, async (popup) => {
      const id = await popup.getAttribute('data-property-id');
      const spec = assigned[id];
      expect(spec, `popup ${id} belongs to a tampered listing`).toBeTruthy();
      kindsSeen.push(spec.kind);

      const facts = await inspect(popup);
      expect(facts.tags.filter((t) => !POPUP_TAGS.includes(t)), 'elements injected into the popup').toEqual([]);
      expect(facts.attrNames.filter((a) => !POPUP_ATTRS.includes(a)), 'attributes injected into the popup').toEqual([]);

      const image = popup.locator('img');
      const placeholder = popup.locator('.map-popup__image--placeholder');
      if (spec.trusted) {
        // Positive control: a legitimate upload is requested from the backend, and shown.
        await expect(image, spec.kind).toHaveCount(1);
        await expect(placeholder).toHaveCount(0);
        const src = await image.getAttribute('src');
        expect(new URL(src).origin, spec.kind).toBe(API_ORIGIN);
        expect(src).toBe(new URL(spec.url, API_ORIGIN).href);
        await expect(image).toHaveAttribute('referrerpolicy', 'no-referrer');
        await expect.poll(() => image.evaluate((el) => el.complete && el.naturalWidth), { message: `${spec.kind}: image loaded` }).toBe(1);
      } else {
        await expect(image, spec.kind).toHaveCount(0);
        await expect(placeholder, spec.kind).toHaveCount(1);
        expect(facts.urls, spec.kind).toEqual([]);
        expect(await popup.evaluate((el) => el.outerHTML), spec.kind).not.toContain(UNTRUSTED);
        refusedPopupId = refusedPopupId || id;
      }

      // The rest of the popup is intact either way.
      await expect(popup.locator('.map-popup__title')).not.toBeEmpty();
      await expect(popup.locator('.map-popup__price')).toContainText('KES');
      await expect(popup.getByRole('button', { name: 'View Details' })).toBeVisible();
      await expect(popup.getByRole('button', { name: 'Get directions' })).toBeVisible();
      // Give an image request a moment to start before the popup is closed.
      await page.waitForTimeout(250);
    });
    expect(opened).toBe(HOSTILE_LISTINGS.length);
    expect(kindsSeen.sort()).toEqual(round.map((spec) => spec.kind).sort());

    // THE assertion: from the moment the map was shown, through opening every popup, the
    // browser asked the untrusted host for nothing.
    expect(untrustedSince(mapShown), 'requests to the untrusted host while the map was open').toEqual([]);

    // Every image the map did ask for came from the app, the API, or the map-tile provider
    // (OpenStreetMap — chosen by the application, not by any listing).
    const imageOrigins = [...new Set(requests.slice(mapShown).filter((r) => r.type === 'image').map((r) => new URL(r.url).origin))];
    expect(
      imageOrigins.filter((origin) => origin !== WEB_ORIGIN && origin !== API_ORIGIN && !/^https:\/\/[abc]\.tile\.openstreetmap\.org$/.test(origin)),
      'image requests to any other origin while the map was open',
    ).toEqual([]);

    // The trusted image was really requested from the backend, and without a Referer header.
    const trusted = round.find((spec) => spec.trusted);
    const trustedRequests = requests.slice(mapShown).filter((r) => r.url === new URL(trusted.url, API_ORIGIN).href);
    expect(trustedRequests.length, 'the trusted upload was requested').toBeGreaterThan(0);
    expect(trustedRequests.map((r) => r.referer), 'no Referer on popup image requests').toEqual(trustedRequests.map(() => undefined));

    // Control for the detector itself: had a popup created an <img> for one of those URLs, this
    // is what it would have looked like — and it IS seen (and aborted).
    const controlUrl = `https://${UNTRUSTED}/detector-control.png`;
    const beforeControl = requests.length;
    await page.evaluate((url) => { new Image().src = url; }, controlUrl);
    await expect.poll(() => untrustedSince(beforeControl)).toEqual([controlUrl]);

    // "View Details" still works from a popup whose image was refused.
    expect(refusedPopupId).toBeTruthy();
    const markers = page.locator('.property-map__container .leaflet-marker-icon');
    const popup = page.locator('.leaflet-popup-content .map-popup');
    for (let i = 0; i < (await markers.count()); i += 1) {
      await markers.nth(i).dispatchEvent('click');
      await expect(popup).toBeVisible();
      if ((await popup.getAttribute('data-property-id')) === refusedPopupId) break;
      await page.locator('.leaflet-popup-close-button').dispatchEvent('click');
      await expect(popup).toHaveCount(0);
    }
    await expect(popup).toHaveAttribute('data-property-id', refusedPopupId);
    await popup.getByRole('button', { name: 'View Details' }).click();
    const expected = Object.values(listings).find((l) => l.id === refusedPopupId);
    await expect(page.locator('.pd-header__title')).toHaveText(expected.title);

    await watcher.assertNothingRan();
  });
}
