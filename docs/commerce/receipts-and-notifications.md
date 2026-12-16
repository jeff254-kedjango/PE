# Receipts and receipt notifications (Commerce M10 / WP-C10, OD-33)

Status: engineering record of 2026-12-15. OD-33 (channel precedence, retry counts and windows, fallback, cost
ceilings) is **OPEN**; what runs is the register's "proceeds meanwhile": **in-app always, every other channel off**.
Nothing here is a channel policy.

## 1. The flow

```
Commerce                                                     Weespas
POST /shops/{s}/shop-orders/{o}/payments/{cash|rail}
  └─ ONE transaction: payment + settlement records,
     the shop receipt, ONE receipt_outbox event
receipt outbox dispatcher (services/receipt_outbox.py,
standalone process, purpose `sweeper` → commerce_sweeper)
  └─ POST /internal/commerce/receipt-issued  ───────────────▶ routers/internal_commerce.py (X-Service-Secret =
     (X-Service-Secret: Commerce's own secret)                  COMMERCE_INTROSPECTION_SECRET; closed event schema)
                                                               └─ services/receipt_channels.py
                                                                  in_app: ONE notification per event id
                                                                  push/sms/whatsapp: disabled | no_consent | …
  ◀──────────── 200 {"event_id", "channels": [{channel, status[, failure_code]} × 4]}
  └─ receipt_delivery_attempts: one row per channel per attempt (append-only)
```

* **Exactly once for the customer.** Delivery is at-least-once; the inbox row's id is derived from the event id
  (`uuid5(event_id)`), so a retry, a lost answer or a replay is answered `duplicate` and files nothing.
* **Delivery state is derived**, never set: `delivered` (an attempt reported in_app `delivered`/`duplicate`),
  `pending` (attempts left), `failed` (the attempt bound reached; the event is kept, never retried again;
  `python -m PE.commerce.services.receipt_outbox --status` counts it).
* **Bound and backoff** are ENGINEERING DEFAULTS for the in-app channel (core/config.py):
  `RECEIPT_OUTBOX_MAX_ATTEMPTS=8`, backoff 30 s doubling, capped at 1 h. Not an OD-33 decision.
* **Failure codes** recorded by Commerce: `unreachable`, `timeout`, `http-<status>` (e.g. `http-401` wrong secret,
  `http-503`), `answer-invalid`, `transport-error`, `not-configured` (a `transport` row: nobody answered);
  `recipient-unknown` (an `in_app` row: Weespas answered, the customer has no active account there).

## 2. What a notification may carry

The event carries who, which receipt, the shop's name, when, and a relative in-app link
(`/trade/orders/{shop_order_id}`) — **no amount, item or payment detail**; the consumer refuses any other field
(422). Every preview template is rendered from the shop's name alone ("Your receipt from {shop}").

## 3. Channels and consent

| channel | in force | needs |
|---|---|---|
| in_app | always | an active Weespas account |
| push | off (`RECEIPT_CHANNEL_PUSH_ENABLED=false`) | the recorded `users.notify_push` preference; no FCM provider is wired |
| sms | off | explicit recorded receipt consent — **none exists**, so `no_consent` for everybody |
| whatsapp | off | as SMS |

No unconsented fallback: with channels enabled and no consent, a channel is `no_consent` and its provider is never
called; with more than one channel enabled and no `RECEIPT_CHANNEL_MODE` chosen, none is attempted. No provider
(FCM/SMS/WhatsApp) exists in the repository; tests use fakes only.

## 4. The customer's receipt (API and screen)

Self routes (routers/finance.py), each the uniform 404 for anybody but the buyer:

* `GET /me/shop-orders/{shop_order_id}/receipt` — what the screen uses (the notification's link is the order page);
* `GET /me/shop-receipts/{receipt_id}`, `GET /me/shop-receipts`, `GET /me/shop-receipts/{id}/text`.

The customer payload (`MyShopReceiptOut`) carries the shop, lines, subtotal / discount / total paid and method, issue
time, hashes, the order's current money state and returned amount, and `document_type: customer_receipt`,
`tax_invoice: false`, `tax_notice: "NOT A TAX INVOICE"`, `statutory_invoice` (null while eTIMS is disabled). It does
**not** carry the buyer id, the shop's commission / net / `commission_status`, who took the payment, or the delivery
record — those are the shop side's (`GET /shops/{s}/shop-receipts/{id}`, financial read).

Screen (weespas-frontend): `/trade/orders/:orderId` (`pages/MyShopOrdersPage.tsx`) shows the order and — once the
order reports a money state other than `none` — its receipt (`components/trade/receipts/`), fetched with
`api/receipts.ts` on the self route only. The label `NOT A TAX INVOICE` is shown first and last, verbatim, whatever
the payload says beside it. **Commission:** the shop-order commission is not approved (new sales record
`commission_status: not_assessed`); the customer payload carries none, and the screen shows a commission only if a
payload says exactly `commission_status: "assessed"` with an amount — otherwise nothing.

No API change was needed for the screen. If a future screen is to tell the customer that a commission was or was not
assessed, that is a **contract change**: add `commission_status` (never the amount of the shop's net) to
`MyShopReceiptOut` deliberately, reviewed against the confidentiality rule above — do not widen the member payload.

## 5. The cross-service test (in-process)

`commerce/tests/test_receipt_integration_weespas.py` runs the REAL dispatcher pass (`receipt_outbox._tick`, purpose
`sweeper`) and `WeespasTransport` against the REAL Weespas application (ASGI, in-process) through a fault-injecting
httpx transport (refused, connect timeout, 503, answer lost after delivery, 502 after delivery, garbage answer). It
needs both applications in one interpreter: the Weespas environment plus GeoAlchemy2 (the only package Commerce has
that Weespas lacks). In the plain Commerce environment it is skipped with that reason;
`PE_REQUIRE_RECEIPT_INTEGRATION=1` makes the skip a failure.

```bash
# from commerce/, with ci/lib.sh's PYTHONPATH (the PE import root + ci/), a disposable Redis (REDIS_URL) and,
# for PostgreSQL, a disposable PostGIS server (COMMERCE_TEST_PG_URL) — see ci/lib.sh pe_start_pg / pe_pg_createdb
mkdir -p /tmp/geo && ln -sfn "$PWD/../.ci-work/venvs/commerce/lib/python3.12/site-packages/geoalchemy2" /tmp/geo/
PYTHONPATH="$PYTHONPATH:/tmp/geo" PE_REQUIRE_RECEIPT_INTEGRATION=1 \
  ../.ci-work/venvs/weespas/bin/python -m pytest -p pytest_pe_guard tests/test_receipt_integration_weespas.py
COMMERCE_TEST_DB=postgres …same…      # Commerce under the production privilege model (dispatcher = commerce_sweeper)
```

Not yet wired into a CI script (ci/test-cross-service.sh would need a step with that interpreter).
On PostgreSQL, Weespas gets its own fresh database on the same disposable server, created by the cluster superuser
(not Weespas's restricted runtime role).

## 6. Running-services verification (2026-12-16)

The in-process test above is NOT a running-services verification: both applications share one interpreter and talk
through an httpx transport. `commerce/tests/test_receipt_cross_service_processes.py` runs the same flow over SEPARATE
operating-system processes on loopback, started by `ci/test-receipt-cross-service.sh`:

| process | what | database credential |
|---|---|---|
| PostgreSQL (initdb, ci/lib.sh) | throwaway cluster; the Commerce database provisioned with the PRODUCTION role model (tests/operations_pg_support.py `build_database`), a Weespas database beside it | — |
| redis-server | Weespas OTP / rate-limit store | — |
| Weespas API (uvicorn) | APP_ENV=test: sign-up codes to the test SMS outbox file; session authority of Commerce (issues the database assertion); consumer `POST /internal/commerce/receipt-issued`; receipt channels push/SMS/WhatsApp disabled, no provider | disposable cluster superuser (as dev/e2e/ws2_identity_e2e.py) |
| Commerce API (uvicorn) | `DATABASE_SCHEMA_STARTUP=verify` (refuses a non-restricted role); every request introspected at Weespas | `commerce_app`; every purpose has its own credential (no fallback) |
| receipt dispatcher × 2 | `python -m PE.commerce.services.receipt_outbox`, interval 1 s, backoff 1 s doubling capped at 3 s (test values; the bound stays the engineering default 8), timeout 1 s; the two share the advisory lock | `commerce_sweeper` only (its DATABASE_URL is the sweeper's too) |
| fault proxy | `commerce/tests/receipt_cross_service_proxy.py` between the dispatchers and Weespas: per-event scripts of `reset`, `hang`, `503`, `garbage-before` (Weespas never sees the event) and `lost`, `502-after`, `garbage-after`, `truncated-after` (Weespas filed it); a closed listener for a real ECONNREFUSED window; a 502 when Weespas itself is down | — |

The script re-executes itself inside an unprivileged user + network namespace whose ONLY interface is loopback (a
nested user namespace maps the caller's uid back, because initdb refuses root): no process of the stack can reach
anything off the machine. People sign up through the real Weespas API (+254 199 test-range numbers, codes from the test
outbox); the shop, the Manager's membership and the catalogue are created through the Commerce API; the Manager's cash
payment runs under the EXISTING test-only synthetic Owner authority (tests/finance_support.py TEST_AUTHORITY, signed
with the synthetic Owner key of tests/owner_decision_support.py registered in the disposable database only) — after the
suite has shown that without it the Manager is refused (403, default deny).

What it checks: (1) one sale → payment + settlement + receipt + ONE outbox event committed together; a refused payment
(wrong amount) leaves none; delivered on attempt 1 with every channel's status; the dispatcher's purpose recorded under
`commerce_sweeper`; the customer's inbox through the Weespas HTTP API holds exactly one notice, nobody else's does;
25 replays through the proxy and 8 concurrent replays straight to Weespas are all `duplicate`; a wrong secret is 401;
(2) 40 sales under ≥ 100 injected failures — every attempt matched to the fault that caused it, every event delivered
within the bound, `duplicate` exactly when an earlier attempt had reached Weespas; (3) both dispatchers SIGKILLed while
sales commit, Weespas stopped (Commerce then refuses authenticated requests, 503 — fail closed), dispatchers restarted
(attempts fail `http-502`), Weespas restarted → all delivered, one notice each; (4) an undeliverable event ends `failed`
after 8 attempts, is never tried again, files no notice; the operator's `--status` command (its own process, sweeper
credential) counts it; the customer still reads the receipt and the Owner sees the failure; (5) totals: one receipt
and one event per sale, at most one notice per sale, external channels only `disabled` / `not_attempted`, no
`receipt_statutory_references` row (eTIMS disabled), the test SMS outbox holds the sign-up codes only, no traceback in
any service log. Previews carry the shop's name only; no amount / item / payment detail in any request body the proxy
saw or any inbox item.

```bash
flock <lock> ci/test-receipt-cross-service.sh            # RECEIPT_CROSS_SERVICE_OUT=<dir outside the repo> optional
```

Without COMMERCE_TEST_PG_URL / redis-server / the Weespas interpreter the module is SKIPPED with the reason;
`PE_REQUIRE_RECEIPT_CROSS_SERVICE=1` (set by the script) makes that a failure. The module also runs under the plain
commerce runner (normal network namespace; the evidence then records `"isolated": false`). Evidence:
`receipt-cross-service.json` (pids, ports, roles, process starts/stops, counts, the proxy's request log) and every
process log. Measured results of the recorded runs: docs/commerce/wp-c10-acceptance-record.md.

Not covered here: Weespas runs on the disposable superuser, not its production role split; Commerce runs with
`COMMERCE_ENV=development` (production would also require TLS database links), schema in `verify` mode; real
providers (FCM / SMS / WhatsApp / e-mail) do not exist and are not exercised; the dispatcher timings are test values.
