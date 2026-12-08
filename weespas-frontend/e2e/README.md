# Browser tests (Playwright): authentication, map-popup XSS, and image privacy

End-to-end tests for sign-up, phone verification, sign-in and account lifecycle:
a real browser against the real frontend and the real Weespas API.

In CI these run through `ci/test-e2e.sh pr` (desktop; at least 47 tests) and `ci/test-e2e.sh release` (desktop +
mobile; at least 94), with a locked Playwright install (`ci/e2e-tools`) and `E2E_REQUIRE_POSTGRES=1`. The commands
below are the manual equivalent.

```bash
# once: a Playwright install OUTSIDE this package (same NODE_PATH convention as commerce/e2e)
mkdir -p /tmp/pw && cd /tmp/pw && npm init -y >/dev/null
npm i @playwright/test @axe-core/playwright && npx playwright install chromium

# run (from the repo root)
WEESPAS_PYTHON=/path/to/venv/bin/python NODE_PATH=/tmp/pw/node_modules \
  weespas-frontend/e2e/run-auth-e2e.sh                 # both viewports
  weespas-frontend/e2e/run-auth-e2e.sh --project=mobile  # one viewport
```

`@playwright/test` is deliberately **not** added to `package.json`: nothing in the app's
dependency set changes. `@axe-core/playwright` is optional — without it the automated
accessibility scan is reported as skipped.

## What `run-auth-e2e.sh` starts

A throwaway stack in a temp directory, on private ports, removed afterwards:

| Piece | How | Why |
|---|---|---|
| Redis | `redis-server` on `:16391`, no persistence | one-time-code + rate-limit state |
| Database | `initdb` Postgres on `:15441` (SQLite file if `initdb` is absent) | disposable, empty |
| API | `uvicorn … --workers 2` on `:18010` | limits are exercised across workers |
| Frontend | production build (to the temp dir) served by `vite preview` on `:15180` | the real UI, as shipped |

It never touches a real database, the default Redis/ports, or an SMS provider. Codes are
delivered by the API's **test-only outbox** (`SMS_PROVIDER=test_outbox`, accepted only with
`APP_ENV=test`): each message is appended to a file in the temp directory and the tests
read the code from that file, the way a person reads it from their phone. Every limit is
the shipped default except the resend cooldown (6 s instead of 60 s) so the suite does not
wait a minute between resends. `DEBUG=true` is set on purpose — it must not expose a code.

After the run the script scans the API log for every code that was issued and fails if it
finds one.

## Files

- `map-popup-xss.e2e.cjs` — hostile listing text must not run as script in the map popups,
  and a listing's image URL must not make the browser call an untrusted host (see
  "Map-popup XSS spec" below).
- `image-privacy.e2e.cjs` — no image surface anywhere makes the browser contact an unapproved
  host, and the `img-src` Content-Security-Policy is delivered and enforced (see "Image-privacy
  spec" below). `media-servers.cjs` is its pair of throwaway image servers.
- `listing-fixture.cjs` — the listings both of those specs look at, staged once per run.
- `auth.e2e.cjs` — the authentication scenarios. CommonJS (`.cjs`) because this package is `"type": "module"` and only `require()` honours `NODE_PATH`; the `.e2e.cjs` name also keeps vitest from collecting it.
- `account-security.e2e.cjs` — phone change (password step-up + code from the outbox), password
  change (a wrong old password keeps the session), "sign out other devices", and a session
  revoked on another device; each checks what the page shows, which token it holds afterwards,
  and that the revoked token is never sent again (see "Account-security and downstream specs").
- `device-sessions.e2e.cjs` — per-device sessions across Weespas, commerce and InSAR (see the section on it below).
- `downstream.e2e.cjs` — commerce and InSAR from a signed-in browser; needs `E2E_DOWNSTREAM=1`
  (otherwise reported as skipped). `dev/e2e/insar_nodata_fixture.py` builds its InSAR data.
- `team-governance.e2e.cjs` — the seller console's staff-and-roles screens (M8 / WP-C8) against the real
  Commerce API with real Weespas sessions; needs `E2E_DOWNSTREAM=1`. The Owner invites and removes through
  the screens; only the invited person accepts; a Staff member, a Manager and another business's Owner are
  refused by the backend (403 / the uniform 404) and the screens show that refusal — also with a forged role
  in localStorage / the URL; a removed member's open page becomes the refusal on their next request. Also
  asserts the pages clear the fixed navbar and never scroll sideways (desktop and mobile projects).
- `shop-operations.e2e.cjs` — core shop operations, the SELLER side (M9 / WP-C9,
  `docs/commerce/shop-operations.md`) against the real Commerce API with real Weespas sessions; needs
  `E2E_DOWNSTREAM=1`. An Owner with two branches of one business sets different hours and settings on each
  (a change to one does not alter the other; "open now" is the server's evaluation); a product with three
  variants is a draft (not on the shop page, the storefront, the feed or search for a visitor or another
  customer) → published → withdrawn; a stock adjustment appears in the ledger with its reason and person;
  a transfer shows both linked ledger rows and is refused towards another business; suppliers are business
  records; an offer created through the form changes the customer's price (the server's computation) until it
  is ended; a Staff member (invited, then accepting in their own browser) is offered no M9 operation and is
  answered 403 on each, a Manager works only within the shop of their membership, another business's Owner
  gets the uniform 404, a signed-out visitor the sign-in gate and no Commerce call.
- `basket-orders.e2e.cjs` — the CUSTOMER side and fulfilment (M9 / WP-C9); needs `E2E_DOWNSTREAM=1`. A
  customer fills a basket with four lines (three variants + a plain item) priced by the server, is refused
  when asking for more than there is, checks out into exactly ONE order (the same request again returns the
  same order); the seller moves it accepted → prepared → ready → collected through the moves the server
  offers, an invalid jump is refused, another order is cancelled with a reason (shown with the person), a
  delivery order goes dispatched → delivered; the customer sees each state, the shop as "The shop" and no
  claim of payment (none exists in M9); the responses a visitor's browser received carry no stock quantity,
  supplier or sales field.
- `shop-ops-helpers.cjs` — what the two specs above share: real sign-ups with their Weespas-minted Commerce
  token, a business with mapped shops at a point of its own per run (the visiting browser is given that
  location, so the feed it loads holds only that run's listings), the browser→Commerce call record.
- `helpers.cjs` — outbox reader, API helpers, page helpers.
- `global-setup.cjs` — creates the one admin the scenarios need through the real procedure:
  sign up + verify, then `python -m PE.weespas.scripts.bootstrap_admin --email … --phone-last4 …`.
- `playwright.config.cjs` — `desktop` (1280×800) and `mobile` (Pixel 5) projects, one worker.
- The "never verified" account is staged by `weespas/e2e/seed_auth_e2e.py` (no API can
  create that state any more; the helper refuses to run unless `APP_ENV=test`).

Artifacts (JSON results; trace + screenshot for a failing test only) are written to
`$E2E_OUTPUT_DIR` (default `/tmp/weespas-auth-e2e-results`), never into the repository.
A trace of a failing test can show the throwaway test codes typed during that run.

## Map-popup XSS spec

`map-popup-xss.e2e.cjs` stages a stored cross-site-scripting attack the way an attacker
would — an admin-approved agent creates listings through the public API whose title,
location and description are script payloads — and then views them as another, signed-in
user: in the listing map's pin popups and in the listing-details location popup (which
opens by itself). A second group tampers with API responses in transit to cover values the
backend does not store today (hostile currency, image URLs, ids, a `javascript:` directions
link).

Execution is detected three ways in the real browser — a sentinel the payloads set
(`window.__xss`), a request to a canary host (`http://127.0.0.1:9/`, aborted), and any
dialog — plus a structural check that each popup contains only the elements the app builds.
`window.open` is stubbed so no test navigates to a third party; the stub records what the
app tried to open.

The same spec also covers **popup image privacy** (two scenarios, "popup images are only
requested from the app's own origins"): the list response is tampered so every listing's
image URL points at — or imitates — a host that is not ours (an external http/https host, a
protocol-relative one, lookalikes of the backend host, credentials, a `data:` image), next to
one legitimate upload per round (a relative `/uploads/...` path, and an absolute URL on the
API origin). Every request the browser makes is recorded. With the map shown and every pin
opened: nothing was asked of the untrusted host (`untrusted-images.example`, reserved and
aborted in any case), each such popup shows the placeholder and its buttons still work, and
the legitimate upload **was** requested from the API origin, loaded, and sent no `Referer`.
A control at the end creates an `<img>` for the untrusted host by hand and checks the
recorder sees it. The list view's cards load listing images through a different, unchanged
path; the scenario waits until the list is unmounted before measuring and records what the
cards did as an `out-of-scope` annotation in the JSON results (see SECURITY.md §12).

```bash
weespas-frontend/e2e/run-auth-e2e.sh map-popup-xss      # only this spec, both viewports
weespas-frontend/e2e/run-auth-e2e.sh                    # every *.e2e.cjs
```

(The runner keeps its original name; it starts the same throwaway stack for every spec.)

## Image-privacy spec

`image-privacy.e2e.cjs` checks, in a real browser against the production build, that an image
URL in API data cannot make a viewer's browser contact a host the application did not approve
— through either layer: the page-side check (`TrustedImage` / `trustedMediaUrl`) or the
`img-src` Content-Security-Policy the build ships (SECURITY.md §13).

The runner builds the frontend with `VITE_MEDIA_ORIGINS=http://127.0.0.1:<media port>` — and
`WEESPAS_ALLOW_LOOPBACK_BUILD=1`, because a build otherwise refuses loopback origins — then
runs `image-csp.mjs verify --allow-loopback` on the artifact before any browser starts. The
spec starts two image servers on private loopback ports (`E2E_MEDIA_PORT`, default 15190;
`E2E_UNTRUSTED_PORT`, default 15191):

| Server | Role |
|---|---|
| media (approved) | the one configured media origin: `/ok/*` serves a PNG, `/redirect/*` answers 302 to the untrusted server |
| untrusted | answers every request with a PNG and **records it** |

"No request was made" is read from the untrusted server's own log, not inferred from the page,
and every blocked case has a **control** in a context with the policy bypassed (Playwright
`bypassCSP`) in which the same request does arrive — a test that could not see a leak fails
its control. Scenarios:

- the policy is present as a response header and as the first `<meta>` in the document, equal,
  on `/` and on client-side routes;
- the deployment check (`scripts/image-csp.mjs verify`) passes against the built artifact and
  the header the running server sends, refuses the same artifact as *deployable* (it names
  loopback origins), and fails for a host config written for another API host;
- a hand-made `<img>` and a CSS image for the untrusted host are blocked (control: they load);
- an image on the approved media origin that **redirects** to the untrusted host: the approved
  origin receives the request, the destination receives nothing (control: it does);
- untrusted URLs (direct, protocol-relative, credentials, lookalike, `data:`) planted into the
  list, featured-gallery, listing-detail (photos, lightbox, video thumbnail, agent photo),
  agent-directory, own-profile and shop (banner, shop picture, covers) responses: placeholders
  are shown, the legitimate image in the same response loads, nothing is requested, and the
  policy reports no violation (the page-side check dropped them first);
- a real avatar uploaded through the API is stored as a relative `/uploads/...` path and
  displayed from the API's own mount, while an external avatar URL is refused with 422;
- the map still works under the policy (tiles, marker icons, popup, View Details).

Hostile URLs are planted by tampering with real API responses in transit; the commerce service
is not part of the stack, so the shop page's commerce calls are answered by routes. Map tiles
and web fonts are answered locally: the spec contacts no public host.
An empty database has no property categories and no API creates them, so the spec calls
`weespas/e2e/seed_listing_e2e.py category apartment` once — it inserts that one row and
refuses to run unless `APP_ENV=test`. The jsdom unit tests for the same code live in
`src/components/map/*.test.*` and `src/utils/safeUrl.test.ts`.

If `@playwright/test` is ALSO present in `weespas-frontend/node_modules`, Node resolves the
spec's `require` there first, so put that directory first in `NODE_PATH` (the CLI and the
specs must be the same copy, or Playwright reports "did not expect test…() to be called
here"), e.g. `NODE_PATH=$PWD/weespas-frontend/node_modules:/tmp/pw/node_modules`.

## Account-security and downstream specs

```bash
weespas-frontend/e2e/run-auth-e2e.sh account-security                 # Weespas only
E2E_DOWNSTREAM=1 weespas-frontend/e2e/run-auth-e2e.sh downstream      # + commerce + InSAR
E2E_DOWNSTREAM=1 weespas-frontend/e2e/run-auth-e2e.sh                 # every spec
```

`E2E_DOWNSTREAM=1` additionally starts, on private ports, each authorizing every request with the
Weespas session authority (`POST /internal/auth/introspect`, a throwaway credential per service —
SECURITY.md §11.12): **commerce** (its own database in the throwaway
Postgres — needs `initdb` + PostGIS, `COMMERCE_PYTHON`), the **InSAR read API** serving a
throwaway copy of `demo.duckdb` (`INSAR_PYTHON`), and the **InSAR SPA** (vite, proxying `/api` to
it). Weespas signs both services' tokens with the dev key pair in `dev/keys`. The copy holds three
fixture buildings (`dev/e2e/insar_nodata_fixture.py`): one measured at exactly 0.0 mm/yr, one
unmeasured, one unmeasured with a structural UNSAFE flag (tier HIGH).

`downstream.e2e.cjs` covers: commerce working with the page's token; a password change on this
device replacing the cached commerce token (the old one is refused by the real commerce); a
refused commerce token renewed once without touching the Weespas session (the expiry is
simulated by answering requests that carry that one token with 401 in transit); commerce refusing
every token → one renewal, no loop, no sign-out; a Weespas session revoked on another device →
one redirect to sign-in, and signing in again restores commerce; InSAR's sidebar, map tooltip and
CSV keeping a measured 0.0 apart from "no data" (HIGH preserved); and an InSAR token revoked while
the map is open → "session ended", one redirect to sign-in, and sign-in returning to the map.

## Device-sessions spec

`device-sessions.e2e.cjs` (needs `E2E_DOWNSTREAM=1`; desktop project only — the journey spans
three browsers, the mobile project would only repeat it) signs one account in on three separate
browser contexts (Chrome/Linux, Firefox/Windows, Safari/macOS user agents — separate storage, real
sign-in page). Device A signs B out from Preferences → Active devices; the spec then asks the real
services: B's Weespas token is refused as `session_revoked`, B's commerce and InSAR tokens minted
before the sign-out are refused by commerce and InSAR, `/insar/verify` and the mints refuse B,
B's browser is sent to sign-in once at its next request, and A and C keep working (downstream
included). Then "Sign out of all other devices" (same session, fresh token for A; C ended), a
device signing itself out, and Logout revoking the device server-side. Two more journeys: with the
real Redis unresponsive (`redis-cli CLIENT PAUSE`), a sign-out answers 200 `revoked` at once, the
row leaves the list, and — still inside the pause — B's Weespas, commerce and InSAR tokens are all
refused (Redis has no part in the decision); and a sign-out whose response is "outcome unknown"
(503, injected in transit) is NOT shown as done — the page re-reads the real state (still signed
in), keeps the row, shows the error, and the retry then succeeds (SECURITY.md §11.12).
