# Development seed — synthetic Weespas accounts and Commerce population (DISPOSABLE databases only)

Package: `dev/seed/` (tests: `dev/seed/tests/`). Command: `python -m PE.dev.seed`. Nothing in any service imports
it; it is on no production start-up path. Status: engineering tool, 2026-12-16.

## 1. What it does — and what it never does

It creates a deterministic, labelled, synthetic population for development and load work:
Weespas accounts (Owners, Managers, Staff, customers) → businesses → shop locations → Manager and Staff memberships →
published listings → orders → completed sales — **only** through the platform's own code, **only** in databases it
has positively identified as disposable.

It never: runs in production; writes to a database that is remote, implicit, on a standing cluster (5432 / 5433) or
not marked disposable; connects as a superuser / BYPASSRLS / CREATEROLE role; writes raw SQL to an application
table; deletes or overwrites a record; touches an existing (non-demo) account or record; creates a role, permission,
duty-profile bundle, delegation, approval, Owner decision or key; invents a `wsp_id`, a building, a coordinate, a
footprint, an address or a boundary; contacts any SMS / WhatsApp / e-mail / voice / payment / eTIMS provider.

## 2. Architecture

| Module | Runs in | Role |
|---|---|---|
| `config.py` | any | profiles, targets, counting definitions, environment (secrets from the environment only) |
| `ids.py` | any | the dedicated uuid5 namespace (`pe-dev-seed/v1`) and every deterministic synthetic value |
| `safety.py` | any | gates (production, providers, URLs, read-only probes, disposability), network + provider tripwires |
| `plan.py` | any | the layout per index (who owns / manages / staffs / buys where) and the requested→planned table |
| `manifest.py` | any | the resumable run manifest (stable run id, per county × entity counters, completed chunks) |
| `accounts.py` | Weespas venv | phase 1: accounts, written exactly as `complete_registration` writes them |
| `commerce.py` | Commerce venv | phase 2: the Commerce FastAPI app in-process (TestClient), every write an API request |
| `financial.py` | Commerce venv | phase 3: paid sales via the protected financial workflow — BLOCKED without authority |
| `browsing.py` | Commerce venv | the opt-in heartbeat simulator |

Weespas and Commerce have separate virtualenvs, so `--apply --phase all` runs each phase as a child process with its
service's interpreter (`.ci-work/venvs/<service>/bin/python`, or `PE_DEMO_SEED_WEESPAS_PYTHON` /
`PE_DEMO_SEED_COMMERCE_PYTHON`). The phases share nothing but the deterministic ids and the manifest directory; the
Commerce phase verifies each account it needs in the Weespas database (read-only transaction) before using it.

### 2.1 Accounts (Weespas)

Weespas sign-up is phone-OTP gated: `start_registration` texts a code, `complete_registration` checks it and inserts
`User(name, email, phone, hashed_password, phone_verified_at=now)`. The seeder sends no code, so it performs only the
second half, with the same model and the same hasher (`services/auth_service.hash_password`, passlib bcrypt) — as the
project's own helpers do (`tests/auth_helpers.make_user`, `e2e/seed_auth_e2e.py`). Deliberate differences: the
deterministic demo id; ONE bcrypt hash of the shared development password per run (36 000 bcrypt rounds would take
hours; the accounts share the password anyway). Accounts sign in through the real `login_user`
(`dev/seed/tests/login_check.py` proves it, and that a wrong password is refused). No Weespas role, no session.

* e-mail: `pe-demo.<role>.<nnnnn>@example.invalid` (reserved, undeliverable); name: `… (demo)`;
* telephone: ONLY the project's existing synthetic-number convention, `+254700000000`–`+254700002999`
  (`weespas/tests/postgres/legacy_fixture.py` `+254700000xxx` / `+254700001xxx` / `+254700002xxx`;
  `+2547000000NN` throughout `weespas/tests`). **That is 3 000 numbers.** Weespas needs a unique telephone per
  account (`users.phone` NOT NULL UNIQUE, phone-verified sign-up; there is no e-mail-only account), so the convention
  caps synthetic accounts at 3 000, split by role in the default profile's proportions:
  Owner 83 · Manager 417 · Staff 833 · customer 1 667. Requests beyond are reported **BLOCKED (telephone capacity)**;
  no real-looking number is invented. Lifting the cap needs a project decision on a larger safe number range.
* password: `PE_DEMO_SEED_PASSWORD` or `PE_DEMO_SEED_PASSWORD_FILE` (0600, outside git); never logged or stored.

### 2.2 Commerce (in-process API)

The real `PE.commerce.main.app` behind Starlette's TestClient: routers, permission declarations, the authorisation
engine, `scoped_db`, services, PostgreSQL row-level security — unchanged. No lifespan (no schema work), no socket.
Only two things are stood in for:

* **authentication** — each request carries a real RS256 Commerce token (the claims of Weespas
  `create_commerce_token`) signed with an ephemeral in-memory key; the app verifies it with the real
  `verify_token`. The Weespas session authority (an HTTP call) is replaced: the seeder attaches a database assertion
  signed with the **development authority key the operator registered** in the disposable Commerce database
  (`PE_DEMO_SEED_AUTHORITY_KEY` / `_KID`; register with `python -m PE.ops.db assertion-key-register --profile
  commerce-tenant`, as the dev/e2e stacks do — `dev/e2e/assertion_keys.py`). PostgreSQL verifies it as in production.
  The seeder creates and registers no key.
* **ids** — while an operation runs, a SQLAlchemy `before_insert` hook fills an EMPTY string primary key with
  `uuid5(ns, "op:<operation>|<table>|<n>")`. The services decide what they insert; only the id is deterministic.

Governance (OD-29 / OD-30), as the platform enforces it: the Owner registers the business and its shop locations;
ONLY the Owner invites a Manager (one per shop location — the one-Manager-per-scope safe minimum); the invited account
accepts; the shop's Manager invites that shop's Staff with one of the six approved duty profiles; the Staff member
accepts. The seeder asserts its copy of the duty profiles equals `core/permissions.DUTY_PROFILES`.

Catalogue: items drawn from the approved product categories matching the shop category; titles combine stems,
qualifiers and sizes (no repeats inside a shop); price bands per category; stock 50–499; every description says
"PE demo seed — synthetic development data — not a real offer". Orders: basket → checkout, collection only
(delivery stays off), deterministic `Idempotency-Key`. Sales: §2.3.

### 2.3 Paid sales (protected financial workflow)

`POST /shops/{shop}/shop-orders/{order}/payments/rail` by the shop's Manager (the Owner never writes a financial
record): payment + settlement + receipt ("NOT A TAX INVOICE") + outbox event in one transaction; inert stub rail;
commission `not_assessed`; eTIMS disabled. First `core/financial_authority.current` is read: **nothing in force →
the step is BLOCKED with the reason "no Owner-approved financial authority is in force
(commerce/core/financial_authority.current returned None)" and nothing financial is written.** The seeder never
records or simulates an Owner decision; the automated tests put a SYNTHETIC authority in force inside their disposable
database with `commerce/tests/owner_decision_support.py` only. Idempotency-Key = uuid5 of the planned sale, so a
resumed run replays (200) instead of paying twice (C10 `idempotency-key-reused` respected).

### 2.4 Buildings, locations, counties

* **Building links: 0.** A shop is linked only by the twin's reference round (`services/building_identity.py`
  apply_result) to a genuine, active, admitted `wsp_id`. The geo inventory
  (`~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/geo-inventory/inventory.md`) found 0 admitted identities
  anywhere and no established path to load them; the seeder reports the target twin's admitted-identity count and
  never writes a `wsp_id`.
* **Unlinked shops: no point.** No independently authorised location source exists, so every seeded shop is
  `location_status = 'unmapped'` (no lat/lng, no geography). Consequence: Commerce refuses a listing on an unmapped
  shop (`catalog.ShopUnmapped` / `shop-location-unmapped`), so **listings are BLOCKED, orders and sales SKIPPED** in
  every real run. A clearly labelled test-fixture location source (Antarctic plateau points) exists only for the
  automated tests and is refused unless the Commerce database is marked `pe-demo-seed:disposable:test-fixture`.
* **Counties** are plan labels of the manifest — nothing geographic is written. `--county-basis auto` uses the
  target twin: counties with an admitted genuine (non-test-fixture) county boundary (e.g. geoBoundaries ADM1 loaded
  into a disposable twin with `python -m PE.twin.ingest_m3`, inventory §3.4) get equal weight; without all three it
  falls back to nominal 2 : 1 : 1 (Nairobi : Mombasa : Nakuru), labelled as such. `--county-weights` overrides.
  Wards are never used.

## 3. Command

```bash
# from the directory containing the PE checkout (or an import root on PYTHONPATH)
export PE_DEMO_SEED_WEESPAS_DATABASE_URL=postgresql+psycopg2://weespas_app@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_COMMERCE_DATABASE_URL=postgresql+psycopg2://commerce_app@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_TWIN_DATABASE_URL=postgresql+psycopg2://twin_api@127.0.0.1:<port>/<db>
export PE_DEMO_SEED_AUTHORITY_KEY=/path/dev-authority.pem PE_DEMO_SEED_AUTHORITY_KID=<kid>
export PE_DEMO_SEED_PASSWORD_FILE=~/.config/pe-demo-seed/password      # chmod 600
PY=PE/.ci-work/venvs/commerce/bin/python
$PY -m PE.dev.seed --dry-run --profile default                         # zero writes; prints the plan
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --apply --profile default --batch-size 200
PE_DEMO_SEED_ALLOW=1 $PY -m PE.dev.seed --simulate-browsing --duration 120 --concurrency 2 --rate 5
```

Each target database must be marked by whoever created it: `COMMENT ON DATABASE <db> IS 'pe-demo-seed:disposable'`.
Options: `--profile test|small|default`, `--target ENTITY=N` (repeatable), `--batch-size 1..2000`,
`--phase all|accounts|commerce|financial`, `--county-basis`, `--county-weights`, `--report FILE`.
Exit: 0 done · 2 configuration · 3 refused (nothing written) · other = a phase failed.

## 4. Profiles and counting

| Entity (counts) | test | small | default |
|---|---|---|---|
| owners (unique accounts, one business each) | 3 | 50 | 1 000 |
| managers (unique accounts; one Manager membership each, one shop) | 6 | 250 | 5 000 |
| staff (unique accounts; one Staff membership, one approved duty profile) | 8 | 500 | 10 000 |
| customers (unique accounts, buyers only) | 10 | 1 000 | 20 000 |
| businesses (`businesses` rows) | 3 | 50 | 1 000 |
| shops (`shops` rows = shop locations) | 6 | 250 | 5 000 |
| listings (published catalogue items) | 18 | 1 250 | 25 000 |
| orders (`shop_orders` by checkout) | 24 | 2 000 | 40 000 |
| sales (receipts of the protected workflow; ≤ 1 per order) | 8 | 1 000 | 20 000 |

Every entity is reported per county × outcome: requested · planned · created · already_present · skipped
(dependency missing) · blocked (refused / impossible, with the reason and examples).

## 5. Safety gates (in order; any refusal = exit 3, nothing written)

1. `COMMERCE_ENV` / `TWIN_ENV` / `APP_ENV` / `PE_WEESPAS_APP_ENV` = production; live provider credentials
   (M-Pesa, `AT_API_KEY`, non-stub `PAYMENT_RAIL`, `ETIMS_ENABLED`).
2. URLs parsed without connecting: PostgreSQL, explicit loopback host, explicit port, no libpq overrides
   (`host=`, `hostaddr=`, `service=` …); three distinct databases.
3. Read-only probes (`default_transaction_read_only=on` + `SET TRANSACTION READ ONLY`, verified): server really is
   loopback on that port (no proxy); login flags; the database is what it claims (Weespas `users`+`auth_sessions`;
   Commerce `businesses`/`shops`/`memberships`/… + `pe_auth`; twin `twin_database_identity`) and holds no other
   service's tables.
4. `--apply` (only for the database the phase writes): `PE_DEMO_SEED_ALLOW=1`; port not 5432/5433; the login is not
   SUPERUSER / BYPASSRLS / CREATEROLE; the disposable marker is present.

Tripwires: an audit hook refuses (and counts) every non-loopback Python socket connection or name lookup; the
Weespas phase replaces every send / deliver / notify / STK function of the SMS, OTP, M-Pesa, notification and
receipt-channel services with one that raises and counts. Both counters are in every manifest and must be 0.
Redis: only `PE_DEMO_SEED_REDIS_URL` (loopback, not 6379) or the discard port.

## 6. Determinism, idempotency, recovery

* ids: uuid5 in namespace `uuid5(URL, "https://pe.invalid/pe-dev-seed/v1")` — accounts `weespas.user:<role>:<i>`,
  rows `op:<operation>|<table>|<n>`. Same configuration ⇒ same ids (tested on two independent stacks).
* create-or-verify per item (as the acting person, through the API): present and identical ⇒ `already_present`,
  never modified; present but different, or a deterministic id refused by the database ⇒ `blocked` (collision);
  missing ⇒ created. An e-mail / telephone held by any other account ⇒ that synthetic account is blocked; the
  existing one is never changed.
* bounded work: accounts one transaction per batch; Commerce one transaction per API request; manifest checkpoint
  after every batch (`--batch-size`). Streaming: every value is computed from its index; nothing holds the dataset
  (the largest structure is the county → shop index list, ≤ shops ints).
* manifest: `<state-dir>/<run-id>/manifest-<phase>.json` (0600, atomic replace). `run_id` = hash of namespace,
  targets, weights and target databases (no credentials). An interrupted run is resumed by running the same command;
  the chunk in progress is re-verified item by item (tested by SIGKILL mid-run).

## 7. Browsing simulator

Reuses `POST /api/v1/shops/{id}/heartbeat` (the storefront telemetry the Viewing Card / history / trending read).
Off by default; only `--simulate-browsing` (plus `PE_DEMO_SEED_ALLOW=1` and the Commerce apply gates) starts it.
`session_id` prefix `pe-demo-sim-`; demo shops only; demo customers or anonymous; bounded: duration ≤ 3600 s,
≤ 8 threads, ≤ 50 heartbeats/s, a fixed session pool ⇒ at most shops × sessions × 2 rows; SIGINT/SIGTERM stop it.
The API has no deletion and the seeder writes no SQL, so the bounded rows stay as history (not live after 60 s).
Missing for a richer simulation (not built here): product-page dwell events, a retention job for
`shop_view_events`, a synthetic-flag column.

## 8. Results (2026-12-16)

Evidence: `~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/seed/` (disposable clusters only).

### 8.1 Tests — `dev/seed/tests/test_seed.py`

`flock …/test.lock scratchpad/seed/run-tests.sh seed-tests-r1 dev/seed/tests/test_seed.py` (Commerce venv; ci/lib.sh
throwaway PostgreSQL 14 + PostGIS and Redis; `PE_CI_GUARD=1`): **exit 0 — 21 collected, 21 passed, 0 failed,
0 skipped, 289 s** (`seed-tests-r1.{log,junit.xml,meta}`). Covered: production refusal (3 variables × apply/dry-run);
remote / unexpected host refusal before any write (TEST-NET address, unresolvable name, libpq `host=` override,
standing port 5433 refused from the URL alone) with a write trap; no opt-in / no marker / superuser login refused;
dry run writes nothing (write trap + row fingerprints, both interpreters); full population through the platform;
OD-29 / OD-30 (Owner appoints every Manager, each shop's Manager invites its Staff, approved duty profiles only, no new
key / decision / approval / delegation); distinct business / shop / account ids, no `wsp_id`, no point, twin
unchanged; determinism on two independent stacks; rerun = no new rows; existing accounts unchanged + collisions
blocked; SIGKILL mid-run then resume without duplicates; synthetic credentials through the real `login_user` (wrong
password refused); listings + orders + the financial gate (BLOCKED without authority, then the SYNTHETIC test
authority → 8 sales through the protected workflow, receipts, commission `not_assessed`, replay on rerun);
test-fixture locations refused on an ordinary target; network guard; simulator off unless started, bounded rows.

### 8.2 Read-only assessment of the standing databases (127.0.0.1:5433)

`--dry-run --profile default` with `PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000'`,
runtime roles from ~/.pgpass (`standing-dry-run-r1.json`): every read in a READ ONLY transaction; exit 0. Apply
REFUSED for every target (no opt-in, standing port, no disposable marker). Commerce: identity verified as
`commerce_app` (not privileged), 0 financial authority rows, schema check finding *"table idempotency_keys lacks
column(s) request_fingerprint"* (the standing database predates the C10 column — for the lead). Twin: identity
verified (`twin_api`), schema 27, **0 admitted building identities, 0 admin units**. Weespas: unreachable (no
credential for it on this host) — reported, not fatal, in a dry run only.

### 8.3 Volume run — profile `default`, disposable stack (`volume-default-r1*`)

Stack: templates built the production way (14 s); genuine geoBoundaries ADM1 loaded into the disposable twin with the
established loader `python -m PE.twin.ingest_m3 <accepted M3 bundle>` (5 s, 48 admin units) → `--county-basis auto`
selected **twin: equal weights over Nairobi, Mombasa, Nakuru**. Batch 200.

| Phase | Wall time | Peak RSS | Result |
|---|---|---|---|
| dry run | 2.2 s | 86 MB | plan, apply permitted |
| accounts (Weespas venv) | 3.9 s | 93 MB | 3 000 accounts, 15 transactions of ≤ 200 |
| commerce (Commerce venv) | 771.7 s | 131 MB | businesses 17 s · shops 395 s · Managers 100 s · Staff 227 s · listings 28 s (all blocked) |
| financial | 3.4 s | 110 MB | SKIPPED (no order) |
| rerun accounts / commerce | 2.5 s / 49.6 s | — | 0 created, everything `already_present`, row counts identical |

Population (requested → created; per county Nairobi / Mombasa / Nakuru):

| Entity | Requested | Created | By county (N / M / K) | Not created — reason |
|---|---|---|---|---|
| owners | 1 000 | 83 | 28 / 25 / 30 | 917 blocked: telephone capacity (convention block 83) |
| managers (accounts = memberships) | 5 000 | 417 | 173 / 183 / 61 | 4 583 blocked: telephone capacity |
| staff (accounts = memberships) | 10 000 | 833 | 345 / 366 / 122 | 9 167 blocked: telephone capacity |
| customers | 20 000 | 1 667 | 578 / 541 / 548 | 18 333 blocked: telephone capacity |
| businesses | 1 000 | 83 | 28 / 25 / 30 | 917: no Owner account (one business per Owner) |
| shops | 5 000 | 5 000 | 1 688 / 1 506 / 1 806 | — (≈ 60 per business) |
| listings | 25 000 | 0 | — | 25 000 blocked: shop-location-unmapped (no authorised location source) |
| orders | 40 000 | 0 | — | 40 000 skipped: no published listing |
| sales | 20 000 | 0 | — | 20 000 skipped: no order (and no authority in force) |

Building-linked shops **0**; unlinked shops 5 000, all without a point (`unmapped`). Rows: users 3 000, businesses 83,
shops 5 000, sellers 83, memberships 1 250, invitations 1 250, permission_decisions 6 333 (attribution of every
registration / shop creation / invitation), business_identity_events 5 083, listings / orders / financial records 0.
Database growth (`pg_database_size`): Weespas +1.9 MB (11.8 → 13.7 MB), Commerce +15.7 MB (22.5 → 38.2 MB), rerun
+0.1 MB (verification reads: the assertion cache), twin +0.13 MB (autovacuum / analyse after the boundary load — the
seeder only reads it). Tripwires: 0 non-loopback connections, 0 provider calls in every phase. Throughput is bounded
by one request at a time through the full stack (each transaction verifies an RS256 assertion in PostgreSQL):
≈ 12.6 shops/s, ≈ 4 memberships/s (invite + accept + verification reads).

Not run: a volume run with test-fixture locations and the synthetic financial authority (listings / orders / sales at
volume). Recording a synthetic authority outside the automated test suite was declined; listings, orders and paid
sales are proven by the automated test at test-profile scale only.

### 8.4 Limitations

* 3 000 synthetic accounts at most (telephone convention) — needs a project decision on a larger safe range.
* No listings / orders / sales in any real run until an authorised location source (or genuine admitted buildings
  via the twin reference round) gives shops a point.
* Accounts are written as `complete_registration` writes them, not through the OTP HTTP flow (no code is ever sent).
* Authentication is stood in for (the session authority's HTTP introspection); everything after it is the real API.
* One request at a time; a parallel commerce phase was not needed at this scale.
