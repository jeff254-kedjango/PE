# Security posture — Weespas + InSAR

This document records the security model for the two-product system: **Weespas** (the
identity + revenue plane) and **InSAR** (the subsidence risk-map plane). It exists because
InSAR makes life-safety claims about *specific buildings*, so the data it serves is both a
commercial asset and a liability surface — it has to be access-controlled, not just the UI.

Scope: this covers the cross-service trust boundary, the data API, and the controls shipped
to date. It is a living document — update it when a control changes.

---

## 1. Trust model & identity

- **One identity provider.** Weespas owns identity: phone-OTP / phone-or-email + password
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
  (the caller is not told which check failed). The offline checks are O(1): a signature check and a
  scope comparison. **After them every request is decided by the Weespas session authority** (§11.12):
  a revoked or signed-out session → 401; the authority unavailable → 503.
- **Inert when unconfigured — but fail-closed at boot in prod.** With no public key set, the
  data endpoints stay public (dev default, lets the dep deploy before keys exist). To stop a
  forgotten key env from *silently* re-exposing the dataset in prod, the app **refuses to
  start** when `INSAR_ENV=production` and no key is configured, or when the session authority is not
  configured (boot guard in `app/main.py` lifespan). So prod is either authenticated or down — never
  silently open.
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
  transaction, its log record. Since M3 (§11.12) it answers **200 `"revoked"`** only once that
  commit is known to have happened — the instant from which all three services refuse the device —
  and 503 otherwise (`revocation_not_recorded` / `revocation_outcome_unknown`). There is no 202 /
  "pending" state any more. Repeats are safe; `GET /me/sessions/{id}/revocation` reads the state.
  The account epoch is NOT touched, so the account's other devices stay signed in. Logout also
  revokes the device's own session (best-effort).
- **Downstream.** *Superseded by §11.12:* commerce and InSAR no longer read Redis markers; they
  ask the session authority on every request.
- **InSAR endpoints on Weespas** (`/insar/verify`, `/insar/shops/near`, `/insar/contact`,
  `/insar/contact/stream`, `POST /insar-telemetry/event`) check the account, epoch and session in
  the database before anything else (`require_insar_telemetry_principal`); a live contact stream is
  re-decided before every data frame (§11.12).
- **Account-wide revocation unchanged:** phone change, password change and "sign out other
  devices" bump the epoch as before; the caller keeps its session (fresh token, same `sid`) and the
  account's other sessions are marked ended.

### 11.11 Durable revocation propagation and store recovery (added 2026-11-04) — RETIRED by §11.12

Until M3, commerce and InSAR authorized from a Redis copy of session state (`pe:auth_session:*`,
`pe:auth_epoch:*`, gated on `pe:auth_store:checkpoint`) that a transactional outbox and a worker
kept up to date. That design bounded the revocation window but could not close it: a revocation
committed in PostgreSQL could still be accepted downstream while its event was pending, and a
restored snapshot younger than the checkpoint TTL could re-authorize a revoked session until the
worker's next cycle. M3 removes Redis from every authorization decision (§11.12). What remains:
`auth_revocation_events` as a revocation log (rows written already "published"), the retired
tables `auth_store_state` / `auth_revocation_workers` (kept, unmapped, fenced by a trigger), and
`python -m PE.weespas.workers.revocation_worker`, which now only retires the checkpoint and exits.
The `/health/revocation` route answers the same as `/health/authority`.

### 11.12 Authoritative session authorization — revocation in force at commit, everywhere (M3, added 2026-11-05)

Supersedes the downstream-enforcement parts of §11.8, §11.10 and all of §11.11.

#### The guarantee

> Once a device revocation (`auth_sessions.revoked_at` set) or an account-wide revocation
> (`users.auth_epoch` advanced) has **committed** on the Weespas PostgreSQL primary, every protected
> authorization decision on Weespas, commerce and InSAR whose authoritative read starts after that
> commit refuses the session — whatever Redis holds (stale markers, a restored snapshot, nothing,
> or no Redis at all), with no worker running, across restarts. If the decision cannot be taken,
> the request is refused (503), never admitted.

#### Architecture

- **One authority.** `weespas/services/session_authority.py::decide` is the only thing that
  authorizes a session. It is ONE SQL statement — `users` LEFT JOIN `auth_sessions` by primary key —
  on the primary, under READ COMMITTED. It accepts only if the account exists, is active and
  phone-verified, the token's `ae` equals `users.auth_epoch`, and the token's `sid` names a
  session of that account with `revoked_at IS NULL` (or, for a session-less legacy token, the
  `LEGACY_SESSIONLESS_TOKENS_UNTIL` window is open). Nothing caches its answer, anywhere.
- **Weespas' own routes** (`get_current_user`, `get_current_user_optional`, the telemetry routes via
  `require_insar_telemetry_principal`) call it in-process on the request's database session.
- **Commerce and InSAR** keep their offline checks (RS256 signature with the public key, `exp`,
  `sub`, audience scope), then on EVERY protected request call
  `POST /internal/auth/introspect` with the bearer and their own credential. The endpoint
  re-verifies the token, binds it to the caller's audience, runs `decide` on its own connection
  pool, and answers `{"active": true, sub, sid, ae, role}` or `{"active": false}`
  (`weespas/routers/internal_auth.py`; clients: `commerce/services/session_authority.py`,
  `InSAR-Final-main/backend/app/session_authority.py`).
- **Where the authority runs.** The main Weespas app serves `/internal/auth/*`. For production,
  run it as its own process too: `uvicorn PE.weespas.authority_app:app` on an internal address,
  with `--workers N`. It uses the same router, decision and database, without the browser
  middleware stack (analytics session, security headers, CORS). That stack is about a third of a
  decision's latency on the main app, and running separately means browser load and downstream
  authorization load no longer share an event loop and threadpool. Point
  `WEESPAS_AUTHORITY_URL` / `INSAR_WEESPAS_URL` at it.
- **Redis is not in any authorization decision.** The Redis keys of the pre-M3 design
  (`pe:auth_session:*`, `pe:auth_epoch:*`, `pe:auth_store:checkpoint`) are not read by any M3
  service. The checkpoint is actively *retired* so that an un-upgraded instance fails closed (see
  Rollout).

**Alternatives considered.**

| Option | Why not chosen |
|---|---|
| Keep Redis markers, shorten TTLs / poll faster (the M2 design, tuned) | Only shrinks the window. Positive state in a copy can always be stale: a pending delivery, a restored snapshot. |
| Commerce / InSAR read Weespas' PostgreSQL directly (a read-only role or a `SECURITY DEFINER` function) | Also authoritative, and saves one HTTP hop (~1–2 ms locally). But it hands database credentials to InSAR, the most exposed service; couples both services to Weespas' schema and migrations; and duplicates the decision logic in three codebases. |
| Positive-result cache with a version fence | Validating a cached "yes" needs an authoritative read per request, so the cache saves nothing. Without that read it is the M2 window again. |
| **Authoritative introspection (chosen)** | One decision implementation, one trust boundary (Weespas owns identity data). Per-caller credentials with audience binding. No positive state outside the primary. Costs an HTTP round trip plus one PK query per downstream request (measured below). |

#### Consistency model and the linearization point

- **Linearization point:** the COMMIT of the revoking transaction on the primary. A device sign-out
  is `UPDATE auth_sessions SET revoked_at = now()` plus its log row in one transaction. An
  account-wide sign-out (phone change, password change, "sign out other devices") advances
  `auth_epoch` and ends the other sessions in one transaction.
- **Why one statement matters:** PostgreSQL READ COMMITTED takes each statement's snapshot when the
  statement starts, so the snapshot contains every transaction committed before then. A decision
  is a single statement. So a decision that starts after the commit sees the revocation and
  refuses, and one that started before it is ordered before the revocation.
- **No resurrection.** Revocations are permanent and the database enforces it (triggers,
  `models/auth_invariants.py`, migration `d7e8f9a0b1c2`): `revoked_at` can never be cleared or
  moved, a session never changes `id` / `user_id`, and `auth_epoch` never decreases. Sign-in always
  creates a NEW session. Minting a downstream token writes nothing that any decision trusts: a
  token is only a pointer to (sub, sid, ae), decided at each use.
- **Proven, not assumed:** `tests/postgres/test_authority_concurrency.py` observes the point
  directly. With the revoking transaction open (row updated, uncommitted), decisions still accept
  and do not block (MVCC). The first decision after COMMIT refuses. In a stress run, no decision
  that started after `revoke()` returned ever accepted.

#### What a successful revocation response means

- `DELETE /me/sessions/{id}` → **200 `{"status":"revoked"}`** only once the commit is KNOWN to have
  happened. From that instant every service refuses the device. There is nothing to propagate, so
  there is no 202 / "pending" state. `propagation: "complete"` is still sent for older clients.
- A commit that raises is not assumed to have failed: the row is re-read on a fresh connection.
  The answer is then 200 (it did commit), **503 `revocation_not_recorded`** (it did not: nothing
  changed), or **503 `revocation_outcome_unknown`** (it could not be read; retrying is safe).
- `DELETE /me/sessions`, `POST /auth/change-password` and `POST /me/phone/confirm` work the same
  way: a fresh token only after a known commit, 503 otherwise.
- Repeat-safe: a retry never revokes twice, never reactivates anything, and returns the current
  state. The web app removes a device from the list only on a 200 `"revoked"`. After
  `revocation_outcome_unknown` it re-reads `GET /me/sessions/{id}/revocation` and reports what the
  server says.

#### In-flight requests and residual risk

A request whose decision was taken **before** the commit is in flight. What it can still do:

- **Ordinary reads and writes** complete with the authority they had. The exposure is the
  remaining handler time, typically milliseconds.
- **Credential changes are fenced.** Change password, phone / email change confirm, and "sign out
  other devices" re-decide the caller's session inside their own transaction, under row locks
  (`session_authority.fence`). A revocation that committed meanwhile makes them fail with 401 and
  change nothing; one that arrives later waits for them. Example: an owner signs out a stolen
  device while its change-password is in flight. The password is changed only if that commit came
  first. Two devices pressing "sign out other devices" at once are serialized: exactly one wins.
- **Open SSE streams** (`/insar/contact/stream`, the only long-lived connection in the three
  services) re-decide the session before EVERY data frame, and at least every heartbeat while idle.
  No event is delivered after the revocation commits. A decision that cannot be taken ends the
  stream.
- **Background work queued by an earlier request** runs after the request: OTP SMS delivery,
  listing-verification tasks, metering events, InSAR rebuild triggers. It runs under the
  authorization of the request that queued it. None of it grants access, discloses data to the
  revoked device, or moves money. M-Pesa STK pushes and reveal-quota spends are synchronous in
  their request.
- **Weespas → commerce S2S reads** (`/insar/shops/near`, `/insar/contact`) carry the caller's own
  `sid` / `ae`, so commerce decides them like the user's own requests.
- **Pre-M3 instances during a rollout:** see Rollout. An un-upgraded commerce / InSAR instance is
  fenced (503 for everyone). It could still accept again only if someone restored a Redis
  snapshot whose checkpoint is unexpired (≤ 30 s of the pre-M3 TTL), and only until the next
  fence.

#### Trust boundary and credentials

- `COMMERCE_INTROSPECTION_SECRET`, `INSAR_INTROSPECTION_SECRET` and `TWIN_INTROSPECTION_SECRET` (Weespas) are
  pairwise distinct, ≥ 32 characters in production (boot fails otherwise), and compared in constant time. The
  twin API (M5.2) is the third caller: its web client is the InSAR client, so it may introspect only
  `insar_telemetry` tokens (`weespas/routers/internal_auth.py`). The secret
  identifies the caller, which may introspect only its own audience's tokens. A compromised InSAR
  can neither validate commerce tokens through it nor mint anything: Weespas re-verifies the
  signature and only answers about tokens it signed.
- `/internal/` is outside `/api/v1`, skipped by the analytics middleware, and refused at the
  gateway (`deploy/insar-gateway.conf`). The secret is the control; network isolation is defence in
  depth.
- **Role freshness (commerce):** the authority returns the account's current role. A role claim
  the account no longer holds is downgraded to `user` (a demoted staff token loses staff routes at
  once).
- Unchanged: RS256 verification and the audience checks in each service, the HS256/RS256
  algorithm-confusion defences, the scope guards, and the denylist on commerce money routes.
  Commerce's heartbeat optional identity now uses the same verifier plus authority. Before M3 it
  checked no audience, so an InSAR token passed as a commerce identity.

#### Fail-closed behaviour

| Condition | Weespas protected | commerce / InSAR protected | Public routes, `/health` |
|---|---|---|---|
| Revoked / unknown / other account's session, epoch moved | 401 `session_revoked` | 401 | unaffected |
| Weespas DB down or unreachable (refused or silently dropped), pool exhausted, statement timeout, lock on `users` / `auth_sessions` | 503 `authorization_unavailable`, in bounded time | 503 | unaffected |
| DSN points at a hot standby | 503 (connection refused at connect) | 503 | unaffected |
| Weespas down / frozen / network timeout | — | 503 within the read timeout (1.5 s) | unaffected |
| Authority answer malformed, about another sid, or 401 to the caller | — | 503 | unaffected |
| Primary vanishes with connections ESTABLISHED (host crash, VM freeze, partition, failover) | 503 within ~5–8 s (TCP keepalives + `tcp_user_timeout`) | 503 (the authority pool errors within ~2–4 s) | unaffected |
| A route that queries the database directly (sign-in, sign-up, profile writes) while it is unreachable | 503 `service_unavailable` + `Retry-After` | commerce: 503 + `Retry-After` | unaffected |
| Worker over its admission bound (overload) | 503 `overloaded` + `Retry-After: 1`, at once | 503 (commerce / InSAR's own bound, or the authority's, which they turn into their fail-closed 503) | `/health*` never shed |
| Redis down, flushed, restored from any snapshot | **no effect** | **no effect** | unaffected |
| Optional-auth routes with a token that cannot be decided | 503 (not silently anonymous) | commerce heartbeat: anonymous (no identity granted) | — |

Bounds (Weespas): `AUTHORITY_DB_POOL_SIZE` 20, `AUTHORITY_DB_MAX_OVERFLOW` 0 (a fixed-size pool:
an overflow connection is closed on return, so a pool smaller than the load reconnects on every
request beyond it),
`AUTHORITY_DB_POOL_TIMEOUT_S` 1.0, `AUTHORITY_DB_CONNECT_TIMEOUT_S` 2.0,
`AUTHORITY_DB_STATEMENT_TIMEOUT_MS` 1500, `DB_POOL_TIMEOUT_S` 30 (request pool, unchanged default).

Weespas' own routes decide on the **request pool**, after the analytics session middleware has
written its row on the same pool. Both are bounded:
- `DB_CONNECT_TIMEOUT_S` 2.0 is the request pool's connect bound. Without it, a primary whose host
  stops answering blocks each connection attempt for the kernel's SYN retries (about 130 s on
  Linux). That happens when the host is down, the network is partitioned, or a firewall drops
  packets. WSL2's mirrored networking does the same to a stopped local PostgreSQL. `/auth/me` then
  hangs instead of answering 503, and each hung request holds a threadpool thread (2026-11-05,
  found by the E2E).
- The decision statement runs under `AUTHORITY_DB_STATEMENT_TIMEOUT_MS`, set transaction-locally
  just for that statement and then restored (`session_authority.decide`). The request's other
  queries keep the default, and the deliberate row-lock waits of `session_authority.fence` are
  unchanged.
- The analytics write is bounded at 1 s and skipped on failure. Its FK to `users` is blocked by an
  `ACCESS EXCLUSIVE` lock, for example from DDL.

Worst case while the primary is unreachable: a Weespas request makes two connection attempts,
about 4 s, and then answers 503. Under a lock it takes about 2.5 s. The E2E asserts these bounds
(< 6 s), and `tests/postgres/test_request_pool_bounds.py` covers them. That test uses a primary
that accepts TCP and never answers, and it fails on the pre-fix code.

**Established connections** (2026-11-05, launch-readiness milestone). A primary that vanishes
without a reset leaves a query in flight waiting for TCP retransmission to give up, about 15
minutes on Linux, and `statement_timeout` cannot help because the server enforcing it is gone.
Every pool of Weespas and commerce therefore sets TCP keepalives and libpq's `tcp_user_timeout`:
`DB_TCP_USER_TIMEOUT_MS` 5000 (request pool), `AUTHORITY_DB_TCP_USER_TIMEOUT_MS` 2000 (authority
pool), and commerce's `DB_TCP_USER_TIMEOUT_MS` 5000 (commerce also gained a `DB_CONNECT_TIMEOUT_S`;
it had none). Both settings are needed: `tcp_user_timeout` catches a query sent into the void, and
keepalives catch the void opening while the answer is awaited. A live server acknowledges both even
during a long query, so neither cuts a slow query short. `dev/e2e/db_partition_check.py` drops 100 %
of the packets on established connections, in a network namespace, for the services' real engine
factories. It measured: before, blocked > 45 s in every case; after, an error in 2–8 s.

**Decisions run in autocommit.** The authority pool is `isolation_level="AUTOCOMMIT"`. A decision
is one read-only `SELECT`; in autocommit that statement is its own transaction, with its snapshot
taken when it starts. That is exactly the property the linearization point relies on, unchanged.
What it removes is psycopg2's `BEGIN` and the closing `ROLLBACK`: a warm decision went from four
round trips to two (pre-ping, decision). `tests/postgres/test_authority_engine.py` proves the
linearization point, account-wide revocation and an 8-thread stress test on this exact engine. It
reads PostgreSQL's own statement log to show that no `BEGIN` or `ROLLBACK` is sent. The one write
the operator tool did through this pool (`revocation_status --cleanup-days`) now uses the request
pool.

Callers (commerce / InSAR): connect 0.5 s, read `SESSION_AUTHORITY_TIMEOUT_S` /
`INSAR_SESSION_AUTHORITY_TIMEOUT_S` 1.5 s. Each request thread has its own HTTP client with one
keep-alive connection. One shared client's pool lock, plus a `select()` over every pooled
connection on each request, had become the largest single cost of the call under concurrency.
They retry at most once, and only for a connection that was dead before the request reached
Weespas.

**Admission control** (`ADMISSION_MAX_INFLIGHT` 12 per worker, `AUTHORITY_ADMISSION_MAX_INFLIGHT`
64, `ADMISSION_MAX_WAIT_MS` 250; commerce's own settings, InSAR's `INSAR_ADMISSION_*`; 0 = off).
Beyond the bound, a request is answered 503 + `Retry-After` at once instead of queueing past every
client's timeout. A refused request has done nothing — no token check, no decision, no database —
so shedding can never admit. It exists because, without it, overload is a congestion collapse: at
1.45× the dev host's saturation throughput only ~12 % of requests were still served (dev/bench/RESULTS.md).

#### Replicas

Authorization never reads a replica. There is no setting that points the authority elsewhere than
`DATABASE_URL`, and every new connection of both Weespas pools runs `pg_is_in_recovery()`: a
standby is refused at connect (503). `tests/postgres/test_authority_failures.py` builds a real
streaming replica and pauses its replay. The standby then still shows a revoked session as active,
the authority refuses to decide on it, and the primary refuses the session.

#### Cross-service coverage matrix

Every protected route reaches the authority through exactly one dependency. This is checked on the
real route tables, not by hand: `weespas/tests/test_authority_coverage.py` (92 required, 5 optional,
5 telemetry, 3 service-to-service, 23 public), `commerce/tests/test_authority_coverage.py`
(64 required, 1 optional, 2 public) and `InSAR-Final-main/backend/tests/test_authority_coverage.py`
(all 6 data routes). Each test fails if a route is neither authorized nor explicitly listed as
public.

| Service | Routes | Dependency → authority | Revocation tests |
|---|---|---|---|
| Weespas | every route behind `get_current_user` / `require_role(...)` (`require_agent` / `_staff` / `_admin` / `_certifier`): auth/me, change-password, me/\*, sessions, billing checkout, reveal, favorites, dismissals, saved searches, notifications, policy/me, properties write, media, admin/\*, staff/\*, analytics/\*, structural-flags, flag-reviews, role-applications, commerce/insar session-token, insar listing confirm/candidates | `get_current_user` → `session_authority.decide` (in-process) | `test_device_sessions.py`, `test_session_revocation.py`, `test_auth_flows.py`, postgres suites, e2e |
| Weespas | optional identity: GET /properties, /properties/shorts, /properties/{id}, /insar/listing/{id}/risk, POST /metering/event | `get_current_user_optional` → `decide` (revoked → anonymous; undecidable → 503) | `test_session_revocation.py`, `test_device_sessions.py` |
| Weespas | InSAR SPA token: /insar/verify, /insar/shops/near, /insar/contact, /insar/contact/stream (SSE, re-decided per frame), POST /insar-telemetry/event | `require_insar_telemetry_principal` → `decide` | `test_device_sessions.py` (all five, incl. no side effect when refused), e2e |
| Weespas | S2S: POST /commerce/users/lookup | `X-Service-Secret` (commerce's lookup secret), no user session | unchanged (`test_users_lookup_bridge.py`) |
| Weespas | S2S: POST /internal/auth/introspect, GET /internal/auth/health | per-caller `X-Service-Secret` plus audience binding | `test_internal_auth.py` |
| commerce | every route behind `get_current_principal`, `require_scope("create:trades")`, `require_staff`, `require_settlement_principal` (64 routes: feed, search, trending, engagement, orders, receipts, reviews, sellers, shops, boosts, admin caps, weesstock, ranking, shop views) | offline RS256 + audience → `session_authority.check` (HTTP) | `test_session_authority.py`, e2e |
| commerce | POST /shops/{id}/heartbeat (optional identity) | same verifier + authority; any failure → anonymous | `test_session_authority.py` |
| InSAR | GET /aois, /aoi/{code}/bundle (incl. 304 revalidation), /buildings, /buildings/at-date, /buildings/{id}/timeseries, /risk-summary | `rate_limit` → `require_telemetry_token` → `session_authority.is_active` (HTTP) | `test_session_revocation.py` (every route; trailing-slash aliases and other methods too), e2e |

**Intentionally public:** `/health` on every service (liveness; no tokens, no user data), the
Weespas sign-up / sign-in / OTP routes (before any session exists), public listings / agents /
categories, `/billing/tiers`, `POST /contact`, `POST /sessions/geo` (analytics cookie only, no
identity), the M-Pesa callback (body trusted only as a lookup key, outcome re-queried at Daraja),
`/uploads/*`, and the OpenAPI docs. **InSAR control API** (`scripts/pipeline/control_api.py`,
:8001) is operator-only, behind `X-Admin-Token`, which is now compared in constant time. Two
findings there were noted and NOT changed in this milestone: `GET /admin/refresh/{task_id}` is
public, and its `/health` echoes the Celery broker URL.

#### Rollout (no window during a partial deployment)

The danger is an old (pre-M3) commerce / InSAR instance still honouring Redis markers. The
migration makes that impossible to rely on:

1. **`alembic upgrade head`** (`d7e8f9a0b1c2`): installs the invariant triggers, marks pending
   outbox rows published, clears `auth_store_state.incarnation`, and installs a trigger that
   REFUSES every write to `auth_store_state`. From this moment no pre-M3 Weespas worker can ever
   vouch for the Redis store again: its recovery write is refused and its recovery deletes the
   checkpoint first. `tests/postgres/test_migration_upgrade.py` runs the real M2 worker and the real
   M2 commerce decision code (from `git archive 5653671`) against the migrated database.
2. **`python -m PE.weespas.scripts.revocation_status --fence-legacy-store`**: deletes the
   checkpoint that is live right now. Any pre-M3 commerce / InSAR instance then answers 503 to
   every token: fail closed. New Weespas processes also do this at startup
   (`LEGACY_STORE_FENCE_ON_STARTUP`, default on).
3. **Deploy Weespas** (all instances), plus the dedicated authority process
   (`PE.weespas.authority_app`, internal address, same environment). Set
   `COMMERCE_INTROSPECTION_SECRET` and `INSAR_INTROSPECTION_SECRET`. Check
   `GET /health/authority` on the API and `GET /health` on the authority process → 200.
4. **Deploy commerce and InSAR** with `WEESPAS_AUTHORITY_URL` (or `WEESPAS_URL`) and
   `WEESPAS_INTROSPECTION_SECRET`, and `INSAR_WEESPAS_URL` and `INSAR_WEESPAS_INTROSPECTION_SECRET`.
   Production refuses to start without them. Each instance's `/health` reports
   `"authorization": "session_authority"` (a pre-M3 instance does not), and `/health/authority`
   → 200.
5. Remove retired settings: `REVOCATION_WORKER_*`, `AUTH_STORE_*`, `COMMERCE_AUTH_EPOCH_REDIS_URL`,
   `COMMERCE_/INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL`, `INSAR_AUTH_EPOCH_REDIS_URL`. They are
   accepted and ignored, with a startup warning, so an old `.env` still boots. Remove any standalone
   `revocation_worker` process: it now only fences and exits 0.

**During steps 1–4:**
- Pre-M3 commerce / InSAR instances refuse every authenticated request (503). That is safe but an
  outage of those routes until they are upgraded, so keep steps 2–4 short.
- M3 commerce / InSAR enforce the guarantee as soon as they start.
- Pre-M3 Weespas instances still running keep enforcing revocations for their own routes (database)
  and cannot re-enable old downstream instances.

**Minimum versions:** commerce and InSAR at M3 require Weespas at M3 (the introspection endpoint).
Before then they answer 503: deploy Weespas first.

**Rollback:** `alembic downgrade c5d6e7f8a9b0` removes the triggers and the fence. The pre-M3 code
then rebuilds its store from the database on its first worker cycle. Rolling back re-opens the
pre-M3 bounded windows (§11.11).

**Residual during rollout:** if an operator restores a Redis snapshot that contains a still-valid
pre-M3 checkpoint while a pre-M3 instance is serving, that instance trusts the snapshot. It does so
until the checkpoint expires (its pre-M3 TTL, 30 s by default) or the next fence. In that window it
**accepts revoked sessions**. M3 instances are never affected.

**A pre-M3 commerce / InSAR instance cannot safely remain in production traffic.** The fence is a
one-off deletion, not a standing control: the next restore re-opens the residual. Operator
procedure:
- Find un-upgraded instances: their `/health` lacks `"authorization": "session_authority"`.
- Drain them from the load balancer, or upgrade them, as part of step 4.
- Do not restore a Redis snapshot while any of them is serving.
- Finish with `revocation_status` (exit 0, `legacy_store_checkpoint: absent`). Exit 1 / `PRESENT`
  means something re-created the checkpoint: fence again and find the instance.

`dev/e2e/downstream_revocation_e2e.py --with-m2` demonstrates each step: the M2 instance accepting
a revoked session after a restore, `revocation_status` detecting it, the fence, a second restore
re-opening it, a Weespas restart fencing again, and M3 unaffected throughout.

#### Startup and multiple workers

Every worker of every instance runs the startup schema work (`create_tables()`) at once —
`uvicorn --workers N`, a rolling deploy. Concurrently, `create_all` races on PostgreSQL's catalog
when a table is missing (a fresh database, a release that adds one); the losing worker exits with
"Application startup failed", nothing restarts it, and the instance silently serves on fewer
workers while `/health` stays green. Both Weespas and commerce now serialize it with a
session-level advisory lock (bounded by `lock_timeout` 120 s); the rest then find the schema in
place. Check after a deploy that every instance runs its configured number of workers.

#### Monitoring and runbook

- **Probes:**
  - Weespas `GET /health/authority`, and `/health/revocation` for old probes: 200 when a decision
    can be taken on the primary (`database`, `primary`, `isolation`).
  - commerce / InSAR `GET /health/authority`: 200 when Weespas answers. The body includes decision
    counters (`decisions`, `active`, `inactive`, `unavailable`).
  - `/health` stays a pure liveness check everywhere.
- **Alert on:**
  - `/health/authority` 503 on any service: every authenticated request there is being refused.
  - A rising `unavailable` counter.
  - `session_authority.unavailable` warnings (commerce / InSAR, with the reason).
  - `session_authority.unavailable` / `fence_unavailable` errors (Weespas).
  - `legacy_store.checkpoint_removed` after the rollout (something re-created it: a pre-M3 process
    is alive).
  - `revocation_status` exit code 1.
- **Is this session refused everywhere?**
  `python -m PE.weespas.scripts.revocation_status --sid <id>` reports `refused_everywhere`.
  Revoked in the database means refused by all three; there is no copy that could disagree.
- **Authority unavailable.** Check the primary: is it reachable, and is the pool sized for the
  downstream concurrency (`AUTHORITY_DB_POOL_SIZE`)? Check slow statements, lock contention on
  `users` / `auth_sessions`, and that `DATABASE_URL` reaches the primary. Do NOT disable the
  authority to "restore service": `SESSION_AUTHORITY_MODE=disabled` / `INSAR_SESSION_AUTHORITY=disabled`
  are refused in production by design.
- **Redis incidents** need no auth action. Restoring any snapshot is safe for M3 services.
- **Troubleshooting a 503 on commerce / InSAR with Weespas healthy:**
  - wrong or missing secret: Weespas logs a 401 to the caller, and the caller logs `status 401`;
  - wrong `WEESPAS_AUTHORITY_URL` / `INSAR_WEESPAS_URL`: `ConnectError`;
  - or the gateway blocking `/internal/`: use the internal address, not the public host.

#### Tests and measurements

- Unit and real-HTTP tests: `weespas/tests/test_device_sessions.py`, `test_internal_auth.py`,
  `test_revocation_log.py`; `commerce/tests/test_session_authority.py`;
  `InSAR-Final-main/backend/tests/test_session_revocation.py`.
- Real PostgreSQL: `weespas/tests/postgres/test_authority_concurrency.py` (linearization point,
  stress, mint / sign-in / password / account-wide races), `test_authority_failures.py` (standby,
  timeouts, pool exhaustion, outage), `test_request_pool_bounds.py` (Weespas' own routes: a silent
  primary, locks, outage and recovery, on the request pool; TCP liveness read back from libpq),
  `test_authority_engine.py` (the linearization point, account-wide revocation and stress ON the
  production authority engine — autocommit — and its statement log), `test_migration_upgrade.py`
  (M2 → M3 with M2's own code).
- Failure shapes no unit test can make: `dev/e2e/db_partition_check.py` (a database vanishing
  under established connections, 100 % packet loss in a network namespace, every pool of Weespas
  and commerce) and `dev/e2e/concurrent_startup_check.py` (4 workers starting at once on a fresh
  database: before the fix 3 of 4 died in every trial, for both services).
- Cross-service with real processes: `dev/e2e/downstream_revocation_e2e.py [--with-m2]`. It covers:
  - an immediate pre-revocation snapshot restore;
  - Redis killed, then all three services restarted;
  - account-wide sign-out, phone change and password change;
  - the authority database stopped: every answer is 503 within a bound asserted on Weespas'
    own routes and on commerce / InSAR, readiness goes 503 and then 200, and the revoked session
    stays refused after recovery. Also Weespas frozen, and a lock-pressure test on all three;
  - mint races;
  - an SSE stream;
  - worker independence: a second Weespas instance and the dedicated authority process refuse a
    revocation made through another instance at once, with no revocation worker;
  - the M2 rollout: an un-upgraded instance accepting a revoked session, then detection, the
    fence, and why fencing alone is not enough.

  Only `--with-m2` is accepted; anything else is refused. `E2E_PORT_OFFSET` moves every port, and
  the run refuses to start on a port that is taken.
- Browser: `weespas-frontend/e2e/device-sessions.e2e.cjs`.
- Performance and capacity: `dev/bench/product_bench.py` (product journeys, capacity scenarios
  with revocation probes running throughout, failures under load) — the launch-readiness report
  is `dev/bench/RESULTS.md`; the M3 record (`auth_bench.py`) is kept there too.

**Measured cost** (one 8-vCPU WSL2 host shared by every service, both databases and the load
generator; ±20 % run to run):
- **Steady c16** (dedicated authority ×2): commerce `/me/saves` 120 → 75 rps (p50 128 → 204 ms),
  InSAR `/aois` 152 → 94 rps (p50 99 → 168 ms). Weespas' own routes are unchanged.
- **Database cost:** two Weespas transactions per downstream request (pool pre-ping plus the one
  decision SELECT). Before M3 this was one Redis MGET.
- **Where the comparison reverses:**
  - Weespas at c64: the baseline completes 0 requests (an existing event-loop deadlock, now fixed).
    M3 serves 50–54 rps.
  - Commerce / InSAR at c64: the baseline answers 91–100 % 503 (the deadlock starved the
    checkpoint). M3 serves 100 % 200.
  - Redis down: the baseline answers 100 % 503 on commerce / InSAR. M3 is unaffected.
- **One authority process** sustains about 140 decisions/s at c16 here; two processes about 220.
  The authority is stateless, so add processes, and run it with `uvicorn[standard]`, for more
  capacity.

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
- **Downstream revocation** is enforced by the session authority (§11.12), not by Redis; the
  windows the pre-M3 design left (pending delivery, young snapshot restore) are closed. The
  residual behaviours that remain are listed in §11.12 ("In-flight requests and residual risk").
- **Session-less legacy tokens** (minted before §11.10) cannot be revoked one device at a time.
  They are refused unless the transition window is configured (`LEGACY_SESSIONLESS_TOKENS_UNTIL`
  on Weespas — since M3 it decides for commerce and InSAR too), and even then the account epoch
  still ends them. Deploy with the window set to deploy time + the longest token TTL (2 h) to
  avoid signing everyone out, or leave it unset to require one sign-in per device.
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

---

## 14. Database privilege separation, backups and monitoring (Production Readiness Baseline, added 2026-11-07)

**Database roles.** The database guards (§11.12 invariants on `auth_sessions` / `users.auth_epoch`, the
append-only `notification_audit` and `payment_ledger`) bind every role except the tables' owner. No
serving process owns anything any more: each database has a NOLOGIN owner (`weespas_owner`,
`commerce_owner`), a migrator that reaches it only by `SET ROLE` from migration jobs, and restricted
runtime roles — `weespas_app` (API), `weespas_worker` (Celery), `weespas_authority` (read-only session
authority), `commerce_app` — with DML only, no TRUNCATE / TRIGGER / REFERENCES, no CREATE anywhere, no
memberships, and no UPDATE / DELETE on the append-only tables (now including Commerce's `order_events`
and `receipts`). Default privileges carry the same grants to future objects. In production the services
refuse to start when their credential could own, create, alter or truncate, or assume the owner, when
the schema is not at the release's revision, or when a guard is missing or disabled. Alembic and the
Commerce schema tool refuse to fall back to the runtime credential. Model, procedures and rotation:
[`ops/README.md`](ops/README.md); proof: `weespas/tests/postgres/test_privilege_separation.py`,
`commerce/tests/test_privilege_separation_postgres.py`.

**The twin database** (M2 onwards; added to this section 2026-11-30) has its own role set
(`ops/db/privileges.py` `TWIN`, `ops/README.md` §1): NOLOGIN `twin_owner`, `twin_migrator` (SET ROLE only),
`twin_worker` (publication, ingestion, identity registration and the adjudication worker), read-only `twin_api`,
`twin_reviewer` (may only INSERT into `adjudication_request` and `restricted_access_audit`) and `twin_backup`. The
twin API refuses to start if its read credential can write or its review credential holds more than those two
INSERT grants. Its own controls — explicit `TWIN_ENV`, https to the session authority in production, an explicit
review grant (`TWIN_IDENTITY_REVIEW_GRANT`), audit events, per-process limits
(`TWIN_API_AUTH_FAILURES_PER_MINUTE`, `TWIN_API_DECISIONS_PER_MINUTE`, `TWIN_API_TRUSTED_PROXIES`) — are documented
in `twin/README.md` and `docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md`. Known gap, pinned by a
test and left for the owner (OD-12): `twin_api` can read dwelling rows directly; the API hides them, the database
does not (`twin/tests/test_database_privilege_boundary.py`). Since migration `0012` (2026-12-01) the **database**
refuses a real (non-simulated) dwelling record for every caller — the prohibition no longer rests on the application
alone, and a twin database without that trigger is reported as not ready; the read restriction itself is still the
open decision. Every actor's outcome on a dwelling record is in `docs/privacy/access-matrix.md` §1
(`twin/tests/test_dwelling_access_matrix.py`).

**Privacy.** The platform privacy and data-access policy, its requirement traceability, the access matrix and the
recommended retention schedule are in `docs/privacy/` (engineering direction since 2026-12-01; formal and legal
approval: OD-22). It is applied inside the existing milestones, and the controls this document describes are its
implementation where they exist; the traceability record names the gaps (for example: no general audit record in
Weespas, an unaudited administrator bypass of listing ownership, staff directory access without a job scope).

**Backups** are taken by a per-database backup role — member of no role (no longer `pg_read_all_data`,
which read every database of the cluster), explicit SELECT on its own database's tables, sequences and
large objects only, default privileges for future objects, BYPASSRLS so a dump is never silently
partial, no write / administrative / grant capability; `pg_backup` refuses to dump with any other
credential (ops/README.md §1.1; `weespas/tests/postgres/test_backup_credential.py`). They are encrypted
(GPG AES-256) before they reach the backup directory, checksummed, and restorable only into a
database that does not exist on a cluster that is not the source (`ops/backup/`). In each provisioned
database only the owner role may create large objects (any role could, by PostgreSQL default). **Logs** are JSON in production with request ids, and credentials
(bearer tokens, JWTs, URL passwords, `password/secret/token=` values) are redacted before output;
`/metrics` is off unless `METRICS_TOKEN` is set, then bearer-only, and blocked at the gateway.

Independent assessment status and scope: [`docs/production-readiness/SECURITY_ASSESSMENT_READINESS.md`](docs/production-readiness/SECURITY_ASSESSMENT_READINESS.md)
— **not yet performed**.

## 15. Documents an owner uploads to a listing: owner-chosen visibility (added 2026-12-02)

Policy: [`docs/privacy/README.md` §2.3](docs/privacy/README.md). Code: `weespas/routers/property_documents.py`,
`weespas/services/property_document_service.py`, `weespas/services/property_document_tasks.py`. Awaiting owner
review; the frontend screens are not built.

- **One access rule** (`can_access`) decides the list and the download: the owning agent always; anyone else only
  while the listing is active and the document is `public`, or `interested` and the caller is an interested user
  (signed in, and has saved the listing or holds an active location unlock). Role gives nothing: an administrator
  or staff member who is not the owner is an ordinary caller. A refusal is the 404 of a document that does not
  exist — a private document is not confirmed to exist.
- **Not under the public mount.** Files are written to `PRIVATE_DOCUMENT_DIR` (0700 / 0600), never under
  `UPLOAD_DIR`, which `/uploads` serves to everyone (§13). The application refuses to start, and every storage call
  refuses, when the private directory is the upload directory or inside it. Storage keys are generated
  (`<32 hex>.<ext>`) and matched against that pattern before they are joined to the directory; the client's file
  name is never used as a path. Type is checked twice (declared content type and magic bytes: PDF, PNG, JPEG, WebP),
  size while streaming (`property_document_max_bytes`).
- **No silent choice.** A write that sets or changes the visibility is applied only with the choice named and
  `acknowledged=true`; otherwise nothing is stored and the response (409 `confirmation_required`) carries the three
  choices with their consequences in plain language. `private` is the offered default.
- **History, not a flag.** Every upload, change of choice, withdrawal or reactivation of the listing and deletion is
  a row of `property_document_events` — append-only **in the database** since Alembic `b0c1d2e3f4a5`: a row trigger
  refuses UPDATE and DELETE, a statement trigger refuses TRUNCATE, and the API and worker roles hold neither UPDATE
  nor DELETE on it; both triggers are guards of the role model, so production start-up refuses a database without
  them (`ops/db/privileges.py`; `weespas/tests/postgres/test_property_document_events_guard.py`, as every runtime
  role). The one change a row can undergo is the clearing of its actor reference when that user account is erased.
  A document row with history cannot be deleted (nor its listing): the cascade is refused. Availability is computed from it; the
  retention job (`documents.retention_sweep`) deletes only a floor plan that the history shows was never retrievable
  by users in its first six months, re-reads the row and its history before deleting, and changes no choice.
- **What is returned to a non-owner:** id, kind, title, type, size, `public` | `interested`. Never the uploader, the
  original file name, the storage key or another document.
- **Known limits (tracked):** downloads are not individually audited; the history is append-only but the document
  row beside it (`uploaded_at`, `deleted_at`, which the availability calculation also reads) is an ordinary table the
  API and worker roles may update; the table owner and a superuser can remove a guard (as on `notification_audit`,
  `payment_ledger`); the Weespas service roles read the rows like
  every other Weespas table; backup / restore of the private directory is not integrated (`ops/README.md` §3.4);
  no malware scanning; the two reminder lead times (7 and 30 days) await the owner's confirmation (decision register
  OD-26 b). Who counts as "interested" is established: signed in and has saved the listing or holds an active
  location unlock for it.
- **Tests:** `weespas/tests/test_property_documents_*.py` (visibility × caller × listing state on both the list and
  the download; the static mount cannot serve the store; no personal data in non-owner responses) and, over real
  processes, the documents section of `dev/e2e/ws2_identity_e2e.py` (`ci/test-cross-service.sh release`).
