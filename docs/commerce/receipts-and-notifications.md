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

## 5. The cross-service test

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
