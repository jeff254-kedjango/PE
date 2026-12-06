# Database identity assertions — design, threat model and operations

M7 security hardening, 2026-12-06. Implementation: `ops/db/assertions.py` (verifier SQL, key registry, signer,
presenter), `ops/db/assertion_keys.py` (key generation), `ops/db/__main__.py` (`assertion-key-*` commands),
`ops/db/privileges.py` (the `verifier` role of each model; provisioning and audit). Status: **engineering
implementation, uncommitted, awaiting Project Owner review** — nothing here is an Owner acceptance.

## 1. The defect

PostgreSQL row-level security in three services decided *who* a transaction acted for from values the database
could not authenticate:

| Service | Where | What any holder of the runtime credential could do |
|---|---|---|
| Commerce | `commerce_principal()` read `current_setting('pe.principal')` | `set_config('pe.principal', '<another account>', true)` as `commerce_app`: read and write another tenant's businesses, orders, receipts |
| Weespas documents | `weespas_doc_principal()` read `weespas.doc_principal / doc_user / doc_unlocked / doc_listing` | as `weespas_app`: claim another active account; forge an interested-document unlock for any listing; claim `listing_state` for any listing (read its documents' names / storage keys, append withdrawal events); as `weespas_worker`: claim `retention` |
| Twin | `twin_restricted_read(…, p_subject, p_role, …)`; `twin_reviewer` INSERT on `restricted_access_audit`; `adjudication_request.reviewer_subject`; `contribution_submission.contributor_subject` | as `twin_reviewer`: read a dwelling in another reviewer's name or with an invented role; write audit rows naming anyone; file a decision in another reviewer's name. As `twin_contributor`: file a contribution in another contributor's name. Roll back a read and keep the data without the audit row |

`current_user` proves the database credential, not the end user; a syntactically valid setting proves nothing.

## 2. The mechanism

An **assertion** is a compact JWS (RS256; header `typ: pe-dba+jwt`, `kid`) with claims
`iss, aud, pur, sub?, iat, exp, jti, cnf` (+ purpose-specific: Weespas `unl` / `lst` / `act`, twin `rol`, `sid`).

```
  issuer (holds a PRIVATE key)                  presenter (holds an EPHEMERAL presenter key)        PostgreSQL
  ───────────────────────────                   ─────────────────────────────────────────────        ──────────
  Weespas session authority ──introspection──▶  Commerce API (commerce_app)                ──▶  pe_auth.establish
     (aud pe-db:commerce, pur tenant)            (sends its presenter JWK as `cnf`)                  verifies, binds
  Weespas session authority ──introspection──▶  twin API (twin_reviewer / twin_contributor)──▶  to (pid, xact)
     (aud pe-db:twin, pur session, rol)
  Weespas API process (in-process) ───────────▶  Weespas API (weespas_app)                  ──▶  policies read
     (aud pe-db:weespas, pur user / listing_state)                                                  pe_auth.claims
  Weespas workers (in-process) ───────────────▶  Weespas workers (weespas_worker)
     (aud pe-db:weespas, pur retention / listing_state)
```

1. **Key registry** (`pe_auth.issuer_key`): PUBLIC keys only, each registered for ONE issuer, ONE audience, its
   purposes and the login roles that may present its assertions, with a maximum assertion lifetime (≤ 900 s), a
   validity window and revocation. Written only with the provisioning (superuser) credential. A key never changes
   (guard trigger); it is revoked once, or its end is brought forward. The Barrett constant for verification is
   computed by the database at registration.
2. **Verification in the database** (`pe_auth.establish(assertion, audience, proof)`, SECURITY DEFINER of the
   NOLOGIN `<svc>_verifier` role): RS256 in PL/pgSQL (PKCS #1 v1.5 — the whole encoded message is rebuilt and
   compared; e = 65537; Barrett reduction over `numeric`, exact constant via `div()`; checked against Python's
   `pow()` for random 2048–4096-bit moduli), then, against the database clock and the key's registration: key in
   force; `iss` = key's issuer; `aud` = requested audience = key's audience; `pur` among the key's purposes;
   `session_user` among the key's presenters; `exp` future, `iat` not future (60 s skew), lifetime ≤ the key's
   maximum; `jti` present; `dbn` (if present) = `current_database()`.
3. **Proof of possession** (RFC 7800 `cnf`): each presenting process generates an RSA key in memory at first use
   (never written or logged) and sends its public JWK to the issuer, which binds it into the assertion. In each
   transaction the presenter calls `pe_auth.challenge()` (= `<backend pid>.<transaction id>`, assigning the id) and
   signs `pe-dba-pop/1.<challenge>.<sha256(assertion)>`; `establish` verifies that proof with the `cnf` key. A
   copy of an assertion — from `pg_stat_activity` (visible to other sessions of the same role), a statement log, a
   dump, a network capture — is useless in any other transaction or session without the presenter's private key.
4. **Binding**: the verified claims are written to the UNLOGGED `pe_auth.binding`, keyed by backend pid and
   recording the postmaster start time and the transaction's `xid8`. `pe_auth.claims(audience)` returns them only
   while backend, postmaster, transaction, presenting role and audience match, the assertion has not expired and
   its key is still in force (revocation takes effect at the next statement). COMMIT, ROLLBACK, an exception, a
   rolled-back savepoint that established it, and the next borrower of a pooled connection all see no binding.
5. **Cache** (`pe_auth.verified`, UNLOGGED, per backend): a signature verified once is not verified again for the
   assertion's lifetime; the proof and every time / key / presenter check are repeated on every presentation. Rows
   are keyed per backend so no transaction waits on another backend's insert; expired rows are removed with
   `SKIP LOCKED`.
6. **Service policies read only `pe_auth.claims`**: Commerce `commerce_principal()` (pur `tenant`); Weespas
   `weespas_doc_principal()` / `_user()` / `_unlocked()` / `_listing()` / `_listing_active()` (and the anonymous
   `public` principal, the one value still taken from a setting: it opens public documents of active listings only,
   from the API credential only); twin `twin_verified_session()`, `twin_verified_reviewer()` and the
   `twin_verified_filer_check` trigger, plus Owner designations (`twin_operator_designation`, empty by default).

## 3. What it protects against — and what it does not

**Protects against** (each demonstrated by direct-SQL tests on real restricted roles — §5):

* a holder of a runtime database credential (leaked DSN, SQL injection, another process sharing the credential, an
  operator with `psql`) naming another account, a forged unlock, another listing, the retention purpose, a reviewer
  or contributor identity, or a reviewer role — through any custom setting, function argument or column value;
* altered, re-signed, foreign-key, wrong-issuer, wrong-audience, wrong-purpose, wrong-database, expired,
  over-long, `alg: none` and HS256-confusion assertions;
* an assertion presented by a credential its key does not name (the API key on the worker credential, a tenant
  assertion on a purpose role, the backup role, the twin read credential);
* replay of an assertion and proof captured from `pg_stat_activity`, logs or dumps, in another transaction or
  session; a binding surviving its transaction, a rollback, a savepoint rollback or a pooled reuse; a binding row
  restored from a backup into another cluster;
* writing, reading or redefining the verifier, the key registry or the bindings from a runtime role; SET ROLE to the
  verifier; a weakened installation (missing / outdated verifier, a principal function that reads a setting again,
  0018's spoofable twin reader still present, a key not registered for this credential) — start-up, `db_migrate
  status`, the preflight and the privilege audit refuse it.

**Does not protect against** (stated, not hidden):

* **A compromised issuer process.** The Weespas session authority can assert any Commerce / twin account; the
  Weespas API can assert any Weespas account and any unlock (it also holds the HS256 secret that is the root of
  every Weespas session, so this adds no new power); the workers can assert retention and listing state. Separate
  keys bound to purposes and presenting credentials limit each issuer to its own purposes. In a small deployment
  where the main Weespas app also serves `/internal/auth`, the API process holds the authority key as well.
* **A compromised presenter process during an assertion's lifetime.** Commerce (or the twin API) holding a user's
  assertion and its own presenter key can act as that user for ≤ the key's maximum lifetime (default 120 s) —
  the same exposure as the request that carried it.
* **Revocation latency at the database.** A revoked Weespas session is refused by every API at once (the session
  authority); a database binding made just before the revocation lasts until that assertion expires (≤ 120 s by
  default; ≤ the key's `max_lifetime_s`).
* **The truth of facts only the issuer can see.** The interested-document unlock lives in Redis; the database
  verifies that the API's key signed the unlock, not the Redis entry.
* **Superusers, the table owner (which can disable row security on its own tables) and the BYPASSRLS backup role**
  — unchanged from before.
* **OD-30 building-review acceptance — the residual recorded here on 2026-12-06 is CLOSED (post-checkpoint work on
  `85389df`, uncommitted, awaiting Owner review).** It read: "enforced by the application …, not by this mechanism:
  a holder of the `commerce_references` operator credential is not prevented by the database from writing an
  acceptance." Implemented as designed: the session authority issues a `building_review` assertion for the reviewer's
  own token (same private key, a second key id — profile `commerce-review`, presenter `commerce_references` only);
  `accept_review` presents it in the acceptance's transaction; `trg_shop_building_reviews_acceptance` refuses a review
  that becomes `accepted`, and `trg_business_identity_events_acceptance` an acceptance event not attributed to the
  verified reviewer, unless the asserted subject's latest row in `building_reviewer_designations` is a `designate` in
  force (`commerce/core/rls.py REVIEW_GUARD_DDL`; `commerce/tests/test_od30_database_enforcement_postgres.py`). The
  designation process is unchanged: append-only, migration credential only, nobody by default.
  **What remains, by design of OD-28:** `commerce_references` is also the credential that APPLIES twin reference
  results to shops (`pe_references_update`), so its holder can still write a shop's building reference directly —
  the guard guarantees that no *acceptance* (the review's state, its event in the business log) exists without a
  verified designated reviewer, not that the operator credential cannot move a shop. Binding the apply path to a
  verified twin result would be a new control and is not part of OD-30.

## 4. Operations

Provisioning order (a new database or an upgrade):

1. `python -m PE.ops.db provision --service <svc> --database <name>` (superuser): creates `<svc>_verifier`
   (NOLOGIN), installs / upgrades `pe_auth` owned by it, grants EXECUTE of the verifier functions to the runtime
   roles and the owner, SELECT on `pe_auth` to the backup role. Idempotent.
2. Keys — per environment, never shared between environments:
   * `python -m PE.ops.db.assertion_keys generate --private <issuer-key.pem> --public <issuer-key.pub.pem>`
   * `python -m PE.ops.db assertion-key-register --service <svc> --database <name> --profile <profile> --kid <kid>
     --public-key <issuer-key.pub.pem>` with profiles `commerce-tenant` (authority → Commerce), `commerce-review`
     (authority → Commerce, OD-30 acceptances: the SAME public key registered under the review key id — by default
     `<kid>.review`, or `AUTHORITY_DB_ASSERTION_REVIEW_KID`), `twin-session` (authority → twin), `weespas-api`,
     `weespas-worker`. Without the `commerce-review` key no building review can be accepted (fail closed).
3. Issuer configuration: Weespas authority `AUTHORITY_DB_ASSERTION_KEY_PATH` / `_KID` (`_TTL_S`, default 120);
   Weespas API `DB_ASSERTION_KEY_PATH` / `_KID`, `DB_ASSERTION_ISSUER=weespas-api`; Weespas workers the same with
   `weespas-worker` and the workers' key.
4. Migrations: Commerce `db_migrate apply` (row security reads `pe_auth`); Weespas `db_migrate upgrade`
   (`d2e3f4a5b6c7`); twin `migrate apply` (0021). Each refuses without the verifier.
5. Twin designations (Owner decisions, migration credential): `INSERT INTO twin_operator_designation (subject,
   capability, action, designated_by, approval_reference)` — capability `identity_review` or `data_contribution`.
   **None is created by engineering.** Without a designation every restricted read, decision and contribution is
   refused by the database.

Rotation: generate a new pair under a new kid, register it, switch the issuer, revoke the old kid
(`assertion-key-revoke --kid … --reason …`) once its assertions have expired. Revocation is final and takes effect
at the next statement of every transaction that bound an assertion of that key.

Downgrade: every migration of this change retains its protection on downgrade (the previous release then fails
closed for signed-in document access / tenant rows); restoring the setting-based functions by hand reopens the
defect.

Cost (measured on the development laptop, load 6–16): RSA signature verification ≈ 2–5 ms per new assertion in
PL/pgSQL; every presentation additionally verifies a proof (one RSA verification) and costs one extra round trip
(`challenge()`); each binding is one write to an UNLOGGED table, which assigns a transaction id even to a read-only
transaction.
