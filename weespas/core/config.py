from functools import lru_cache
from pathlib import Path
from typing import ClassVar, Optional

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from PE.weespas.core.media_policy import parse_media_origins


@lru_cache(maxsize=8)
def _read_pem_cached(path: str) -> str:
    """Read a PEM file once and cache by path. Empty/blank path or a missing file ⇒ ''
    (treated as 'not configured' by callers, never an exception at import/startup)."""
    if not path:
        return ""
    p = Path(path)
    if not p.is_file():
        return ""
    return p.read_text()


# Values shipped in weespas/.env.example and deploy/weespas.env.prod.example.
_PLACEHOLDER_SECRET_KEYS = frozenset({
    "change-me-to-a-long-random-string",
    "__set_a_long_random_secret__",
})
_MIN_SECRET_KEY_LEN = 32


class Settings(BaseSettings):
    # Required — no default on purpose. These used to ship as hard-coded
    # literals (a real DB password + a guessable JWT secret), which meant the
    # app ran with insecure credentials whenever `.env` was absent. They are
    # now mandatory env vars: the app fails fast at startup if either is
    # missing. Set both in `.env` (see `.env.example`). DATABASE_URL is the
    # full SQLAlchemy URL; SECRET_KEY signs JWTs — rotating it logs everyone out.
    database_url: str
    secret_key: str
    # ---- Database privilege separation (ops/README.md, ops/db/privileges.py) ----
    # What start-up does to the schema: "create" runs create_all (local stacks and tests: the
    # connecting role builds what is missing), "verify" changes NOTHING — it checks that the schema
    # is installed and migrated to this release, that the guard triggers are in force, and that the
    # connected role is a restricted RUNTIME role (owns nothing, cannot SET ROLE an owner, cannot
    # CREATE, TRUNCATE or alter the append-only tables) — and refuses to start otherwise. Empty =
    # "verify" when APP_ENV is production, "create" for development / test. "create" is refused
    # in production: schema changes are made by the migration process with its own credential
    # (python -m PE.weespas.scripts.db_migrate), never by the application at start-up.
    database_schema_startup: str = ""
    # The session authority's pool (core/database.py authority_engine). Empty = DATABASE_URL. In
    # the separated model the authority process connects as the read-only weespas_authority role.
    authority_database_url: str = ""
    # TLS of the database links (ops/db/connection_security.py; ops/README.md §1.3), applied to the
    # request pool, the authority pool and the workers. Production with a REMOTE database host
    # requires DATABASE_SSLMODE=verify-full and DATABASE_SSLROOTCERT=<CA file> (or sslmode= /
    # sslrootcert= in the URL); anything weaker is refused at start-up — never a silent unencrypted
    # or unverified fallback. A unix-socket / loopback link (development, co-located DB) needs neither.
    database_sslmode: str = ""
    database_sslrootcert: str = ""
    # ---- Monitoring (ops/README.md) ----
    # GET /metrics (Prometheus text) needs `Authorization: Bearer <METRICS_TOKEN>`; empty = the route
    # answers 404 (off). The gateway also refuses /metrics from the internet (deploy/insar-gateway.conf).
    metrics_token: str = ""
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    # Defaults to False (was True). `debug` no longer changes ANY authentication
    # behaviour: one-time codes are never returned in a response or written to a
    # log regardless of this flag (see services/otp_service.py). It is kept only as
    # a general-purpose switch so existing `.env` files that set it still parse.
    debug: bool = False

    # Deployment label: "production" (default), "development" or "test". The default
    # is the SAFE one, so an environment that forgets to set it gets production
    # behaviour. It gates the test-only SMS outbox and the SECRET_KEY strength check below.
    app_env: str = "production"

    # Africa's Talking SMS
    at_username: str = "sandbox"
    at_api_key: str | None = None
    # Empty in sandbox; set to your approved alphanumeric sender ID in prod
    # (e.g. "WEESPAS"). Passed through to africastalking.SMS.send when set.
    at_sender_id: str = ""

    # ---- One-time-code delivery ----
    # "africastalking" (default) sends real SMS when AT_API_KEY is set; with no key
    # the code is simply NOT delivered (and never logged). "test_outbox" appends the
    # message to SMS_TEST_OUTBOX_PATH instead of sending — for automated tests and
    # local development ONLY. The app REFUSES TO START with "test_outbox" unless
    # APP_ENV is "development" or "test", the outbox path is set, and COOKIE_SECURE
    # is off (see _validate_sms_provider) so it can never be enabled by accident on
    # a TLS deployment.
    sms_provider: str = "africastalking"
    sms_test_outbox_path: str = ""

    # ---- One-time codes: lifetime, attempt limits, send limits ----
    # All state lives in Redis (shared by every worker/instance), written atomically
    # by Lua. See services/otp_service.py for the full contract.
    otp_ttl_s: int = 300                 # a code is valid for 5 minutes, single-use
    # Wrong guesses allowed per phone/account inside the failure window, counted
    # ACROSS codes: requesting a new code never resets it. At the limit the active
    # code is destroyed and both verifying and requesting codes are refused until
    # the window expires.
    otp_max_failures: int = 5
    otp_failure_window_s: int = 900
    # Per destination phone: minimum gap between sends, and max sends per window.
    otp_send_cooldown_s: int = 60
    otp_send_max: int = 3
    otp_send_window_s: int = 900
    # Per client IP (secondary, best-effort — mobile carriers put many users behind
    # one address, so this is deliberately generous). 0 disables.
    otp_ip_send_max: int = 30
    otp_ip_send_window_s: int = 900
    # Per client IP: code VERIFICATIONS and password attempts per window. Bounds one
    # client spreading guesses across many phones/accounts (each of which has its own
    # small budget). 0 disables.
    auth_ip_attempt_max: int = 100
    auth_ip_attempt_window_s: int = 900
    # How long an unconfirmed sign-up is kept before the visitor must start again.
    registration_pending_ttl_s: int = 900
    # Wrong PASSWORD attempts per login identifier per window before a 429.
    # Secondary control (bcrypt is the primary); fails OPEN on a Redis error.
    login_max_failures: int = 10
    login_failure_window_s: int = 900
    # Number of trusted reverse proxies in front of the app. 0 (default) = use the
    # socket peer address and IGNORE X-Forwarded-For (a client can forge it). Set to
    # 1 behind the single nginx gateway in deploy/, so the limiter keys on the
    # address nginx appended rather than on anything the client sent.
    # Do NOT run uvicorn with --forwarded-allow-ips='*': that makes the "peer" itself
    # the left-most, client-supplied X-Forwarded-For entry.
    trusted_proxy_hops: int = 0

    # Analytics / GeoIP
    geoip_db_path: str = "data/GeoLite2-City.mmdb"
    analytics_cache_ttl: int = 300  # seconds

    # Session cookie hardening. `cookie_secure=True` forces the browser to
    # only send `weespas_session` over HTTPS — required in prod and for the
    # `SameSite=None` fallback that some embedded contexts need. Stays
    # False in dev so the cookie works on `http://localhost`. Set via env
    # var `COOKIE_SECURE=true` in production.
    #
    # Why this matters: without it, the per-visitor session cookie was
    # being silently dropped on HTTPS by some browser/edge configs. The
    # middleware then created a fresh `user_sessions` row on every request
    # (`last_seen_at == created_at`), so /analytics/engagement aggregated
    # to all-zero series. See `compute_engagement()` in analytics_service.py.
    cookie_secure: bool = False

    # Media origins: which hosts a client-supplied media URL (today: the profile
    # avatar on PATCH /auth/me) may point at. A stored image URL is loaded by every
    # browser that views it, so a client may only store a relative /uploads/... path
    # (what the upload endpoints return) or an absolute http(s) URL on one of these
    # origins. Comma-separated exact origins (scheme://host[:port]); EMPTY by
    # default — no CDN or object store is configured, so none is assumed. Keep it
    # equal to the frontend's VITE_MEDIA_ORIGINS (see core/media_policy.py). An
    # entry that is not a bare origin refuses to start rather than being ignored.
    media_origins: str = ""

    # CORS allow-list (browser origins permitted to call the API with credentials).
    # Comma-separated in .env (CORS_ORIGINS). Default = the local Vite dev ports so
    # dev is unchanged; in prod set CORS_ORIGINS to the real frontend origin(s) only.
    # See cors_origins_list for the parsed form used by main.py.
    cors_origins: str = (
        "http://localhost:5173,http://localhost:5174,http://localhost:5175,"
        "http://localhost:5176,http://localhost:3000,"
        "http://127.0.0.1:5173,http://127.0.0.1:5174,http://127.0.0.1:5175,"
        "http://127.0.0.1:5176,http://127.0.0.1:3000"
    )

    # Redis (shared cache)
    redis_url: str = "redis://localhost:6379/0"
    # The Redis that pre-M3 commerce / InSAR read session markers and the "store checkpoint"
    # from. Nothing authorizes from it any more (SECURITY.md §11.12); it is used only to RETIRE
    # that checkpoint (scripts/revocation_status.py --fence-legacy-store, and at startup), so an
    # un-upgraded commerce / InSAR instance refuses every token instead of trusting stale
    # markers. Empty = redis_url.
    auth_epoch_redis_url: str = ""
    legacy_store_fence_on_startup: bool = True
    # Tokens minted before per-device sessions existed carry no `sid` and cannot be revoked one
    # device at a time. They are accepted only while this ISO-8601 instant has not passed —
    # set it at deploy to (deploy time + the longest token TTL) so nobody is signed out by the
    # release; every legacy token has expired by then anyway. Empty (the default) = never
    # accepted. Account-wide revocation (auth_epoch) still ends them inside the window.
    # Applies to commerce / InSAR tokens too: the session authority decides for them.
    legacy_sessionless_tokens_until: str = ""

    # ---- Session authority (services/session_authority.py, SECURITY.md §11.12) ----
    # Every protected request on Weespas, commerce and InSAR is decided against auth_sessions /
    # users in THIS database's primary — Weespas' own routes in-process, commerce and InSAR
    # through POST /internal/auth/introspect. Each downstream service has its own credential,
    # sent as X-Service-Secret, and may introspect only tokens of its own audience. Blank = that
    # caller is refused (503 to it, so it fails closed). Set the same value on the peer:
    # commerce WEESPAS_INTROSPECTION_SECRET, InSAR INSAR_WEESPAS_INTROSPECTION_SECRET, the twin API
    # TWIN_WEESPAS_INTROSPECTION_SECRET (M5.2: it introspects the token of the twin web client — the InSAR
    # client — with a credential of its own, so the two services stay separately attributable and revocable).
    commerce_introspection_secret: str = ""
    insar_introspection_secret: str = ""
    twin_introspection_secret: str = ""
    # The authority's own connection pool (core/database.py authority_engine): separate from the
    # request pool, bounded waits, so a decision that cannot be made quickly is refused (503)
    # rather than queued. Fixed size by default: an overflow connection is CLOSED when returned,
    # so a pool smaller than the steady downstream concurrency reconnects (a new PostgreSQL
    # backend) on every request beyond it. Size it for the concurrent decisions it serves.
    authority_db_pool_size: int = 20
    authority_db_max_overflow: int = 0
    authority_db_pool_timeout_s: float = 1.0      # wait for a free connection, then 503
    authority_db_connect_timeout_s: float = 2.0   # TCP/handshake to PostgreSQL, then 503
    authority_db_statement_timeout_ms: int = 1500  # the decision query itself, then 503
    # The request pool's wait for a free connection (core/database.py engine). Weespas' own
    # routes decide authorization on this pool; past this wait they answer 503.
    db_pool_timeout_s: float = 30.0
    # The request pool's TCP/handshake bound to PostgreSQL. Without it a database host that
    # stops answering (host down, partition, a firewall dropping SYNs) blocks each connection
    # attempt for the kernel's SYN-retry budget (~130 s on Linux) — every Weespas request then
    # hangs instead of answering 503. libpq rounds to whole seconds, minimum 2.
    db_connect_timeout_s: float = 2.0
    # Liveness of ESTABLISHED connections (core/database.py _liveness_args). A primary that vanishes
    # without closing its sockets (host crash, VM freeze, network partition, a failover) sends no
    # reset: a query in flight then waits for TCP retransmission to give up — ~15 minutes on Linux —
    # and PostgreSQL's statement_timeout cannot help (the server enforcing it is gone). TCP
    # keepalives probe a connection that is waiting for an answer, and tcp_user_timeout drops it
    # when data or probes go unacknowledged this long: a vanished primary becomes an error (→ 503)
    # in seconds. A live server's kernel acknowledges both even during a long query, so neither
    # cuts a slow query short. Measured: blocked > 45 s without, ~3 s with (RESULTS.md).
    # Admission control (middleware/admission.py): at most this many requests in the application
    # per worker; one that cannot start within the wait is answered 503 + Retry-After at once,
    # instead of queueing past every client's timeout (congestion collapse — RESULTS.md). The
    # authority process gets its own bound (its decisions are short and I/O-bound). 0 = off.
    admission_max_inflight: int = 12
    authority_admission_max_inflight: int = 64
    admission_max_wait_ms: int = 250
    db_tcp_user_timeout_ms: int = 5000            # request pool
    authority_db_tcp_user_timeout_ms: int = 2000  # authority pool (its statements are ≤ 1.5 s)
    # ---- Retired (M3): accepted and IGNORED, so an existing .env still loads (unknown keys are
    # refused). Nothing reads them; startup logs a warning when one is set. Remove them.
    revocation_worker_enabled: Optional[str] = None
    revocation_worker_interval_s: Optional[str] = None
    revocation_lease_s: Optional[str] = None
    revocation_retry_base_s: Optional[str] = None
    revocation_retry_max_s: Optional[str] = None
    revocation_stuck_after_attempts: Optional[str] = None
    revocation_worker_stale_after_s: Optional[str] = None
    revocation_worker_max_backoff_s: Optional[str] = None
    auth_store_checkpoint_ttl_s: Optional[str] = None
    auth_store_max_pending_age_s: Optional[str] = None
    feed_cache_ttl: int = 300  # seconds — personalized feed cache TTL

    # Celery broker + backend. Split from app cache so a flood of analytics
    # results never starves the personalization-feed Redis. In dev they
    # default to the same instance on a different DB index.
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/1"

    # ---- Per-feature Celery flags ----
    # Flip these on one at a time in prod with a 15-min watch window so we
    # can roll back a single offload without redeploying. Each new task
    # path keeps the old synchronous fallback (see services/celery_helpers.py).
    celery_send_otp_enabled: bool = False         # Phase 1.1
    celery_log_search_enabled: bool = False       # Phase 1.2
    celery_record_view_enabled: bool = False      # Phase 1.3
    celery_session_geo_enabled: bool = False      # Phase 2.1
    celery_last_seen_enabled: bool = False        # Phase 2.3
    celery_beat_enabled: bool = False             # Phase 3 — toggles SWR read path
    celery_feed_warm_enabled: bool = False        # Phase 4

    # SWR (stale-while-revalidate) tuning — analytics blobs have an internal
    # `computed_at` stamp; if older than ttl × ratio, the read path triggers
    # a background refresh while still serving the stale value.
    analytics_swr_refresh_ratio: float = 0.5

    # ---- P4a: InSAR integration ----
    # Path to the InSAR read-only DuckDB (the building footprints + danger tiers the
    # resolver matches listings against). Empty ⇒ integration disabled: the resolver
    # returns "not monitored" for every listing rather than guessing. Read-only.
    insar_duckdb_path: str = ""
    # Max metres a listing point may sit outside a footprint and still resolve to it
    # (nearest-fallback radius). Beyond this ⇒ "not monitored", never a wrong match.
    insar_match_radius_m: float = 30.0
    # --- Disambiguating resolver (the "bad pin" problem) ---
    # Radius (m) in which ALL candidate footprints are gathered for attribute-aware
    # ranking. A dropped pin in dense areas sits near several buildings; we score every
    # footprint in this buffer rather than blindly taking the nearest.
    insar_buffer_radius_m: float = 15.0
    # Radius (m) over which a `land` listing's ground movement is estimated from
    # neighbouring monitored buildings (land has no footprint of its own to read).
    insar_land_aggregate_radius_m: float = 40.0
    # If the top-2 candidate scores are within this gap, the match is AMBIGUOUS →
    # needs_confirmation (the owner taps the right building) rather than an auto-snap.
    insar_ambiguity_score_gap: float = 0.15
    # Max candidates persisted/offered for confirmation per listing (UI shows 2-4).
    insar_max_candidates: int = 6
    # Directory the structural-flag exporter writes <aoi>.json into — the same dir
    # the InSAR build's fetch_structural_flags() reads. Empty ⇒ export disabled.
    insar_flags_export_dir: str = ""
    # InSAR pipeline control-API base URL (the Phase 3 control plane) + its admin
    # token. When both are set, recording a flag also fires a DEBOUNCED rebuild of
    # that AOI so the new flag reaches the score without a manual re-seed. Empty URL
    # ⇒ no auto-rebuild (export still happens; operator rebuilds when ready).
    insar_control_api_url: str = ""
    insar_admin_token: str = ""
    # Best-effort trigger timeout (seconds) — kept short; the rebuild is async on
    # the InSAR side, we only need the enqueue to be accepted.
    insar_control_timeout_s: float = 3.0

    # ---- Billing: M-Pesa STK Push (Daraja) ----
    # The listing-location access model (commercial_model.md). Billing is DISABLED
    # until consumer key + secret are set — then checkout/STK go live. In dev point
    # mpesa_base_url at the Daraja SANDBOX and use the sandbox shortcode/passkey.
    # NOTHING here is a real secret in the repo; set in .env (see .env.example).
    # "sandbox" or "production" — convenience label; when set it also picks the
    # right Daraja host so you don't have to set mpesa_base_url by hand.
    mpesa_env: str = "sandbox"
    mpesa_base_url: str = "https://sandbox.safaricom.co.ke"
    mpesa_consumer_key: str = ""
    mpesa_consumer_secret: str = ""
    mpesa_shortcode: str = ""            # Business ShortCode (sandbox test: 174379)
    mpesa_passkey: str = ""              # Lipa Na M-Pesa Online passkey
    # Public URL Safaricom POSTs the STK result to. In dev this is an ngrok/tunnel
    # URL ending in /api/v1/billing/mpesa/callback.
    mpesa_callback_url: str = ""
    mpesa_timeout_s: float = 30.0        # STK round-trip can be slow

    # Checkout rate-limit (billing_architecture.md §10) — a user must not be able
    # to machine-gun STK prompts (cost + abuse). Fixed window, O(1) in Redis, keyed
    # on user id. Fail-OPEN: a Redis outage degrades to no-throttle, never blocks a
    # paying user (auth is the real control). Generous defaults: a real buyer taps a
    # few times; only automation hits the cap.
    checkout_rate_max: int = 5           # max checkout attempts per window per user
    checkout_rate_window_s: int = 300    # window length in seconds (5 min)

    # M-Pesa callback IP allow-list (defense-in-depth, billing_architecture.md §10).
    # Comma-separated Safaricom callback IPs. DEFAULT EMPTY = no IP check (so the
    # Daraja sandbox and local dev keep working unchanged). When set in prod, a
    # callback from a non-listed IP is ignored but STILL answered 200 (a non-200
    # makes Safaricom retry-storm). The body is already trusted only as a lookup key.
    mpesa_callback_allowed_ips: str = ""

    # ---- §8: metering & company-detection policy engine ----
    # The commercial-likelihood SCORE crossing this triggers the SOFT gate (an upsell
    # to a business plan), never a block. Tunable lever; see commercial_model.md §7.2.
    company_score_threshold: float = 0.6
    # Rolling window (days) the score is computed over.
    company_score_window_days: int = 30
    # Commercial-action counts that map to a full "volume" / "breadth" signal (1.0).
    # A normal house-hunter is far below these; a portfolio sweep saturates them.
    company_volume_saturation: int = 50      # commercial actions in window → volume=1.0
    company_breadth_saturation: int = 4      # distinct AOIs swept → breadth=1.0
    company_export_saturation: int = 5       # CSV/report exports → export signal=1.0
    # Email domains that strongly indicate a corporate account (one signal among
    # several — never decisive alone). Comma-separated in .env; lower-cased here.
    company_email_domains: str = (
        "kcbgroup.com,equitybank.co.ke,equitygroupholdings.com,britam.com,"
        "jubileeinsurance.com,co-opbank.co.ke,absa.co.ke,ncbagroup.com"
    )

    # ---- InSAR integration bridge (telemetry identity + deep-link) ----
    # Where the public InSAR risk-map SPA is served. Used to build the deep-link
    # URL ("Risk Map" / "View on risk map") the Weespas frontend opens. Local dev
    # topology: the InSAR Vite dev server runs on 5173 and the Weespas FE on 5174
    # (both pinned in their vite.config.ts) — so this MUST point at 5173, not the
    # Weespas FE. Set INSAR_PUBLIC_URL in the environment if your port differs.
    insar_public_url: str = "http://localhost:5173"
    # Where InSAR sends an UNAUTHENTICATED visitor. InSAR is now free-but-login-required
    # (no anonymous access): on load it verifies its telemetry token against
    # GET /insar/verify, and on a miss redirects here so the user signs in on Weespas
    # and re-enters the map via the "Risk Map" link. This is the WEESPAS FE origin
    # (:5174 in local dev), NOT the InSAR FE — the sign-in page lives on Weespas. The
    # InSAR SPA reads this from its own VITE_WEESPAS_LOGIN_URL too; this server value
    # keeps the deep-link/redirect contract in one authoritative place. Carries
    # ?next=insar so login can bounce back.
    weespas_login_url: str = "http://localhost:5174/login"
    # TTL of the telemetry-scoped token handed to the InSAR frontend. Long enough
    # for a map session, short enough to bound a leaked-in-URL token (see
    # auth_service.create_insar_telemetry_token).
    insar_telemetry_token_ttl_min: int = 120
    # TTL of the commerce-scoped token handed to the frontend for the :8003 trading
    # service (see auth_service.create_commerce_token). Same posture as the telemetry TTL.
    commerce_token_ttl_min: int = 120
    # M11 / WP-C11: lifetime of the Commerce token Weespas mints SERVER-SIDE for one discovery request of the Twin
    # client (services/commerce_discovery_client.py; clamped to 10 … 300 s). It never leaves Weespas.
    commerce_discovery_token_ttl_s: int = 60
    # Development-only: the Twin's view of Commerce's simulated development placements (GET
    # /insar/discovery/dev/placements). Refused whatever this says unless APP_ENV is development / test.
    insar_discovery_dev_placements: bool = False
    # WP-C11 (2026-12-17): base URL of the Twin API (internal), asked SERVER-SIDE whether a building identity may
    # carry shops (services/twin_identity_client.py: GET {twin_api_url}/v1/assets/{wsp_id}, discovery_eligibility).
    # Empty ⇒ no identity can be verified and every building-linked discovery answer is WITHHELD (fail closed). Shared
    # name: any other server-side Twin read of Weespas uses this same setting (env TWIN_API_URL).
    twin_api_url: str = ""
    # Read timeout (seconds) of one such identity question; and the lifetime of the telemetry-scoped token Weespas
    # mints for it (clamped to 10 … 300 s). The token never leaves Weespas.
    twin_read_timeout_s: float = 3.0
    twin_identity_token_ttl_s: int = 60
    # Public base URL of the commerce service — returned alongside the session token so the
    # frontend knows where to talk. Override in prod.
    commerce_public_url: str = "http://localhost:8003"
    # Shared secret used by the commerce → weespas /commerce/users/lookup S2S bridge (§8
    # Chunk C+). Commerce sends the secret in an X-Service-Secret header; weespas checks it
    # constant-time. NOT used for any user-facing endpoint — only the one S2S surface.
    #
    # Blank ⇒ the bridge is DISABLED (weespas returns 503 on the endpoint). This is fail-closed:
    # a dev env without the secret configured must not silently accept a wrong-secret call.
    #
    # To enable, set the SAME value on both services: here as env COMMERCE_USERS_LOOKUP_SECRET,
    # and on commerce as env WEESPAS_USERS_LOOKUP_SECRET (each service's var is named for the
    # PEER it authenticates, which is why the two names differ). PE/dev/dev.env sets both from
    # one place in local dev.
    commerce_users_lookup_secret: str = ""
    # S2S read timeout (seconds) for the shops-on-map aggregator's call to commerce
    # (services.commerce_read_client). Kept short: the map must never hang or go dark on a
    # slow commerce — the aggregator degrades to no-shop-pins past this bound. Same posture
    # as insar_control_timeout_s.
    commerce_read_timeout_s: float = 3.0
    # Max building links pulled for one AOI's shops-on-map lookup (anti-O(n), S8). An AOI has
    # far fewer linked buildings than this; the cap is a hard backstop so a pathological AOI
    # can never build an unbounded S2S batch. Mirrors the commerce-side batch cap (200).
    commerce_shops_aoi_link_cap: int = 200
    # Fixed-window rate limit for the shops-on-map aggregator (GET /insar/shops/near), keyed by
    # the telemetry token's verified sub. Each call is a bounded 1:1 S2S amplifier into commerce;
    # this stops a single signed-in account looping it to pressure commerce. O(1) Redis, fail-open
    # on a Redis error (auth is the real control — a Redis blip must not blind the risk map).
    # max=0 disables the check entirely. Same discipline as checkout_rate_* (billing).
    shops_on_map_rate_max: int = 60          # max aggregator calls per window per sub
    shops_on_map_rate_window_s: int = 60     # window length in seconds (1 min)

    # ---- §8.1b pair-radiate: SSE contact bus (generic realtime rail) ----
    # The realtime downlink (GET /insar/contact/stream) and its uplink (POST /insar/contact) form
    # the §5 SSE + Redis Pub/Sub rail. Built generic on weespas (services/event_bus.py) so mobility
    # reuses it verbatim later. Pub/Sub is instance-global (works across the shared Redis), so the
    # async client reuses redis_url (db0) as the plain cache client does.
    #
    # SSE stream heartbeat cadence (seconds): a ``:keep-alive`` comment frame keeps intermediaries
    # (and the client's fetch reader) from timing out an idle connection. Must be well under any
    # proxy read timeout. 0 disables the heartbeat (tests).
    contact_sse_heartbeat_s: float = 20.0
    # Hard ceiling (seconds) on a single SSE connection before the server closes it and the client
    # reconnects. Bounds server-side fan-out state so a forgotten open tab can't hold a subscriber
    # slot forever (anti-resource-leak). Client transparently re-opens. 0 disables the cap.
    contact_sse_max_connection_s: float = 3600.0
    # Glow TTL (seconds) advertised to the frontend in the contact payload — the breath-then-fade
    # window after which a pin returns to the data ramp. No "contact ended" bookkeeping: a closed
    # tab simply never refreshes and the glow decays. Frontend clamps this defensively.
    contact_glow_ttl_s: int = 10
    # Per-sub fixed-window rate limit on POST /insar/contact. Each call resolves footprints + does
    # one Pub/Sub publish + one S2S shop_id→seller lookup, so it is a bounded amplifier — throttle
    # it per verified sub exactly like the shops-on-map aggregator (O(1) Redis, fail-open; auth is
    # the real control). max=0 disables. A pin-open is a human action, so the budget is generous.
    contact_rate_max: int = 120              # max contact POSTs per window per sub
    contact_rate_window_s: int = 60          # window length in seconds (1 min)
    # Hard cap on how many of the viewer's OWN footprints one contact resolves + returns (anti-O(n),
    # S8). A person owns a handful of buildings in any single AOI, so this is a backstop against a
    # pathological account, never a real truncation. Ordered by building_id so a bite is deterministic.
    contact_footprint_cap: int = 50

    # ---- Property documents (floor plans and other building documents) ----
    # models/property_document.py, services/property_document_service.py. The files are stored in
    # the PRIVATE directory named by the PRIVATE_DOCUMENT_DIR environment variable (default
    # "private_documents"), which must never be inside UPLOAD_DIR — the public /uploads mount.
    # ---- Media storage locations (core/media_storage.py resolves and documents them) ----
    # UPLOAD_DIR: the PUBLIC media root served at /uploads (property photos and videos, avatars,
    # trade / advertisement media). PRIVATE_DOCUMENT_DIR: the private document directory (never
    # served statically). Both are read from the process environment FIRST and, failing that, from
    # these fields — which is what lets weespas/.env set them. (Before they were declared here a
    # UPLOAD_DIR line in weespas/.env stopped the application from starting: "Extra inputs are not
    # permitted".) Unset ⇒ <weespas package>/uploads and <weespas package>/private_documents.
    upload_dir: Optional[str] = None
    private_document_dir: Optional[str] = None
    # Largest accepted document, enforced while the upload is streamed to disk.
    property_document_max_bytes: int = 20 * 1024 * 1024      # 20 MB
    # Most non-deleted documents one listing may hold.
    property_document_max_per_listing: int = 30
    # Reminder lead times of the daily retention sweep (services/property_document_tasks.py).
    # The owner specified the periods themselves — available for four months within the six
    # months after upload; a floor plan never made available is deleted after six months — but
    # NOT these two lead times: they are configurable defaults awaiting the owner's confirmation.
    # Warn the listing's owner this many days before the four-month expectation stops being reachable.
    property_document_availability_warning_days: int = 7
    # Warn the listing's owner this many days before a never-available floor plan is deleted.
    property_document_deletion_warning_days: int = 30

    # ---- InSAR telemetry token: RS256 signing (asymmetric trust) ----
    # The bridge/telemetry token is moving from HS256 (shared secret_key) to RS256 so the
    # InSAR read app can VERIFY tokens with a public key WITHOUT ever holding a secret that
    # could MINT one. Weespas keeps the private key (sign + verify); InSAR gets public only.
    # A breached InSAR can then verify access tokens but never forge a money (/reveal) or
    # PII (/policy/me) token. Access tokens stay HS256 (secret_key/algorithm above) — only
    # this one token type goes RS256.
    #
    # Empty private-key path ⇒ fall back to HS256 minting (lets the dual-verify rollout land
    # before keys are provisioned). Public-key path lets Weespas verify its OWN RS256 tokens.
    insar_jwt_private_key_path: str = ""
    insar_jwt_public_key_path: str = ""
    insar_jwt_algorithm: str = "RS256"
    # Post-cutover cleanup switch (rollout step 5). While the dual-verify window is open,
    # legacy HS256 telemetry tokens are still accepted so in-flight tokens aren't rejected.
    # Once a full token TTL has elapsed past the RS256 minter flip in prod, set this True to
    # REJECT any telemetry-scoped token that arrived via HS256 — pinning the telemetry path
    # to RS256 without touching access tokens (which legitimately stay HS256 and share the
    # decoder). Default False so nothing changes until you flip it (one env var, no deploy).
    insar_telemetry_require_rs256: bool = False

    @property
    def insar_jwt_private_key(self) -> str:
        """RSA private PEM for signing the InSAR telemetry token, or '' if not configured
        (⇒ HS256 fallback). Read once and memoized — the hot mint path must not touch disk."""
        return _read_pem_cached(self.insar_jwt_private_key_path)

    @property
    def insar_jwt_public_key(self) -> str:
        """RSA public PEM for verifying Weespas's own RS256 telemetry tokens, or '' if not
        configured. Memoized like the private key."""
        return _read_pem_cached(self.insar_jwt_public_key_path)

    @property
    def insar_jwt_rs256_enabled(self) -> bool:
        """True once a private key is provisioned — the minter then signs RS256 instead of
        HS256. Lets the dual-verify changes deploy inert until keys land (rollout step 1→3)."""
        return bool(self.insar_jwt_private_key)

    # ---- M7 security hardening: database identity assertions (ops/db/assertions.py) ----
    # PostgreSQL decides who a property-document transaction acts for from an RS256 assertion it verifies itself —
    # never from a custom setting the runtime credential could type. Each process signs with ITS OWN key (the
    # database knows the public halves: python -m PE.ops.db assertion-key-register):
    #   DB_ASSERTION_KEY_PATH / DB_ASSERTION_KID   this process's key; DB_ASSERTION_ISSUER says whose:
    #       weespas-api     the API (user, listing state) — presented by weespas_app only
    #       weespas-worker  the Celery workers (retention, listing state) — presented by weespas_worker only
    #   AUTHORITY_DB_ASSERTION_KEY_PATH / _KID     the session authority's key: the assertion it returns to Commerce
    #       (tenant) and the twin API (session) with a positive introspection answer.
    # Not configured: no assertion is issued and the database opens no private row (fail closed); production start-up
    # refuses (core/schema_check.py).
    db_assertion_key_path: str = ""
    db_assertion_kid: str = ""
    db_assertion_issuer: str = "weespas-api"
    db_assertion_ttl_s: int = 120
    authority_db_assertion_key_path: str = ""
    authority_db_assertion_kid: str = ""
    # The key id of the authority's `building_review` assertions (OD-30; registered with --profile commerce-review).
    # Empty: "<AUTHORITY_DB_ASSERTION_KID>.review". Same private key; a separate id binds the purpose to its presenter.
    authority_db_assertion_review_kid: str = ""
    authority_db_assertion_ttl_s: int = 120

    RETIRED_SETTINGS: ClassVar[tuple[str, ...]] = (
        "revocation_worker_enabled", "revocation_worker_interval_s", "revocation_lease_s",
        "revocation_retry_base_s", "revocation_retry_max_s", "revocation_stuck_after_attempts",
        "revocation_worker_stale_after_s", "revocation_worker_max_backoff_s",
        "auth_store_checkpoint_ttl_s", "auth_store_max_pending_age_s")

    @property
    def retired_settings_in_use(self) -> list[str]:
        return [n.upper() for n in self.RETIRED_SETTINGS if getattr(self, n) is not None]

    @property
    def company_domain_set(self) -> set[str]:
        return {d.strip().lower() for d in (self.company_email_domains or "").split(",") if d.strip()}

    @property
    def cors_origins_list(self) -> list[str]:
        """Parsed CORS allow-list (CSV → list) for the CORSMiddleware in main.py."""
        return [o.strip() for o in (self.cors_origins or "").split(",") if o.strip()]

    @field_validator("media_origins")
    @classmethod
    def _media_origins_are_origins(cls, value: str) -> str:
        parse_media_origins(value)  # raises on a path, wildcard, bare host name or credentials
        return value

    @property
    def media_origins_set(self) -> frozenset:
        """Parsed MEDIA_ORIGINS: the exact origins a stored media URL may point at."""
        return parse_media_origins(self.media_origins)

    @property
    def mpesa_callback_allowed_ip_set(self) -> set[str]:
        """Parsed Safaricom callback IP allow-list (CSV → set). Empty ⇒ no IP check."""
        return {ip.strip() for ip in (self.mpesa_callback_allowed_ips or "").split(",") if ip.strip()}

    @property
    def is_billing_enabled(self) -> bool:
        return bool(self.mpesa_consumer_key and self.mpesa_consumer_secret
                    and self.mpesa_shortcode and self.mpesa_passkey)

    @property
    def mpesa_host(self) -> str:
        """The Daraja base URL to actually use. mpesa_env wins for production so a
        stale sandbox mpesa_base_url can't accidentally point live traffic at the
        sandbox; otherwise the explicit mpesa_base_url is honoured."""
        if (self.mpesa_env or "").lower().startswith("prod"):
            return "https://api.safaricom.co.ke"
        return self.mpesa_base_url or "https://sandbox.safaricom.co.ke"

    @property
    def is_sms_enabled(self) -> bool:
        return bool(self.at_api_key)

    @property
    def schema_startup_mode(self) -> str:
        mode = (self.database_schema_startup or "").strip().lower()
        if mode:
            return mode
        return "create" if (self.app_env or "").strip().lower() in {"development", "test"} else "verify"

    @property
    def is_test_outbox(self) -> bool:
        return (self.sms_provider or "").strip().lower() == "test_outbox"

    @model_validator(mode="after")
    def _validate_sms_provider(self):
        """Fail CLOSED at boot on an unsafe one-time-code delivery configuration.

        The test outbox writes raw codes to a local file, so it must be impossible to
        enable by accident on a real deployment: it is refused unless the operator
        has ALSO declared a non-production APP_ENV, named an outbox file, and is not
        running with the HTTPS-only cookie switch that marks a TLS deployment."""
        # A zero/negative window would make Redis delete the counter the moment it is
        # created — i.e. silently switch the limit off. Refuse to boot instead.
        for name in ("otp_ttl_s", "otp_failure_window_s", "otp_send_window_s",
                     "otp_ip_send_window_s", "auth_ip_attempt_window_s",
                     "login_failure_window_s", "registration_pending_ttl_s"):
            if int(getattr(self, name)) <= 0:
                raise ValueError(f"{name.upper()} must be a positive number of seconds")
        if int(self.authority_db_max_overflow) < 0:
            raise ValueError("AUTHORITY_DB_MAX_OVERFLOW cannot be negative")
        for name in ("authority_db_pool_timeout_s", "authority_db_connect_timeout_s",
                     "authority_db_statement_timeout_ms", "authority_db_pool_size", "db_pool_timeout_s",
                     "db_connect_timeout_s", "db_tcp_user_timeout_ms", "authority_db_tcp_user_timeout_ms"):
            if float(getattr(self, name)) <= 0:
                raise ValueError(f"{name.upper()} must be positive (an unbounded wait would queue "
                                 "authorization decisions instead of refusing them)")
        # One credential per caller: a shared one would let either service introspect the
        # other's tokens (the audience binding in routers/internal_auth.py keys on it).
        c, i = self.commerce_introspection_secret, self.insar_introspection_secret
        if c and i and c == i:
            raise ValueError("COMMERCE_INTROSPECTION_SECRET and INSAR_INTROSPECTION_SECRET must differ")
        t = self.twin_introspection_secret
        if t and t in (c, i):
            raise ValueError("TWIN_INTROSPECTION_SECRET must differ from the commerce and InSAR introspection secrets")
        if int(self.otp_max_failures) < 1 or int(self.otp_send_max) < 1:
            raise ValueError("OTP_MAX_FAILURES and OTP_SEND_MAX must be at least 1")
        for name in ("otp_send_cooldown_s", "otp_ip_send_max", "auth_ip_attempt_max",
                     "login_max_failures", "trusted_proxy_hops"):
            if int(getattr(self, name)) < 0:
                raise ValueError(f"{name.upper()} cannot be negative")

        if self.db_assertion_issuer not in {"weespas-api", "weespas-worker"}:
            raise ValueError("DB_ASSERTION_ISSUER must be 'weespas-api' or 'weespas-worker'")
        for path, kid, label in ((self.db_assertion_key_path, self.db_assertion_kid, "DB_ASSERTION"),
                                 (self.authority_db_assertion_key_path, self.authority_db_assertion_kid,
                                  "AUTHORITY_DB_ASSERTION")):
            if (path or "").strip() and not (kid or "").strip():
                raise ValueError(f"{label}_KEY_PATH is set without {label}_KID")
        for name in ("db_assertion_ttl_s", "authority_db_assertion_ttl_s"):
            if not 10 <= int(getattr(self, name)) <= 900:
                raise ValueError(f"{name.upper()} must be between 10 and 900 seconds")

        mode = self.schema_startup_mode
        if mode not in {"create", "verify"}:
            raise ValueError(f"DATABASE_SCHEMA_STARTUP must be 'create' or 'verify', got {mode!r}")
        if mode == "create" and (self.app_env or "").strip().lower() not in {"development", "test"}:
            raise ValueError(
                "DATABASE_SCHEMA_STARTUP=create is refused when APP_ENV is production: the "
                "application never changes the schema at start-up there. Install or upgrade the "
                "schema with the migration credential (python -m PE.weespas.scripts.db_migrate; "
                "ops/README.md), or set APP_ENV=development for a local stack. Refusing to start.")
        from PE.ops.db.connection_security import link_policy
        production = (self.app_env or "").strip().lower() not in {"development", "test"}
        for label, url in (("DATABASE_URL", self.database_url), ("AUTHORITY_DATABASE_URL", self.authority_database_url)):
            if url and url.startswith("postgresql"):
                pol = link_policy(url, sslmode=self.database_sslmode, sslrootcert=self.database_sslrootcert,
                                  production=production, label=label)
                if pol.findings:
                    raise ValueError("insecure database connection: " + "; ".join(pol.findings)
                                     + ". Refusing to start.")

        # SECRET_KEY signs every HS256 access token (an admin token included), keys the
        # one-time-code HMACs and derives the queued-SMS Fernet key. A guessable value is
        # a full compromise, so a production deployment refuses to boot with one of the
        # placeholders shipped in the env templates, or with a short key.
        env = (self.app_env or "").strip().lower()
        if env not in {"development", "test"}:
            key = (self.secret_key or "").strip()
            if key in _PLACEHOLDER_SECRET_KEYS or len(key) < _MIN_SECRET_KEY_LEN:
                raise ValueError(
                    f"SECRET_KEY must be a random value of at least {_MIN_SECRET_KEY_LEN} "
                    "characters, not a template placeholder (generate one with "
                    "`python -c 'import secrets; print(secrets.token_urlsafe(48))'`, or set "
                    "APP_ENV=development for a local stack). Refusing to start."
                )
            for name in ("commerce_introspection_secret", "insar_introspection_secret",
                         "twin_introspection_secret", "metrics_token"):
                value = getattr(self, name) or ""
                if value and len(value) < _MIN_SECRET_KEY_LEN:
                    raise ValueError(f"{name.upper()} must be at least {_MIN_SECRET_KEY_LEN} "
                                     "random characters. Refusing to start.")

        provider = (self.sms_provider or "").strip().lower()
        if provider not in {"africastalking", "test_outbox"}:
            raise ValueError(
                f"SMS_PROVIDER must be 'africastalking' or 'test_outbox', got {self.sms_provider!r}"
            )
        if provider == "test_outbox":
            env = (self.app_env or "").strip().lower()
            if env not in {"development", "test"}:
                raise ValueError(
                    "SMS_PROVIDER=test_outbox is only allowed with APP_ENV=development "
                    "or APP_ENV=test (refusing to start)"
                )
            if self.cookie_secure:
                raise ValueError(
                    "SMS_PROVIDER=test_outbox cannot be combined with COOKIE_SECURE=true "
                    "(refusing to start)"
                )
            outbox = (self.sms_test_outbox_path or "").strip()
            if not outbox:
                raise ValueError("SMS_PROVIDER=test_outbox requires SMS_TEST_OUTBOX_PATH")
            # /uploads is served statically by the app: a code file there would be public.
            if "uploads" in Path(outbox).parts:
                raise ValueError("SMS_PROVIDER=test_outbox: SMS_TEST_OUTBOX_PATH must not be under an uploads/ directory")
        return self

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

settings = Settings()
