"""Row-level security and guards of the financial tables (M10 / WP-C10) — part of core/rls.py's policy set.

Plain literal SQL (no statement is built from input), in the manner of core/rls_governance.py and
core/rls_operations.py. The same boundary as the API (core/financial_context.py, services/financial_records.py,
services/financial_delegation.py), enforced by PostgreSQL for whoever holds the runtime credential:

  * the principal is the DATABASE-VERIFIED assertion's (``commerce_principal()``) — never a setting;
  * every table here is APPEND-ONLY for every role: ops/db/privileges.py COMMERCE.append_only revokes UPDATE / DELETE
    / TRUNCATE from the runtime and purpose roles (``commerce_app`` included), and the statement trigger
    ``commerce_append_only()`` refuses them for everybody else — the owner of the tables too. A correction is a new
    row; nothing here is ever rewritten;
  * the OWNER of a business READS its financial records and WRITES NONE — refused by the insert policy and, for any
    writer, by the guard;
  * a MANAGER whose membership in force covers the shop may write (which actions is the permission engine's — an
    Owner-approved financial authority, core/financial_authority.py; the database keeps the tenant and role boundary);
  * a STAFF member writes ONLY under a delegation IN FORCE for that person, shop and action, judged by the database
    at ``statement_timestamp()`` on every insert: inside its window, not revoked, the recipient's Staff membership
    and the granting Manager's membership both in force. An expired or revoked delegation therefore opens nothing on
    the NEXT statement — inside a live Weespas session, inside an open transaction, on any pooled connection;
  * a delegation is granted by a Manager (never the Owner, never Staff — no onward delegation), as itself, for a Staff
    member, and lends payment actions only;
  * a CUSTOMER reads the financial records and the receipt of its own order, and nothing of the shop's;
  * the chain: a record continues the chain of its order (``seq``, ``prev_hash``, ``state_before``), its ``row_hash``
    IS the hash of its content, a correction references a record of the same order, and the net of an order stays
    between zero and its payment — for every writer.

``commerce_financial_delegations_in_force`` is an OWNER-OWNED security-barrier view (the pattern of core/rls.py VIEWS
and core/rls_governance.py ``commerce_manager_scopes`` — no SECURITY DEFINER function is added): it reads with its
owner's rights and returns only the delegations of the VERIFIED principal that are usable now. It is what lets the
database judge the granting Manager's membership, which the Staff member's own policies do not show it.

Who reaches what (policies for commerce_app; one purpose role is named, for two tables):

  financial_records                  read: the Owner, a covering Manager, a Staff member holding a delegation in force
                                     for the shop, the acting person (its own rows), the order's customer.
                                     append: a covering Manager; a Staff member under a delegation in force.
  financial_delegations              read: the granting Manager, the recipient, the Owner, a covering Manager.
                                     append: a covering Manager, as itself.
  financial_delegation_revocations   read: whoever reads the delegation. append: the Owner or a covering Manager.
  shop_receipts                      read: the customer, the Owner, a covering Manager, a delegate in force, the
                                     issuer. append: the person who wrote the settlement record it binds.
  receipt_outbox                     read: the recipient; whoever reads the receipt; the dispatcher. append: with a
                                     receipt the writer can read, for that receipt's customer.
  receipt_delivery_attempts          read: whoever reads the event; the dispatcher. append: the dispatcher ONLY.
  receipt_statutory_references       read: whoever reads the receipt. append: NOBODY (OD-34: eTIMS is disabled).

The dispatcher of the receipt outbox is a cross-shop background job: it runs on the existing background-job
credential ``commerce_sweeper`` (core/tenancy.py purpose ``sweeper``) and records its purpose
(``receipt_outbox.dispatch``). That role gains exactly: read ``receipt_outbox``, read and append
``receipt_delivery_attempts`` — no financial record, no receipt, no delegation. ``commerce_weesstock`` and every other
purpose role reach NO row of these tables (docs/commerce/weestock-financial-record-contract.md).
"""
from __future__ import annotations

import re

from sqlalchemy import text

from PE.commerce.core import permissions as _perms

# ----------------------------- the ONE financial authority (2026-12-15) -----------------------------
# Which financial writes a Manager holds, and which it may lend, is an Owner decision recorded in ``owner_decisions``
# (models/owner_decisions.py) and verified by the DATABASE (pe_auth). ``commerce_financial_authority_in_force`` — an
# owner-owned security-barrier view — is the only reading of it, for the policies and guards below AND for the
# application (core/financial_authority.py ``current``). No copy exists anywhere else that could disagree.
# No decision (production: no Project-Owner key is registered) → the view is EMPTY → every Manager financial write,
# every delegation and every Staff use is refused here, whatever the application decides.
_GRANT_KEY = "staff.delegation.grant"
_PAYMENT_KEYS = tuple(sorted(p.key for p in _perms.CATALOGUE
                             if p.kind == _perms.FINANCIAL_WRITE and not p.planned and p.area == "payments"))
assert all(re.fullmatch(r"[a-z][a-z_.]*", k) for k in (*_PAYMENT_KEYS, _GRANT_KEY))   # literal SQL below
_SQL_PAYMENT_KEYS = "ARRAY[" + ", ".join(f"'{k}'" for k in _PAYMENT_KEYS) + "]::text[]"
_SQL_MANAGER_KEYS = "ARRAY[" + ", ".join(f"'{k}'" for k in (*_PAYMENT_KEYS, _GRANT_KEY)) + "]::text[]"
OWNER_ISSUER, OWNER_PURPOSE, COMMERCE_AUDIENCE = "pe-project-owner", "owner_decision", "pe-db:commerce"
AUTHORITY_VIEW = "commerce_financial_authority_in_force"

# 06 §2 holds no class letter for a shop's financial records; plan 15 §8 item 7 names their class: confidential.
CLASSIFICATION: dict[str, str] = {
    "financial_records": "confidential",
    "financial_delegations": "confidential",
    "financial_delegation_revocations": "confidential",
    "shop_receipts": "confidential",
    "receipt_outbox": "confidential",
    "receipt_delivery_attempts": "confidential",
    "receipt_statutory_references": "confidential",
}
FINANCIAL_TABLES: tuple[str, ...] = tuple(CLASSIFICATION)
FINANCIAL_APPEND_ONLY: tuple[str, ...] = FINANCIAL_TABLES

_P = "(SELECT commerce_principal())"
# the shops of a business the verified principal OWNS
_OWNED = ("(SELECT s.id FROM shops s JOIN businesses b ON b.id = s.business_id "
          "WHERE b.owner_user_uuid = (SELECT commerce_principal()))")
# the shops a MANAGER membership in force of the verified principal covers (core/rls_governance.py)
_MANAGED = ("(SELECT s.id FROM commerce_manager_scopes ms JOIN shops s ON s.business_id = ms.business_id "
            "AND (ms.shop_id IS NULL OR ms.shop_id = s.id))")
# the shops where the verified principal holds a financial delegation in force
_DELEGATED = "(SELECT v.shop_id FROM commerce_financial_delegations_in_force v)"
_GOVERNED = "shop_id IN " + _OWNED + " OR shop_id IN " + _MANAGED

# the Manager HOLDS the record's action under the Owner-approved authority in force (the guard then requires, for an
# ``approval_required`` outcome, the in-app approval consumed in this very transaction)
_HELD = ("permission IN (SELECT a.action FROM " + AUTHORITY_VIEW + " a WHERE a.manager_outcome IN "
         "('allowed', 'approval_required'))")
# the action is lendable now (a Staff member's use: the Manager's authority is judged again at every use)
_LENDABLE = "permission IN (SELECT a.action FROM " + AUTHORITY_VIEW + " a WHERE a.delegable)"
# a Manager may grant (and therefore revoke) delegations
_MAY_GRANT = ("EXISTS (SELECT 1 FROM " + AUTHORITY_VIEW + " a WHERE a.action = '" + _GRANT_KEY
              + "' AND a.manager_outcome = 'allowed')")
# every action a delegation lends is lendable now
_ALL_LENDABLE = ("NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text((actions)::jsonb) x "
                 "WHERE x NOT IN (SELECT a.action FROM " + AUTHORITY_VIEW + " a WHERE a.delegable))")

_RECEIPT_VISIBLE = (
    "(receipt_kind = 'shop_order' AND EXISTS (SELECT 1 FROM shop_receipts r WHERE r.id = {t}.receipt_id)) "
    "OR (receipt_kind = 'order' AND EXISTS (SELECT 1 FROM receipts r WHERE r.id = {t}.receipt_id))")
_RECEIPT_OF_RECIPIENT = (
    "(receipt_kind = 'shop_order' AND EXISTS (SELECT 1 FROM shop_receipts r WHERE r.id = receipt_outbox.receipt_id "
    "AND r.buyer_uuid = receipt_outbox.recipient_user_uuid)) "
    "OR (receipt_kind = 'order' AND EXISTS (SELECT 1 FROM receipts r WHERE r.id = receipt_outbox.receipt_id "
    "AND r.buyer_uuid = receipt_outbox.recipient_user_uuid))")
_EVENT_VISIBLE = "EXISTS (SELECT 1 FROM receipt_outbox o WHERE o.id = receipt_delivery_attempts.outbox_id)"
# the customer of the order the record belongs to
_OWN_ORDER = (" OR EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = financial_records.shop_order_id "
              "AND o.buyer_uuid = (SELECT commerce_principal()))")
# who writes a record: a Manager (never under a delegation) …
_AS_MANAGER = "actor_role = 'manager' AND delegation_id IS NULL AND "
# … or a Staff member, under one of ITS delegations in force in that shop
_AS_DELEGATE = ("(actor_role = 'staff' AND delegation_id IN (SELECT v.delegation_id "
                "FROM commerce_financial_delegations_in_force v WHERE v.shop_id = financial_records.shop_id))")
# the receipt binds a settlement record the issuer itself wrote
_OWN_SETTLEMENT = ("EXISTS (SELECT 1 FROM financial_records r WHERE r.id = shop_receipts.settlement_record_id "
                   "AND r.actor_user_uuid = (SELECT commerce_principal()))")

# (table, policy name, command, USING, WITH CHECK, to)
FINANCIAL_POLICIES: tuple[tuple, ...] = (
    # --- financial records (append-only, hash-chained) -----------------------------------------------------------
    ("financial_records", "pe_party_select", "SELECT",
     _GOVERNED + " OR shop_id IN " + _DELEGATED + " OR actor_user_uuid = " + _P + _OWN_ORDER, None, "app"),
    ("financial_records", "pe_writer_insert", "INSERT", None,
     "actor_user_uuid = " + _P + " AND shop_id NOT IN " + _OWNED + " AND ((" + _AS_MANAGER + "shop_id IN " + _MANAGED
     + " AND " + _HELD + ") OR (" + _AS_DELEGATE + " AND " + _LENDABLE + "))", "app"),

    # --- delegations and their revocations (append-only) ---------------------------------------------------------
    ("financial_delegations", "pe_party_select", "SELECT",
     "granted_by = " + _P + " OR staff_user_uuid = " + _P + " OR " + _GOVERNED, None, "app"),
    ("financial_delegations", "pe_manager_insert", "INSERT", None,
     "granted_by = " + _P + " AND shop_id IN " + _MANAGED + " AND " + _MAY_GRANT + " AND " + _ALL_LENDABLE, "app"),
    ("financial_delegation_revocations", "pe_delegation_select", "SELECT",
     "EXISTS (SELECT 1 FROM financial_delegations d WHERE d.id = financial_delegation_revocations.delegation_id)",
     None, "app"),
    ("financial_delegation_revocations", "pe_governor_insert", "INSERT", None,
     "revoked_by = " + _P + " AND (shop_id IN " + _OWNED + " OR (shop_id IN " + _MANAGED + " AND " + _MAY_GRANT
     + "))", "app"),

    # --- the Owner decisions: every runtime role READS them (the authority view is their reading); only the
    #     migration credential, under the Project Owner's verified assertion, appends (owner_decisions_guard) ---------
    ("owner_decisions", "pe_read", "SELECT", "true", None, "app"),

    # --- the receipt of a shop-order sale (append-only) ----------------------------------------------------------
    ("shop_receipts", "pe_party_select", "SELECT",
     "buyer_uuid = " + _P + " OR issued_by = " + _P + " OR " + _GOVERNED + " OR shop_id IN " + _DELEGATED,
     None, "app"),
    ("shop_receipts", "pe_issuer_insert", "INSERT", None,
     "issued_by = " + _P + " AND " + _OWN_SETTLEMENT, "app"),

    # --- the transactional outbox and its delivery attempts (append-only) ----------------------------------------
    ("receipt_outbox", "pe_party_select", "SELECT",
     "recipient_user_uuid = " + _P + " OR " + _RECEIPT_VISIBLE.format(t="receipt_outbox"), None, "app"),
    ("receipt_outbox", "pe_receipt_insert", "INSERT", None, _RECEIPT_OF_RECIPIENT, "app"),
    ("receipt_outbox", "pe_dispatcher_select", "SELECT", "true", None, "sweeper"),
    ("receipt_delivery_attempts", "pe_event_select", "SELECT", _EVENT_VISIBLE, None, "app"),
    ("receipt_delivery_attempts", "pe_dispatcher_select", "SELECT", "true", None, "sweeper"),
    ("receipt_delivery_attempts", "pe_dispatcher_insert", "INSERT", None, _EVENT_VISIBLE, "sweeper"),

    # --- statutory references: readable with the receipt; NO runtime role writes one (OD-34) ---------------------
    ("receipt_statutory_references", "pe_receipt_select", "SELECT",
     _RECEIPT_VISIBLE.format(t="receipt_statutory_references"), None, "app"),
)

# (table, trigger, function, pg_trigger.tgtype) — registered in ops/db/privileges.py COMMERCE.guards, so a production
# start-up refuses a database without one of them (tests/test_financial_records_append_only_postgres.py keeps the
# lists equal). tgtype: ROW 1 | BEFORE 2 | INSERT 4 | DELETE 8 | UPDATE 16 | TRUNCATE 32.
FINANCIAL_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("financial_records", "trg_financial_records_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("financial_records", "trg_financial_records_guard", "financial_records_guard", 1 | 2 | 4),
    ("financial_delegations", "trg_financial_delegations_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("financial_delegations", "trg_financial_delegations_guard", "financial_delegations_guard", 1 | 2 | 4),
    ("financial_delegation_revocations", "trg_financial_delegation_revocations_append_only", "commerce_append_only",
     2 | 8 | 16 | 32),
    ("financial_delegation_revocations", "trg_financial_delegation_revocations_guard",
     "financial_delegation_revocations_guard", 1 | 2 | 4),
    ("shop_receipts", "trg_shop_receipts_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("shop_receipts", "trg_shop_receipts_guard", "shop_receipts_guard", 1 | 2 | 4),
    ("receipt_outbox", "trg_receipt_outbox_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("receipt_delivery_attempts", "trg_receipt_delivery_attempts_append_only", "commerce_append_only",
     2 | 8 | 16 | 32),
    ("receipt_statutory_references", "trg_receipt_statutory_references_append_only", "commerce_append_only",
     2 | 8 | 16 | 32),
)

# The Owner decisions (not financial data: the Owner's rule about it) — append-only for every role, and a row only
# under the Project Owner's verified assertion. Registered in ops/db/privileges.py COMMERCE.guards as well.
OWNER_DECISION_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("owner_decisions", "trg_owner_decisions_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("owner_decisions", "trg_owner_decisions_guard", "owner_decisions_guard", 1 | 2 | 4),
)

ORDER_STATE_VIEW = "commerce_shop_order_financial_states"
FINANCIAL_VIEWS: tuple[str, ...] = ("commerce_financial_delegations_in_force", AUTHORITY_VIEW, ORDER_STATE_VIEW)
FINANCIAL_FUNCTIONS: tuple[str, ...] = ("financial_records_guard", "financial_delegations_guard",
                                        "financial_delegation_revocations_guard", "shop_receipts_guard",
                                        "owner_decisions_guard", "idempotency_keys_financial_guard")


# The upgrade of a database built by the first M10 release (e2b7e03): the commission status of a settlement and of a
# receipt (2026-12-15: no unapproved commission on shop-order sales). Additive and idempotent; the CHECKs are added
# NOT VALID — they bind every NEW row, and the rows already written (append-only: never rewritten) keep NULL, i.e.
# "written before the status was recorded". core/database.py runs these with the other additive statements.
FINANCIAL_ADDITIVE_DDL: tuple[str, ...] = (
    # 2026-12-16 (C10 defect 1A): the request a financial Idempotency-Key stands for. NOT VALID: rows written before
    # it keep NULL (and services/operations.py refuses to replay them as financial: "idempotency-key-unverifiable").
    "ALTER TABLE idempotency_keys ADD COLUMN IF NOT EXISTS request_fingerprint VARCHAR(64)",
    """DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_idempotency_financial_fingerprint'
                      AND conrelid = 'idempotency_keys'::regclass) THEN
        ALTER TABLE idempotency_keys ADD CONSTRAINT ck_idempotency_financial_fingerprint CHECK (
            scope NOT LIKE 'fin-%' OR (request_fingerprint IS NOT NULL AND length(request_fingerprint) = 64))
            NOT VALID;
    END IF;
END $$""",
    "ALTER TABLE financial_records ADD COLUMN IF NOT EXISTS commission_status VARCHAR(16)",
    "ALTER TABLE shop_receipts ADD COLUMN IF NOT EXISTS commission_status VARCHAR(16)",
    """DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_financial_records_commission_status'
                      AND conrelid = 'financial_records'::regclass) THEN
        ALTER TABLE financial_records ADD CONSTRAINT ck_financial_records_commission_status CHECK (
            (record_type = 'settlement' AND commission_status IS NOT NULL
             AND commission_status IN ('not_assessed', 'assessed')
             AND (commission_status = 'assessed' OR commission_cents = 0))
            OR (record_type <> 'settlement' AND commission_status IS NULL)) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_shop_receipts_commission_status'
                      AND conrelid = 'shop_receipts'::regclass) THEN
        ALTER TABLE shop_receipts ADD CONSTRAINT ck_shop_receipts_commission_status CHECK (
            commission_status IS NOT NULL AND commission_status IN ('not_assessed', 'assessed')
            AND (commission_status = 'assessed' OR commission_cents = 0)) NOT VALID;
    END IF;
END $$""",
)


def _append_only_trigger(table: str) -> str:
    return f"""
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_{table}_append_only'
                      AND tgrelid = '{table}'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON {table} FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;"""  # nosec B608  # called below with the literal table names of FINANCIAL_APPEND_ONLY only


def _row_trigger(table: str, function: str) -> str:
    return f"""
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_{table}_guard'
                      AND tgrelid = '{table}'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_{table}_guard BEFORE INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION {function}();
    END IF;"""  # nosec B608  # literal table and function names of this module only


# The canonical content a record's row_hash covers is spelled out, literally, inside financial_records_guard below:
# the SAME fields, in the same order, joined by '|', as services/financial_records.py ``canonical``. The two are held
# together by test — every record of tests/test_financial_records_append_only_postgres.py is written through the
# service on PostgreSQL, where a divergence refuses it ("row_hash is not the hash of the record").

# Plain plpgsql running with the CALLER's rights (never SECURITY DEFINER). ``commerce_append_only()`` and the view
# ``commerce_manager_scopes`` are core/rls_governance.py's (installed before these).
# 2026-12-16 (C10 defect 1A): a financial idempotency key is bound to its request for good — no writer (the owner of
# the table included) may re-point it to another resource, scope, key or request. (Deleting an expired key stays
# possible: the key may then be used for a NEW request, never replay another one.)
IDEMPOTENCY_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION idempotency_keys_financial_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF (OLD.scope LIKE 'fin-%' OR NEW.scope LIKE 'fin-%')
       AND (NEW.scope, NEW.idem_key, NEW.order_id, NEW.request_fingerprint, NEW.status_code)
           IS DISTINCT FROM (OLD.scope, OLD.idem_key, OLD.order_id, OLD.request_fingerprint, OLD.status_code) THEN
        RAISE EXCEPTION 'idempotency_keys: a financial idempotency key stays bound to the request it stood for'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    """DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_idempotency_keys_financial_guard'
                      AND tgrelid = 'idempotency_keys'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_idempotency_keys_financial_guard BEFORE UPDATE ON idempotency_keys
            FOR EACH ROW EXECUTE FUNCTION idempotency_keys_financial_guard();
    END IF;
END $$""",
)
IDEMPOTENCY_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("idempotency_keys", "trg_idempotency_keys_financial_guard", "idempotency_keys_financial_guard", 1 | 2 | 16),
)

OWNER_DECISION_DDL: tuple[str, ...] = (
    # ---- an Owner decision is recorded only under the Project Owner's DATABASE-VERIFIED assertion --------------
    r"""
CREATE OR REPLACE FUNCTION owner_decisions_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    c jsonb := pe_auth.claims('pe-db:commerce');
    d jsonb;
BEGIN
    IF c IS NULL OR c ->> 'iss' IS DISTINCT FROM 'pe-project-owner' OR c ->> 'pur' IS DISTINCT FROM 'owner_decision' THEN
        RAISE EXCEPTION 'owner_decisions: an Owner decision is recorded only under a database-verified assertion of the Project Owner (issuer pe-project-owner, purpose owner_decision)'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.document_sha256 IS DISTINCT FROM encode(sha256(convert_to(NEW.document, 'UTF8')), 'hex')
       OR c ->> 'dsh' IS DISTINCT FROM NEW.document_sha256 OR c ->> 'dkd' IS DISTINCT FROM NEW.kind THEN
        RAISE EXCEPTION 'owner_decisions: the verified assertion does not sign this decision (kind, document digest)'
            USING ERRCODE = '42501';
    END IF;
    IF c ->> 'okid' IS DISTINCT FROM NEW.owner_kid OR NOT EXISTS (
           SELECT 1 FROM pe_auth.key_status('pe-db:commerce') k
            WHERE k.kid = NEW.owner_kid AND k.issuer = 'pe-project-owner' AND 'owner_decision' = ANY (k.purposes)
              AND k.in_force) THEN
        RAISE EXCEPTION 'owner_decisions: the decision names the Project-Owner key, in force, it was signed with'
            USING ERRCODE = '42501';
    END IF;
    -- pe_auth.claims does not return the key id the signature was verified with: with two Project-Owner keys in
    -- force, the claimed okid could name the OTHER key (and revoking the signer would not withdraw the decision).
    -- A decision is therefore recorded only while exactly ONE Project-Owner key is in force — then okid IS the signer.
    IF (SELECT count(*) FROM pe_auth.key_status('pe-db:commerce') k
         WHERE k.issuer = 'pe-project-owner' AND 'owner_decision' = ANY (k.purposes) AND k.in_force) <> 1 THEN
        RAISE EXCEPTION 'owner_decisions: a decision is recorded only while exactly one Project-Owner key is in force (key rotation: revoke the old key first)'
            USING ERRCODE = '42501';
    END IF;
    BEGIN
        d := NEW.document::jsonb;
    EXCEPTION WHEN others THEN
        RAISE EXCEPTION 'owner_decisions: a decision document is a JSON object' USING ERRCODE = '23514';
    END;
    IF jsonb_typeof(d) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'owner_decisions: a decision document is a JSON object' USING ERRCODE = '23514';
    END IF;
    IF NEW.kind = 'financial_authority' THEN
        IF EXISTS (SELECT 1 FROM jsonb_object_keys(d) x
                    WHERE x NOT IN ('manager', 'delegable', 'note', 'approval_reference', 'status'))
           OR lower(coalesce(d ->> 'status', '')) LIKE 'proposal%'
           OR jsonb_typeof(coalesce(d -> 'manager', '{}'::jsonb)) IS DISTINCT FROM 'object'
           OR jsonb_typeof(coalesce(d -> 'delegable', '[]'::jsonb)) IS DISTINCT FROM 'array' THEN
            RAISE EXCEPTION 'owner_decisions: a financial authority holds manager {action: outcome} and delegable [actions] only, and is no proposal'
                USING ERRCODE = '23514';
        END IF;
        IF EXISTS (SELECT 1 FROM jsonb_each(coalesce(d -> 'manager', '{}'::jsonb)) m
                    WHERE NOT (m.key = ANY (@MANAGER_KEYS@)) OR jsonb_typeof(m.value) IS DISTINCT FROM 'string'
                       OR (m.value #>> '{}') NOT IN ('allowed', 'denied', 'approval_required')
                       OR (m.key = 'staff.delegation.grant' AND (m.value #>> '{}') = 'approval_required')) THEN
            RAISE EXCEPTION 'owner_decisions: a Manager holds only the financial writes of the catalogue, with a known outcome (nothing for the Owner or Staff by role)'
                USING ERRCODE = '23514';
        END IF;
        IF EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(d -> 'delegable', '[]'::jsonb)) x
                    WHERE jsonb_typeof(x) IS DISTINCT FROM 'string' OR NOT ((x #>> '{}') = ANY (@PAYMENT_KEYS@))
                       OR (d -> 'manager' ->> (x #>> '{}')) IS DISTINCT FROM 'allowed') THEN
            RAISE EXCEPTION 'owner_decisions: a Manager lends only payment actions it holds outright (no onward delegation)'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    NEW.verified_issuer := c ->> 'iss';
    NEW.verified_subject := c ->> 'sub';
    NEW.verified_at := statement_timestamp();
    NEW.recorded_by := session_user;
    NEW.recorded_at := statement_timestamp();
    RETURN NEW;
END $fn$
""".replace("@MANAGER_KEYS@", _SQL_MANAGER_KEYS).replace("@PAYMENT_KEYS@", _SQL_PAYMENT_KEYS),
    # ---- THE financial authority in force: the latest decision, while the Owner key it was signed with is in force
    r"""
CREATE OR REPLACE VIEW commerce_financial_authority_in_force WITH (security_barrier = true) AS
WITH latest AS (
    SELECT od.id, od.owner_kid, od.document::jsonb AS doc FROM owner_decisions od
     WHERE od.kind = 'financial_authority' ORDER BY od.id DESC LIMIT 1)
SELECT l.id AS decision_id, m.key AS action, m.value AS manager_outcome,
       (m.value = 'allowed' AND m.key = ANY (@PAYMENT_KEYS@)
        AND coalesce(l.doc -> 'delegable', '[]'::jsonb) ? m.key) AS delegable
  FROM latest l
  CROSS JOIN LATERAL jsonb_each_text(coalesce(l.doc -> 'manager', '{}'::jsonb)) m
 WHERE m.key = ANY (@MANAGER_KEYS@) AND m.value IN ('allowed', 'denied', 'approval_required')
   AND EXISTS (SELECT 1 FROM pe_auth.key_status('pe-db:commerce') k
                WHERE k.kid = l.owner_kid AND k.issuer = 'pe-project-owner' AND 'owner_decision' = ANY (k.purposes)
                  AND k.in_force)
""".replace("@MANAGER_KEYS@", _SQL_MANAGER_KEYS).replace("@PAYMENT_KEYS@", _SQL_PAYMENT_KEYS),
)

# 2026-12-17: the FINANCIAL STATE WORD of a shop order (none | paid | settled | partially_refunded | refunded |
# reversed) for exactly the people who can already read that order — its customer and the shop's Owner / members in
# force (the predicate of shop_orders.pe_party_select, core/rls_operations.py). Until this view the order payload
# said "none" for ever (a constant), so a paid order looked unpaid and the customer's receipt was never requested.
# Only the one word leaves the view: no amount, actor, record or receipt. A Staff member without a delegation cannot
# read financial_records (and still cannot); it learns "paid" for an order it serves, nothing more.
from PE.commerce.core.rls_operations import OPERATED_SHOPS as _OPERATED_SHOPS  # noqa: E402

ORDER_STATE_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE VIEW commerce_shop_order_financial_states WITH (security_barrier = true) AS
SELECT o.id AS shop_order_id,
       coalesce((SELECT r.state_after FROM financial_records r
                  WHERE r.shop_order_id = o.id ORDER BY r.seq DESC LIMIT 1), 'none') AS financial_state
  FROM shop_orders o
 WHERE o.buyer_uuid = (SELECT commerce_principal()) OR o.shop_id IN """ + _OPERATED_SHOPS,
)

FINANCIAL_GUARD_DDL: tuple[str, ...] = IDEMPOTENCY_GUARD_DDL + OWNER_DECISION_DDL + (
    # ---- the delegations of the VERIFIED principal that are usable NOW (owner-owned security-barrier view) -------
    r"""
CREATE OR REPLACE VIEW commerce_financial_delegations_in_force WITH (security_barrier = true) AS
SELECT DISTINCT d.id AS delegation_id, d.business_id, d.shop_id, d.actions
  FROM financial_delegations d
  JOIN memberships sm ON sm.id = d.staff_membership_id
  JOIN memberships gm ON gm.id = d.granter_membership_id
 WHERE d.staff_user_uuid = (SELECT commerce_principal())
   AND d.starts_at <= statement_timestamp() AND d.expires_at > statement_timestamp()
   AND NOT EXISTS (SELECT 1 FROM financial_delegation_revocations r WHERE r.delegation_id = d.id)
   AND sm.user_uuid = d.staff_user_uuid AND sm.role = 'staff' AND sm.business_id = d.business_id
   AND (sm.shop_id IS NULL OR sm.shop_id = d.shop_id)
   AND sm.revoked_at IS NULL AND sm.suspended_at IS NULL
   AND (sm.ends_at IS NULL OR sm.ends_at > statement_timestamp())
   AND gm.user_uuid = d.granted_by AND gm.role = 'manager' AND gm.business_id = d.business_id
   AND (gm.shop_id IS NULL OR gm.shop_id = d.shop_id)
   AND gm.revoked_at IS NULL AND gm.suspended_at IS NULL
   AND (gm.ends_at IS NULL OR gm.ends_at > statement_timestamp())
""",
    # ---- financial records: the chain, the links, the totals, the writer ----------------------------------------
    r"""
CREATE OR REPLACE FUNCTION financial_records_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p    text := commerce_principal();
    o    record;
    last record;
    pay  record;
    d    record;
    held record;
    net  bigint;
    pay_permission text;
BEGIN
    SELECT x.shop_id, x.business_id, x.currency, x.total_cents INTO o FROM shop_orders x WHERE x.id = NEW.shop_order_id;
    IF NOT FOUND OR o.shop_id IS DISTINCT FROM NEW.shop_id OR o.business_id IS DISTINCT FROM NEW.business_id THEN
        RAISE EXCEPTION 'financial_records: the order is not an order of the shop and business' USING ERRCODE = '23514';
    END IF;
    IF NEW.currency IS DISTINCT FROM o.currency THEN
        RAISE EXCEPTION 'financial_records: a record is in the currency of its order' USING ERRCODE = '23514';
    END IF;
    -- the chain of the order
    SELECT r.seq, r.row_hash, r.state_after INTO last FROM financial_records r
     WHERE r.shop_order_id = NEW.shop_order_id ORDER BY r.seq DESC LIMIT 1;
    IF NOT FOUND THEN
        IF NEW.seq <> 0 OR NEW.prev_hash IS NOT NULL OR NEW.state_before <> 'none' OR NEW.record_type <> 'payment' THEN
            RAISE EXCEPTION 'financial_records: the chain of an order begins with its payment' USING ERRCODE = '23514';
        END IF;
        IF NEW.amount_cents <> o.total_cents THEN
            RAISE EXCEPTION 'financial_records: a payment is the total of its order' USING ERRCODE = '23514';
        END IF;
    ELSE
        IF NEW.seq <> last.seq + 1 OR NEW.prev_hash IS DISTINCT FROM last.row_hash
           OR NEW.state_before IS DISTINCT FROM last.state_after THEN
            RAISE EXCEPTION 'financial_records: a record continues the chain of its order (seq, prev_hash, state_before)'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.record_type = 'payment' THEN
            RAISE EXCEPTION 'financial_records: an order has one payment; what follows is a linked record'
                USING ERRCODE = '23514';
        END IF;
        SELECT r.id, r.amount_cents, r.permission, r.actor_user_uuid, r.actor_role, r.delegation_id
          INTO pay FROM financial_records r
         WHERE r.id = NEW.payment_record_id AND r.shop_order_id = NEW.shop_order_id AND r.record_type = 'payment';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'financial_records: a linked record names the payment of its order' USING ERRCODE = '23514';
        END IF;
        pay_permission := pay.permission;
        IF NOT EXISTS (SELECT 1 FROM financial_records r
                        WHERE r.id = NEW.original_record_id AND r.shop_order_id = NEW.shop_order_id) THEN
            RAISE EXCEPTION 'financial_records: a correction references a record of the same order' USING ERRCODE = '23514';
        END IF;
        IF NEW.record_type = 'settlement' AND (NEW.original_record_id IS DISTINCT FROM pay.id
                                               OR NEW.amount_cents <> pay.amount_cents) THEN
            RAISE EXCEPTION 'financial_records: a settlement settles the payment of its order, in full' USING ERRCODE = '23514';
        END IF;
        -- 2026-12-16 (C10 defect 1C): a settlement is written by the SAME writer as the payment it settles, in the
        -- same capacity and under the same delegation — never by another Manager, another role or another grant
        IF NEW.record_type = 'settlement' AND (NEW.actor_user_uuid IS DISTINCT FROM pay.actor_user_uuid
                                               OR NEW.actor_role IS DISTINCT FROM pay.actor_role
                                               OR NEW.permission IS DISTINCT FROM pay.permission
                                               OR NEW.delegation_id IS DISTINCT FROM pay.delegation_id) THEN
            RAISE EXCEPTION 'financial_records: a settlement is attributed to the writer of the payment it settles (actor, role, permission, delegation)'
                USING ERRCODE = '42501';
        END IF;
        SELECT COALESCE(sum(r.effect_cents), 0) INTO net FROM financial_records r WHERE r.shop_order_id = NEW.shop_order_id;
        IF net + NEW.effect_cents < 0 OR net + NEW.effect_cents > pay.amount_cents THEN
            RAISE EXCEPTION 'financial_records: the net of an order stays between zero and its payment' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF NEW.row_hash IS DISTINCT FROM encode(sha256(convert_to(
        NEW.id
        || '|' || NEW.shop_order_id
        || '|' || NEW.seq::text
        || '|' || NEW.record_type
        || '|' || coalesce(NEW.method, '')
        || '|' || coalesce(NEW.original_record_id, '')
        || '|' || coalesce(NEW.payment_record_id, '')
        || '|' || NEW.amount_cents::text
        || '|' || NEW.effect_cents::text
        || '|' || NEW.currency
        || '|' || coalesce(NEW.commission_cents::text, '')
        || '|' || coalesce(NEW.net_to_shop_cents::text, '')
        || coalesce('|commission_status=' || NEW.commission_status, '')
        || '|' || coalesce(NEW.rail_ref, '')
        || '|' || coalesce(NEW.reason, '')
        || '|' || NEW.actor_user_uuid
        || '|' || NEW.actor_role
        || '|' || NEW.permission
        || '|' || coalesce(NEW.delegation_id, '')
        || '|' || NEW.correlation_id
        || '|' || NEW.state_before
        || '|' || NEW.state_after
        || '|' || coalesce(NEW.prev_hash, ''),
        'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'financial_records: row_hash is not the hash of the record' USING ERRCODE = '23514';
    END IF;
    -- the writer
    IF p IS NOT NULL AND NEW.actor_user_uuid IS DISTINCT FROM p THEN
        RAISE EXCEPTION 'financial_records: a financial record is attributed to the verified person' USING ERRCODE = '42501';
    END IF;
    IF EXISTS (SELECT 1 FROM businesses b WHERE b.id = NEW.business_id AND b.owner_user_uuid = NEW.actor_user_uuid) THEN
        RAISE EXCEPTION 'financial_records: the Owner reads the financial records of the business and writes none'
            USING ERRCODE = '42501';
    END IF;
    -- the action IS the record: a caller cannot name another permission than the one its kind of record is written
    -- under (a settlement carries the permission of the payment it settles)
    IF NEW.permission IS DISTINCT FROM (CASE
           WHEN NEW.record_type = 'payment' AND NEW.method = 'cash' THEN 'payments.cash.record'
           WHEN NEW.record_type = 'payment' AND NEW.method = 'rail' THEN 'payments.payment.take'
           WHEN NEW.record_type = 'settlement' THEN pay_permission
           WHEN NEW.record_type = 'refund' THEN 'payments.refund.issue'
           WHEN NEW.record_type = 'reversal' THEN 'payments.reversal.issue'
           WHEN NEW.record_type = 'correction' THEN 'payments.correction.record'
           WHEN NEW.record_type = 'adjustment' THEN 'payments.adjustment.record'
           WHEN NEW.record_type = 'chargeback' THEN 'payments.chargeback.record' END) THEN
        RAISE EXCEPTION 'financial_records: the permission is the one this kind of record is written under'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.delegation_id IS NOT NULL THEN
        SELECT x.* INTO d FROM financial_delegations x WHERE x.id = NEW.delegation_id;
        IF NOT FOUND OR d.staff_user_uuid IS DISTINCT FROM NEW.actor_user_uuid OR d.shop_id IS DISTINCT FROM NEW.shop_id
           OR d.business_id IS DISTINCT FROM NEW.business_id
           OR NOT jsonb_exists((d.actions)::jsonb, NEW.permission)
           OR d.starts_at > statement_timestamp() OR d.expires_at <= statement_timestamp()
           OR EXISTS (SELECT 1 FROM financial_delegation_revocations r WHERE r.delegation_id = d.id)
           OR (p IS NOT NULL AND NOT EXISTS (SELECT 1 FROM commerce_financial_delegations_in_force v
                                              WHERE v.delegation_id = NEW.delegation_id)) THEN
            RAISE EXCEPTION 'financial_records: the delegation is not in force for this person, shop and action'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    -- the Owner-approved authority IN FORCE (commerce_financial_authority_in_force), judged here for every writer:
    -- none in force → no Manager writes and no delegation is usable
    SELECT a.manager_outcome, a.delegable INTO held FROM commerce_financial_authority_in_force a
     WHERE a.action = NEW.permission;
    IF NEW.actor_role = 'manager' THEN
        IF NOT FOUND OR held.manager_outcome = 'denied' OR (held.manager_outcome = 'approval_required' AND NOT EXISTS (
               SELECT 1 FROM permission_approvals pa
                WHERE pa.requested_by = NEW.actor_user_uuid AND pa.shop_id = NEW.shop_id
                  AND pa.permission = NEW.permission AND pa.state = 'approved' AND pa.consumed_at IS NOT NULL
                  AND pa.xmin::text = (pg_current_xact_id()::text::numeric % 4294967296)::text)) THEN
            RAISE EXCEPTION 'financial_records: the Manager does not hold this financial action under an Owner-approved authority in force'
                USING ERRCODE = '42501';
        END IF;
    ELSIF NEW.delegation_id IS NOT NULL AND (NOT FOUND OR NOT held.delegable) THEN
        -- (a Staff record naming no delegation is refused by CHECK ck_financial_records_actor and the policy)
        RAISE EXCEPTION 'financial_records: the action is not lendable under the Owner-approved authority in force'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    # ---- delegations: a Manager in force, as itself, to a Staff member in force; payment actions only -----------
    r"""
CREATE OR REPLACE FUNCTION financial_delegations_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
BEGIN
    IF NOT EXISTS (SELECT 1 FROM shops s WHERE s.id = NEW.shop_id AND s.business_id = NEW.business_id) THEN
        RAISE EXCEPTION 'financial_delegations: the shop is not a shop location of the business' USING ERRCODE = '23514';
    END IF;
    IF p IS NOT NULL AND NEW.granted_by IS DISTINCT FROM p THEN
        RAISE EXCEPTION 'financial_delegations: a delegation is granted by the verified person' USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM memberships m
                    WHERE m.id = NEW.granter_membership_id AND m.user_uuid = NEW.granted_by AND m.role = 'manager'
                      AND m.business_id = NEW.business_id AND (m.shop_id IS NULL OR m.shop_id = NEW.shop_id)
                      AND m.revoked_at IS NULL AND m.suspended_at IS NULL
                      AND (m.ends_at IS NULL OR (m.ends_at > statement_timestamp() AND m.ends_at >= NEW.expires_at))) THEN
        RAISE EXCEPTION 'financial_delegations: a delegation is granted by a Manager whose membership in force covers the shop, and does not outlast it'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM memberships m
                    WHERE m.id = NEW.staff_membership_id AND m.user_uuid = NEW.staff_user_uuid AND m.role = 'staff'
                      AND m.business_id = NEW.business_id AND (m.shop_id IS NULL OR m.shop_id = NEW.shop_id)
                      AND m.revoked_at IS NULL AND m.suspended_at IS NULL
                      AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())) THEN
        RAISE EXCEPTION 'financial_delegations: the recipient is a Staff member whose membership in force covers the shop'
            USING ERRCODE = '42501';
    END IF;
    IF jsonb_typeof((NEW.actions)::jsonb) IS DISTINCT FROM 'array' OR jsonb_array_length((NEW.actions)::jsonb) = 0
       OR EXISTS (SELECT 1 FROM jsonb_array_elements_text((NEW.actions)::jsonb) a WHERE a NOT LIKE 'payments.%') THEN
        RAISE EXCEPTION 'financial_delegations: a delegation lends payment actions only (no onward delegation)'
            USING ERRCODE = '23514';
    END IF;
    -- the Owner-approved authority IN FORCE: the Manager may grant, and every action lent is one it holds outright
    -- and may lend — none in force → no delegation at all
    IF NOT EXISTS (SELECT 1 FROM commerce_financial_authority_in_force a
                    WHERE a.action = 'staff.delegation.grant' AND a.manager_outcome = 'allowed') THEN
        RAISE EXCEPTION 'financial_delegations: no Owner-approved authority in force lets a Manager grant a delegation'
            USING ERRCODE = '42501';
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements_text((NEW.actions)::jsonb) x
                WHERE x NOT IN (SELECT a.action FROM commerce_financial_authority_in_force a WHERE a.delegable)) THEN
        RAISE EXCEPTION 'financial_delegations: a Manager lends only actions it holds and may lend under the Owner-approved authority in force'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    # ---- revocations: of an existing delegation, once (unique), by the Owner or a covering Manager, as itself ----
    r"""
CREATE OR REPLACE FUNCTION financial_delegation_revocations_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
BEGIN
    IF NOT EXISTS (SELECT 1 FROM financial_delegations d WHERE d.id = NEW.delegation_id
                      AND d.business_id = NEW.business_id AND d.shop_id = NEW.shop_id) THEN
        RAISE EXCEPTION 'financial_delegation_revocations: the revocation names a delegation of the shop' USING ERRCODE = '23514';
    END IF;
    IF p IS NOT NULL AND NEW.revoked_by IS DISTINCT FROM p THEN
        RAISE EXCEPTION 'financial_delegation_revocations: a revocation is attributed to the verified person' USING ERRCODE = '42501';
    END IF;
    IF NEW.revoked_role = 'owner' THEN
        IF NOT EXISTS (SELECT 1 FROM businesses b WHERE b.id = NEW.business_id AND b.owner_user_uuid = NEW.revoked_by) THEN
            RAISE EXCEPTION 'financial_delegation_revocations: not the Owner of the business' USING ERRCODE = '42501';
        END IF;
    ELSIF NOT EXISTS (SELECT 1 FROM memberships m
                       WHERE m.user_uuid = NEW.revoked_by AND m.role = 'manager' AND m.business_id = NEW.business_id
                         AND (m.shop_id IS NULL OR m.shop_id = NEW.shop_id)
                         AND m.revoked_at IS NULL AND m.suspended_at IS NULL
                         AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp())) THEN
        RAISE EXCEPTION 'financial_delegation_revocations: not a Manager whose membership in force covers the shop' USING ERRCODE = '42501';
    ELSIF NOT EXISTS (SELECT 1 FROM commerce_financial_authority_in_force a
                       WHERE a.action = 'staff.delegation.grant' AND a.manager_outcome = 'allowed') THEN
        RAISE EXCEPTION 'financial_delegation_revocations: a Manager revokes a delegation only while it may grant one (the Owner always may)'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    # ---- receipts: the receipt IS the settled sale it binds ------------------------------------------------------
    r"""
CREATE OR REPLACE FUNCTION shop_receipts_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
    s record;
BEGIN
    SELECT r.* INTO s FROM financial_records r
     WHERE r.id = NEW.settlement_record_id AND r.shop_order_id = NEW.shop_order_id AND r.record_type = 'settlement';
    IF NOT FOUND OR s.shop_id IS DISTINCT FROM NEW.shop_id OR s.business_id IS DISTINCT FROM NEW.business_id
       OR s.payment_record_id IS DISTINCT FROM NEW.payment_record_id OR s.amount_cents <> NEW.gross_cents
       OR s.commission_cents IS DISTINCT FROM NEW.commission_cents
       OR s.net_to_shop_cents IS DISTINCT FROM NEW.net_to_shop_cents
       OR s.commission_status IS DISTINCT FROM NEW.commission_status
       OR s.currency IS DISTINCT FROM NEW.currency OR s.row_hash IS DISTINCT FROM NEW.chain_tip_hash THEN
        RAISE EXCEPTION 'shop_receipts: a receipt states the settlement record it binds, exactly' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = NEW.shop_order_id AND o.buyer_uuid = NEW.buyer_uuid) THEN
        RAISE EXCEPTION 'shop_receipts: a receipt is the receipt of the customer of its order' USING ERRCODE = '23514';
    END IF;
    IF p IS NOT NULL AND NEW.issued_by IS DISTINCT FROM p THEN
        RAISE EXCEPTION 'shop_receipts: a receipt is issued by the verified person' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    "DO $$ BEGIN" + "".join(_append_only_trigger(t) for t in FINANCIAL_APPEND_ONLY)
    + _row_trigger("financial_records", "financial_records_guard")
    + _row_trigger("financial_delegations", "financial_delegations_guard")
    + _row_trigger("financial_delegation_revocations", "financial_delegation_revocations_guard")
    + _row_trigger("shop_receipts", "shop_receipts_guard")
    + _append_only_trigger("owner_decisions") + _row_trigger("owner_decisions", "owner_decisions_guard")
    + "\nEND $$",
)
FINANCIAL_GUARD_DDL = FINANCIAL_GUARD_DDL + ORDER_STATE_DDL



def findings(conn) -> list[str]:
    """What makes this database unfit for the financial routes: the delegation view or a guard function missing.
    (The triggers themselves are COMMERCE.guards: ops/db/privileges.py runtime_self_check.) Catalog reads only."""
    out: list[str] = []
    for view in FINANCIAL_VIEWS:
        if not conn.execute(text("SELECT to_regclass(:v)"), {"v": view}).scalar():
            out.append(f"financial view {view} is missing")
    have = {r[0] for r in conn.execute(text(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = current_schema() AND p.proname = ANY(:f)"), {"f": list(FINANCIAL_FUNCTIONS)})}
    out += [f"financial guard function {f}() is missing" for f in FINANCIAL_FUNCTIONS if f not in have]
    return out
