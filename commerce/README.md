# commerce — neighbour commerce (the trading layer's marketplace)

A social, proximity-native marketplace in which a seller is found because they are next door:
- shops, listings and POS stock;
- a proximity feed, search, trending and flash-sale grids;
- engagement, reviews and receipts;
- a settlement ledger.

It has its own PostgreSQL + PostGIS database and its own port (:8003), and it verifies Weespas-minted RS256 tokens with
the public key only. Design: [`../weespas_trade_architecture.md`](../weespas_trade_architecture.md) (§6–§8, the
locked decisions). Project overview: [`../README.md`](../README.md).

**Development plan.** Commerce's next development is planned as one work package in each milestone M7 – M13 (owner
directive 2026-12-04): [15 — Commerce development plan](../docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md)
(what each milestone builds, its acceptance criteria and tests, the open decisions OD-27 … OD-39). The status table
below is the implementation as it stands; the plan's §3 maps it to the agreed product direction.

## Status

| Area | State |
|---|---|
| Proximity feed, search, trending rail, Quick Buys, Flash Sales (`routers/feed.py`, `search.py`, `trending.py`, `quick_buys.py`, `flash_sales.py`) | **Implemented and verified** (suite below) |
| Seller write path: shops, listings, POS stock, bulk CSV with no cross-tenant existence oracle (`routers/sellers.py`); shop ranking and live viewers (`shop_ranking.py`, `shop_views.py`) | **Implemented and verified** |
| Engagement, reviews gated on a settled order, read-only receipts (`engagement.py`, `reviews.py`, `receipts.py`) | **Implemented and verified** |
| Settlement and orders (`orders.py`) | **Partially implemented**: the ledger and state machine are in place, with append-only `order_events` / `receipts` and a Redis denylist that fails closed; the payment rail is a **stub** (no live M-Pesa) |
| WeesStock discovery and analytics (`weesstock.py`) | **Implemented** as discovery and analytics only: nothing transacts |
| Authentication | every protected request checks the Weespas session authority (`POST /internal/auth/introspect`, `SECURITY.md` §11.12); 503 when it is unreachable or not configured. In production the service refuses to start without its JWT public key |
| Database roles | `commerce_owner` / `commerce_migrator` / `commerce_app` (DML only; `ops/README.md`); schema changed only by `python -m PE.commerce.scripts.db_migrate` (credential `COMMERCE_MIGRATION_DATABASE_URL`); verify-only start-up in production |

Outstanding within Commerce:
- the live payment rail and its provider integration;
- linking shops to permanent `wsp:` building identities (M5.2 Workstream 2): **implemented in this service, not
  yet run against a twin or on PostgreSQL** (SQLite tests only). A shop keeps its own id — a shop id is a reference
  to a building, never an identity. `python -m PE.commerce.scripts.building_references export --out BUNDLE.json`
  writes one reference per shop (id + stored point, mode 0600); the twin's worker resolves it; `… apply RESULT.json`
  stores `shops.wsp_id` / `building_identity_status` in one transaction. Unresolved, ambiguous and conflicting
  shops stay explicitly not linked (nothing is guessed). Reads: `POST /api/v1/shops/by-building`,
  `GET /api/v1/shops/{id}/building`, and `wsp_id` on `/shops/by-property` (`services/building_identity.py`).
  The three new `shops` columns need `db_migrate apply` before a verify-mode start-up.

## Interfaces and dependencies

- **Weespas:** issues the `commerce_trade` RS256 tokens and is the session authority (`PE_COMMERCE_INTROSPECTION_SECRET`).
- **PostgreSQL + PostGIS:** the durable graph.
- **Redis:** the denylist; money actions fail closed without it.
- **Frontend:** `weespas-frontend` (`/trade`, `/trade/sell`).

## Run and test locally

```bash
dev/commerce-backend.sh          # :8003 (venv commerce/.venv; settings from commerce/.env)
dev/commerce-sweeper.sh          # negotiation expiry (a separate process, not Celery)
ci/test-backend.sh commerce      # SQLite pass + PostgreSQL / PostGIS pass as commerce_app; floors 1019 / 1015 tests
node commerce/e2e/run_all.js     # live checks against a running stack (commerce/e2e/README.md)
```

## Limitations

- The payment rail is a stub, so no real money moves.
- **Privacy (platform policy, `../docs/privacy/`).** A shop's orders, receipts and settlement are readable only by
  the parties; one owner never reads another's shop; staff and administrators have no route to a shop's finances;
  a shop is listed on WeStock only by its owner's switch (default off) — all enforced in the application and tested.
  Not implemented: financial delegates and shop managers (resource-level grants); database-level isolation between
  shops (one runtime role reads every shop's rows). Awaiting the owner: which figures a WeStock listing publishes,
  and an explicit viewer setting for sharing a phone number with a shop (today: following the shop). See
  [`privacy-traceability.md`](../docs/privacy/privacy-traceability.md) PRIV-SHOP-01 … 07.
- The demo seeders (`dev/commerce-*-demo.sh`) fabricate synthetic sellers and are double-gated off in production.
- Commerce does no matching or identity resolution, so the project's deferred real-world evaluation phase does not
  apply to it. Engineering performance targets are listed in the project's acceptance register.
