# Financial authority — one policy, enforced by the application and by PostgreSQL (WP-C10, 2026-12-15)

> **Status: ENGINEERING. Not an Owner decision, not Owner acceptance.** No financial authority is in force anywhere.
> No Project-Owner key is registered in any standing database. Every production financial write and every
> delegation is **default deny** — at the application and at the database. The choices in §5 are the Owner's.

Baseline: published commit `e2b7e038` ("Advance M9, M10 and Commerce C9/C10 implementation"). This document records
work performed on the current working tree after that commit; it is uncommitted until the Owner's process commits it.

## 1. The defect corrected

At `e2b7e038`:

| Layer | What decided a Manager's financial write | Weakness |
| --- | --- | --- |
| Application (`core/financial_authority.py`) | An in-memory document loaded from `COMMERCE_FINANCIAL_AUTHORITY_FILE`, accepted when `approval_reference` was any non-empty text | A text is not proof that the Project Owner decided anything; anybody able to place a file and set an environment variable could activate financial authority |
| PostgreSQL `financial_records.pe_writer_insert` | Manager membership in force covering the shop | **No action check**: a holder of `commerce_app` with a verified Manager principal could insert any payment / refund / reversal record no Owner had approved |
| PostgreSQL `financial_delegations.pe_manager_insert` | Manager membership in force covering the shop | **No authority check**: a Manager could lend actions it did not hold |
| Revocation, Staff use | Membership and window checks only | A Staff use stayed valid in the database after the Manager's authority was withdrawn |

The two layers did not share one source and could disagree; the database was the weaker.

## 2. The mechanism (reuse, not invention)

PE already had an independently verifiable authority mechanism: **`pe_auth`** (`ops/db/assertions.py`) — RS256
assertions verified *inside PostgreSQL* against PUBLIC keys that only the provisioning (superuser) credential can
register, bound to one transaction, one presenting login role and a proof of possession of the presenter's key.
It already identifies every tenant principal and every building-review reviewer. This work adds **one key profile
and one purpose** to it — nothing new is trusted:

```
profile commerce-owner-decision   issuer pe-project-owner   audience pe-db:commerce
                                  purposes (owner_decision)  presenters (commerce_migrator)
profile twin-owner-decision       issuer pe-project-owner   audience pe-db:twin       (M10 C4 decisions)
```

| Object | Role |
| --- | --- |
| `owner_decisions` (`commerce/models/owner_decisions.py`) | The ONE record of an Owner decision: kind, the exact signed document text, its SHA-256, the Owner key id; `verified_*` filled by the database. Append-only for every role (statement trigger); migration-only (runtime roles read). |
| `owner_decisions_guard()` (`core/rls_financial.py`) | Accepts a row only when `pe_auth.claims('pe-db:commerce')` holds a verified assertion with `iss = pe-project-owner`, `pur = owner_decision`, `dkd` = the kind, `dsh` = the SHA-256 the database recomputes from the stored text, `okid` = a `pe-project-owner` key in force; validates the document (catalogue keys only, known outcomes, no proposal, delegable ⊆ held payment actions, nothing for the Owner or Staff). |
| `commerce_financial_authority_in_force` (view) | The latest financial-authority decision, **while the key it was signed with is in force** (`pe_auth.key_status`). Revoking the Owner key withdraws it. A later decision supersedes; a withdrawal is a decision with an empty `manager` map. |
| Row policies `pe_writer_insert`, `pe_manager_insert`, `pe_governor_insert` | Now also require the action (or the grant) in that view. |
| Row guards `financial_records_guard`, `financial_delegations_guard`, `financial_delegation_revocations_guard` | Bind **every writer** (the table owner included): the permission must be the one the record type is written under; a Manager record needs the action `allowed` (or `approval_required` with the in-app approval consumed in the same transaction); a Staff record needs the action lendable *now*; a delegation needs `staff.delegation.grant` allowed and every lent action lendable; a Manager revokes only while it may grant (the Owner always may). |
| `fa.current(db)` (`core/financial_authority.py`) | The application's reading — **the same view** on PostgreSQL. SQLite (tests / development) reads the latest row unverified, and never in production. |
| `COMMERCE_FINANCIAL_AUTHORITY_FILE` | **Retired**: a non-empty value refuses the start. |

What the migration credential alone can do: nothing — without the Owner's signature the guard refuses the row.
What a text `approval_reference`, a JSON file declaring itself approved, or a configuration flag can do: nothing.

### Threat model (stated honestly)

Not protected against: a database superuser (can register any key); the table-owner role (can `DISABLE TRIGGER` on
its own tables — unchanged, documented in `ops/db/privileges.py`); compromise of the Owner's private key. The
Owner's key's SPKI fingerprint should be recorded in the owner-decision register so a substituted key is
detectable (`pe_auth.issuer_key.spki_sha256`).

## 3. What did not change

- The Owner is read-only on financial records (policy + guard), whatever any decision says.
- Staff hold no financial write by role or duty profile; only through a bounded, revocable delegation.
- No onward delegation; delegations lend `payments.*` actions only.
- Append-only, hash-chained records; linked corrections; reconciliation; idempotency.
- No money moves; the rail stays the inert stub; eTIMS stays disabled.

## 4. Shop-order commission (correction of the same date)

The new shop-order settlement used `settings.commission_bps` (the legacy single-listing 3 %). That inherited an
unapproved commission. Now every shop-order settlement and receipt carries `commission_status = 'not_assessed'`,
`commission_cents = 0`, `net_to_shop_cents = gross`; the rail's `collect_commission` is not called; a CHECK refuses a
deduction without an assessment; the customer's receipt states nothing about commission. The legacy single-listing
order/settlement flow is unchanged (regression: `tests/test_financial_records.py::
test_a_shop_order_sale_does_not_inherit_the_unapproved_legacy_commission`). Upgraded databases: the new column is
added NULLable and the CHECKs `NOT VALID` — rows written before stay as written (append-only), every new row is
bound. **NEEDS OWNER DECISION:** whether, and at what rate, commission applies to shop-order sales.

## 5. The Project Owner's minimum choices (none taken here)

1. **Owner signing key.** Generate an RSA-2048+ key pair offline, keep the private key off every server, and have
   the provisioning operator register the PUBLIC key under profile `commerce-owner-decision` (and, for M10,
   `twin-owner-decision`): `python -m PE.ops.db assertion-key-register --profile commerce-owner-decision …`.
   Record the key id and SPKI SHA-256 in the owner-decision register. *Alternative:* designate a different,
   already-existing verifiable identity (e.g. a Weespas account with step-up) — that needs an issuer process to
   sign on the Owner's behalf, i.e. more trusted code; not recommended.
2. **The authority itself** (plan 15 F-09): which of `payments.cash.record`, `payments.payment.take`,
   `payments.refund.issue`, `payments.reversal.issue`, `payments.correction.record`, `payments.adjustment.record`,
   `payments.chargeback.record` a Manager holds (`allowed` / `approval_required` / `denied`), whether a Manager may
   grant delegations (`staff.delegation.grant`), and which held payment actions are lendable.
3. **Recording procedure** (operator + Owner):
   `owner_decision digest DOC.json` → Owner verifies the text and signs an assertion with claims
   `{aud: pe-db:commerce, pur: owner_decision, dkd: financial_authority, dsh: <digest>, okid: <kid>, cnf: <presenter
   JWK from "owner_decision presenter-key">}` valid ≤ 5 min → operator runs `owner_decision record …` →
   `owner_decision status`. *No signing tool is provided in this repository on purpose.*
4. **Withdrawal:** a new decision with `"manager": {}`; or revoke the key (withdraws every decision it signed).

Until (1)–(3) happen: production financial writes and delegations remain refused by both layers.

## 6. Evidence

| Test module | What it proves | Database |
| --- | --- | --- |
| `tests/test_financial_authority_postgres.py` | The 13 mandatory direct-SQL refusals (§7.4 of the assignment) with no authority in force; positive Manager/Staff paths under a synthetic TEST-ONLY decision and refusal after its withdrawal; application = database on every case; the Owner decision refused when unsigned, self-declared, mis-signed, signed with a tenant key, a proposal, overreaching, or written by a runtime role; revoking the Owner key withdraws the decision | disposable PostgreSQL, production role model, real `commerce_app` / migrator |
| `tests/test_financial_records_append_only_postgres.py` | Append-only matrix, chain, tenant isolation, readiness, upgrade (pre-existing, rerun) | same |
| `tests/test_financial_records.py`, `test_financial_delegation.py`, `test_financial_permissions.py` | API engine under default deny and under recorded TEST-ONLY decisions; commission not inherited | SQLite and PostgreSQL |

Exact runs, counts and evidence files: `docs/commerce/wp-c10-acceptance-record.md` §8 (reconciliation of
2026-12-15).
