# Security posture — Weespas + InSAR

This document records the security model for the two-product system: **Weespas** (the
identity + revenue plane) and **InSAR** (the subsidence risk-map plane). It exists because
InSAR makes life-safety claims about *specific buildings*, so the data it serves is both a
commercial asset and a liability surface — it has to be access-controlled, not just the UI.

Scope: this covers the cross-service trust boundary, the data API, and the controls shipped
to date. It is a living document — update it when a control changes.

---

## 1. Trust model & identity

- **One identity provider.** Weespas owns identity: phone-OTP / email-password / social
  login → HS256 JWT access token (`auth_service.create_access_token`) + a `weespas_session`
  cookie. InSAR has **no login of its own**; it rides Weespas identity.
- **The bridge token is scoped and asymmetric.** When a signed-in user opens InSAR, Weespas
  mints a short-lived token with claim `scope:"insar_telemetry"`
  (`create_insar_telemetry_token`, TTL `insar_telemetry_token_ttl_min` = 120 min). It can do
  exactly two things: append metering rows for its own `sub`, and read the InSAR data API.
  It is **RS256-signed**: Weespas holds the **private** key (sign + verify), InSAR holds the
  **public** key only.
  - **Why RS256 not a shared HS256 secret:** if InSAR held the HS256 `secret_key` to verify
    tokens, a compromise of the (more exposed, read-only) InSAR service would also let an
    attacker **mint** tokens against Weespas's money (`/reveal`, M-Pesa) and PII
    (`/policy/me`) endpoints. With RS256, a breached InSAR can *verify* but never *forge*.
  - Access tokens stay HS256; only the telemetry/bridge token is RS256.
- **Scope guard (alg-agnostic).** `get_current_user` / `get_current_user_optional` reject any
  token whose `scope == "insar_telemetry"`, so a telemetry token leaked in an InSAR URL can
  never authenticate a money/PII request. This guard is independent of the signing algorithm.
- **Algorithm-confusion defense.** Weespas's dual-algorithm verifier (`_decode_token`)
  branches on the token's own header `alg` and verifies with exactly one (key, alg) pair —
  HS256 only ever against the HMAC secret, RS256 only against the RSA public key. The public
  key is therefore never usable as an HMAC secret (the classic RS→HS downgrade attack). InSAR
  verifies **RS256 only**, so it is immune by construction. Both are covered by tests
  (`test_insar_bridge.py::test_alg_confusion_rejected_on_weespas_side`,
  `test_auth.py::test_alg_confusion_attack_is_rejected`).

## 2. The data API (InSAR `:8002`)

The `:8002` read app serves the precomputed risk bundle — every building's footprint,
`classification`, `danger_level`, `failure_mode`, velocity and confidence σ. Login-gating only
the map UI left this `curl`-able; that is now closed.

- **Auth required.** `/aois`, `/aoi/{code}/bundle`, `/buildings`, `/buildings/at-date`,
  `/buildings/{id}/timeseries`, `/risk-summary` all require a valid RS256 telemetry token
  (`app/auth.py::require_telemetry_token`). `/health` stays open for liveness probes.
- **Fail-closed.** Missing / malformed / expired / bad-signature / wrong-scope → 401, opaque
  (the caller is not told which check failed). Verification is O(1): a signature check and a
  scope comparison, no DB, no network.
- **Inert when unconfigured — but fail-closed at boot in prod.** With no public key set, the
  data endpoints stay public (dev default, lets the dep deploy before keys exist). To stop a
  forgotten key env from *silently* re-exposing the dataset in prod, the app **refuses to
  start** when `INSAR_ENV=production` and no key is configured (boot guard in `app/main.py`
  lifespan). So prod is either authenticated or down — never silently open.
- **Bulk pulls are visible to §8.** A valid-token holder can still pull within the rate limit
  — but a full bundle pull now emits a server-side `insar_bundle_fetch` to Weespas's metering
  sink (`app/usage_meter.py`, best-effort background task, only on a fresh 200, not a 304
  revalidation, and only for the bundle endpoint — not the animation-driven `/buildings/at-date`).
  This feeds the §8 company-detection scorer (volume + breadth + automation), so a scraper that
  curls bundles directly — emitting zero frontend clicks — still crosses the metered threshold
  and hits the upsell. A pure-bundle scraper scores 0.70 vs a normal individual's ~0.14.
  Inert unless `WEESPAS_TELEMETRY_URL` is wired (read app keeps its no-live-network default).
- **Still future (§7):** per-AOI / per-tier *authorization* (today any signed-in user may read
  any AOI, which matches "free for individuals").

## 3. Rate limiting

- Per-account fixed window on the data endpoints (`app/ratelimit.py`), keyed on the verified
  `sub` (runs after auth). Blunts bulk exfiltration by a *signed-in* account.
- **Fail-OPEN, deliberately.** Auth (the RSA signature) is the real security control and is
  redis-independent; a redis outage must not 503 the whole read API, so a redis error
  degrades to "no throttling" (logged), not denial. Contrast the auth dep, which fails
  CLOSED. Inert when `REDIS_URL` is unset.

## 4. CORS & transport

- **Origin-locked CORS.** InSAR allows only `INSAR_ALLOWED_ORIGINS` (default: local Vite
  servers). The cross-origin data GET carries an `Authorization` header → a non-simple
  request → browser preflights `OPTIONS`, answered only for allow-listed origins. No cookies
  on the data path (Bearer header), so `allow_credentials` stays false.
- **Transport (prod requirement, not yet enforced in dev):** terminate TLS at the edge;
  enable HSTS. Tokens travel in the `Authorization` header (never the query string after the
  initial deep-link, which `telemetry.ts` strips from the URL on load) so they don't land in
  access logs, referrers, or browser history.

## 5. Token hygiene

- Telemetry token is short-lived (120 min) and held **in memory** on the InSAR SPA (never
  localStorage) — it dies with the tab, bounding a leak.
- The `?wt=` deep-link param is stripped from the URL via `history.replaceState` on first
  load (`telemetry.ts::initTelemetryFromUrl`).
- Rotating the RSA keypair invalidates outstanding telemetry tokens (≤120 min blast radius);
  rotating Weespas's HS256 `secret_key` logs everyone out (access tokens).

## 6. Secrets & key management

- **Private key lives only on Weespas.** Public key is distributed to InSAR. Neither PEM is
  committed (`dev/keys/.gitignore` excludes `*.pem`; dev keys are generated locally with
  `openssl`). Prod keys are provisioned out-of-band (secret manager / mounted file) and
  referenced by `*_PATH` env vars.
- Config: Weespas `insar_jwt_private_key_path` / `insar_jwt_public_key_path` /
  `insar_jwt_algorithm`; InSAR `INSAR_JWT_PUBLIC_KEY[_PATH]` / `INSAR_JWT_ALGORITHM` /
  `INSAR_JWT_SCOPE`. PEMs are read once and cached (no per-request disk I/O).
- M-Pesa / Africa's Talking / DB credentials are mandatory env vars (no in-repo defaults);
  the app fails fast at startup if `DATABASE_URL` / `SECRET_KEY` are missing.

## 7. Edge isolation & future hardening (tracked, not yet done)

- **Edge isolation (prod):** `:8002` should not be publicly routable — bind both app processes
  to `127.0.0.1` and front them with one TLS gateway. Reference config:
  [`deploy/insar-gateway.conf`](deploy/insar-gateway.conf) (nginx); prod env templates:
  [`deploy/insar.env.prod.example`](deploy/insar.env.prod.example) +
  [`deploy/weespas.env.prod.example`](deploy/weespas.env.prod.example). In dev the Vite proxy
  (`/api → :8002`) already keeps it same-origin.
- **Per-AOI / per-tier authorization:** today any signed-in user may read any AOI (free for
  individuals). Enterprise/portfolio tiers will need the token to carry AOI scopes and the
  data dep to enforce them.
- **Audit trail:** the Weespas integration audit table is append-only + hash-chained; extend
  coverage to data-API access if/when contractual audit is required.
- **HS256 cleanup:** once one full token TTL (120 min) has elapsed past the RS256 minter
  cutover in prod, pin telemetry tokens to RS256 by setting `insar_telemetry_require_rs256=True`.
  This does NOT touch `_decode_token` (the shared decoder must keep HS256 — **access tokens are
  HS256 too**); it adds a telemetry-path-only check in `require_insar_telemetry_token` that
  rejects a telemetry-scoped token presented via HS256. One env flip, no code deploy.

## 8. Rollout ordering (no-lockout invariant)

The RS256 migration must not reject an in-flight token. Safe order:
1. Provision keys; deploy dual-alg verifiers (accept HS256 **and** RS256) — inert, no RS256
   tokens exist yet.
2. Deploy the InSAR data-API auth dep gated on the public key being set (don't set it yet).
3. Flip the Weespas minter to RS256 (private key now signs).
4. Enable InSAR enforcement (set its public key) + FE Bearer + CORS lock together. Pre-cutover
   HS256 holders simply re-enter via the deep-link for a fresh RS256 token.
5. After ≥ one token TTL: remove HS256 acceptance (§7 cleanup).

Hazards if mis-ordered: minting RS256 before verifiers are dual → Weespas 500s its own
tokens; enabling InSAR enforcement before the minter flips → 401s every live token.

## 9. Weespas application hardening (added 2026-06-25)

Four additive, env-gated, inert-by-default controls on the Weespas plane. With no new env
vars set, behaviour is byte-identical to before (dev/sandbox unchanged); operators flip them
on in prod.

- **Celery task time-limits.** Both Celery apps now set `task_soft_time_limit` /
  `task_time_limit` (`core/celery_app.py` defaults 120 s / 180 s for the short Weespas tasks;
  `scripts/pipeline/celery_app.py` defaults 3000 s / 3600 s for the heavy InSAR pipeline,
  env-overridable). A wedged stage can no longer pin a worker forever; the soft limit raises
  `SoftTimeLimitExceeded` (catchable cleanup) before the hard SIGKILL. Combined with the
  existing `acks_late` + idempotent scripts, a killed task re-queues and re-runs safely.
- **Checkout rate-limit.** `POST /billing/checkout` is now throttled per user (Redis fixed
  window, `services/entitlement_service.check_rate_limit`, defaults 5 / 5 min via
  `checkout_rate_max` / `checkout_rate_window_s`). O(1). **Fail-OPEN** on Redis error — auth is
  the real control and a Redis outage must never block a paying user (same posture as §3). Stops
  a user machine-gunning STK PIN prompts (cost + abuse).
- **Env-driven CORS.** Weespas's previously-hardcoded localhost origin list moved to
  `settings.cors_origins` (`CORS_ORIGINS` CSV; default = the local Vite ports, so dev is
  unchanged). In prod set `CORS_ORIGINS` to the real frontend origin(s) only. `allow_credentials`
  stays true (session cookie + JWT); origin-locking is the meaningful control.
- **M-Pesa callback IP allow-list (opt-in).** `POST /billing/mpesa/callback` honours
  `MPESA_CALLBACK_ALLOWED_IPS` (CSV; **default empty = no check**, keeping Daraja sandbox/dev
  working). When set, a callback from a non-listed IP is ignored — but **still answered 200**, so
  Safaricom does not retry-storm. The body was already trusted only as a lookup key (verified
  `ResultCode` + `Amount`, deduped on receipt via Redis NX + a UNIQUE ledger column); this is
  defense-in-depth on top of that. Client IP resolved via `middleware/session._client_ip`
  (honours `X-Forwarded-For` behind a proxy).

## 10. Shops-on-the-InSAR-map aggregator (added 2026-07-19)

`GET /insar/shops/near` (`routers/insar.py`) is a new authenticated cross-service read on the
Weespas plane (`:8000`), added for §8.1a (shop pins on the risk map). The stateless InSAR SPA
holds only its telemetry token; Weespas owns the `BuildingLink` spine + `StructuralFlag` and
mints a short-lived, least-privilege (`role:"user"`, `scope:["read:feed"]`) S2S commerce token
to fetch shop display-meta.

- **Same gate as `/insar/verify`.** Requires a `scope:"insar_telemetry"` token
  (`require_insar_telemetry_token`); a plain access token is 401. Reachable only by the InSAR
  SPA's own token, never a money/PII token.
- **Coordinates never cross (S6).** The response carries `insar_building_id` + non-PII display
  meta (`name`, `category`, `confirmed`) only — **no lat/lng, no avatar**. The footprint the
  client already renders *is* the location; commerce projects exactly these fields at
  `/shops/by-property` and the batch is bounded (`SHOPS_BY_PROPERTY_BATCH_MAX` = 200, anti-O(n)).
- **Least-privilege S2S mint.** The aggregator hardcodes `role="user"` and passes only the
  verified `sub` — it does not trust the telemetry token's role claim for the downstream mint.
- **Degrade, never fail-open into error.** A commerce read failure returns empty pins +
  `partial=true`, HTTP 200 — the life-safety map never goes dark on a commerce hiccup.
- **Per-sub rate-limit.** Each call is a bounded 1:1 S2S amplifier into commerce, so it is
  throttled per verified `sub` (Redis fixed window, `entitlement_service.check_rate_limit`,
  defaults 60 / min via `shops_on_map_rate_max` / `shops_on_map_rate_window_s`). O(1), throttles
  *before* any DB/commerce work. **Fail-OPEN** on Redis error — auth is the real control and a
  Redis blip must not blind the risk map (same posture as §3 and the §9 checkout limit).

## 11. Authentication & account-lifecycle hardening (added 2026-10-19)

Scope: one-time codes, sign-up, verification state, deactivation/reactivation and admin
bootstrap on the Weespas plane. Supersedes the parts of §1 that describe login. Covered by
`weespas/tests/test_otp_service.py`, `test_auth_flows.py`, `test_admin_bootstrap.py` and the
browser suite in `weespas-frontend/e2e/`.

### 11.1 One-time codes (`services/otp_service.py`)

Every code Weespas issues — phone login, sign-up, phone change, email change — goes through
one module. Properties, all enforced server-side:

- **CSPRNG.** `secrets.randbelow`; the `random` module is not used anywhere in the auth path.
- **Never disclosed.** A code is not returned in any API response and not written to any
  log, under any setting. `DEBUG` no longer affects authentication at all (it used to put
  the code in the login response *and* the log, and it defaulted to on). The SMS service
  used to log the code whenever `AT_API_KEY` was unset; it now logs only a masked recipient.
- **Hashed at rest.** Stored only as `HMAC-SHA256(secret_key, purpose | subject | binding |
  code)` in Redis. The plaintext `users.otp_code` column is no longer written (migration
  `c9d0e1f2a3b4` NULLs old values). Redis key names carry an HMAC of the phone/user id, never
  the value itself.
- **Short-lived and single-use.** `OTP_TTL_S` (300 s). Check-and-consume is one Lua script,
  so two concurrent verifications of the same code cannot both succeed.
- **Bound.** A code is tied to its purpose, its subject and — for contact changes — the new
  value it authorises: a code texted for number A cannot confirm number B.
- **Attempt-limited across codes.** `OTP_MAX_FAILURES` (5) wrong guesses per phone/account
  per `OTP_FAILURE_WINDOW_S` (15 min), shared by all purposes. Requesting a new code does
  **not** reset the count. At the limit the active code is destroyed and both verifying and
  requesting codes return 429 until the window ends. A guess with no active code still
  counts. A successful sign-in/sign-up clears the count; a successful contact change does
  not (a signed-in user must not be able to wipe the count they ran up guessing a code for
  a number they do not own).
- **Send-limited.** Per destination phone: `OTP_SEND_COOLDOWN_S` (60 s) between sends and
  `OTP_SEND_MAX` (3) per `OTP_SEND_WINDOW_S`. Per client IP: `OTP_IP_SEND_MAX` (30) code
  requests per window.
- **Per-client attempt budget.** `AUTH_IP_ATTEMPT_MAX` (100) code verifications + password
  attempts per client IP per window, so one client cannot spread guesses across many
  phones/accounts that each have their own small budget.
- **Client address.** The socket peer — or, with `TRUSTED_PROXY_HOPS=N`, the Nth
  `X-Forwarded-For` entry **from the right** (falling back to the peer if the header is
  missing). A client-supplied header is never trusted. Loopback/private/link-local
  addresses are never used as a key (they are a proxy or container bridge; keying on one
  would put every visitor in one bucket and let a single abuser exhaust it for the whole
  site) — in that case the per-IP limits are skipped and the per-phone/per-account limits
  still apply, and startup logs a warning on a TLS deployment with `TRUSTED_PROXY_HOPS=0`.
  Do not run uvicorn with `--forwarded-allow-ips='*'`. (This deliberately does not reuse
  `middleware/session._client_ip`, which takes the first, spoofable entry; that helper
  still backs the M-Pesa callback allow-list — see §9.)
- **Validated tunables.** The app refuses to boot with a zero/negative window or TTL (which
  would silently disable the corresponding limit).
- **Shared state, atomic decisions.** All counters live in Redis and every decision is a Lua
  script, so limits hold across workers and instances. Nothing is process-local (the old
  limiter was an in-memory dict per worker).
- **Fail-CLOSED.** If Redis is unreachable, codes can be neither issued nor verified (503).
  This is the opposite posture to the secondary limiters in §3/§9: here Redis *is* the
  brute-force control. Password sign-in does not depend on it.
- **Not on the queue in the clear.** With `CELERY_SEND_OTP_ENABLED` the task argument is the
  code sealed with Fernet (key derived from `secret_key`), opened only inside the worker;
  the task stores no result.
- **No account oracle on code requests.** Asking for a login code answers identically
  (status, body, limits) for a real, unknown or deactivated number; only a real, active one
  is texted, and the SMS is sent *after* the response (FastAPI background task) so the
  provider's latency is not observable. Wrong, expired, used and never-issued codes share
  one error.

### 11.2 Sign-up and verification state

- **No account until the phone is proven.** `POST /auth/register` parks the details in
  Redis under a random registration id, texts a code, and returns `202` with no token.
  `POST /auth/register/verify` (registration id + code) creates the user with
  `phone_verified_at` set and only then issues a session. The code is bound to the
  registration id that requested it. Unverified rows are therefore
  never created by sign-up, which removes phone/email squatting and the "register the
  victim's phone with my password, wait for them to verify" pre-hijack.
- **`users.phone_verified_at`** is the source of truth; it is set only by a successful code
  check (sign-up, phone-code login, confirmed phone change). Existing rows were **not**
  backfilled — no existing account ever proved its phone.
- **Unverified accounts hold no session.** `get_current_user` rejects them (401,
  `phone_verification_required`) on every protected route, including for tokens minted
  before this change; `get_current_user_optional` treats them as anonymous. A correct
  password for an unverified account returns 403 with a masked phone hint and no token; the
  user completes a phone-code sign-in, which verifies the number.
- **Legacy accounts: the phone's owner is the account's owner.** A row created before this
  change has a password set by someone who never proved the phone (the old sign-up accepted
  any number; the seed scripts used published passwords). The first time such a row is
  verified by code, its password survives **only if the same request also proves it**
  (`password` on `POST /auth/verify-otp`; the web app sends it when the user came from the
  password tab). Otherwise the password is replaced by an unusable marker and the response
  carries `password_cleared: true`; the account remains reachable by phone code. This closes
  "register the victim's number with my password, wait for them to verify".
- **Email is not verified** (no mail channel yet) and confers no privilege anywhere.
- **Hostile passwords are rejected at the edge** (NUL byte, over 128 chars → 422) and
  `verify_password` never raises, so existing and unknown accounts answer alike (they used
  to differ: 500 vs 401).

### 11.3 Deactivation and reactivation

- **Public registration can never reactivate an account.** It used to: registering a
  deactivated account's email or phone flipped it back to active with a new password and
  its old roles. Now any phone/email belonging to *any* account, active or not, gets one
  generic `409` and no code is sent.
- **Reactivation is an explicit admin action** — `PATCH /admin/users/{id}/status` — logged
  with actor and target. It restores the account as it was and does not mark an unverified
  phone as verified.
- A deactivated account cannot sign in by any route and its existing tokens stop working
  immediately (`get_current_user` re-reads the row on every request). After a *correct*
  password the user is told the account is deactivated; before that nothing is revealed.

### 11.4 Administrator bootstrap

- **Startup grants nothing.** The `main.py` seed that promoted a hard-coded email address to
  admin on every boot is removed (emails are unverified, so on any database where that
  address was unclaimed, registering it yielded admin at the next restart).
- **First admin:** an operator runs, once, with the app's environment loaded:
  `python -m PE.weespas.scripts.bootstrap_admin --email <address> --phone-last4 <DDDD>`.
  It has no HTTP route, creates no account and sets no password. The target must already
  exist, be active and be phone-verified, and **the last four digits of its verified phone
  must match what the operator supplies** — emails are unverified, so an account that
  merely carries the owner's email address is refused. It refuses if a usable (active,
  verified) admin already exists (`--allow-additional` is the logged break-glass; unusable
  legacy admin rows do not count), shows the account and asks for a typed `CONFIRM`
  (`--yes` for non-interactive use). Later admins are granted by an admin through
  `PATCH /admin/users/{id}/roles`.

### 11.5 Password sign-in

- Wrong-password attempts are counted per login identifier (`LOGIN_MAX_FAILURES`, 10 per
  15 min) and answered 429 past the limit. Secondary control; fails open on a Redis error.
- Unknown account and wrong password are indistinguishable (same body; a dummy bcrypt
  verify equalises timing).

### 11.6 Test-only code delivery

- `SMS_PROVIDER=test_outbox` appends each message to `SMS_TEST_OUTBOX_PATH` instead of
  sending it, for automated tests and local development. **The app refuses to start** with
  it unless `APP_ENV` is `development`/`test`, the path is set and `COOKIE_SECURE` is off;
  the provider re-checks the same conditions on every send. `APP_ENV` defaults to
  `production`.

### 11.7 Frontend

- The browser treats a visitor as signed in only after the server confirms the stored
  session (`/auth/me`); the stored user object is never trusted for page guards.
  Signed-in-only routes wait for that answer (`components/auth/SessionGate.tsx`). This is a
  rendering rule — the API authorises every call regardless.

### 11.8 Credential revocation and phone-change step-up (added 2026-11-04)

- **Revocable access tokens.** Every access token carries the account's credential epoch
  (`ae` claim, `users.auth_epoch`) and is honoured only while it still equals the column —
  checked in `get_current_user` (→ 401 `session_revoked`) and `get_current_user_optional`
  (→ anonymous). `auth_service.revoke_all_tokens` advances the epoch with an atomic SQL
  increment inside the caller's transaction, so it takes effect iff the change commits,
  and only for that one account. Tokens minted before this release carry no claim and
  count as epoch 0, so the release signs nobody out.
- **What revokes:** a confirmed phone change (`POST /me/phone/confirm`), a password change
  (`POST /auth/change-password`) and "sign out other devices" (`DELETE /me/sessions`). Each
  revokes every earlier token — the caller's too — and returns a fresh `token` for the
  device that made the change, which the web app adopts (`AuthContext.adoptToken`). Every
  other device must sign in again. A wrong / expired code, a taken number or a wrong old
  password revokes nothing.
- **Step-up for a phone change.** A bearer token alone can no longer move the login factor:
  `POST /me/phone/start-change` requires `current_password` (403
  `reauthentication_required` otherwise, attempt-limited per account with the password
  limiter), or — for an account with no usable password — the start texts a code to the
  CURRENT phone too and the confirm requires it as `current_otp` (purpose
  `phone_change_current`, bound to the new number).
- There are no refresh tokens in this system; the access token is the only Weespas
  credential.
- **Web app handling (rendering only — every service still decides).** A Weespas 401 clears the
  stored session and goes to sign-in once (`api/config.ts handleSessionExpired`), except a 401 to
  a token this device has already replaced (a request in flight across a rotation). A commerce 401
  only rejects the commerce token: it is re-minted from the current Weespas token (one shared
  re-mint, at most once per 15 s) and that request is re-sent once with the fresh token — a second
  refusal is an error, never a loop or a sign-out; a rotated Weespas token always mints a new one
  (`api/commerce.ts commerceFetch`, `AuthContext`, `useCommerceSession`).
  A wrong old password on change-password (401 there) is checked against `/auth/me` and does not
  sign the user out. The InSAR SPA drops a token its data API refused and shows "session ended"
  with one automatic redirect to sign-in per minute (`lib/access.ts`).

### 11.10 Per-device sessions (added 2026-11-04)

- **Identity.** Every successful sign-in (password, phone code, completed sign-up) creates an
  `auth_sessions` row; its server-generated UUID is the `sid` claim of the access token and of
  every commerce / InSAR token minted from it (`services/session_service.py`). A client never
  supplies it; a token whose `sid` is malformed, unknown, revoked or another account's is refused.
  There are no refresh tokens; the token exchanges are `GET /commerce/session-token` and
  `GET /insar/session-token`, both behind `get_current_user`, so a revoked session cannot mint.
- **Revocation.** `DELETE /me/sessions/{id}` (own sessions only — any other id is a uniform 404)
  sets `revoked_at` (permanent; signing in again creates a new session) and, in the SAME
  transaction, its outbox event (§11.11). It answers **200 `propagation: "complete"`** once the
  store commerce / InSAR read has acknowledged the tombstone, **202 `"pending"`** when the
  revocation is durable (Weespas refuses the device already) but delivery is still in progress,
  and **503 `revocation_not_recorded`** when the database did not record it (nothing revoked).
  Repeats are safe and report the current state; `GET /me/sessions/{id}/revocation` reads it. The
  account epoch is NOT touched, so the account's other devices stay signed in. Logout also
  revokes the device's own session (best-effort).
- **Downstream.** Commerce and InSAR honour a token only while `pe:auth_session:{sid}` reads
  `"active"` — so a missing key (expired, store flushed) refuses too, fail-closed — and still check
  the epoch independently. Weespas (re)marks a session active on sign-in and on every mint, with a
  compare-and-set that never overwrites a tombstone, and re-reads the session AFTER writing the
  marker (`session_service.prepare_downstream_mint`) — so in every interleaving a mint racing a
  revocation either fails or has its marker overwritten by the revocation's tombstone. Store
  unreachable or not verified whole (§11.11) → 503 (never reported as a revocation; the web app
  keeps the user signed in).
- **InSAR endpoints on Weespas** (`/insar/verify`, `/insar/shops/near`, `/insar/contact`,
  `/insar/contact/stream`, `POST /insar-telemetry/event`) now check the account, epoch and session
  in the database before anything else (`require_insar_telemetry_token`); a live contact stream is
  re-checked every heartbeat and ends on revocation.
- **Account-wide revocation unchanged:** phone change, password change and "sign out other
  devices" bump the epoch as before; the caller keeps its session (fresh token, same `sid`) and the
  account's other sessions are marked ended.

### 11.11 Durable revocation propagation and store recovery (added 2026-11-04)

The Weespas database is the source of truth; the Redis store commerce / InSAR read is an
enforcement copy that is never allowed to contradict it in a way that ACCEPTS a revoked credential.
Code: `services/revocation_outbox.py`, `workers/revocation_worker.py`, `models/revocation_outbox.py`,
`commerce/services/auth_epoch.py`, `InSAR-Final-main/backend/app/auth_epoch.py`.

**Outbox.** Every revocation writes `auth_revocation_events` in the same transaction as the
revocation itself: `session_revoked` (one per session — unique index) for a device sign-out and
for each session an account-wide revocation ends; `epoch_raised` (carrying the new epoch) for
every `auth_epoch` bump. There is no state with a committed revocation and no event. The request
then tries to publish at once; whatever is left, a worker publishes.

**Workers.** A daemon thread in every API process (`REVOCATION_WORKER_ENABLED`, default on), and
optionally standalone (`python -m PE.weespas.workers.revocation_worker`). Each cycle
(`REVOCATION_WORKER_INTERVAL_S`): heartbeat → claim due events with a lease
(`FOR UPDATE SKIP LOCKED`, `REVOCATION_LEASE_S`) → apply each with one Lua script (idempotent:
tombstone SET / epoch compare-and-raise, absolute expiry = event time + retention) → only then
mark it published → verify the store and refresh the checkpoint → periodically clean up.
A crash anywhere leaves an unpublished event: re-claimed when its lease expires; a duplicate
delivery is harmless. Store unreachable → the batch is released for immediate retry (no per-event
penalty) and the worker backs off (≤ `REVOCATION_WORKER_MAX_BACKOFF_S`, jittered). An event the
store itself rejects retries with exponential backoff + jitter (`REVOCATION_RETRY_BASE_S`, capped
at `REVOCATION_RETRY_MAX_S`) forever; from `REVOCATION_STUCK_AFTER_ATTEMPTS` it is reported stuck.
Nothing is ever discarded; published events are kept for the retention window.

**Knowing the store is whole.** Each applied event increments `pe:auth_store:seq` in the same
script; the acknowledgement records (store incarnation, seq). Commerce and InSAR honour a token
only while `pe:auth_store:checkpoint` = "ok" exists. The worker refreshes it (TTL
`AUTH_STORE_CHECKPOINT_TTL_S`) through one atomic Lua compare — the store's
`pe:auth_store:incarnation` is the one `auth_store_state` trusts AND its seq ≥ the highest seq the
database acknowledged in that incarnation — and only while no event is older than
`AUTH_STORE_MAX_PENDING_AGE_S`. Otherwise the checkpoint is deleted (commerce / InSAR → 503) and the
worker **recovers**: under a row lock (one worker at a time) it starts a new incarnation (checkpoint
deleted first), replays every retained event, records the incarnation, and verifies again.
- Flush / data dir lost / restart empty: no incarnation → recovered.
- Stale snapshot restored: lower seq, or an older incarnation → recovered; its own checkpoint was
  restored with its original absolute expiry, so it is already gone unless the snapshot is
  younger than the checkpoint TTL (then: the worker's next cycle — bound in §11.9).
- Data lost during a recovery: the final compare fails → not vouched for → next cycle retries.
- Active markers lost with the store are not replayed: those devices are refused (fail closed)
  until their next mint re-marks them (the web app does that on the 401 automatically).

**Lifetimes.** Retention = tombstone / epoch-key lifetime = longest token TTL (120 min) + 1 h
margin (absorbs clock skew between services; downstream verifiers use no leeway). A tombstone
outlives every token minted before its revocation; once it expires the key is missing → refused,
never active. An active marker gets that same TTL at each mint (> any token minted then). The
checkpoint is short-lived by design. A revoked session can never be re-marked active: the mint
checks the database before and after writing the marker, and the marker script never overwrites
a tombstone.

**Configuration** (Weespas; defaults in `core/config.py`): `AUTH_EPOCH_REDIS_URL` (the shared
store; commerce `COMMERCE_AUTH_EPOCH_REDIS_URL` and InSAR `INSAR_AUTH_EPOCH_REDIS_URL` MUST point at
the same Redis database), `REVOCATION_WORKER_ENABLED`, `REVOCATION_WORKER_INTERVAL_S`,
`REVOCATION_LEASE_S`, `REVOCATION_RETRY_BASE_S`, `REVOCATION_RETRY_MAX_S`,
`REVOCATION_STUCK_AFTER_ATTEMPTS`, `REVOCATION_WORKER_STALE_AFTER_S`,
`REVOCATION_WORKER_MAX_BACKOFF_S`, `AUTH_STORE_CHECKPOINT_TTL_S`, `AUTH_STORE_MAX_PENDING_AGE_S`.

**Deploy order.** (1) `alembic upgrade head` (b1c2d3e4f5a6, c5d6e7f8a9b0 — additive; the latter
backfills events for sessions already revoked); (2) Weespas (its workers verify and build the
store: watch `/health/revocation` turn 200); (3) commerce and InSAR. Commerce / InSAR of this
version require the checkpoint: started against a store no Weespas worker maintains, they answer
503 to every authenticated request. Older commerce / InSAR versions ignore the new keys.

#### Runbook

1. **Start / monitor the worker.** It starts with every API process. `GET /health/revocation`
   → 200 when healthy, 503 with `problems` otherwise (counts and ages only: `pending_events`,
   `oldest_pending_age_s`, `stuck_events`, `workers_alive`, `propagation_latency_s`,
   `store_checkpoint`, `last_recovery`). Logs: `revocation.published` (with `latency_s`),
   `revocation.publish_deferred`, `revocation.publish_failed` (ERROR once stuck),
   `revocation.store_unreachable`, `auth_store.unverified`, `auth_store.recovery_started` /
   `_completed`, `auth_store.checkpoint_withheld`, `revocation_worker.cycle_failed`. Standalone /
   one-shot: `python -m PE.weespas.workers.revocation_worker [--once]`.
2. **Growing backlog** (`pending_events` / `oldest_pending_age_s` rising): is the store reachable
   (`redis` in the health body)? is any worker alive (`workers_alive`, table
   `auth_revocation_workers`)? `python -m PE.weespas.scripts.revocation_status --failing` lists the
   oldest pending events with their `last_error`.
3. **Redis outage.** Nothing to do for correctness: revocations stay durable (API answers 202),
   commerce / InSAR refuse with 503, Weespas itself keeps working. When Redis is back the worker
   drains the backlog within seconds and rebuilds the store if it lost data.
4. **Complete flush / data loss.** Automatic: the next cycle sees no trusted incarnation and
   recovers. To force it: `revocation_status --recover`. Users' downstream tokens are refused once
   and transparently re-minted.
5. **Stale restore.** Automatic (seq / incarnation regression). If in doubt, `--recover`: always
   safe. Never "fix" it by setting `pe:auth_store:checkpoint` by hand.
6. **Restart a failed worker.** Restart the API process (or the standalone worker) at any time:
   leased events are re-claimed after `REVOCATION_LEASE_S`; duplicates are harmless.
7. **Repeatedly failing events.** `--failing` shows `attempts` / `last_error`. A store-side error
   (OOM, read-only replica, ACL) fails every event — fix the store. After the fix,
   `revocation_status --retry-now` makes every pending event due at once. Never delete an event.
8. **Did THIS session's revocation reach enforcement?** `revocation_status --sid <session id>`:
   `revoked_at`, its event (`published`, `attempts`, `last_error`), the store marker, and
   `enforced_downstream` (exit code 1 if not).

### 11.9 Known limits (tracked, not done)

- **Lock-out by a third party.** Anyone can spend a phone's guess budget (5 wrong codes →
  15 min) or send budget (3 code requests → 15 min), or a login identifier's password
  budget, without knowing anything. This is the usual price of per-account limits; the
  per-client budgets bound how many accounts one address can do it to. No CAPTCHA.
- **Legacy accounts that cannot receive an SMS** (placeholder or non-canonical phone
  numbers from seed data) can never verify and are therefore unusable; there is
  deliberately no "mark verified" admin action. Purge or correct them before launch.
- **A cleared password cannot be set again yet**: there is no password-reset / set-password
  flow (change-password needs the old one). Such accounts sign in by phone code.
- **Downstream revocation needs the shared epoch store.** InSAR / commerce tokens carry
  `ae`, and each revocation is published to `pe:auth_epoch:{user}` in one Redis shared by
  the three services (weespas `AUTH_EPOCH_REDIS_URL`, `COMMERCE_AUTH_EPOCH_REDIS_URL`,
  `INSAR_AUTH_EPOCH_REDIS_URL`); both services refuse an older token on every protected
  request and fail closed (503) if the store is unreachable; production refuses to start
  without it. Publication is durable (§11.11): a store outage delays it — commerce / InSAR
  then refuse everything with 503 — but never loses it.
- **Bounded windows that remain (§11.11):** (a) while a revocation is PENDING (store reachable
  but the write not yet delivered — e.g. a blip), commerce / InSAR may still accept that device's
  existing tokens; it is reported as pending, never as done, and if it stays pending longer than
  `AUTH_STORE_MAX_PENDING_AGE_S` (60 s) the checkpoint is withheld and they refuse everything.
  (b) After the store is restored from a snapshot YOUNGER than `AUTH_STORE_CHECKPOINT_TTL_S`
  (30 s), revocations made after that snapshot may be missing until the worker's next cycle
  (`REVOCATION_WORKER_INTERVAL_S`, 2 s) detects the regression — at most the checkpoint TTL.
- **Session-less legacy tokens** (minted before §11.10) cannot be revoked one device at a time.
  They are refused unless the transition window is configured (`LEGACY_SESSIONLESS_TOKENS_UNTIL`,
  `COMMERCE_/INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL`), and even then the account epoch still ends
  them. Deploy with the window set to deploy time + the longest token TTL (2 h) to avoid signing
  everyone out, or leave it unset to require one sign-in per device.
- **An open `/insar/contact/stream` ends within one heartbeat** (`CONTACT_SSE_HEARTBEAT_S`, 20 s)
  of a revocation, not instantly; nothing is sent to a refused token.
- **Email is unverified**, so an email address can be registered by someone who does not
  own it (they still need their own verified phone).
- **Enumeration that remains:** `POST /auth/register` answers 409 for a taken phone/email
  (per-IP limited), and the signed-in phone/email-change endpoints answer 409 for a taken
  value (5 starts per account per window).
- **No global SMS spend cap/alarm** beyond the per-phone and per-IP limits.
- **`africastalking` is not listed in `weespas/requirements.txt`**; without it every send
  fails (logged, code not delivered).

## 12. Frontend output handling: map popups, popup images and opened URLs (added 2026-10-19)

Scope: `weespas-frontend`. Listing text (title, location, description, …) is typed by agents
and is stored and returned verbatim by the API — encoding is the frontend's job, and React
does it everywhere a value is rendered as `{text}`. The exception was Leaflet.

- **The hole that was closed.** Leaflet's `bindPopup` / `bindTooltip` / `setContent` parse a
  *string* as HTML. `PropertyMap` (pin popups) and `PropertyLocationMap` (the address popup
  on the listing panel, which opens by itself) built their popups as HTML strings from
  listing fields, so a title or location such as `<img src=x onerror=…>` ran as script for
  every visitor — stored XSS, in a page whose session token is readable from
  `localStorage`. Reproduced in a real browser before the fix: opening the listing sent the
  signed-in visitor's token to a canary host with no interaction.
- **The rule now.** Leaflet content is always a DOM element built by
  `src/components/map/popupContent.ts` (`textContent` and DOM properties only) — never a
  string. All three Leaflet users follow it (`PropertyMap`, `PropertyLocationMap`,
  `BuildingConfirmMap`). Because the browser never parses the value, there is no escaping
  step to get wrong and no sanitiser dependency.
- **URLs.** `src/utils/safeUrl.ts`: only absolute `http:`/`https:` URLs are loaded or opened.
  Popup images go through `popupImageUrl` (trusted origins only — next item).
  "Get directions" goes through `openDirections`, which uses the server's `directions_url`
  only if it is http(s) and otherwise rebuilds the maps link from the numeric coordinates in
  the same response; it never passes an API-supplied string to `window.open` unchecked.
- **Popup images: trusted origins only (Phase 2B).** A popup image is requested the moment
  a pin is opened, so whoever chooses its URL chooses which server learns the viewer's IP
  address, user agent and timing. Requiring http(s) did not stop a listing pointing that at
  a host of its own; HTTPS does not help, and a referrer policy does not hide an IP address.
  `popupImageUrl` now returns a URL only if its **origin** is one the application serves
  media from (`src/utils/media.ts` `trustedMediaUrl`):
  - the page's own origin;
  - the backend origin, i.e. the origin of `VITE_API_BASE_URL` — the API writes every image
    URL itself as `/uploads/...` (`weespas/routers/media.py`,
    `weespas/services/image_processing.py`) and serves them from its own `/uploads` mount;
  - origins listed in `VITE_MEDIA_ORIGINS` (comma-separated, exact, **empty by default** —
    the project configures no CDN or object store today, so none is assumed).

  The value is parsed by the platform URL parser and the *resolved* URL is what is checked
  and what is loaded: scheme, host and port must equal a trusted origin exactly (no
  substring/suffix matching, so `api.host.evil.example` and `evil.example/api.host` are just
  other origins), embedded credentials are refused, and so is anything that is not http(s)
  or does not parse. Relative upload paths resolve against the backend exactly as
  `resolveMediaUrl` does. A refused image is replaced by the existing initial-letter
  placeholder; the rest of the popup (title, price, View Details, Get directions) is
  unchanged. The `<img>` also carries `referrerpolicy="no-referrer"` — defence in depth only.
  `popupImage` in `popupContent.ts` is the one place map content creates an `<img>`.
- **Tripwire.** `src/components/map/htmlSinks.test.ts` fails the unit suite if application
  source reintroduces `dangerouslySetInnerHTML`, `innerHTML`/`outerHTML` assignment,
  `insertAdjacentHTML`, `document.write`, string content for Leaflet popups/tooltips, or
  `window.open(<something>.…url)`; and if anything under `src/components/map/` other than
  `popupImage` creates an image element or assigns a `src`/`srcset`/CSS image. (The repo has
  no ESLint config to hold such a rule.)
- **Tests.** jsdom: `src/components/map/*.test.*`, `src/utils/safeUrl.test.ts`,
  `src/utils/media.test.ts` (trusted origins), `src/components/property/PropertyDetails.xss.test.tsx`.
  Real browser: `weespas-frontend/e2e/map-popup-xss.e2e.cjs`, which also asserts on the wire
  that opening popups for listings with untrusted image URLs sends no request to that host.
- **Still open (defence in depth, tracked):** the only Content-Security-Policy sent restricts
  images (`img-src`, §13) — there is no `script-src`, and the session token remains in
  `localStorage`, so any *future* script-injection bug would again reach it. The API does not
  constrain listing text (by design: output encoding, not input filtering) but also leaves
  `currency` unvalidated.
- **Image privacy outside the map popups** was open here after Phase 2B; it is closed for
  every image path in §13.

## 13. Image loading: trusted media origins everywhere, and an `img-src` policy (added 2026-10-20)

Scope: `weespas-frontend`, the `weespas` and `commerce` write APIs, and how the frontend build
is served. An image is requested as soon as it is rendered, so whoever supplies its URL
chooses which server learns each viewer's IP address, user agent and timing — HTTPS does not
prevent that and a referrer policy does not hide an IP address. §12 closed this for map
popups only; the list-view cards, galleries, details panel, avatars and trade media still
loaded any absolute http(s) URL, and two write routes stored whatever string a client sent.

### One policy, three enforcement points

Trusted for images, and nothing else:

1. the page's own origin;
2. the API origin (`VITE_API_BASE_URL`) — the API writes image URLs itself as `/uploads/...`
   and serves them from its own `/uploads` mount;
3. the exact origins in `VITE_MEDIA_ORIGINS` — **empty by default**. No CDN or object store
   is configured in this project, so none is assumed; the dev seed data's
   `images.unsplash.com` is *not* trusted (a developer may add it to a local `.env`).

`weespas-frontend/src/utils/mediaPolicy.ts` is the single definition (pure functions, no
globals). Values are parsed with the platform URL parser and the *resolved* URL is what is
compared and what is loaded; scheme + host + port must equal a trusted origin exactly (never
substring or suffix); credentials, protocol-relative URLs to other hosts, `javascript:`,
`data:`, `blob:`, `file:`, `vbscript:` and anything unparsable are refused. It is enforced:

- **In the page.** `src/components/ui/TrustedImage.tsx` is the application's only `<img>`.
  Its `src` (and each `srcSet` candidate) goes through `trustedMediaUrl`; a refused or
  missing URL renders the caller's `fallback` (the initial/icon placeholders each surface
  already had). Every former `<img>` — listing cards, related/featured carousels, lightbox,
  details panel (photos, video thumbnail, agent photo), search rows, staff/agent/profile
  avatars, shop avatar/banner, storefront covers, trade cards, the seller dashboard, hidden
  listings, edit-listing thumbnails — now uses it; `<video poster>` takes
  `trustedMediaUrl(...)` directly; map popups keep their DOM builder (§12). The one
  exception is `localPreview`: a `blob:` URL from `URL.createObjectURL` for a file the user
  has just picked (add/edit listing, avatar, shop image, trade media). A blob: URL names an
  object in this browser's memory and cannot make a request; it is never accepted for a
  value from the API.
- **By the browser.** The build ships `Content-Security-Policy: img-src 'self' <API origin>
  <VITE_MEDIA_ORIGINS…> https://{a,b,c}.tile.openstreetmap.org data: blob:` (see "Where the
  policy is delivered"). It is computed from the same configuration by the same module, so
  it cannot disagree with the page-side check. It covers what the page cannot: an approved
  URL that **redirects** to another host (the browser applies `img-src` to every hop), CSS
  images, and any `<img>` a future bug or injected markup creates.
- **At the write APIs.** See "What may be stored".

`data:` and `blob:` are in the policy because the application itself needs them and neither
can reach the network: `data:` for Leaflet's bundled marker/layer icons (Vite inlines assets
under 4 kB) and Leaflet's 1×1 placeholder for abandoned tile loads; `blob:` for the upload
previews above. `tile.openstreetmap.org` (subdomains a/b/c) is the tile provider the three
map components use; a unit test fails if a map uses a tile URL the policy does not list.

### What may be stored (weespas + commerce)

`core/media_policy.py` (identical file in both services; a test in each fails if they
differ) decides what a client may store: a relative `/uploads/...` path without dot-segments,
or an absolute http(s) URL whose origin is in `MEDIA_ORIGINS` (exact, empty by default).
Everything else is a 422, including protocol-relative URLs, lookalike hosts, credentials,
other schemes, backslashes, whitespace/control characters and non-ASCII. The allowed origins
come from configuration only — never from `Host`, `Origin`, `Referer` or forwarding headers.

- **commerce** (`schemas/catalog.py`): `media_urls` on `POST /shops/{id}/listings`,
  `POST /posts`, `PATCH /listings/{id}` — every entry, images and the optional video alike,
  at most 21 entries (the seller console's own limit: 20 photos + 1 video) — and
  `avatar_url` / `banner_url` on `POST /shops`. These were plain strings.
- **weespas** (`schemas/auth.py`): `avatar` on `PATCH /auth/me`, which accepted any string
  up to 500 characters and is shown to other users (directory, search, agent profile, a
  shop's live viewers). `POST /me/avatar` and the property media routes write their own
  paths and take no URL from the client.

**Frontend ↔ backend relationship.** The frontend decides what is *loaded*; the backends
decide what is *stored* and are deliberately the stricter of the two (they do not accept an
absolute URL on the page or API origin, or a path outside `/uploads/`): everything storable
is displayable, never the reverse. `VITE_MEDIA_ORIGINS` (frontend build) and `MEDIA_ORIGINS`
(weespas, commerce) should hold the same origins. Guards against drift:
`weespas-frontend/src/utils/trustedMedia.vectors.json` is one set of accept/refuse cases run
against the TypeScript and both Python implementations (and asserts backend-accepts ⊆
frontend-accepts); `weespas/scripts/check_media_origins.py` compares the three env files and
exits non-zero if they differ; a backend refuses to start on a `MEDIA_ORIGINS` entry that is
not a bare origin; and a mismatch fails closed either way (an origin missing from a backend
cannot be stored; one missing from the frontend is stored but shown as a placeholder).

**Existing rows.** Nothing is rewritten or deleted. A disallowed URL stored earlier (seed
data, a direct write, or a client before this check) is still returned by the API; the
frontend shows the placeholder for it and the browser policy would block it regardless.
`python -m PE.weespas.scripts.audit_media_urls` and `python -m PE.commerce.scripts.audit_media_urls`
list such rows by table/column and origin, read-only, so an operator can re-upload the media
or — only if the origin is genuinely ours — approve it. No production or development database
was available when this was written; the only known source of such rows is the seed scripts
(`weespas/seed*.py`: Unsplash photos and thumbnails, one remote sample video).

### Where the policy is delivered

This repository contains **no production host for the frontend** (`work_flow.md` §8: "built →
static hosting"; `deploy/` held only the API gateway). The policy is therefore attached to
the artifact itself and to every server the repository does run:

- `vite build` (and `vite` dev) writes `<meta http-equiv="Content-Security-Policy" …>` as
  the first element of `index.html` (`vite.config.ts`, plugin `weespas-image-csp`). A
  browser enforces it wherever that file is served — no host configuration required.
- `vite preview` — what the browser tests run against — sends the same string as a response
  header, read back from the built `index.html`; `vite` dev sends it too.
- `deploy/weespas-frontend.conf` is a reference nginx server block (reference material,
  like `insar-gateway.conf`; **not deployed and not exercised here — no nginx was
  available**). It contains no policy text: it `include`s a snippet generated from the build
  (below). If a header and the `<meta>` ever differ, the browser enforces both.

Only `img-src` is declared; scripts, styles, fonts, connections and frames are exactly as
before.

### A build has no default configuration; the host header is generated, then verified

*The gap this closes (found in the final review of this phase).* `vite build` used the same
fallback as the dev server — `VITE_API_BASE_URL || http://127.0.0.1:8000/api/v1` — so a
production-mode build with no configuration succeeded and carried the developer's own machine
in its policy (`img-src 'self' http://127.0.0.1:8000 …`) *and in the bundle's API base*. The
reference nginx file, meanwhile, contained a policy typed by hand for a placeholder host
(`https://api.weespas.example`). Each was internally consistent; nothing compared them, and
neither named a real deployment.

- **No default for builds** (`src/utils/buildImagePolicy.ts`, called from the
  `weespas-image-csp` plugin's `configResolved` hook, before anything is written). `vite
  build` fails unless `VITE_API_BASE_URL` is set — an absolute http(s) URL, or a root-relative
  path such as `/api/v1` when a reverse proxy serves the API on the frontend's own origin
  (`'self'` then covers it and no API origin appears in the policy). It also fails if that
  value or a `VITE_MEDIA_ORIGINS` entry is a loopback host (`localhost`, `*.localhost`,
  127.0.0.0/8, `::1`, `0.0.0.0`) or would be silently dropped from the policy (no scheme, a
  wildcard, a path). The dev server and the unit tests keep the local default. Production
  values go in `weespas-frontend/.env.production` (git-ignored; template
  `deploy/weespas-frontend.env.prod.example`);
  nothing guesses them.
- **A deliberately local build says so:** `WEESPAS_ALLOW_LOOPBACK_BUILD=1` (the browser-test
  runner sets it). Such an artifact is still refused by the deployment check below.
- **The host header is generated from the artifact, never typed.**
  `weespas-frontend/scripts/image-csp.mjs` (`npm run csp:print | csp:render | csp:verify`)
  reads the policy the build wrote into `dist/index.html` — it has no allow-list of its own —
  and `render`s it as an nginx `add_header` snippet, a `_headers` entry or plain text.
- **Pre-deployment gate.** `npm run csp:verify -- --env-file .env.production --deployed
  <host header config>` exits non-zero unless: the artifact declares exactly one policy,
  first in `<head>`, with `img-src`; it contains the API origin and every media origin the
  env file configures; it contains no loopback origin, wildcard or scheme-wide source; and
  every policy in the host config equals it exactly (the output names the differing
  sources). `--url <frontend URL>` applies the same comparison to the header a running
  server returns. Exit 2 means "could not check", never "pass". The full procedure is in
  `deploy/weespas-frontend.conf`.
- **What is and is not verified.** Automated: the above, in `scripts/image-csp.test.mjs`
  (real `vite build` runs in child processes with fixture configuration under `.example`
  hosts; matching and deliberately mismatched host configs; a local server for `--url`), and
  in the browser suite against `vite preview`. **Not verified: any real deployment.** No
  production frontend URL or API origin exists in this repository, so no live response
  header has been checked; `--url` is the command to run once one exists.

**Approving a new media origin:** add the exact origin to `VITE_MEDIA_ORIGINS` and rebuild
the frontend (this updates the page-side check and the policy together), add it to
`MEDIA_ORIGINS` in weespas and commerce, and run `check_media_origins`. Never widen the
policy by hand, and never use a wildcard — entries that are not bare origins are ignored by
the frontend and rejected by the backends.

### Tests

- Policy: `src/utils/mediaPolicy.test.ts`, `src/utils/media.test.ts`,
  `weespas/tests/test_media_policy.py`, `commerce/tests/test_media_urls.py` (shared vectors,
  schemas, every write route through HTTP, header-independence, legacy rows, the audit and
  drift scripts).
- Surfaces: `src/components/ui/TrustedImage.test.tsx`, `src/components/imageSurfaces.test.tsx`
  (cards, galleries, details, avatars, trade media, shorts posters, previews).
- Tripwire: `src/components/imageSinks.test.ts` fails if application source contains an
  `<img>`/`<picture>`/`<source>`/`<image>` outside `TrustedImage`, a raw `srcSet` string, an
  unchecked `poster`, a CSS image, an imperative image load, or a new use of
  `resolveMediaUrl` (which has no origin check and remains for video sources only).
- Build and deployment consistency: `src/utils/buildImagePolicy.test.ts` (which builds are
  refused) and `scripts/image-csp.test.mjs` (the real build per configuration; the built
  policy equals the central implementation's output; no loopback URL anywhere in a configured
  artifact; `verify` passes a rendered host config and fails a differing one).
- Real browser, desktop + mobile: `weespas-frontend/e2e/image-privacy.e2e.cjs`. An untrusted
  image server records what reaches it. Untrusted URLs planted in list, featured, details,
  agent, profile and shop responses produce no request; the policy header and `<meta>` are
  present and equal; a hand-made `<img>`/CSS image and an approved URL that redirects are
  blocked — each paired with a control context in which the policy is bypassed and the same
  request *does* arrive; a real uploaded avatar and the map (tiles, icons, popups) still work.

### Still open

- **Video sources are not covered.** `<video src>` (listing video tours, shorts, trade
  videos) still resolves with `resolveMediaUrl` and will load from any http(s) host a legacy
  row names; `img-src` does not govern video and no `media-src` is declared. New commerce
  `media_urls` can no longer point a video elsewhere (the write check covers every entry),
  and the weespas video routes write their own paths, so this is reachable only through
  existing rows or a compromised API. Closing it means applying the same check to video
  sources and adding `media-src` — a behaviour change for the seed data's remote sample video.
- **Any path on a trusted origin is accepted for display**, not only `/uploads/`. A stored
  value such as `/uploads/../api/v1/…` cannot be written any more, but a legacy one would be
  requested from the API as an image. Such a request carries no bearer token (the session
  token is a header), so it reaches only GET endpoints that need no sign-in.
- **A trusted origin is trusted entirely.** Content an attacker manages to upload to it, or a
  redirect it issues to another *trusted* origin, is outside what an origin rule can decide.
- **No real deployment has been verified** — only the `<meta>` in the build, the header
  from the Vite servers, and the build-versus-host-config comparison on fixtures. Before
  go-live run `npm run csp:verify -- --env-file .env.production --deployed <host config>`,
  and after it `npm run csp:verify -- --url https://<frontend>/` (external gate; see "A build
  has no default configuration" above). A host that rewrites `index.html` or strips the
  `<meta>` *and* sends no header would remove the policy; the page-side check would remain.
- **Other fetches of API-supplied URLs** (`fetch`, navigation, `window.open`) are governed by
  §12 (`safeUrl`), not by this policy. No `connect-src`, `script-src` or `default-src` is
  declared.
- **Third parties the application chose** — OpenStreetMap tiles, Google Fonts — still see
  the viewer's IP address. They are not attacker-selectable.
