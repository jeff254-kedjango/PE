# Receipts and receipt notifications (Commerce M10 / WP-C10, OD-33)

Status: engineering record of 2026-12-15. OD-33 (channel precedence, retry counts and windows, fallback, cost
ceilings) is **OPEN**; what runs is the register's "proceeds meanwhile": **in-app always, every other channel off**.
Nothing here is a channel policy. Updated 2026-12-17: §7 (consent and channel safety verified over running services
with a fake external adapter) and §8 (the C10 financial-record criteria mapped to executed tests); policy unchanged.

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

Push consent is the customer's own switch (profile → preferences, `PATCH /api/v1/auth/me {"notify_push": …}`); it
is read at each delivery, so a withdrawal takes effect on the next receipt (§7).

No unconsented fallback: with channels enabled and no consent, a channel is `no_consent` and its provider is never
called; a consented channel that fails (`provider-error`, `provider-refused`, `provider-not-configured`) is not
replaced by a channel the customer did not consent to; with more than one channel enabled and no `RECEIPT_CHANNEL_MODE` chosen, none is attempted. No provider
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

## 7. Consent and channel safety over running services (2026-12-17)

Policy is unchanged: **in-app always; push, SMS and WhatsApp off; no provider exists; OD-33 open.** What was added is
the proof — over the same separate processes of §6, inside the loopback-only network namespace — of how the channel
code behaves when a channel *is* enabled, so that enabling one later (an Owner decision) cannot silently message a
customer who did not consent.

**Consent that exists today.** One recorded preference: `users.notify_push` (default false). The customer sets and
clears it on the profile screen (weespas-frontend `components/profile/PreferencesPanel.tsx` → `PATCH /api/v1/auth/me`
`{"notify_push": true|false}`), and `RecordedConsent` reads it at each delivery. No receipt consent is recorded for
SMS or WhatsApp — a phone number on file, `notify_inquiries_sms` or any other preference is not consent — so those
two answer `no_consent` for everybody. No schema change was made; recording SMS / WhatsApp receipt consent is a
schema addition that waits for OD-33.

**The fake external adapter** (`commerce/tests/receipt_cross_service_fake_channels.py`, test-only, two halves):

* a separate loopback process (`--listen PORT`, binds 127.0.0.1 only, standard library) that records every hand-over
  it is given (`POST /send/{push|sms|whatsapp}`: recipient account id, event id, rendered preview) and sends nothing;
  its mode per channel is `accept`, `refuse` or `unavailable` (503), and the test also stops the process outright;
* a launcher for the Weespas process (`uvicorn --app-dir … receipt_cross_service_fake_channels:app`): the real,
  unchanged Weespas application with a provider registered for each external channel that POSTs the hand-over to
  that process. It refuses to start unless `APP_ENV=test` and the adapter URL is `http://127.0.0.1:<port>`.

No application code changed: `PROVIDERS` in `weespas/services/receipt_channels.py` is still empty, and whether a
provider is called is still decided only by `receipt_channels.deliver` (configuration → recorded consent →
precedence).

**Scenarios** (`test_6_consent_and_channel_safety_with_a_fake_external_adapter`; Weespas relaunched with push, SMS
and WhatsApp enabled, precedence `first_success`, a fake provider behind each; every sale is a real Commerce sale
delivered by the dispatcher processes through the fault proxy):

| scenario | Commerce's recorded attempt | fake adapter saw |
|---|---|---|
| customer without consent (phone number on file) | in_app `delivered`; push / sms / whatsapp `no_consent` | nothing |
| customer who recorded the push preference | push `delivered`; sms / whatsapp `no_consent` | one push hand-over: that customer, title "Receipt from <shop>", no amount / item / payment detail |
| delivery answer lost, then 503, then retried (`lost`, `503`) | attempts 1–2 transport failures; attempt 3 in_app `duplicate`, externals `not_attempted` | still one hand-over for that receipt |
| consented channel unavailable (503) | push `failed` / `provider-error`; sms / whatsapp `no_consent` | one refused attempt on push; nothing on SMS / WhatsApp |
| consented channel refuses | push `failed` / `provider-refused`; sms / whatsapp `no_consent` | as above |
| provider process down | push `failed` / `provider-error`; event delivered (inbox), never retried | nothing |
| consent withdrawn (`notify_push` false again) | push `no_consent` | nothing |
| another customer consents | this customer still `no_consent` | nothing |
| push disabled by configuration, SMS + WhatsApp enabled, customer consented to push | push `disabled`; sms / whatsapp `no_consent` | nothing |
| configuration in force (all disabled, plain application) | push / sms / whatsapp `disabled` | nothing |

`test_7_the_whole_journey_…` then checks every sale of the run: one payment + one settlement, one receipt, one
outbox event; exactly one inbox notice per delivered event and none for the deliberately undeliverable one; the
adapter's ledger and Commerce's attempt rows agree (push `delivered` rows = accepted hand-overs, at most one
hand-over per receipt, push only, only to the consenting customer); no `receipt_statutory_references` row, no rail
reference, the test SMS outbox holds the sign-up codes only; no traceback in any process log. Under
`ci/test-receipt-cross-service.sh` the module now **asserts** the isolation (`PE_RECEIPT_XS_EXPECT_ISOLATED=1`: the
namespace's only interface is `lo` and a connection to TEST-NET-1 fails) instead of only recording it — so no SMS,
push, WhatsApp, payment-rail or eTIMS request can have left the machine.

Component level (in-process, fake providers; not integration evidence): `weespas/tests/test_notification_channels.py`
`test_recorded_consent_governs_each_delivery_grant_unavailable_channel_and_withdrawal` (both precedence options) and
`test_no_other_preference_or_contact_detail_is_receipt_consent_for_sms_or_whatsapp`.

Known reporting limit (observed, not a safety issue): when the answer of the delivery that handed a message over is
lost, the retry is answered `duplicate` / `not_attempted`, so Commerce holds no push `delivered` row for that receipt
although one hand-over happened. Commerce's record of an external channel can under-report; it never over-reports and
the message is never handed over twice (run of 2026-12-17: 2 accepted hand-overs, 1 `delivered` row).

Recorded run (`xs-netns-r2`, 7/7): 58 sales → 58 payments, 58 settlements, 58 receipts, 58 events; 57 inbox notices
(1 deliberate terminal failure), never more than one per receipt; 118 injected failures; 4 fake hand-over attempts
(push: 2 accepted, 1 refused, 1 unavailable), 0 SMS / WhatsApp, 0 without recorded consent; interfaces `["lo"]`.

Limits: the fake stands where a provider would stand — no real FCM / SMS / WhatsApp client, device-token store or
credential exists, so nothing is proven about a real provider's behaviour; Weespas still runs on the disposable
superuser; the consent change is made through the HTTP API, not through the browser.

## 8. C10 financial-record criteria → executed tests (2026-12-17)

Node ids are relative to `commerce/` (`tests/…`) unless they start with `weespas/`. "xs" =
`tests/test_receipt_cross_service_processes.py` (running services).

| # | Criterion | Established by |
|---|---|---|
| 1 | identical replay with the same key → one operation + safe replay | `tests/test_c10_defects_postgres.py::test_1a_a_reused_key_replays_only_the_identical_payment`, `::test_1a_a_reused_key_replays_only_the_identical_correction`; `tests/test_financial_records.py::test_a_payment_is_idempotent_and_an_order_is_paid_once` |
| 2 | key reuse with another amount / order / currency / method / other material payload → rejected | the same two `test_1a_a_reused_key_…` tests (409 `idempotency-key-reused` for order, amount, currency, method; refund amount / reason; correction target / direction / amount; adjustment direction) |
| 3 | the same key text under a different operation type is a separate scope | `tests/test_c10_hardening_postgres.py::test_3_the_same_key_text_under_another_operation_type_is_a_separate_scope` (new); actor / shop scopes: `tests/test_c10_defects_postgres.py::test_1a_a_key_is_scoped_to_its_actor_and_shop` |
| 4 | a legacy key without a verifiable fingerprint is never replayed as safe | `tests/test_c10_defects_postgres.py::test_1a_a_financial_key_written_before_fingerprints_is_never_replayed` |
| 5 | concurrent identical and conflicting operations → one write / rejection | `tests/test_c10_defects_postgres.py::test_1a_concurrent_identical_requests_make_one_payment_and_replay`, `::test_1a_concurrent_mismatched_reuse_is_refused`; `tests/test_c10_regression_postgres.py::test_1a_a_conflicting_reuse_refused_on_the_unique_violation_rolls_the_whole_sale_back`; `tests/test_c10_hardening_postgres.py::test_6_a_concurrent_double_submission_of_an_approved_request_performs_once` (new) |
| 6 | approval consumption + record insertion atomic under rollback and the documented retry conditions, incl. the residual | `tests/test_c10_defects_postgres.py::test_1b_a_manager_approval_required_payment_succeeds_and_uses_its_approval_once`, `::test_1b_the_database_still_refuses_an_approval_required_write_without_a_consumed_approval`; `tests/test_c10_hardening_postgres.py::test_6_a_failure_after_the_consumption_rolls_back_the_record_and_the_approval_and_the_same_retry_succeeds` (new: failure at the outbox event, the idempotency row and COMMIT; the same key + approval retried → 201; identical retry after the success → 403 `approval-invalid`, nothing written twice) |
| 7 | fingerprint checks and database triggers enforced, incl. direct SQL | `tests/test_c10_defects_postgres.py::test_1a_the_database_binds_a_financial_key_to_its_request`; `tests/test_c10_hardening_postgres.py::test_7_8_no_runtime_role_can_rewrite_delete_or_unguard_the_fingerprints_records_or_chain_with_direct_sql` (new: every runtime role) |
| 8 | records and hash-chain history cannot be rewritten or deleted by ordinary runtime roles | `tests/test_financial_records_append_only_postgres.py::test_ac_c10_1_update_delete_truncate_fail_for_every_role_by_grant_and_by_trigger` (7 tables), `::test_the_database_refuses_a_forged_chain_link_hash_total_or_writer`; `tests/test_financial_authority_postgres.py::test_13_hash_chain_append_only_and_reconciliation_remain_enforced`; the new `test_7_8_…` (also: no trigger disabled / dropped, no guard function replaced, no row security switched off, no replication-role switch) |
| 9 | settlement attribution equals the linked payment's writer and authority | `tests/test_c10_defects_postgres.py::test_1c_the_database_requires_the_settlement_writer_to_be_the_payment_writer` |
| 10 | dispatcher retries and restarts cannot produce duplicate receipts or notifications | xs `::test_2_over_one_hundred_injected_failures_across_many_sales_all_recover`, `::test_3_dispatcher_killed_and_weespas_down_then_recovery`, `::test_4_an_undeliverable_event_ends_failed_after_the_bound_and_is_never_retried`, `::test_5_totals_one_receipt_and_at_most_one_notice_per_sale_nothing_external`, `::test_7_the_whole_journey_one_receipt_per_sale_at_most_one_notice_and_one_handover_nothing_real` (new); `tests/test_receipt_outbox.py::test_ac_c10_4_exactly_one_receipt_and_one_notification_under_100_injected_failures`; `weespas/tests/test_commerce_receipt_consumer.py::test_ac_c10_4_one_hundred_duplicate_deliveries_file_exactly_one_notification` |
| 11 | a missing financial authority refuses the write | `tests/test_financial_authority_postgres.py::test_01_without_authority_a_manager_cannot_insert_a_payment_record`; `tests/test_financial_records.py::test_production_policy_nobody_holds_a_financial_write`; xs `::test_1_default_deny_then_one_sale_end_to_end` (403 before the test-only authority exists); the closing check of `tests/test_c10_hardening_postgres.py::test_12_…` |
| 12 | no runtime application path can create or manufacture an Owner decision | `tests/test_c10_owner_decision_surface.py::test_12_static_the_only_writer_of_owner_decisions_is_the_operators_tool_on_the_migration_credential` (new, AST), `::test_12_api_no_route_creates_an_owner_decision_whoever_calls_it_with_whatever_body` (new, every mutating route × 5 callers); `tests/test_c10_hardening_postgres.py::test_12_no_runtime_role_can_create_an_owner_decision_with_direct_sql` (new); `tests/test_financial_authority_postgres.py::test_an_owner_decision_needs_the_project_owners_database_verified_signature` |

Every positive path above runs under the TEST-ONLY synthetic Owner decision of `tests/finance_support.py`, signed by a
synthetic key registered in the disposable test database only. Nothing here is a real payment authority, a
delegation ceiling or an Owner approval; in production no Project-Owner key is registered and every financial write is
refused.
