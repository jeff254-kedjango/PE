"""The PostgreSQL privilege model of the Weespas services: who owns the schema, who may change it,
and what the everyday application credential can do.

Why it exists. The database guards (append-only triggers on the audit chain and the payment
ledger, the revocation invariants on `auth_sessions` / `users`) bind every role EXCEPT the owner of
the tables and superusers: an owner can `ALTER TABLE … DISABLE TRIGGER`, replace the guard function
or drop the table. Until this model, the application connected as that owner (it created the tables
at start-up), so a stolen application credential could switch every guard off.

The model, per database (role names are those of `WEESPAS` / `COMMERCE` below):

    <svc>_owner      NOLOGIN. Owns the database, the schema and every object in it. Nobody logs in
                     as it; it is only ever reached by SET ROLE from the migrator.
    <svc>_migrator   LOGIN, NOINHERIT, member of <svc>_owner. Holds no privilege of its own: a
                     migration must `SET ROLE <svc>_owner` first (the migration tools do), so every
                     object it creates is owned by the owner role and picks up the default
                     privileges below. Used only by the migration / administration process.
    readwrite roles  LOGIN, NOINHERIT, member of nothing. SELECT/INSERT/UPDATE/DELETE on the tables,
                     USAGE/SELECT on the sequences, and NOT UPDATE/DELETE on the append-only tables.
                     No TRUNCATE, TRIGGER or REFERENCES anywhere; no CREATE on the schema or the
                     database; no TEMP. One role per process kind (API, workers), so each credential
                     can be rotated and attributed on its own.
    readonly roles   LOGIN. SELECT only (the session authority process).
    submitter roles  (RoleModel.submitters) LOGIN, NOINHERIT. SELECT like a readonly role, plus INSERT on the
                     tables named for the role and NOTHING else: a credential that can file a request for
                     another process to act on, and cannot act itself (twin: the reviewer's decision request).
                     A submitter named in RoleModel.submitter_reads does NOT read like a readonly role: it holds
                     SELECT on the tables listed for it and on nothing else — no other table, no view, no
                     sequence, no default privilege for future objects (twin: the contribution credential).
    migration-only   (RoleModel.migration_only) reference / bookkeeping tables the readwrite roles may
                     only READ: schema-version records, the database identity marker, the curated
                     data-source catalogue. Only a migration (the owner role) writes them.
    <svc>_backup     LOGIN, NOINHERIT, BYPASSRLS, member of NO role. Explicit SELECT on the tables and
                     sequences of ITS OWN database's schema, SELECT on its large objects, USAGE on the
                     schema, CONNECT on the database — and the owner's default privileges give it
                     SELECT on every table / sequence a future migration creates. Nothing else: no
                     INSERT / UPDATE / DELETE / TRUNCATE / REFERENCES / TRIGGER, no USAGE on sequences
                     (nextval would change state), no grant option, no CREATE / TEMP, owns nothing.
                     It used to be a member of pg_read_all_data, which reads every table of EVERY
                     database the login can connect to (cluster-wide), yet still could not dump an
                     RLS-protected table or a large object. BYPASSRLS grants no access by itself: it
                     only stops row-level security from FILTERING rows of tables the role may already
                     SELECT — so a dump is complete, never silently partial (pg_dump runs with
                     row_security=off and fails rather than omit rows). backup_self_check() verifies
                     all of it from effective privileges; pg_backup refuses to run on any finding.

Every function here takes an open SQLAlchemy connection and runs plain SQL against the catalogs; the
security-relevant decisions are made by PostgreSQL, and the verification (`audit`,
`runtime_self_check`) reads effective privileges (has_*_privilege, pg_has_role), not configuration.
Proven against a real server by weespas/tests/postgres/test_privilege_separation.py and
commerce/tests/test_privilege_separation_postgres.py.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, replace
from typing import Iterable, Mapping, Optional, Sequence

from sqlalchemy import text

_ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# Predefined roles whose membership would hand a runtime credential the server's files, programs,
# or write access to every table (bypassing the append-only revokes).
_DANGEROUS_PREDEFINED = ("pg_execute_server_program", "pg_write_server_files", "pg_read_server_files",
                         "pg_write_all_data")
# Cluster-wide data access a per-database backup credential must never hold (pg_maintain: PG ≥ 17).
_CLUSTER_WIDE_DATA = ("pg_read_all_data", "pg_write_all_data", "pg_maintain")
# PostgreSQL lets ANY role create a large object (and then own it): EXECUTE on these is PUBLIC by
# default. Neither service uses large objects, so provision restricts creation to the owner role —
# the backup (and runtime) credentials can neither add data that way nor come to own anything.
# (Server-side lo_import is superuser-only already.)
_LO_CREATE_FUNCTIONS = ("pg_catalog.lo_create(oid)", "pg_catalog.lo_creat(integer)",
                        "pg_catalog.lo_from_bytea(oid, bytea)")


@dataclass(frozen=True)
class Guard:
    """A database trigger that enforces an invariant (it must exist, be enabled, fire on the right
    events at the right level, and call its function, which the owner role must own).

    `tgtype` is pg_trigger.tgtype: ROW 1 | BEFORE 2 | INSERT 4 | DELETE 8 | UPDATE 16 | TRUNCATE 32.
    A trigger with the right name that no longer fires on every event it must (re-created as
    `BEFORE DELETE` only, say) protects nothing against the rest: it is reported. None = unchecked."""
    table: str
    trigger: str
    function: str
    tgtype: Optional[int] = None


# FOR EACH STATEMENT, BEFORE UPDATE OR DELETE OR TRUNCATE (the append-only guards: e8f9a0b1c2d3).
APPEND_ONLY_TGTYPE = 2 | 8 | 16 | 32
# FOR EACH ROW, BEFORE UPDATE (the revocation invariants: d7e8f9a0b1c2).
ROW_BEFORE_UPDATE_TGTYPE = 1 | 2 | 16
# FOR EACH ROW, BEFORE UPDATE OR DELETE (twin: the mutable identity tables; weespas: the document history).
ROW_BEFORE_UPDATE_DELETE_TGTYPE = 1 | 2 | 8 | 16
# FOR EACH STATEMENT, BEFORE TRUNCATE (TRUNCATE has no row-level trigger: the companion of a row guard).
STATEMENT_BEFORE_TRUNCATE_TGTYPE = 2 | 32


class UnsafeLegacyRole(ValueError):
    """A --legacy-role that must never be treated as an ordinary application role (a superuser such
    as `postgres`, a role with administrative attributes, or one that can become such a role)."""


class TargetMismatch(RuntimeError):
    """The connection reached a database other than the one the operator confirmed."""


@dataclass(frozen=True)
class RoleModel:
    service: str
    owner: str
    migrator: str
    readwrite: tuple[str, ...]
    readonly: tuple[str, ...]
    backup: str
    append_only: tuple[str, ...] = ()
    guards: tuple[Guard, ...] = ()
    schema: str = "public"
    # Extensions a superuser must create (provision does): the owner role cannot.
    extensions: tuple[str, ...] = ()
    # Tables the readwrite roles may only SELECT (written by migrations, i.e. the owner role).
    migration_only: tuple[str, ...] = ()
    # (role, tables): roles that read like a readonly role and may INSERT into the named tables only.
    submitters: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # (submitter role, tables): a submitter listed here holds SELECT on THESE tables only — not "like a readonly role":
    # nothing on any other table, on any view or sequence, and nothing by default on what a future migration creates.
    # A table of restricted_read stays unreadable even when listed. twin: the contribution credential, which reads
    # the readiness records and (under row security, twin 0022) the rows the verified session itself filed.
    submitter_reads: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Tables only the readwrite roles and the backup may SELECT: the readonly and submitter roles get no SELECT
    # (a submitter named for the table still INSERTs into it). twin: the original bytes of a contributed file.
    restricted_read: tuple[str, ...] = ()
    # (function signature as regprocedure text, roles): the ONLY SECURITY DEFINER functions of the schema a runtime
    # role may EXECUTE, and which roles. Each is a reviewed write/read path (twin 0018: the audited dwelling read).
    # audit() reports any other SECURITY DEFINER function a runtime role can call, and for a listed one: an owner
    # other than the owner role, a search_path that is not pinned, EXECUTE for PUBLIC or for a role not listed.
    definer_functions: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Extension functions provision() marks LEAKPROOF (superuser only). Under row-level security PostgreSQL uses an
    # index for a caller's condition only when its operator is LEAKPROOF; a function listed here must reveal nothing
    # about its arguments but its result (twin 0018: PostGIS's bounding-box `&&`, so that the read credential's
    # spatial lookups keep their GiST index on a table with row security).
    leakproof_functions: tuple[str, ...] = ()
    # M7 security hardening (2026-12-06; ops/db/assertions.py): the NOLOGIN role that owns the database identity
    # assertion verifier (schema pe_auth: the registered public keys, the verified-assertion cache, the per-transaction
    # binding). It owns nothing else, belongs to no role and no role belongs to it; the runtime roles may only EXECUTE
    # its verifier functions. "" = no verifier (a model that reads no identity from the database).
    verifier: str = ""

    def __post_init__(self):
        for name in (self.owner, self.migrator, self.backup, *self.readwrite, *self.readonly, *self.submitter_roles,
                     *((self.verifier,) if self.verifier else ())):
            if not _ROLE_NAME.match(name):
                raise ValueError(f"invalid role name {name!r}")
        if len(set(self.all_roles)) != len(self.all_roles):
            raise ValueError("role names must be distinct")
        for role, _tables in self.submitter_reads:
            if role not in self.submitter_roles:
                raise ValueError(f"{role!r} has a read allow-list and is not a submitter role")

    @property
    def submitter_roles(self) -> tuple[str, ...]:
        return tuple(r for r, _ in self.submitters)

    def submitter_tables(self, role: str) -> tuple[str, ...]:
        return next((t for r, t in self.submitters if r == role), ())

    @property
    def narrow_submitters(self) -> tuple[str, ...]:
        """The submitter roles that read their allow-list only (submitter_reads)."""
        return tuple(r for r, _ in self.submitter_reads)

    def submitter_read_tables(self, role: str) -> Optional[tuple[str, ...]]:
        """The read allow-list of a narrow submitter; None for a role that reads like a readonly role."""
        return next((t for r, t in self.submitter_reads if r == role), None)

    @property
    def runtime(self) -> tuple[str, ...]:
        return self.readwrite + self.readonly + self.submitter_roles

    @property
    def all_roles(self) -> tuple[str, ...]:
        return (self.owner, self.migrator, *self.readwrite, *self.readonly, *self.submitter_roles, self.backup,
                *((self.verifier,) if self.verifier else ()))

    @property
    def login_roles(self) -> tuple[str, ...]:
        return (self.migrator, *self.readwrite, *self.readonly, *self.submitter_roles, self.backup)

    def with_prefix(self, prefix: str) -> "RoleModel":
        """The same model under prefixed role names (roles are cluster-wide: two databases on one
        cluster, or two tests, each get their own set)."""
        p = prefix.lower()
        return replace(self, owner=p + self.owner, migrator=p + self.migrator, backup=p + self.backup,
                       verifier=(p + self.verifier) if self.verifier else "",
                       readwrite=tuple(p + r for r in self.readwrite),
                       readonly=tuple(p + r for r in self.readonly),
                       submitters=tuple((p + r, t) for r, t in self.submitters),
                       submitter_reads=tuple((p + r, t) for r, t in self.submitter_reads),
                       definer_functions=tuple((f, tuple(p + r for r in roles)) for f, roles in self.definer_functions))


WEESPAS = RoleModel(
    service="weespas",
    owner="weespas_owner",
    migrator="weespas_migrator",
    # API server (main app) and Celery workers / beat: identical table access, separate credentials.
    readwrite=("weespas_app", "weespas_worker"),
    # The session authority process (authority_app; AUTHORITY_DATABASE_URL): it only reads.
    readonly=("weespas_authority",),
    backup="weespas_backup",
    # M7 security hardening: who a document transaction acts for is a VERIFIED assertion (ops/db/assertions.py)
    verifier="weespas_verifier",
    # property_document_events (b0c1d2e3f4a5): the history a document's availability to users is computed
    # from, and on which the six-month floor-plan rule decides a deletion. property_document_access_log
    # (c1d2e3f4a5b6): the record of every document access, refusal and action.
    append_only=("notification_audit", "payment_ledger", "property_document_events", "property_document_access_log"),
    # c1d2e3f4a5b6: the property documents are under row-level security (WEESPAS_ROW_SECURITY below); the
    # session authority has no purpose there, so it holds no SELECT on them at all.
    restricted_read=("property_documents", "property_document_events", "property_document_access_log"),
    guards=(
        Guard("notification_audit", "trg_notification_audit_no_update", "notification_audit_append_only",
              APPEND_ONLY_TGTYPE),
        Guard("payment_ledger", "trg_payment_ledger_no_update", "payment_ledger_append_only",
              APPEND_ONLY_TGTYPE),
        # A ROW guard plus a TRUNCATE guard, not one statement trigger: the table's foreign keys carry
        # referential actions, which PostgreSQL runs as statements on this table even when they match no
        # row (erasing ANY user account issues `UPDATE … SET actor_user_id = NULL`). The row guard lets
        # only that clearing of the actor reference through; a cascade that would DELETE history is refused.
        Guard("property_document_events", "trg_property_document_events_no_update",
              "property_document_events_append_only", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("property_document_events", "trg_property_document_events_no_truncate",
              "property_document_events_append_only", STATEMENT_BEFORE_TRUNCATE_TGTYPE),
        # c1d2e3f4a5b6: the access log (the same row + TRUNCATE pattern) and the document row guard (what
        # was uploaded never changes, a deletion is final, the six-month deletion only when due by the
        # database clock, the retention job never changes a sharing choice).
        Guard("property_document_access_log", "trg_property_document_access_log_no_update",
              "property_document_access_log_append_only", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("property_document_access_log", "trg_property_document_access_log_no_truncate",
              "property_document_access_log_append_only", STATEMENT_BEFORE_TRUNCATE_TGTYPE),
        Guard("property_documents", "trg_property_documents_guard", "property_documents_guard",
              ROW_BEFORE_UPDATE_TGTYPE),
        # d2e3f4a5b6c7 (M7): at COMMIT, a listing withdrawal / reactivation event agrees with the listing's actual
        # state (a deferred constraint trigger) — no withdrawal in the history of a listing that stayed active.
        Guard("property_document_events", "trg_property_document_events_listing_state",
              "property_document_events_listing_state_check", 1 | 4),
        Guard("auth_sessions", "pe_auth_sessions_guard", "pe_auth_sessions_guard", ROW_BEFORE_UPDATE_TGTYPE),
        Guard("users", "pe_users_auth_epoch_guard", "pe_users_auth_epoch_guard", ROW_BEFORE_UPDATE_TGTYPE),
    ),
)


@dataclass(frozen=True)
class RowSecurity:
    """A table under ENABLE + FORCE ROW LEVEL SECURITY with EXACTLY these policies, each PERMISSIVE and
    for PUBLIC (the policies decide by the transaction's principal, not by role grants). `policies`:
    (name, pg_policy.polcmd) — r SELECT, a INSERT, w UPDATE, d DELETE. A missing, disabled or unforced
    row security, a missing policy, and ANY extra policy (permissive policies are OR-ed: one more can
    only widen access) are findings."""
    table: str
    policies: tuple[tuple[str, str], ...]


# The property documents (c1d2e3f4a5b6; weespas/models/property_document_security.py). Production start-up
# (weespas/core/schema_check.py), `db_migrate status` and the migration audit refuse a database where any of
# this is missing; the helper functions must exist, owned by the owner and NOT SECURITY DEFINER.
WEESPAS_ROW_SECURITY = (
    RowSecurity("property_documents", (("pd_read", "r"), ("pd_create", "a"), ("pd_change", "w"),
                                       ("pd_remove", "d"))),
    RowSecurity("property_document_events", (("pde_read", "r"), ("pde_append", "a"), ("pde_owner_change", "w"),
                                             ("pde_owner_remove", "d"))),
    RowSecurity("property_document_access_log", (("pdal_read", "r"), ("pdal_append", "a"), ("pdal_owner_change", "w"),
                                                 ("pdal_owner_remove", "d"))),
)
WEESPAS_ROW_SECURITY_FUNCTIONS = (
    "weespas_doc_runtime_role", "weespas_doc_is_table_owner", "weespas_doc_principal", "weespas_doc_user",
    "weespas_doc_unlocked", "weespas_doc_listing", "weespas_doc_listing_active", "weespas_doc_owns_listing",
    "weespas_doc_shared", "weespas_doc_retention_due", "property_documents_guard",
)
# d2e3f4a5b6c7 (M7 security hardening): the principal comes from a database-verified assertion. These functions must
# read pe_auth.claims, and NO row-security function may read the caller-settable settings c1d2e3f4a5b6 used.
WEESPAS_VERIFIED_PRINCIPAL_FUNCTIONS = ("weespas_doc_principal", "weespas_doc_user", "weespas_doc_unlocked",
                                        "weespas_doc_listing", "weespas_doc_listing_active")
WEESPAS_FORGEABLE_SETTINGS = ("weespas.doc_user", "weespas.doc_unlocked", "weespas.doc_listing")
# The principals are bound to credentials by the role model's NAMES (<prefix>weespas_owner owns the tables;
# <prefix>weespas_app / <prefix>weespas_worker are admitted): weespas_doc_runtime_role().
WEESPAS_ROW_SECURITY_OWNER_SUFFIX = "weespas_owner"


def row_security_findings(conn, specs: Sequence[RowSecurity] = WEESPAS_ROW_SECURITY, *, schema: str = "public",
                          functions: Sequence[str] = WEESPAS_ROW_SECURITY_FUNCTIONS,
                          owner: Optional[str] = None) -> list[str]:
    """Every deviation from the declared row security (catalog reads only; any role can run it)."""
    out: list[str] = []
    for spec in specs:
        row = conn.execute(text("""
            SELECT c.oid, c.relrowsecurity, c.relforcerowsecurity, pg_get_userbyid(c.relowner)
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relname = :t AND c.relkind IN ('r', 'p')"""),
                           {"s": schema, "t": spec.table}).first()
        if row is None:
            out.append(f"row security: table {spec.table} does not exist")
            continue
        oid, enabled, forced, table_owner = row
        if not enabled:
            out.append(f"row security on {spec.table} is DISABLED")
        if not forced:
            out.append(f"row security on {spec.table} is not FORCED (its owner would bypass the policies)")
        if not str(table_owner).endswith(WEESPAS_ROW_SECURITY_OWNER_SUFFIX):
            out.append(f"row security on {spec.table}: owner {table_owner} does not follow the role model's "
                       f"naming (*{WEESPAS_ROW_SECURITY_OWNER_SUFFIX}); no runtime credential could be admitted")
        found = {name: (cmd, permissive, roles, qual, check) for name, cmd, permissive, roles, qual, check in
                 conn.execute(text("""
            SELECT polname, polcmd::text, polpermissive, polroles::oid[]::text, polqual IS NOT NULL,
                   polwithcheck IS NOT NULL
              FROM pg_policy WHERE polrelid = :o"""), {"o": oid})}
        expected = dict(spec.policies)
        for name, cmd in expected.items():
            if name not in found:
                out.append(f"row-security policy {name} on {spec.table} is MISSING")
                continue
            got_cmd, permissive, roles, qual, check = found[name]
            if got_cmd != cmd:
                out.append(f"row-security policy {name} on {spec.table} applies to command {got_cmd}, expected {cmd}")
            if not permissive:
                out.append(f"row-security policy {name} on {spec.table} is RESTRICTIVE, expected PERMISSIVE")
            if roles != "{0}":
                out.append(f"row-security policy {name} on {spec.table} applies to roles {roles}, expected PUBLIC")
            if cmd in ("r", "w", "d") and not qual:
                out.append(f"row-security policy {name} on {spec.table} has no USING expression")
            if cmd in ("a", "w") and not check:
                out.append(f"row-security policy {name} on {spec.table} has no WITH CHECK expression")
        for name in sorted(set(found) - set(expected)):
            out.append(f"unexpected row-security policy {name} on {spec.table} (an extra permissive policy "
                       "widens access)")
    if functions is WEESPAS_ROW_SECURITY_FUNCTIONS:
        out += _verified_principal_findings(conn, schema)
    defined = {}
    for name, secdef, fowner in conn.execute(text("""
            SELECT p.proname, p.prosecdef, pg_get_userbyid(p.proowner)
              FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = :s AND p.proname = ANY(:f)"""), {"s": schema, "f": list(functions)}):
        defined.setdefault(name, []).append((secdef, fowner))
    for fn in functions:
        rows = defined.get(fn)
        if not rows:
            out.append(f"row-security function {fn} is MISSING")
            continue
        if len(rows) > 1:
            out.append(f"row-security function {fn} is overloaded ({len(rows)} definitions)")
        for secdef, fowner in rows:
            if secdef:
                out.append(f"row-security function {fn} is SECURITY DEFINER (it must run with the caller's rights)")
            if owner and fowner != owner:
                out.append(f"row-security function {fn} is owned by {fowner}, expected {owner}")
    return out

def _verified_principal_findings(conn, schema: str) -> list[str]:
    """The document principal is the database-verified assertion's (d2e3f4a5b6c7): a database still on the setting-
    based functions of c1d2e3f4a5b6 (or one edited back to them) lets the runtime credential name any account."""
    from PE.ops.db import assertions
    out: list[str] = []
    if assertions.installed_version(conn) != assertions.VERSION:
        out.append("the database assertion verifier (pe_auth) is missing or outdated: provision the role model "
                   "(python -m PE.ops.db provision --service weespas)")
    bodies = {name: src for name, src in conn.execute(text("""
            SELECT p.proname, p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = :s AND p.proname = ANY(:f)"""), {"s": schema, "f": list(WEESPAS_ROW_SECURITY_FUNCTIONS)})}
    for fn in WEESPAS_VERIFIED_PRINCIPAL_FUNCTIONS:
        if fn in bodies and "pe_auth.claims('pe-db:weespas')" not in bodies[fn]:
            out.append(f"row-security function {fn} does not read the verified assertion (pe_auth.claims): "
                       "the principal could be set by the runtime credential")
    for fn, src in sorted(bodies.items()):
        for setting in WEESPAS_FORGEABLE_SETTINGS:
            if setting in src:
                out.append(f"row-security function {fn} reads the caller-settable setting {setting}")
    return out


COMMERCE = RoleModel(
    service="commerce",
    owner="commerce_owner",
    migrator="commerce_migrator",
    # OD-27 / OD-28 (Owner-approved direction, 2026-12-05): every commerce table has row-level security ENABLED and
    # FORCED (commerce/core/rls.py; COMMERCE_ROW_SECURITY below). commerce_app is the per-request role: its rows are
    # those of the transaction-local principal (commerce/core/tenancy.py). Each cross-shop purpose has its OWN login
    # role, named in its own policies only — the table grants are this model's readwrite / readonly grants, the rows
    # each role reaches are its policies' (a role with no policy on a table reaches no row of it):
    #   commerce_sweeper     the expiry sweeper: pending orders → EXPIRED, and their events
    #   commerce_references  building_references export / apply / reviews / accept (shops' building reference)
    #   commerce_staff       sponsored-cap decisions and staff comment moderation
    readwrite=("commerce_app", "commerce_sweeper", "commerce_references", "commerce_staff"),
    #   commerce_ranking     shop ranking: SETTLED orders of peer shops (read)
    #   commerce_weesstock   WeesStock market: orders / receipts / inquiries of CONSENTING sellers only (read)
    # M8 / WP-C8 (AC-C8-8): both read exactly as before, and may additionally INSERT into ONE table — the append-only
    # purpose log, where each cross-shop operation records its purpose under the role that ran it (row policies admit
    # a role's own purpose only: commerce/core/rls_governance.py). They are therefore "submitters" of this model.
    readonly=(),
    submitters=(("commerce_ranking", ("service_purpose_records",)),
                ("commerce_weesstock", ("service_purpose_records",))),
    backup="commerce_backup",
    # M7 security hardening: the tenant principal is a VERIFIED assertion of the session authority (ops/db/assertions.py)
    verifier="commerce_verifier",
    # The hash-chained order event log and the receipts: the service only ever INSERTs them
    # (models/order.py, models/receipt.py); the runtime role is refused UPDATE / DELETE / TRUNCATE.
    # business_identity_events (M7 / WP-C7, models/business.py): who created or changed a business,
    # a shop location or its building association — attribution the runtime role can only add to.
    # building_reviewer_designations (OD-30): the Project Owner's designations of building-review reviewers —
    # one row per decision, a withdrawal is a new row.
    # permission_decisions (M8 / WP-C8): the attribution of every sensitive action — actor, shop, permission, outcome,
    # approver. service_purpose_records (AC-C8-8): the purpose each cross-shop service operation recorded.
    append_only=("order_events", "receipts", "business_identity_events", "building_reviewer_designations",
                 "permission_decisions", "service_purpose_records",
                 # M9 / WP-C9 (core shop operations): the inventory ledger (every stock change: a mistake is corrected
                 # by a compensating row), stock transfers, the publication history of a catalogue item, the price
                 # snapshot of a shop order's lines and its fulfilment history.
                 "inventory_ledger", "stock_transfers", "catalogue_events", "shop_order_lines", "shop_order_events",
                 # M10 / WP-C10 (orders to money; commerce/models/finance.py): the hash-chained financial records of
                 # a shop order (a correction is a new linked row), the financial delegations and their revocations,
                 # the receipts of shop-order sales, the receipt outbox with its delivery attempts, and the statutory
                 # invoice references — every one append-only for every runtime and purpose role.
                 "financial_records", "financial_delegations", "financial_delegation_revocations", "shop_receipts",
                 "receipt_outbox", "receipt_delivery_attempts", "receipt_statutory_references",
                 # 2026-12-15: the Project-Owner decisions the service enforces (commerce/models/owner_decisions.py)
                 "owner_decisions",
                 # 2026-12-16: the development-data contract (commerce/models/development.py; dev/seed/) — rows exist
                 # only in a database marked disposable, written by the seeder through the migration credential
                 "synthetic_provenance", "dev_shop_placements", "dev_simulated_sales"),
    # Written by the migration credential only (building_references designate-reviewer / withdraw-reviewer): no
    # runtime or service role can designate a reviewer, itself included. owner_decisions (2026-12-15): the migration
    # credential presents the Project Owner's VERIFIED assertion — it records nothing on its own (owner_decisions_guard).
    migration_only=("building_reviewer_designations", "owner_decisions",
                    # 2026-12-16: the development-data contract — the runtime and purpose roles only read it
                    "synthetic_provenance", "dev_shop_placements", "dev_simulated_sales"),
    # shops.location_revision (WP-C7 hardening; commerce/core/database.py POSTGRES_LOCATION_REVISION_DDL):
    # the database counts every change of a shop's point and refuses a lower value, for every writer.
    # A twin reference result is applied only to the revision it was exported for, so a database
    # without this trigger (or with it disabled) could take a stale result for a current one.
    guards=(
        Guard("shops", "trg_shops_location_revision", "shops_location_revision_guard", ROW_BEFORE_UPDATE_TGTYPE),
        # OD-30: no role — the owner included — updates, deletes or truncates a reviewer designation.
        Guard("building_reviewer_designations", "trg_building_reviewer_designations_append_only",
              "building_reviewer_designations_append_only", APPEND_ONLY_TGTYPE),
        # OD-27 (commerce/core/rls.py): a party who is not a listing's seller (the buyer settling) changes only its
        # stock, by one unit; a shop never changes business (WP-C7), whoever writes it.
        Guard("listings", "trg_listings_party_write_guard", "listings_party_write_guard", ROW_BEFORE_UPDATE_TGTYPE),
        Guard("shops", "trg_shops_business_immutable", "shops_business_immutable", ROW_BEFORE_UPDATE_TGTYPE),
        # OD-30 at the database (post-checkpoint, 2026-12-06; commerce/core/rls.py REVIEW_GUARD_DDL): a review becomes
        # `accepted`, and an acceptance is logged, only under a database-verified building_review assertion of a
        # reviewer whose designation is in force. Without these the references credential could accept by itself.
        Guard("shop_building_reviews", "trg_shop_building_reviews_acceptance", "shop_building_review_acceptance_guard",
              1 | 2 | 4 | 16),
        Guard("business_identity_events", "trg_business_identity_events_acceptance",
              "business_identity_event_acceptance_guard", 1 | 2 | 4),
        # M8 / WP-C8 shop governance (commerce/core/rls_governance.py GOVERNANCE_GUARD_DDL), for every writer:
        # a membership is created only as its accepted invitation offered it, is never deleted, and changes only by
        # its revocation, once; an invitation is answered or revoked once; an approval is decided once by the Owner or
        # an active Manager of the shop who is not the requester, and used once; a permission decision that claims an
        # approval names a valid one; the decision log and the purpose log are append-only for every role.
        Guard("memberships", "trg_memberships_guard", "memberships_guard", 1 | 2 | 4 | 8 | 16),
        Guard("membership_invitations", "trg_membership_invitations_guard", "membership_invitations_guard",
              1 | 2 | 4 | 8 | 16),
        Guard("permission_approvals", "trg_permission_approvals_guard", "permission_approvals_guard",
              1 | 2 | 4 | 8 | 16),
        Guard("permission_decisions", "trg_permission_decisions_guard", "permission_decisions_guard", 1 | 2 | 4),
        Guard("permission_decisions", "trg_permission_decisions_append_only", "commerce_append_only",
              APPEND_ONLY_TGTYPE),
        Guard("service_purpose_records", "trg_service_purpose_records_append_only", "commerce_append_only",
              APPEND_ONLY_TGTYPE),
        # M9 / WP-C9 core shop operations (commerce/core/rls_operations.py OPERATIONS_GUARD_DDL), for every writer:
        # the ledger, the transfers, the publication history, the order lines and the fulfilment history are
        # append-only; a ledger row carries THE balance of the item it names, in its shop and business; a transfer
        # joins two shop locations of ONE business; a shop order only makes a legal fulfilment move, keeps its price
        # snapshot and is never deleted; a customer moves a variant's stock by what it ordered, no more; a member
        # (not the Owner) edits a shop's profile and location details only — never its point or building association.
        Guard("inventory_ledger", "trg_inventory_ledger_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("inventory_ledger", "trg_inventory_ledger_guard", "inventory_ledger_guard", 1 | 2 | 4),
        Guard("stock_transfers", "trg_stock_transfers_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("stock_transfers", "trg_stock_transfers_guard", "stock_transfers_guard", 1 | 2 | 4),
        Guard("catalogue_events", "trg_catalogue_events_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("shop_order_lines", "trg_shop_order_lines_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("shop_order_events", "trg_shop_order_events_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("shop_orders", "trg_shop_orders_guard", "shop_orders_guard", 1 | 2 | 8 | 16),
        Guard("listing_variants", "trg_listing_variants_party_write_guard", "listing_variants_party_write_guard",
              ROW_BEFORE_UPDATE_TGTYPE),
        Guard("shops", "trg_shops_member_write_guard", "shops_member_write_guard", ROW_BEFORE_UPDATE_TGTYPE),
        # M10 / WP-C10 orders to money (commerce/core/rls_financial.py FINANCIAL_GUARD_DDL), for every writer: the
        # seven financial tables are append-only (the statement trigger refuses the owner of the tables too); a
        # financial record continues the hash chain of its order, IS what its row_hash says, references a record of
        # the same order when it corrects one, keeps the order's net between zero and its payment, is never written
        # by the business Owner, and — written by a Staff member — names a delegation in force for that person, shop
        # and action at this statement; a delegation is granted by a Manager in force to a Staff member in force and
        # lends payment actions only; a revocation is the Owner's or a covering Manager's; a receipt states exactly
        # the settlement record it binds. A database without them lets a writer rewrite or forge financial history.
        Guard("financial_records", "trg_financial_records_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("financial_records", "trg_financial_records_guard", "financial_records_guard", 1 | 2 | 4),
        Guard("financial_delegations", "trg_financial_delegations_append_only", "commerce_append_only",
              APPEND_ONLY_TGTYPE),
        Guard("financial_delegations", "trg_financial_delegations_guard", "financial_delegations_guard", 1 | 2 | 4),
        Guard("financial_delegation_revocations", "trg_financial_delegation_revocations_append_only",
              "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("financial_delegation_revocations", "trg_financial_delegation_revocations_guard",
              "financial_delegation_revocations_guard", 1 | 2 | 4),
        Guard("shop_receipts", "trg_shop_receipts_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("shop_receipts", "trg_shop_receipts_guard", "shop_receipts_guard", 1 | 2 | 4),
        Guard("receipt_outbox", "trg_receipt_outbox_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("receipt_delivery_attempts", "trg_receipt_delivery_attempts_append_only", "commerce_append_only",
              APPEND_ONLY_TGTYPE),
        Guard("receipt_statutory_references", "trg_receipt_statutory_references_append_only", "commerce_append_only",
              APPEND_ONLY_TGTYPE),
        # 2026-12-15 (commerce/core/rls_financial.py OWNER_DECISION_GUARDS): an Owner decision is never rewritten, and
        # is recorded only under the Project Owner's database-verified assertion. Without them the migration
        # credential alone could put a financial authority in force.
        Guard("owner_decisions", "trg_owner_decisions_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("owner_decisions", "trg_owner_decisions_guard", "owner_decisions_guard", 1 | 2 | 4),
        # 2026-12-16 (C10 defect 1A; commerce/core/rls_financial.py IDEMPOTENCY_GUARDS): a financial idempotency key
        # stays bound to the request it stood for (scope, key, resource, fingerprint, status) — no writer re-points it.
        Guard("idempotency_keys", "trg_idempotency_keys_financial_guard", "idempotency_keys_financial_guard",
              ROW_BEFORE_UPDATE_TGTYPE),
        # 2026-12-16 (commerce/core/rls_development.py DEVELOPMENT_GUARDS): the development-data tables are append-only
        # for every role, and refuse every insert unless the database carries the disposable marker — no development
        # row can be written in a production database, by any credential.
        Guard("synthetic_provenance", "trg_synthetic_provenance_append_only", "commerce_append_only",
              APPEND_ONLY_TGTYPE),
        Guard("synthetic_provenance", "trg_synthetic_provenance_dev_guard", "commerce_dev_data_guard", 1 | 2 | 4),
        Guard("dev_shop_placements", "trg_dev_shop_placements_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("dev_shop_placements", "trg_dev_shop_placements_dev_guard", "commerce_dev_data_guard", 1 | 2 | 4),
        Guard("dev_simulated_sales", "trg_dev_simulated_sales_append_only", "commerce_append_only", APPEND_ONLY_TGTYPE),
        Guard("dev_simulated_sales", "trg_dev_simulated_sales_dev_guard", "commerce_dev_data_guard", 1 | 2 | 4),
    ),
    # PostGIS is not a trusted extension (superuser only); pg_trgm backs the search indexes.
    extensions=("postgis", "pg_trgm"),
)
# OD-27: the commerce tables that must have row-level security ENABLED and FORCED — every table of the schema
# (commerce/core/rls.py classifies each and holds its policies; tests/test_tenant_isolation_postgres.py keeps the
# three lists equal). Production start-up refuses a database where one is missing, disabled or not forced
# (commerce/core/schema_check.py). (RoleModel has no row-security field yet: see the report of 2026-12-05.)
COMMERCE_ROW_SECURITY = (
    "sellers", "shops", "listings", "reviews", "listing_comments", "neighbourhoods", "businesses",
    "business_identity_events", "shop_building_reviews", "shop_sponsored_cap_overrides", "shop_subscriptions",
    "shop_view_events", "boost_grants", "boost_allowances", "orders", "order_events", "receipts", "saved_listings",
    "comment_likes", "ranking_entitlements", "idempotency_keys", "listing_inquiries", "building_reviewer_designations",
    # M8 / WP-C8: shop governance and the purpose log
    "memberships", "membership_invitations", "permission_approvals", "permission_decisions", "service_purpose_records",
    # M9 / WP-C9: core shop operations
    "shop_settings", "shop_opening_hours", "shop_hours_exceptions", "listing_variants", "catalogue_events", "offers",
    "inventory_ledger", "suppliers", "supplier_prices", "stock_transfers", "baskets", "basket_lines", "shop_orders",
    "shop_order_lines", "shop_order_events",
    # M10 / WP-C10: orders to money (confidential: commerce/core/rls_financial.py CLASSIFICATION)
    "financial_records", "financial_delegations", "financial_delegation_revocations", "shop_receipts",
    "receipt_outbox", "receipt_delivery_attempts", "receipt_statutory_references",
    # 2026-12-15: the Project-Owner decisions (read by commerce_app; written by the migration credential only)
    "owner_decisions",
    # 2026-12-16: the development-data contract (commerce/core/rls_development.py)
    "synthetic_provenance", "dev_shop_placements", "dev_simulated_sales",
)

# The digital-twin spatial core (docs/insar-city-digital-twin/08-m2-spatial-foundation.md): its own
# database, never the Weespas or commerce one. twin_worker publishes and ingests (append-only
# lineage); twin_api — the read-only spatial API — only reads; twin_reviewer (M5.2) only files requests.
_TWIN_APPEND_ONLY = ("twin_schema_migrations", "dataset_generation", "publication_event", "processing_run",
                     "processing_input", "simulation_run", "satellite_product", "provenance",
                     "admin_boundary_version", "coverage_record", "observation", "field_observation_detail",
                     "observation_review", "asset_lineage",
                     # 0003 (M3 environmental foundation)
                     "admin_unit_source_code", "hydro_catchment", "processing_extent",
                     # 0005 (M3 final integration)
                     "hydro_river", "hydro_catchment_river_status", "raster_asset",
                     # 0006 (M5.1 identity evidence): the M4 run, its import record and every evidence row
                     "m4_run", "m4_import_dataset", "m4_import_batch", "m4_import_event", "source_release",
                     "source_file", "source_record", "m4_source_occurrence", "m4_source_footprint",
                     "m4_footprint_key", "m4_rejected_record", "m4_candidate", "m4_candidate_member", "m4_match_pair",
                     "m4_shared_origin_pair", "m4_coverage_flag", "m4_diagnostic_record",
                     # 0007 (M5.1 identity admission): the issuance ledger, decisions, admissions, labels
                     "wsp_identity_ledger", "identity_decision", "identity_admission", "identity_admission_member",
                     "match_label_set", "match_label",
                     # 0009 (M5.2 identity operations): proposals, the reviewer's requests, the decisions, the
                     # candidate → asset resolutions, registrations and the audit of restricted reads
                     "match_proposal", "adjudication_request", "identity_adjudication", "identity_resolution",
                     "identity_resolution_member", "asset_registration", "restricted_access_audit",
                     # 0015 (Owner decisions D-1 / D-2; D-3 preparation): registered matcher configurations,
                     # calibrations, evaluations, and the reversal of a candidate → asset resolution
                     "match_config", "match_calibration", "match_evaluation", "identity_resolution_reversal",
                     # 0016 (M7 CSV contribution): what was submitted, its bytes, the validator's result, the
                     # registered dataset versions and the processing history
                     "contribution_submission", "contribution_original", "contribution_result",
                     "contribution_dataset_version", "contribution_event",
                     # 0017 (M7 hardening): the Owner's authority for destructive identity operations
                     "identity_operation_authority",
                     # 0021 (M7 security hardening): reviewer / contributor designations, committed restricted-read
                     # requests, the independent references whose provenance cannot be verified
                     "twin_operator_designation", "restricted_read_request", "match_label_set_legacy",
                     # 0023 (M8 flood screening): the register of flood screening products and their scenario contract
                     "flood_product",
                     # 0024 (M8 closure): the Project Owner's approvals for formal flood validation, and the validation
                     # evidence of a product (exploratory comparisons; a formal acceptance only under those approvals)
                     "flood_validation_approval", "flood_validation_evidence",
                     # 0025 (M9 landslide screening): the register of landslide terrain screening products (regional,
                     # provisional, unvalidated — no row can claim a validation result)
                     "landslide_product",
                     # 0026 (M10 infrastructure): the ingested datasets, the register of infrastructure assets with their
                     # sensitivity class, the generalised public cells of C4 assets, the Owner's grants to read C4 and
                     # the committed requests of restricted infrastructure reads
                     "infrastructure_dataset", "infrastructure_public_generalised", "infrastructure_asset",
                     "infrastructure_access_grant", "infrastructure_read_request",
                     # 0027 (M10 reconciliation, 2026-12-15): the VERIFIED Project-Owner decisions, the restricted disclosure
                     # policies, the dam-internal component links and every source observation of an infrastructure asset
                     "twin_owner_decision", "infrastructure_disclosure_policy", "infrastructure_component",
                     "infrastructure_observation",
                     # 0028 (M12 building condition, 2026-12-17): the expiring ownership links, the owner submissions of
                     # condition assertions and the register of IFC submissions / BIM products
                     "property_owner_link", "condition_submission", "bim_product")
# (ROW_BEFORE_UPDATE_DELETE_TGTYPE — the row guard on the mutable identity tables — is defined above.)
# Deferred lineage checks: CONSTRAINT TRIGGER AFTER INSERT, FOR EACH ROW.
ROW_AFTER_INSERT_TGTYPE = 1 | 4
# M5.1 identity guards (twin 0007): BEFORE INSERT / BEFORE UPDATE row checks, the AFTER INSERT statement
# trigger that writes the issuance ledger, and the deferred AFTER UPDATE row check of a status change.
ROW_BEFORE_INSERT_TGTYPE = 1 | 2 | 4
ROW_BEFORE_UPDATE_ONLY_TGTYPE = 1 | 2 | 16
STATEMENT_AFTER_INSERT_TGTYPE = 4
ROW_AFTER_UPDATE_TGTYPE = 1 | 16
# twin 0018 (OD-12 option (b), PRIV-DWL-03): the relations whose dwelling rows the database itself hides. Each has row
# level security ENABLED and FORCED (the owner — and so every owner-owned view — is bound) and the three policies
# `<t>_public` (FOR SELECT TO PUBLIC: rows that are not restricted), `<t>_registrar` (the worker: every row) and
# `<t>_owner` (the owner: every row only while acting as the owner or for a caller who may create assets). A twin
# database without them is not ready (twin/schema_check.py reads these constants).
TWIN_ROW_SECURITY_TABLES = ("asset", "asset_registration", "asset_hierarchy", "asset_geometry_version",
                            "attribute_assertion", "asset_xref", "asset_lineage", "wsp_identity_ledger")
TWIN_ROW_SECURITY_POLICIES = ("public", "registrar", "owner")
TWIN_ROW_SECURITY_VERSION = 18
# 0018's reader took the reviewer's subject and role as ARGUMENTS (spoofable); 0021 (M7 security hardening) replaced it
# with a committed request + a read, both deriving the reviewer from a database-verified assertion.
TWIN_RESTRICTED_READ_FUNCTION_0018 = "twin_restricted_read(text, text, text, text, text, text, date, timestamp with time zone)"
TWIN_RESTRICTED_READ_FUNCTION = "twin_restricted_read(uuid, date, timestamp with time zone)"
TWIN_RESTRICTED_READ_REQUEST_FUNCTION = "twin_restricted_read_request(text, text, text, text)"
TWIN_VERIFIED_IDENTITY_VERSION = 21
# twin 0022 (M7 least privilege): the contribution credential reads ONLY the rows the verified session itself filed.
# Row-level security (ENABLED; not forced — the owner's views are how the API's read credential reads, and the
# contribution credential holds no view) on the two tables that credential still SELECTs, with exactly these policies:
# (policy suffix, command, roles as role-model names, restricts rows). A twin database without them lets the
# contribution credential read every contributor's submissions and every designation (twin/schema_check.py).
TWIN_CONTRIBUTION_ROW_SECURITY_VERSION = 22
TWIN_CONTRIBUTION_ROW_SECURITY = {
    "contribution_submission": (("filer", "*", ("twin_contributor",), True),
                                ("registrar", "*", ("twin_worker",), False),
                                ("readers", "r", ("twin_api", "twin_reviewer"), False)),
    "twin_operator_designation": (("filer", "r", ("twin_contributor",), True),
                                  ("readers", "r", ("twin_api", "twin_reviewer", "twin_worker"), False)),
}
# What the contribution credential reads (RoleModel.submitter_reads): the two readiness records every runtime
# credential must read before its first statement (twin/schema_check.py), its own submissions (the idempotent replay
# lookup, and the trigger that checks the bytes against the submission) and its own designation (the 0021 trigger
# that requires one) — the last two under the row security above.
TWIN_CONTRIBUTOR_READS = ("twin_database_identity", "twin_schema_migrations", "contribution_submission",
                          "twin_operator_designation")
# twin 0026 (M10 Core, critical infrastructure; 06 §2: C0 public geographic / C4 sensitive infrastructure). The
# register infrastructure_asset has row-level security ENABLED and FORCED with exactly the three policies of the 0018
# pattern (`_public`: C0 rows; `_registrar`: the worker; `_owner`), and asset / wsp_identity_ledger each carry ONE
# additional RESTRICTIVE policy `<t>_infrastructure` (FOR SELECT TO PUBLIC): an asset of an infrastructure kind is
# visible only with a register row the caller can read. C4 rows are read through the two audited SECURITY DEFINER
# functions only. A twin database without them is not ready (twin/schema_check.py reads these constants).
TWIN_INFRASTRUCTURE_VERSION = 26
TWIN_INFRASTRUCTURE_KINDS = ("road_segment", "bridge", "dam_reservoir", "utility_asset", "facility")
TWIN_INFRASTRUCTURE_REGISTER = "infrastructure_asset"
TWIN_INFRASTRUCTURE_RESTRICTIVE_POLICIES = {"asset": "asset_infrastructure",
                                            "wsp_identity_ledger": "wsp_identity_ledger_infrastructure"}
TWIN_INFRASTRUCTURE_READ_REQUEST_FUNCTION = "twin_infrastructure_read_request(jsonb, text, text)"
TWIN_INFRASTRUCTURE_READ_FUNCTION = "twin_infrastructure_read(uuid)"
# twin 0027 (M10 reconciliation, 2026-12-15): row-level security (ENABLED and FORCED, exactly the three policies of the
# 0018 pattern) on the generalised public cells — public only while a VERIFIED Owner decision for the dataset AND an
# active disclosure policy for the family and county are in force — and on the source observations — public only for a
# C0 observation of an identity whose C0 register row the caller can read. (table → what its public policy must read)
TWIN_INFRASTRUCTURE_RECONCILIATION_VERSION = 27
TWIN_INFRASTRUCTURE_ROW_SECURITY_0027 = {"infrastructure_public_generalised": "twin_infrastructure_public_cell_keys()",
                                         "infrastructure_observation": "infrastructure_asset"}

# twin 0028 (M12 building condition; 04 §5–§7, 06 §2–§3). Condition attributes are attribute_assertion rows of a
# controlled vocabulary; owner-controlled (C2 / C3) records are written and read ONLY through five audited SECURITY
# DEFINER functions that take the caller from the database-verified session and require an ownership link in force;
# attribute_assertion carries ONE additional RESTRICTIVE policy: a row whose provenance is not access_class 'public' is
# not a public row. A twin database without them is not ready (twin/schema_check.py reads these constants).
TWIN_CONDITION_VERSION = 28
TWIN_CONDITION_TABLES = ("condition_attribute", "property_owner_link", "condition_submission", "bim_product")
TWIN_CONDITION_RESTRICTIVE_POLICIES = {"attribute_assertion": "attribute_assertion_condition"}
TWIN_CONDITION_DEFINER_FUNCTIONS = ("twin_condition_owner_attest(text, text, text, integer, boolean, text)",
                                    "twin_condition_submit(text, jsonb, text)",
                                    "twin_condition_read(text, text, text, text)",
                                    "twin_bim_record(text, jsonb, text)",
                                    "twin_bim_withdraw(text, uuid, text, text)")

TWIN = RoleModel(
    service="twin",
    owner="twin_owner",
    migrator="twin_migrator",
    readwrite=("twin_worker",),
    readonly=("twin_api",),
    # M5.2: the credential of the API's adjudication path. It files what an authenticated reviewer decided and
    # records restricted reads; it cannot touch an identity — twin_worker applies a request under the database rules.
    # M7: the credential of the API's CSV contribution path (twin 0016). It files what an authorised contributor
    # submitted — the declaration and the original bytes — and cannot read a file back, record a validation result or
    # register a dataset: twin_worker validates and registers.
    # 0021: the reviewer no longer INSERTs restricted_access_audit itself — the audited-read functions write it, with
    # the subject and role of the database-verified assertion.
    submitters=(("twin_reviewer", ("adjudication_request",)),
                ("twin_contributor", ("contribution_submission", "contribution_original"))),
    # twin 0022: the contribution credential does not read like the API's read credential — it reads its allow-list
    # and nothing else (no other table, no view, no sequence), and of the allow-list only its own rows.
    submitter_reads=(("twin_contributor", TWIN_CONTRIBUTOR_READS),),
    # restricted_access_audit (twin 0018, OD-12 (b)): who read which dwelling and why is not readable by the API's
    # credentials — the reviewer writes it (its submitter INSERT stays), the worker and the backup read it.
    # restricted_read_request (0021): who asked to read which restricted record, and why — like the audit trail.
    # infrastructure_access_grant / infrastructure_read_request (0026, M10): who the Owner granted a read of C4
    # infrastructure, and who asked to read which and why — not readable by the API's credentials either.
    restricted_read=("contribution_original", "restricted_access_audit", "restricted_read_request",
                     "infrastructure_access_grant", "infrastructure_read_request",
                     # 0027 (M10): the Owner's decisions (they name grant subjects and agreements) and the links of C4
                     # dam-internal components to their dam — not readable by the API's credentials
                     "twin_owner_decision", "infrastructure_component",
                     # 0028 (M12): owner-controlled records (C2 / C3) — who owns which building, what an owner submitted
                     # with which evidence, and the IFC submissions — not readable by the API's credentials either
                     "property_owner_link", "condition_submission", "bim_product"),
    # twin 0021: the reviewer reads a dwelling ONLY through these two functions — a committed request, then the read
    # (0018's single function took the reviewer as arguments and is dropped).
    # twin 0026 (M10): C4 infrastructure is read ONLY through the two infrastructure functions — the same two steps,
    # for a database-verified account that holds an Owner grant for the family and county; every asset returned is
    # audited. The credential is the API's review credential (twin_reviewer); the authority is the grant, not the role.
    definer_functions=((TWIN_RESTRICTED_READ_REQUEST_FUNCTION, ("twin_reviewer",)),
                       (TWIN_RESTRICTED_READ_FUNCTION, ("twin_reviewer",)),
                       (TWIN_INFRASTRUCTURE_READ_REQUEST_FUNCTION, ("twin_reviewer",)),
                       (TWIN_INFRASTRUCTURE_READ_FUNCTION, ("twin_reviewer",)),
                       # twin 0028 (M12): the audited owner path — the same credential; the authority is the
                       # database-verified session AND an ownership link in force, not the role
                       *((f, ("twin_reviewer",)) for f in TWIN_CONDITION_DEFINER_FUNCTIONS)),
    # twin 0018: `geometry && geometry` (a bounding-box comparison; its only error does not depend on a stored row) —
    # without it the API's spatial lookups on asset_geometry_version could not use ix_asset_geometry_geom.
    leakproof_functions=("geometry_overlaps(geometry, geometry)",),
    backup="twin_backup",
    # M7 security hardening: a reviewer / contributor is a VERIFIED assertion of the session authority
    verifier="twin_verifier",
    append_only=_TWIN_APPEND_ONLY,
    # identity_policy / match_validation (0007): owner-approved admission rules and validation evidence —
    # reference data like data_source: a runtime credential can read them, never write them.
    # match_config_promotion (0015): which matcher configuration operates — an approved change, like a policy.
    # identity_operation_authority (0017): who may record a split or a physical merge — an Owner decision
    # (OD-6 / OD-16, open): no runtime credential can grant itself that authority.
    # twin_operator_designation (0021): the Owner's designations of reviewers / contributors — like an authority.
    # restricted_read_request (0021): written by the audited-read function (owner rights) only.
    # match_label_set_legacy (0021): the independent references whose provenance cannot be verified.
    # flood_validation_approval (0024): the Project Owner's approvals of the CSI threshold and the binary-extent rule
    # for formal flood validation — no runtime credential can approve its own evidence. EMPTY: nothing is approved.
    # infrastructure_access_grant (0026, M10): the Owner's grants to read C4 infrastructure — like a designation. EMPTY.
    # infrastructure_read_request (0026, M10): written by the audited infrastructure-read function (owner rights) only.
    migration_only=("twin_schema_migrations", "twin_database_identity", "data_source", "identity_policy",
                    "match_validation", "match_config_promotion", "identity_operation_authority",
                    "twin_operator_designation", "restricted_read_request", "match_label_set_legacy",
                    "flood_validation_approval", "infrastructure_access_grant", "infrastructure_read_request",
                    # 0027 (M10): the Owner's decisions — the migration credential PRESENTS the Owner's verified assertion,
                    # it records nothing on its own — and the activation of restricted disclosure policies
                    "twin_owner_decision", "infrastructure_disclosure_policy",
                    # 0028 (M12): the controlled vocabulary is reference data; the three owner-controlled tables are
                    # written by the audited owner functions (owner rights) only — no runtime credential writes them
                    "condition_attribute", "property_owner_link", "condition_submission", "bim_product"),
    guards=(
        *(Guard(t, f"trg_{t}_append_only", "twin_meta_append_only" if t == "twin_schema_migrations"
                else "twin_append_only", APPEND_ONLY_TGTYPE) for t in _TWIN_APPEND_ONLY),
        Guard("twin_database_identity", "trg_twin_database_identity_append_only", "twin_meta_append_only",
              APPEND_ONLY_TGTYPE),
        Guard("asset", "trg_asset_guard", "twin_restrict_update", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("asset_geometry_version", "trg_asset_geometry_version_guard", "twin_restrict_update",
              ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("asset_xref", "trg_asset_xref_guard", "twin_restrict_update", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("attribute_assertion", "trg_attribute_assertion_guard", "twin_restrict_update",
              ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("provenance", "trg_provenance_lineage", "twin_check_provenance_lineage", ROW_AFTER_INSERT_TGTYPE),
        Guard("observation", "trg_observation_field_detail", "twin_check_field_detail", ROW_AFTER_INSERT_TGTYPE),
        # 0006: an import is closed once and never deleted
        Guard("m4_import", "trg_m4_import_guard", "twin_restrict_update", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        # 0007: issuance ledger, admission rules, completeness at COMMIT, lifecycle and lineage safeguards
        Guard("asset", "trg_asset_ledger", "twin_ledger_issue", STATEMENT_AFTER_INSERT_TGTYPE),
        Guard("wsp_identity_ledger", "trg_wsp_identity_ledger_guard", "twin_ledger_guard", ROW_BEFORE_INSERT_TGTYPE),
        Guard("asset", "trg_asset_admission_required", "twin_asset_admission_required", ROW_AFTER_INSERT_TGTYPE),
        Guard("asset", "trg_asset_lifecycle_check", "twin_asset_lifecycle_check", ROW_BEFORE_UPDATE_ONLY_TGTYPE),
        Guard("asset", "trg_asset_status_lineage", "twin_asset_status_lineage", ROW_AFTER_UPDATE_TGTYPE),
        Guard("asset_lineage", "trg_asset_lineage_check", "twin_asset_lineage_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_decision", "trg_identity_decision_check", "twin_identity_decision_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_decision", "trg_identity_decision_complete", "twin_identity_decision_complete",
              ROW_AFTER_INSERT_TGTYPE),
        Guard("identity_admission", "trg_identity_admission_check", "twin_identity_admission_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_admission", "trg_identity_admission_complete", "twin_identity_admission_complete",
              ROW_AFTER_INSERT_TGTYPE),
        # 0008 (M5.1b): the checkpoint chain, the seal on the evidence of a completed import, source-record
        # cross-references only through an admission or a duplicate correction
        Guard("m4_import_batch", "trg_m4_import_batch_check", "twin_m4_import_batch_check", ROW_BEFORE_INSERT_TGTYPE),
        *(Guard(t, f"trg_{t}_sealed", "twin_m4_evidence_sealed", STATEMENT_AFTER_INSERT_TGTYPE)
          for t in ("m4_candidate", "m4_candidate_member", "m4_footprint_key", "m4_match_pair")),
        Guard("asset_xref", "trg_asset_xref_source_record", "twin_asset_xref_source_record_check", ROW_BEFORE_INSERT_TGTYPE),
        # 0009 (M5.2): version-bound requests, decisions that equal their request, resolutions under the candidate
        # lock and complete at COMMIT, no admission of a resolved candidate, registrations and hierarchy rules
        Guard("adjudication_request", "trg_adjudication_request_check", "twin_adjudication_request_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_adjudication", "trg_identity_adjudication_check", "twin_identity_adjudication_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_resolution", "trg_identity_resolution_check", "twin_identity_resolution_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_resolution", "trg_identity_resolution_complete", "twin_identity_resolution_complete",
              ROW_AFTER_INSERT_TGTYPE),
        Guard("identity_admission", "trg_identity_admission_not_resolved", "twin_identity_admission_not_resolved",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("asset_registration", "trg_asset_registration_check", "twin_asset_registration_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("asset", "trg_asset_registration_required", "twin_asset_registration_required", ROW_AFTER_INSERT_TGTYPE),
        Guard("asset_hierarchy", "trg_asset_hierarchy_check", "twin_asset_hierarchy_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("asset_hierarchy", "trg_asset_hierarchy_guard", "twin_restrict_update", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        Guard("match_run", "trg_match_run_guard", "twin_restrict_update", ROW_BEFORE_UPDATE_DELETE_TGTYPE),
        # 0010 (M5.2 WS1.b): server-assigned audit columns; final states of registered units
        Guard("restricted_access_audit", "trg_restricted_access_audit_stamp", "twin_restricted_access_audit_stamp",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("asset", "trg_asset_unit_final_state", "twin_asset_unit_final_state", ROW_BEFORE_UPDATE_ONLY_TGTYPE),
        # 0012 (dwelling privacy, OD-12 / D-6 open): the database refuses a dwelling that does not rest on simulation.
        # A twin database without this trigger is not ready: start-up and the deployment check report it.
        Guard("asset", "trg_asset_real_dwelling_gate", "twin_real_dwelling_gate", ROW_BEFORE_INSERT_TGTYPE),
        # 0013 (M5.2 Workstream 2): a native application reference (Weespas listing, Commerce shop, InSAR building
        # record) names an active BUILDING — never a dwelling, never an identity that has ended
        Guard("asset_xref", "trg_asset_xref_native_reference", "twin_asset_xref_native_reference_check",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0015 (Owner decisions D-1 / D-2; D-3 preparation): calibration and evaluation labels never share a pair, a
        # measurement is bound to the purpose and version of its labels, a configuration operates only by an approved
        # promotion, a reversal undoes what its resolution added
        Guard("match_label", "trg_match_label_separation", "twin_match_label_separation", ROW_BEFORE_INSERT_TGTYPE),
        Guard("match_calibration", "trg_match_calibration_check", "twin_match_measurement_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("match_evaluation", "trg_match_evaluation_check", "twin_match_measurement_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("match_config_promotion", "trg_match_config_promotion_check", "twin_match_config_promotion_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("match_config_promotion", "trg_match_config_promotion_append_only", "twin_append_only", APPEND_ONLY_TGTYPE),
        Guard("identity_resolution_reversal", "trg_identity_resolution_reversal_check",
              "twin_identity_resolution_reversal_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("identity_resolution_reversal", "trg_identity_resolution_reversal_complete",
              "twin_identity_resolution_reversal_complete", ROW_AFTER_INSERT_TGTYPE),
        # 0016 (M7 CSV contribution): server-assigned submission columns, bytes that are the recorded bytes, a
        # dataset version only for an accepted result, in sequence, and with the purpose its label set declares
        Guard("contribution_submission", "trg_contribution_submission_stamp", "twin_contribution_submission_stamp",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("contribution_original", "trg_contribution_original_check", "twin_contribution_original_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("contribution_dataset_version", "trg_contribution_dataset_version_check",
              "twin_contribution_dataset_version_check", ROW_BEFORE_INSERT_TGTYPE),
        # 0017 (M7 hardening): a split or a physical merge only under an authority the Owner approved (OD-6 / OD-16
        # are open: none is installed). A twin database without this trigger lets one reviewer end identities.
        Guard("asset_lineage", "trg_asset_lineage_operation_authority", "twin_asset_lineage_operation_authority",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0020 (M7 hardening): a label set's author is the database's reading, and no runtime credential records an
        # independent reference (D-3 deferred). A twin database without this trigger lets a worker mint one.
        Guard("match_label_set", "trg_match_label_set_check", "twin_match_label_set_check", ROW_BEFORE_INSERT_TGTYPE),
        # 0021 (M7 security hardening): decisions and contributions name the database-verified caller; designations
        # are stamped by the database. A twin database without these lets the credential file in another's name.
        Guard("adjudication_request", "trg_adjudication_request_verified_reviewer", "twin_verified_filer_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("contribution_submission", "trg_contribution_submission_verified_contributor", "twin_verified_filer_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("twin_operator_designation", "trg_twin_operator_designation_stamp", "twin_operator_designation_stamp",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0024 (M8 closure): an approval is recorded only by the owner path; an evidence row is verified by the database
        # when it is written (hash, exact product, independence, approvals in force, PASS / FAIL) and a FORMAL row only by
        # the owner path; a flood coverage record says 'validated_with_limitations' only behind a verified formal PASS.
        # A twin database without these lets a writer declare a flood layer validated.
        Guard("flood_validation_approval", "trg_flood_validation_approval_check", "twin_flood_validation_approval_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("flood_validation_evidence", "trg_flood_validation_evidence_check", "twin_flood_validation_evidence_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("coverage_record", "trg_coverage_record_flood_validated", "twin_flood_coverage_validated_check",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0025 (M9 landslide screening): no landslide layer has a validated state in this version — a coverage record
        # that says 'validated' or 'validated_with_limitations' for one is refused, whoever writes it. A twin database
        # without this lets a writer declare an unvalidated screening layer validated.
        Guard("coverage_record", "trg_coverage_record_landslide_validated", "twin_landslide_coverage_never_validated",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0026 (M10 infrastructure): a dataset is synthetic exactly when its source and generation are, and a real source
        # only with a verified licence and the Owner's authorisation; a register row agrees with its asset, dataset,
        # provenance, geometry and county, and derives the generalised public cell of a C4 asset; an asset of an
        # infrastructure kind cannot be committed without its register row (and so without a sensitivity class); the
        # generalised cells are written by the database only; no infrastructure coverage record is validated or rests
        # on synthetic records; a grant is stamped by the database. A twin database without these lets a writer store
        # an unclassified or mislabelled infrastructure asset.
        Guard("infrastructure_dataset", "trg_infrastructure_dataset_check", "twin_infrastructure_dataset_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_asset", "trg_infrastructure_asset_check", "twin_infrastructure_asset_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("asset", "trg_asset_infrastructure_required", "twin_asset_infrastructure_required", ROW_AFTER_INSERT_TGTYPE),
        Guard("infrastructure_public_generalised", "trg_infrastructure_public_generalised_guard",
              "twin_infrastructure_generalised_guard", ROW_BEFORE_INSERT_TGTYPE),
        Guard("coverage_record", "trg_coverage_record_infrastructure_check", "twin_infrastructure_coverage_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_access_grant", "trg_infrastructure_access_grant_stamp", "twin_infrastructure_access_grant_stamp",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0027 (M10 reconciliation): a decision only under the Owner's verified assertion; a grant, a generalised dataset
        # and an activated disclosure policy only on a decision in force that authorises exactly them; a dam-internal
        # component only C4 and linked to ONE dam; every register row with its source observation; an observation joins
        # an identity only by an identifier. Without them a migration credential alone could open C4.
        Guard("twin_owner_decision", "trg_twin_owner_decision_verify", "twin_owner_decision_verify", ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_access_grant", "trg_infrastructure_access_grant_authorised",
              "twin_infrastructure_access_grant_authorised", ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_dataset", "trg_infrastructure_dataset_decision", "twin_infrastructure_dataset_decision",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_disclosure_policy", "trg_infrastructure_disclosure_policy_check",
              "twin_infrastructure_disclosure_policy_check", ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_component", "trg_infrastructure_component_check", "twin_infrastructure_component_check",
              ROW_BEFORE_INSERT_TGTYPE),
        Guard("infrastructure_asset", "trg_infrastructure_asset_component_required", "twin_infrastructure_component_required",
              ROW_AFTER_INSERT_TGTYPE),
        Guard("infrastructure_asset", "trg_infrastructure_asset_observation_required",
              "twin_infrastructure_observation_required", ROW_AFTER_INSERT_TGTYPE),
        Guard("infrastructure_observation", "trg_infrastructure_observation_check", "twin_infrastructure_observation_check",
              ROW_BEFORE_INSERT_TGTYPE),
        # 0028 (M12 building condition): an assertion of a vocabulary attribute has the vocabulary's unit and a value
        # of its kind, and is never 'professionally_verified' while M13 (verified credential + active assignment) is
        # not installed — whoever writes it. A twin database without this lets a writer record a verified condition.
        Guard("attribute_assertion", "trg_attribute_assertion_condition_check", "twin_condition_assertion_check",
              ROW_BEFORE_INSERT_TGTYPE),
    ),
    # PostGIS is not a trusted extension: the provisioning superuser creates it.
    extensions=("postgis",),
)

MODELS = {"weespas": WEESPAS, "commerce": COMMERCE, "twin": TWIN}


# ---- helpers ---------------------------------------------------------------------------------

def _q(conn, name: str) -> str:
    return conn.dialect.identifier_preparer.quote(name)


def _scalar(conn, sql: str, **params):
    return conn.execute(text(sql), params).scalar()


def _rows(conn, sql: str, **params) -> list:
    return list(conn.execute(text(sql), params))


def scram_sha256_verifier(password: str, *, iterations: int = 4096) -> str:
    """The SCRAM-SHA-256 verifier PostgreSQL stores for `password` (RFC 5802 / 7677), computed
    client-side so the clear-text password never reaches the server — not even its statement log.
    ASCII only (SASLprep is the identity there); generate passwords with secrets.token_urlsafe."""
    if not password or not password.isascii() or not password.isprintable():
        raise ValueError("database passwords must be non-empty printable ASCII")
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def _role_exists(conn, role: str) -> bool:
    return bool(_scalar(conn, "SELECT 1 FROM pg_roles WHERE rolname = :r", r=role))


# ---- safety gates (run BEFORE any change) ----------------------------------------------------

_SYSTEM_DATABASES = ("postgres", "template0", "template1")


def target_identity(conn) -> dict:
    """What the connection actually reached — printed before a privileged operation, so the operator
    sees the database, server and cluster the change is about to be made on. Never a credential."""
    row = conn.execute(text("""
        SELECT current_database(), current_user, current_setting('server_version'),
               current_setting('server_version_num')::int,
               COALESCE(host(inet_server_addr()), 'unix-socket'), inet_server_port(),
               (SELECT system_identifier::text FROM pg_control_system())""")).one()
    return {"database": row[0], "user": row[1], "server_version": row[2], "server_version_num": row[3],
            "server_addr": row[4], "server_port": row[5], "system_identifier": row[6]}


def confirm_target(conn, expected_database: Optional[str], *, expected_system_identifier: Optional[str] = None,
                   allow_system_database: bool = False) -> dict:
    """Refuse (TargetMismatch) unless the connection reached exactly the database the operator named.

    A privileged operation (provisioning transfers ownership of every object and rewrites every
    grant) must never run against whatever database an environment URL happens to point at: a
    mis-set PE_DB_ADMIN_URL would otherwise silently re-own the wrong database. The operator states
    the database name (and, optionally, the cluster's system identifier) explicitly; nothing is
    inferred from naming conventions."""
    ident = target_identity(conn)
    if not expected_database:
        raise TargetMismatch("the target database must be confirmed explicitly (--database NAME)")
    if ident["database"] != expected_database:
        raise TargetMismatch(f"connected to database {ident['database']!r}, but the operation was confirmed "
                             f"for {expected_database!r}: refusing (check the connection URL)")
    if ident["database"] in _SYSTEM_DATABASES and not allow_system_database:
        raise TargetMismatch(f"{ident['database']!r} is a system database; application roles are never "
                             "provisioned there")
    if expected_system_identifier and ident["system_identifier"] != str(expected_system_identifier):
        raise TargetMismatch(f"connected to cluster {ident['system_identifier']}, but the operation was "
                             f"confirmed for cluster {expected_system_identifier}: refusing")
    return ident


def legacy_role_findings(conn, model: "RoleModel", legacy_roles: Sequence[str]) -> list[str]:
    """Why each of `legacy_roles` must NOT be treated as an ordinary previous-release application
    role. Empty = all safe.

    A legacy role keeps READWRITE grants during the cut-over and is later retired. That is only
    meaningful for an ordinary login role. A superuser (the observed development databases are
    owned by `postgres`, a superuser) bypasses every grant and trigger, so handing it "readwrite
    grants" would record a privilege model that does not bind it, and `retire_legacy` would then
    claim to have retired a role that still holds everything. The same applies to a role with
    CREATEROLE / CREATEDB / REPLICATION / BYPASSRLS, to one that can SET ROLE to such a role
    (membership is enough: SET ROLE needs no INHERIT), and to PostgreSQL's reserved pg_* roles."""
    out: list[str] = []
    me = _scalar(conn, "SELECT current_user")
    for r in legacy_roles:
        if not _ROLE_NAME.match(r or ""):
            out.append(f"invalid legacy role name {r!r}")
            continue
        if r in model.all_roles:
            out.append(f"{r} is part of the {model.service} role model; it cannot also be a legacy role")
            continue
        if r.startswith("pg_"):
            out.append(f"{r} is a reserved PostgreSQL role name")
            continue
        if r == me:
            out.append(f"{r} is the role running this operation (the provisioning superuser), not an "
                       "application role")
            continue
        row = conn.execute(text("""SELECT oid, rolsuper, rolcreaterole, rolcreatedb, rolreplication,
                                          rolbypassrls FROM pg_roles WHERE rolname = :r"""), {"r": r}).first()
        if row is None:
            out.append(f"legacy role {r} does not exist")
            continue
        oid, *attrs = row
        if int(oid) == 10:
            out.append(f"{r} is the cluster's bootstrap superuser")
        named = [n for n, v in zip(("SUPERUSER", "CREATEROLE", "CREATEDB", "REPLICATION", "BYPASSRLS"), attrs) if v]
        if named:
            out.append(f"{r} has {', '.join(named)}: it is not an ordinary application role and cannot be "
                       "constrained by grants (provision without --legacy-role, or create a dedicated "
                       "previous-release login role)")
        for (reach, sup, crole, rep, bypass) in _rows(conn, """
                WITH RECURSIVE up(oid) AS (
                    SELECT m.roleid FROM pg_auth_members m WHERE m.member = :o
                    UNION SELECT m.roleid FROM pg_auth_members m JOIN up ON m.member = up.oid)
                SELECT rolname, rolsuper, rolcreaterole, rolreplication, rolbypassrls
                  FROM pg_roles WHERE oid IN (SELECT oid FROM up) ORDER BY 1""", o=int(oid)):
            if sup or crole or rep or bypass:
                out.append(f"{r} can SET ROLE {reach}, which has administrative attributes")
            elif reach in _DANGEROUS_PREDEFINED or reach in _CLUSTER_WIDE_DATA:
                out.append(f"{r} is a member of {reach} (cluster-wide data / server access)")
            elif reach in model.all_roles:
                out.append(f"{r} is a member of {reach}, a role of the {model.service} model")
    return out


def require_safe_legacy_roles(conn, model: "RoleModel", legacy_roles: Sequence[str]) -> None:
    findings = legacy_role_findings(conn, model, legacy_roles)
    if findings:
        raise UnsafeLegacyRole("unsafe --legacy-role, nothing was changed: " + "; ".join(findings))


def _schema_objects_not_owned_by(conn, schema: str, owner: str) -> list[tuple[str, str]]:
    """(kind, SQL identity) of every object in `schema` NOT owned by `owner`, extension members
    excluded (they belong to the extension's installer, e.g. PostGIS's spatial_ref_sys)."""
    return _rows(conn, """
        WITH ext AS (SELECT objid, classid FROM pg_depend WHERE deptype = 'e')
        SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
                              WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE'
                              ELSE 'TABLE' END,
               format('%I.%I', n.nspname, c.relname)
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','S','f')
           AND c.relowner <> (SELECT oid FROM pg_roles WHERE rolname = :o)
           AND NOT EXISTS (SELECT 1 FROM ext WHERE ext.objid = c.oid AND ext.classid = 'pg_class'::regclass)
           -- a sequence OWNED BY a table column follows its table (ALTER TABLE moves it)
           AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid
                     AND d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
                     AND d.deptype IN ('a','i')))
        UNION ALL
        SELECT CASE p.prokind WHEN 'a' THEN 'AGGREGATE' ELSE 'ROUTINE' END,
               format('%I.%I(%s)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid))
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = :s AND p.proowner <> (SELECT oid FROM pg_roles WHERE rolname = :o)
           AND NOT EXISTS (SELECT 1 FROM ext WHERE ext.objid = p.oid AND ext.classid = 'pg_proc'::regclass)
        UNION ALL
        SELECT CASE t.typtype WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END, format('%I.%I', n.nspname, t.typname)
          FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
         WHERE n.nspname = :s AND t.typtype IN ('e','d','r')
           AND t.typowner <> (SELECT oid FROM pg_roles WHERE rolname = :o)
           AND NOT EXISTS (SELECT 1 FROM ext WHERE ext.objid = t.oid AND ext.classid = 'pg_type'::regclass)
        UNION ALL
        SELECT 'TYPE', format('%I.%I', n.nspname, c.relname)
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind = 'c'
           AND c.relowner <> (SELECT oid FROM pg_roles WHERE rolname = :o)
           AND NOT EXISTS (SELECT 1 FROM ext WHERE ext.objid = c.oid AND ext.classid = 'pg_class'::regclass)
        ORDER BY 1, 2
    """, s=schema, o=owner)


# ---- provisioning (superuser, once per database and again whenever the model changes) ---------

def provision(conn, model: RoleModel, *, legacy_roles: Sequence[str] = (),
              passwords: Optional[Mapping[str, str]] = None, log=print, install_verifier: bool = True) -> None:
    """Create / correct the roles, hand the database, the schema and every object in it to the
    owner role, close the PUBLIC defaults, and apply the grants. Idempotent: safe on a fresh
    database, on an existing one built under the old single-role model, and on one already
    provisioned. Must run as a superuser, in ONE transaction (the caller's).

    `legacy_roles`: the role(s) the application used to connect as. They lose ownership of
    everything and are kept working with READWRITE grants only, so instances of the previous
    release keep serving until they are replaced (then `retire_legacy`)."""
    if not _scalar(conn, "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"):
        raise PermissionError("provisioning needs a superuser connection (it creates roles and "
                              "transfers ownership); use the provisioning credential, never the "
                              "application's")
    if int(_scalar(conn, "SHOW server_version_num")) < 140000:
        raise RuntimeError("PostgreSQL 14 or newer is required (the supported range; CI runs 14)")
    me = _scalar(conn, "SELECT current_user")
    # Before ANY change: a superuser (e.g. `postgres`) or otherwise privileged role given as a
    # legacy role is refused here, so nothing below runs (UnsafeLegacyRole).
    require_safe_legacy_roles(conn, model, legacy_roles)
    if me in model.all_roles:
        raise ValueError(f"connected as {me}, one of the roles being provisioned")
    db = _scalar(conn, "SELECT current_database()")
    s = model.schema
    q = lambda n: _q(conn, n)  # noqa: E731

    safe = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
    for role in model.all_roles:
        login = "NOLOGIN" if role in (model.owner, model.verifier) else "LOGIN"
        # Only the backup role bypasses row-level security, so a dump is never silently partial. It
        # grants no access of its own (module docstring); every other role stays subject to RLS.
        rls = "BYPASSRLS" if role == model.backup else "NOBYPASSRLS"
        if not _role_exists(conn, role):
            conn.execute(text(f"CREATE ROLE {q(role)} {login} {safe} {rls}"))
            log(f"created role {role} ({login})")
        conn.execute(text(f"ALTER ROLE {q(role)} {login} {safe} {rls}"))
    if passwords:
        for role, pw in passwords.items():
            if role not in model.login_roles:
                raise ValueError(f"{role} is not a login role of the {model.service} model")
            conn.execute(text(f"ALTER ROLE {q(role)} PASSWORD :v"), {"v": scram_sha256_verifier(pw)})
            log(f"password set for {role} (SCRAM verifier; the clear text never left this process)")

    # Memberships: the migrator reaches the owner by SET ROLE only; nothing else reaches it.
    for role in (*model.runtime, model.backup, model.owner, *((model.verifier,) if model.verifier else ())):
        for (granted,) in _rows(conn, """SELECT g.rolname FROM pg_auth_members m
                 JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
                 WHERE u.rolname = :r""", r=role):
            # Upgrade from the previous model: this is where the backup role loses pg_read_all_data.
            conn.execute(text(f"REVOKE {q(granted)} FROM {q(role)}"))
            log(f"revoked membership {role} -> {granted}")
    for role in (*model.runtime, model.backup, *legacy_roles):
        if _scalar(conn, """SELECT 1 FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
                 JOIN pg_roles u ON u.oid = m.member WHERE g.rolname = :o AND u.rolname = :r""",
                   o=model.owner, r=role):
            conn.execute(text(f"REVOKE {q(model.owner)} FROM {q(role)}"))
    conn.execute(text(f"GRANT {q(model.owner)} TO {q(model.migrator)}"))

    # The database: owned by the owner role; PUBLIC may not connect, create schemas or temp tables.
    conn.execute(text(f"ALTER DATABASE {q(db)} OWNER TO {q(model.owner)}"))
    conn.execute(text(f"REVOKE ALL ON DATABASE {q(db)} FROM PUBLIC"))
    for role in (*model.login_roles, *legacy_roles):
        conn.execute(text(f"REVOKE ALL ON DATABASE {q(db)} FROM {q(role)}"))
        conn.execute(text(f"GRANT CONNECT ON DATABASE {q(db)} TO {q(role)}"))

    # The schema and everything in it.
    if not _scalar(conn, "SELECT 1 FROM pg_namespace WHERE nspname = :s", s=s):
        conn.execute(text(f"CREATE SCHEMA {q(s)}"))
    conn.execute(text(f"ALTER SCHEMA {q(s)} OWNER TO {q(model.owner)}"))
    conn.execute(text(f"REVOKE ALL ON SCHEMA {q(s)} FROM PUBLIC"))
    for ext in model.extensions:
        if not _scalar(conn, "SELECT 1 FROM pg_extension WHERE extname = :e", e=ext):
            conn.execute(text(f"CREATE EXTENSION IF NOT EXISTS {q(ext)} SCHEMA {q(s)}"))
            log(f"created extension {ext}")
    for fn in model.leakproof_functions:
        oid = _scalar(conn, "SELECT to_regprocedure(:f)::oid", f=f"{s}.{fn}")
        if oid is not None and not _scalar(conn, "SELECT proleakproof FROM pg_proc WHERE oid = CAST(:o AS oid)", o=int(oid)):
            conn.execute(text(f"ALTER FUNCTION {s}.{fn} LEAKPROOF"))
            log(f"marked {fn} LEAKPROOF")
    for kind, ident in _schema_objects_not_owned_by(conn, s, model.owner):
        conn.execute(text(f"ALTER {kind} {ident} OWNER TO {q(model.owner)}"))
        log(f"ownership {kind.lower()} {ident} -> {model.owner}")
    # Sequences linked to a table moved with it; anything still foreign is reported by audit().
    # Large objects belong to the database, not a schema: any role may lo_create one, so one created
    # by another role is moved to the owner too (apply_grants then makes it readable by the backup).
    for (lo,) in _rows(conn, """SELECT oid FROM pg_largeobject_metadata
                                 WHERE lomowner <> (SELECT oid FROM pg_roles WHERE rolname = :o)
                                 ORDER BY 1""", o=model.owner):
        conn.execute(text(f"ALTER LARGE OBJECT {int(lo)} OWNER TO {q(model.owner)}"))
        log(f"ownership large object {lo} -> {model.owner}")

    for fn in _LO_CREATE_FUNCTIONS:
        conn.execute(text(f"REVOKE EXECUTE ON FUNCTION {fn} FROM PUBLIC"))
        conn.execute(text(f"GRANT EXECUTE ON FUNCTION {fn} TO {q(model.owner)}"))

    # A guard that exists but was switched off is switched back on (a MISSING guard needs its
    # migration: audit() reports it).
    for g in model.guards:
        if _scalar(conn, """SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = :s AND c.relname = :t AND t.tgname = :g AND t.tgenabled = 'D'""",
                   s=s, t=g.table, g=g.trigger):
            conn.execute(text(f"ALTER TABLE {q(s)}.{q(g.table)} ENABLE TRIGGER {q(g.trigger)}"))
            log(f"re-enabled guard {g.trigger} on {g.table}")

    apply_grants(conn, model, legacy_roles=legacy_roles)
    if model.verifier and install_verifier:
        # (install_verifier=False: a database about to receive a restore — the dump carries pe_auth, its registered
        # keys included; the provisioning after the restore re-installs and audits it.)
        # The database identity assertion verifier (ops/db/assertions.py): owned by the verifier role, installed and
        # upgraded with THIS (superuser) credential only — the owner / migrator cannot alter it, the runtime roles may
        # only execute it. The owner is a presenter too: its statements evaluate the same policies.
        from PE.ops.db import assertions
        assertions.install(conn, model.verifier, presenters=(*model.runtime, model.owner), readers=(model.backup,))
        log(f"{model.service}: database assertion verifier installed (schema {assertions.SCHEMA}, "
            f"owner {model.verifier})")
    log(f"{model.service}: provisioned database {db} (schema {s})")


def apply_grants(conn, model: RoleModel, *, legacy_roles: Sequence[str] = ()) -> None:
    """(Re)apply the runtime and backup grants and the owner's default privileges. Idempotent; resets
    drift (e.g. a hand-granted TRUNCATE, or INSERT to the backup role) because it REVOKEs ALL before
    granting. Run as the owner role (the migration tools do, after every migration) or a superuser.
    One transaction."""
    if legacy_roles:
        require_safe_legacy_roles(conn, model, legacy_roles)
    s, q = model.schema, (lambda n: _q(conn, n))
    rw = [q(r) for r in (*model.readwrite, *legacy_roles)]
    ro = [q(r) for r in (*model.readonly, *model.submitter_roles)]     # a submitter reads like a readonly role …
    # … unless it has a read allow-list (submitter_reads): then it reads those tables and nothing else
    readers = [q(r) for r in (*model.readonly, *model.submitter_roles) if r not in model.narrow_submitters]
    bk = q(model.backup)
    everyone = rw + ro + [bk]
    owner = q(model.owner)
    conn.execute(text(f"REVOKE ALL ON SCHEMA {q(s)} FROM PUBLIC"))
    conn.execute(text(f"REVOKE ALL ON SCHEMA {q(s)} FROM {', '.join(everyone)}"))
    conn.execute(text(f"GRANT USAGE ON SCHEMA {q(s)} TO {', '.join(everyone)}"))
    # Only objects the owner owns: extension objects (PostGIS) keep their installer's grants.
    tables = [r[0] for r in _rows(conn, """
        SELECT format('%I.%I', n.nspname, c.relname) FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','f')
           AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :o) ORDER BY 1""",
        s=s, o=model.owner)]
    seqs = [r[0] for r in _rows(conn, """
        SELECT format('%I.%I', n.nspname, c.relname) FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = :s AND c.relkind = 'S'
           AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :o) ORDER BY 1""",
        s=s, o=model.owner)]
    for t in tables:
        conn.execute(text(f"REVOKE ALL ON {t} FROM PUBLIC"))
        conn.execute(text(f"REVOKE ALL ON {t} FROM {', '.join(everyone)}"))
        if rw:
            conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {t} TO {', '.join(rw)}"))
        conn.execute(text(f"GRANT SELECT ON {t} TO {', '.join(readers + [bk])}"))
    for t in model.append_only:
        if rw and _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
            conn.execute(text(f"REVOKE UPDATE, DELETE, TRUNCATE ON {q(s)}.{q(t)} FROM {', '.join(rw)}"))
    for t in model.migration_only:
        if rw and _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
            conn.execute(text(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {q(s)}.{q(t)} FROM {', '.join(rw)}"))
    for t in model.restricted_read:                     # readable by the readwrite roles and the backup only:
        if ro and _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):      # the read-only roles hold nothing on it
            conn.execute(text(f"REVOKE ALL ON {q(s)}.{q(t)} FROM {', '.join(ro)}"))
    for role, read_tables in model.submitter_reads:     # a narrow submitter: SELECT on its allow-list only
        for t in read_tables:
            if t not in model.restricted_read and _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
                conn.execute(text(f"GRANT SELECT ON {q(s)}.{q(t)} TO {q(role)}"))
    for role, sub_tables in model.submitters:           # … and files requests: INSERT on its own tables, nothing more
        for t in sub_tables:
            if _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
                conn.execute(text(f"GRANT INSERT ON {q(s)}.{q(t)} TO {q(role)}"))
    for sq in seqs:
        conn.execute(text(f"REVOKE ALL ON SEQUENCE {sq} FROM PUBLIC"))
        conn.execute(text(f"REVOKE ALL ON SEQUENCE {sq} FROM {', '.join(everyone)}"))
        if rw:
            conn.execute(text(f"GRANT USAGE, SELECT ON SEQUENCE {sq} TO {', '.join(rw)}"))
        # SELECT reads last_value / is_called (what pg_dump needs); USAGE would allow nextval.
        conn.execute(text(f"GRANT SELECT ON SEQUENCE {sq} TO {', '.join(readers + [bk])}"))
    # Large objects (none today; PostgreSQL < 18 has no default privileges for them): every one the
    # owner owns is readable — not writable — by the backup role. Run after each migration, so a
    # migration that creates one is covered; backup_self_check() reports any it cannot read.
    for (lo,) in _rows(conn, """SELECT oid FROM pg_largeobject_metadata
                                 WHERE lomowner = (SELECT oid FROM pg_roles WHERE rolname = :o)
                                 ORDER BY 1""", o=model.owner):
        conn.execute(text(f"REVOKE ALL ON LARGE OBJECT {int(lo)} FROM PUBLIC, {', '.join(everyone)}"))
        conn.execute(text(f"GRANT SELECT ON LARGE OBJECT {int(lo)} TO {bk}"))
    # Future objects: whatever a migration creates as the owner role gets exactly these grants.
    # (A new append-only table still needs its entry in RoleModel.append_only; audit() checks it.)
    mrw = [q(r) for r in model.readwrite]
    dp = f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {q(s)}"
    # Reset drift first (a hand-added TRUNCATE in the defaults, a default grant to PUBLIC), then grant
    # exactly the model: default privileges must never hand a future table more than this.
    for kind in ("TABLES", "SEQUENCES"):
        conn.execute(text(f"{dp} REVOKE ALL ON {kind} FROM {', '.join(['PUBLIC', *mrw, *ro])}"))    # ro: incl. submitters
    if mrw:
        conn.execute(text(f"{dp} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {', '.join(mrw)}"))
        conn.execute(text(f"{dp} GRANT USAGE, SELECT ON SEQUENCES TO {', '.join(mrw)}"))
    # Reset the backup role's defaults first (drift), then exactly SELECT on tables and sequences.
    conn.execute(text(f"{dp} REVOKE ALL ON TABLES FROM {bk}"))
    conn.execute(text(f"{dp} REVOKE ALL ON SEQUENCES FROM {bk}"))
    # (a narrow submitter gets nothing by default: a future table is not on its allow-list until the model says so)
    conn.execute(text(f"{dp} GRANT SELECT ON TABLES TO {', '.join(readers + [bk])}"))
    conn.execute(text(f"{dp} GRANT SELECT ON SEQUENCES TO {', '.join(readers + [bk])}"))


def retire_legacy(conn, model: RoleModel, legacy_roles: Iterable[str], *, log=print) -> None:
    """After the cut-over: the previous application role(s) lose every grant and the right to
    connect (the roles themselves are left for the operator to drop)."""
    db, s, q = _scalar(conn, "SELECT current_database()"), model.schema, (lambda n: _q(conn, n))
    # A role that no longer exists is already retired; every other one must pass the same gate as
    # provisioning (retiring `postgres` would report success while it keeps every privilege).
    require_safe_legacy_roles(conn, model, [r for r in legacy_roles if _role_exists(conn, r)
                                            or not _ROLE_NAME.match(r or "")])
    for r in legacy_roles:
        if not _role_exists(conn, r):
            continue
        conn.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA {q(s)} FROM {q(r)}"))
        conn.execute(text(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {q(s)} FROM {q(r)}"))
        conn.execute(text(f"REVOKE ALL ON SCHEMA {q(s)} FROM {q(r)}"))
        conn.execute(text(f"REVOKE ALL ON DATABASE {q(db)} FROM {q(r)}"))
        log(f"retired legacy role {r} on {db}")


# ---- verification ----------------------------------------------------------------------------

def _membership_closure(conn, role: str) -> list[str]:
    """Every role `role` is a member of, directly or transitively."""
    return [r[0] for r in _rows(conn, """
        WITH RECURSIVE up(oid) AS (
            SELECT m.roleid FROM pg_auth_members m JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = :r
            UNION SELECT m.roleid FROM pg_auth_members m JOIN up ON m.member = up.oid)
        SELECT rolname FROM pg_roles WHERE oid IN (SELECT oid FROM up) ORDER BY 1""", r=role)]


def _elevated_attributes(conn, role: str) -> list[str]:
    row = conn.execute(text("""SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
                                 FROM pg_roles WHERE rolname = :r"""), {"r": role}).first()
    if row is None:
        return ["<missing>"]
    names = ("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS")
    return [n for n, v in zip(names, row) if v]


def _owned_anything(conn, role: str) -> list[str]:
    return [r[0] for r in _rows(conn, """
        SELECT 'database ' || datname FROM pg_database
         WHERE datname = current_database() AND datdba = (SELECT oid FROM pg_roles WHERE rolname = :r)
        UNION ALL SELECT 'schema ' || nspname FROM pg_namespace
         WHERE nspowner = (SELECT oid FROM pg_roles WHERE rolname = :r)
           AND (oid >= 16384 OR nspname = 'public')
        UNION ALL SELECT 'relation ' || c.oid::regclass::text FROM pg_class c
         WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :r) AND c.relkind <> 'i'
           AND c.oid >= 16384
        UNION ALL SELECT 'function ' || p.oid::regprocedure::text FROM pg_proc p
         WHERE p.proowner = (SELECT oid FROM pg_roles WHERE rolname = :r) AND p.oid >= 16384
        UNION ALL SELECT 'type ' || t.oid::regtype::text FROM pg_type t
         WHERE t.typowner = (SELECT oid FROM pg_roles WHERE rolname = :r) AND t.typtype IN ('e','d','r','m')
           AND t.oid >= 16384
        UNION ALL SELECT 'large object ' || l.oid::text FROM pg_largeobject_metadata l
         WHERE l.lomowner = (SELECT oid FROM pg_roles WHERE rolname = :r)
        ORDER BY 1""", r=role)]
# (oid >= 16384 = FirstNormalObjectId: the objects initdb created — pg_catalog, information_schema,
#  — belong to the bootstrap superuser and say nothing here; `public`, created by initdb too, is
#  the one such object an application role can come to own, so it is always checked.)


def _guard_findings(conn, guards: Sequence[Guard], schema: str, owner: Optional[str]) -> list[str]:
    """Every guard must exist, be enabled, fire on its declared events / level, call its function (owned by `owner`).
    One catalog read for all guards of the schema (the checks per guard are unchanged)."""
    out = []
    if not guards:
        return out
    found = {(t, g): (enabled, fn, fowner, tgtype) for t, g, enabled, fn, fowner, tgtype in conn.execute(text("""
            SELECT c.relname, t.tgname, t.tgenabled, p.proname, pg_get_userbyid(p.proowner), t.tgtype
              FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
              JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE n.nspname = :s AND NOT t.tgisinternal"""), {"s": schema})}
    for g in guards:
        row = found.get((g.table, g.trigger))
        if row is None:
            out.append(f"guard {g.trigger} on {g.table} is MISSING")
            continue
        enabled, fn, fowner, tgtype = row
        if enabled not in ("O", "A"):
            out.append(f"guard {g.trigger} on {g.table} is DISABLED (tgenabled={enabled})")
        if g.tgtype is not None and int(tgtype) != g.tgtype:
            out.append(f"guard {g.trigger} on {g.table} fires on the wrong events / level "
                       f"(tgtype={int(tgtype)}, expected {g.tgtype})")
        if fn != g.function:
            out.append(f"guard {g.trigger} on {g.table} calls {fn}, expected {g.function}")
        if owner and fowner != owner:
            out.append(f"guard function {g.function} is owned by {fowner}, expected {owner}")
    return out


_TABLES_OF_SCHEMA = """
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = :s AND c.relkind IN ('r','p')
       AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                       AND d.classid = 'pg_class'::regclass)
     ORDER BY 1"""


def _table_privilege_findings(conn, role: str, schema: str, *, allowed: set[str],
                              required: set[str], append_only: Sequence[str],
                              select_only: Sequence[str] = (), insert_tables: Sequence[str] = (),
                              no_select: Sequence[str] = (), select_tables: Sequence[str] = ()) -> list[str]:
    out = []
    checks = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    # Only the constant privilege names above are interpolated; role and schema are bound parameters.
    cols = ", ".join(f"has_table_privilege(:r, c.oid, '{p}')" for p in checks)
    query = "SELECT c.relname, " + cols + _TABLES_OF_SCHEMA  # nosec B608  # constants only
    rows = _rows(conn, query, r=role, s=schema)
    for name, *flags in rows:
        have = {p for p, f in zip(checks, flags) if f}
        allow = allowed - ({"UPDATE", "DELETE"} if name in append_only else set())
        need = required - ({"UPDATE", "DELETE"} if name in append_only else set())
        if name in select_only:                      # written by migrations only
            allow, need = allow & {"SELECT"}, need & {"SELECT"}
        if name in select_tables:                    # RoleModel.submitter_reads: a narrow submitter's allow-list
            allow, need = allow | {"SELECT"}, need | {"SELECT"}
        if name in no_select:                        # RoleModel.restricted_read: this role may not read the table
            allow, need = allow - {"SELECT"}, need - {"SELECT"}
        if name in insert_tables:                    # a submitter's own request tables
            allow, need = allow | {"INSERT"}, need | {"INSERT"}
        extra = have - allow
        if extra:
            out.append(f"{role} has {', '.join(sorted(extra))} on {name}")
        missing = need - have
        if missing:
            out.append(f"{role} lacks {', '.join(sorted(missing))} on {name} (a workflow needs it)")
    return out


def _narrow_submitter_findings(conn, role: str, schema: str) -> list[str]:
    """What a submitter with a read allow-list (RoleModel.submitter_reads) holds beyond it and its table-level
    INSERTs (those: _table_privilege_findings): a column-level privilege on any table, any privilege on a view,
    materialized view or foreign table, any privilege on a sequence. Effective privileges, catalogs only."""
    out = []
    # (a constant statement: role and schema are bound parameters. A column-level privilege is one the role holds on
    # some column and NOT on the table — the four privileges PostgreSQL grants per column.)
    for name, kind, on_columns_only, anything in _rows(conn, """
            SELECT c.relname, c.relkind::text,
                   (has_any_column_privilege(:r, c.oid, 'SELECT') AND NOT has_table_privilege(:r, c.oid, 'SELECT'))
                   OR (has_any_column_privilege(:r, c.oid, 'INSERT') AND NOT has_table_privilege(:r, c.oid, 'INSERT'))
                   OR (has_any_column_privilege(:r, c.oid, 'UPDATE') AND NOT has_table_privilege(:r, c.oid, 'UPDATE'))
                   OR (has_any_column_privilege(:r, c.oid, 'REFERENCES') AND NOT has_table_privilege(:r, c.oid, 'REFERENCES')),
                   has_any_column_privilege(:r, c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
                   OR has_table_privilege(:r, c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','f')
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                               AND d.classid = 'pg_class'::regclass)
             ORDER BY 1""", r=role, s=schema):
        if kind in ("r", "p"):
            # table-level privileges are reported by _table_privilege_findings; here: a grant on single columns
            if on_columns_only:
                out.append(f"{role} holds a column-level privilege on {name} (access is decided per table)")
        elif anything:
            what = {"v": "view", "m": "materialized view", "f": "foreign table"}[kind]
            out.append(f"{role} holds a privilege on {what} {name} (it reads its allow-list only)")
    for (name,) in _rows(conn, """
            SELECT c.relname FROM pg_sequence q JOIN pg_class c ON c.oid = q.seqrelid
              JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND has_sequence_privilege(:r, q.seqrelid, 'USAGE, SELECT, UPDATE')
             ORDER BY 1""", r=role, s=schema):   # pg_sequence: has_sequence_privilege is only ever handed a sequence
        out.append(f"{role} holds a privilege on sequence {name} (it reads its allow-list only)")
    return out


def runtime_self_check(conn, *, append_only: Sequence[str] = (), guards: Sequence[Guard] = (),
                       schema: str = "public", migration_only: Sequence[str] = ()) -> list[str]:
    """What the CONNECTED role can do that a runtime credential must not — independent of role
    names, read from effective privileges. Empty list = safe. The services call it at start-up in
    production and refuse to serve on any finding (fail closed)."""
    me = _scalar(conn, "SELECT current_user")
    out = [f"{me} has {a}" for a in _elevated_attributes(conn, me)]
    out += [f"{me} owns {o}" for o in _owned_anything(conn, me)]
    for r in _membership_closure(conn, me):
        if r in _DANGEROUS_PREDEFINED or r in _CLUSTER_WIDE_DATA:
            out.append(f"{me} is a member of {r}")
    # Can it become (SET ROLE) whoever owns the schema, the database or a table in the schema?
    for (owner,) in _rows(conn, """
            SELECT DISTINCT pg_get_userbyid(o) FROM (
              SELECT nspowner AS o FROM pg_namespace WHERE nspname = :s
              UNION SELECT datdba FROM pg_database WHERE datname = current_database()
              UNION SELECT c.relowner FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','S')) x""", s=schema):
        if owner != me and _scalar(conn, "SELECT pg_has_role(current_user, :o, 'MEMBER')", o=owner):
            out.append(f"{me} can SET ROLE {owner}, which owns objects of this database")
    if _scalar(conn, "SELECT has_schema_privilege(current_user, :s, 'CREATE')", s=schema):
        out.append(f"{me} may CREATE in schema {schema}")
    if _scalar(conn, "SELECT has_database_privilege(current_user, current_database(), 'CREATE')"):
        out.append(f"{me} may CREATE schemas in this database")
    if _scalar(conn, "SELECT has_database_privilege(current_user, current_database(), 'TEMPORARY')"):
        out.append(f"{me} may create TEMPORARY tables in this database")
    out += _table_privilege_findings(conn, me, schema, allowed={"SELECT", "INSERT", "UPDATE", "DELETE"},
                                     required=set(), append_only=append_only, select_only=migration_only)
    out += _guard_findings(conn, guards, schema, owner=None)
    return out


# ---- the backup credential ------------------------------------------------------------------

def _server_version(conn) -> int:
    return int(_scalar(conn, "SHOW server_version_num"))


def _lo_privilege(conn, role: str, lo: int, priv: str) -> bool:
    """Effective privilege of `role` on large object `lo` (PostgreSQL < 17 has no
    has_largeobject_privilege): superuser, owner, or an ACL entry for the role, PUBLIC or a role it
    is a member of. lo_compat_privileges=on would disable the checks altogether: reported apart."""
    return bool(_scalar(conn, """
        SELECT r.rolsuper OR l.lomowner = r.oid OR EXISTS (
                 SELECT 1 FROM aclexplode(l.lomacl) a
                  WHERE a.privilege_type = :p
                    AND (a.grantee = 0 OR pg_has_role(r.oid, a.grantee, 'USAGE')))
          FROM pg_largeobject_metadata l, pg_roles r WHERE l.oid = :lo AND r.rolname = :r""",
        p=priv, lo=lo, r=role))


_RELATIONS_OF_SCHEMA = """
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = :s AND c.relkind IN ('r','p','v','m','f')
       AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                       AND d.classid = 'pg_class'::regclass)
     ORDER BY 1"""


def _backup_findings(conn, role: str, schema: str) -> list[str]:
    """Everything `role` may do beyond what a per-database backup credential needs, and every
    backup-relevant object of THIS database it cannot read — from effective privileges."""
    out: list[str] = []
    attrs = conn.execute(text("""SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
                                   FROM pg_roles WHERE rolname = :r"""), {"r": role}).first()
    if attrs is None:
        return [f"role {role} does not exist"]
    for name, on in zip(("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION"), attrs[:4]):
        if on:
            out.append(f"{role} has {name}")
    for r in _membership_closure(conn, role):
        hint = (" — the previous model's cluster-wide read role: run `python -m PE.ops.db provision`"
                if r == "pg_read_all_data" else "")
        out.append(f"{role} is a member of {r} (a backup credential belongs to no role){hint}")
    out += [f"{role} owns {o}" for o in _owned_anything(conn, role)]
    if _scalar(conn, "SELECT has_schema_privilege(:r, :s, 'CREATE')", r=role, s=schema):
        out.append(f"{role} may CREATE in schema {schema}")
    if not _scalar(conn, "SELECT has_schema_privilege(:r, :s, 'USAGE')", r=role, s=schema):
        out.append(f"{role} lacks USAGE on schema {schema} (nothing in it could be dumped)")
    for priv in ("CREATE", "TEMPORARY"):
        if _scalar(conn, f"SELECT has_database_privilege(:r, current_database(), '{priv}')", r=role):
            out.append(f"{role} has {priv} on the database")
    for fn in _LO_CREATE_FUNCTIONS:
        if _scalar(conn, "SELECT has_function_privilege(:r, CAST(:f AS regprocedure), 'EXECUTE')", r=role, f=fn):
            out.append(f"{role} may EXECUTE {fn}: it could create (and own) large objects")
    if _scalar(conn, "SHOW lo_compat_privileges") == "on":
        out.append("lo_compat_privileges is on: large-object permission checks are disabled server-wide")

    # Tables, views, materialized views, foreign tables (extension members excluded). INSERT on an
    # auto-updatable view writes its base table with the view owner's rights, so views count too.
    privs = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
    if _server_version(conn) >= 170000:
        privs.append("MAINTAIN")
    cols = ", ".join(f"has_table_privilege(:r, c.oid, '{p}')" for p in privs)
    query = "SELECT c.relname, c.relkind, c.relrowsecurity, " + cols + _RELATIONS_OF_SCHEMA  # nosec B608  # constants only
    rows = _rows(conn, query, r=role, s=schema)
    rls_tables = []
    for name, kind, rls, *flags in rows:
        have = {p for p, f in zip(privs, flags) if f}
        if have - {"SELECT"}:
            out.append(f"{role} has {', '.join(sorted(have - {'SELECT'}))} on {name}")
        if kind in ("r", "p") and "SELECT" not in have:
            out.append(f"{role} lacks SELECT on table {name} (the dump would fail)")
        if rls:
            rls_tables.append(name)
    if rls_tables and not attrs[4]:
        out.append(f"{role} lacks BYPASSRLS but row-level security is enabled on "
                   f"{', '.join(rls_tables)}: those rows could not be dumped completely")
    for name, sel, usage, upd in _rows(conn, """
            SELECT c.relname, has_sequence_privilege(:r, c.oid, 'SELECT'),
                   has_sequence_privilege(:r, c.oid, 'USAGE'), has_sequence_privilege(:r, c.oid, 'UPDATE')
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = :s AND c.relkind = 'S'
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                               AND d.refclassid = 'pg_extension'::regclass)
             ORDER BY 1""", r=role, s=schema):
        if not sel:
            out.append(f"{role} lacks SELECT on sequence {name} (its state would not be dumped)")
        if usage or upd:
            out.append(f"{role} has {'USAGE' if usage else 'UPDATE'} on sequence {name} (can advance it)")
    for (lo,) in _rows(conn, "SELECT oid FROM pg_largeobject_metadata ORDER BY 1"):
        if not _lo_privilege(conn, role, int(lo), "SELECT"):
            out.append(f"{role} cannot read large object {lo} (the dump would fail)")
        if _lo_privilege(conn, role, int(lo), "UPDATE"):
            out.append(f"{role} may write large object {lo}")
    # Grant options anywhere in this database: the credential must not pass access on.
    for (what,) in _rows(conn, """
            SELECT 'relation ' || c.oid::regclass::text FROM pg_class c, aclexplode(c.relacl) a
             WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = :r) AND a.is_grantable
            UNION SELECT 'schema ' || n.nspname FROM pg_namespace n, aclexplode(n.nspacl) a
             WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = :r) AND a.is_grantable
            UNION SELECT 'database ' || d.datname FROM pg_database d, aclexplode(d.datacl) a
             WHERE d.datname = current_database() AND a.is_grantable
               AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = :r)
            UNION SELECT 'large object ' || l.oid::text FROM pg_largeobject_metadata l, aclexplode(l.lomacl) a
             WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = :r) AND a.is_grantable
            UNION SELECT 'default privileges' FROM pg_default_acl d, aclexplode(d.defaclacl) a
             WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = :r) AND a.is_grantable
            ORDER BY 1""", r=role):
        out.append(f"{role} holds a GRANT OPTION on {what}")
    # SECURITY DEFINER code runs with its owner's rights: callable by the backup, it is a write path.
    for (fn,) in _rows(conn, """
            SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE p.prosecdef AND n.nspname = :s
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
               AND has_function_privilege(:r, p.oid, 'EXECUTE')""", r=role, s=schema):
        out.append(f"{role} may EXECUTE SECURITY DEFINER function {fn}")
    return out


def backup_self_check(conn, *, schema: str = "public") -> list[str]:
    """What the CONNECTED credential can do beyond reading this database for a backup, and what of
    this database it cannot read. Empty list = a correct, complete-capable backup credential.
    Role-name agnostic; pg_backup runs it before every dump and refuses to dump on any finding."""
    return _backup_findings(conn, _scalar(conn, "SELECT current_user"), schema)


def schema_has_tables(conn, schema: str = "public") -> bool:
    return bool(_scalar(conn, """SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :s AND c.relkind IN ('r','p') AND NOT EXISTS (SELECT 1 FROM pg_depend d
        WHERE d.objid = c.oid AND d.deptype = 'e' AND d.classid = 'pg_class'::regclass) LIMIT 1""", s=schema))


def audit(conn, model: RoleModel, *, schema_installed: Optional[bool] = None) -> list[str]:
    """Every deviation of the connected database from `model`. Empty list = compliant. Reads only
    the catalogs and has_*_privilege, so any role can run it. On a database whose schema is not
    installed yet (`schema_installed` False; default: detected) the table, append-only and guard
    checks are skipped — provisioning comes before the schema install."""
    s = model.schema
    if schema_installed is None:
        schema_installed = schema_has_tables(conn, s)
    out: list[str] = []
    for role in model.all_roles:
        if not _role_exists(conn, role):
            out.append(f"role {role} does not exist")
    if out:
        return out
    for role in model.all_roles:
        out += [f"{role} has {a}" for a in _elevated_attributes(conn, role)
                if not (role == model.backup and a == "BYPASSRLS")]
    if not _scalar(conn, "SELECT rolbypassrls FROM pg_roles WHERE rolname = :r", r=model.backup):
        out.append(f"{model.backup} lacks BYPASSRLS (a table with row-level security could not be "
                   "dumped completely)")
    if _scalar(conn, "SELECT rolcanlogin FROM pg_roles WHERE rolname = :r", r=model.owner):
        out.append(f"{model.owner} can LOG IN (must be NOLOGIN; reach it via SET ROLE from {model.migrator})")
    if _scalar(conn, "SELECT rolinherit FROM pg_roles WHERE rolname = :r", r=model.migrator):
        out.append(f"{model.migrator} INHERITs (must be NOINHERIT: no owner privileges without SET ROLE)")
    if model.owner not in _membership_closure(conn, model.migrator):
        out.append(f"{model.migrator} is not a member of {model.owner}")
    for role in model.runtime:
        if closure := _membership_closure(conn, role):
            out.append(f"{role} is a member of {', '.join(closure)} (runtime roles belong to no role)")
    # The backup role: member of nothing (above all not of the cluster-wide pg_read_all_data), only
    # SELECT, readable everything of this database, no grant option (_backup_findings).
    out += [f for f in _backup_findings(conn, model.backup, s)
            if schema_installed or not f.startswith(f"{model.backup} lacks SELECT")]
    for (member,) in _rows(conn, """SELECT rolname FROM pg_roles r
             WHERE rolcanlogin AND NOT rolsuper AND rolname <> :m AND rolname <> :o
               AND pg_has_role(r.oid, (SELECT oid FROM pg_roles WHERE rolname = :o), 'MEMBER')""",
                           m=model.migrator, o=model.owner):
        out.append(f"login role {member} can SET ROLE {model.owner} (only {model.migrator} may)")

    if _scalar(conn, "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()") != model.owner:
        out.append(f"the database is not owned by {model.owner}")
    if _scalar(conn, "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s", s=s) != model.owner:
        out.append(f"schema {s} is not owned by {model.owner}")
    out += [f"{kind.lower()} {ident} is not owned by {model.owner}"
            for kind, ident in _schema_objects_not_owned_by(conn, s, model.owner)]
    for role in (model.migrator, *model.runtime):
        out += [f"{role} owns {o}" for o in _owned_anything(conn, role)]
    out += [f"large object {lo} is not owned by {model.owner}" for (lo,) in _rows(conn, """
        SELECT oid FROM pg_largeobject_metadata
         WHERE lomowner <> (SELECT oid FROM pg_roles WHERE rolname = :o) ORDER BY 1""", o=model.owner)]

    for role in model.runtime:          # (the backup role: _backup_findings above)
        if _scalar(conn, "SELECT has_schema_privilege(:r, :s, 'CREATE')", r=role, s=s):
            out.append(f"{role} may CREATE in schema {s}")
        for priv in ("CREATE", "TEMPORARY"):
            if _scalar(conn, f"SELECT has_database_privilege(:r, current_database(), '{priv}')", r=role):
                out.append(f"{role} has {priv} on the database")
    if _scalar(conn, """SELECT EXISTS (SELECT 1 FROM pg_namespace n, aclexplode(n.nspacl) a
                         WHERE n.nspname = :s AND a.grantee = 0 AND a.privilege_type = 'CREATE')""", s=s):
        out.append(f"PUBLIC may CREATE in schema {s}")
    for role in model.readwrite:
        out += _table_privilege_findings(conn, role, s, allowed={"SELECT", "INSERT", "UPDATE", "DELETE"},
                                         required={"SELECT", "INSERT", "UPDATE", "DELETE"},
                                         append_only=model.append_only, select_only=model.migration_only)
    for role in model.readonly:
        out += _table_privilege_findings(conn, role, s, allowed={"SELECT"}, required={"SELECT"},
                                         append_only=(), no_select=model.restricted_read)
    for role, sub_tables in model.submitters:
        read_tables = model.submitter_read_tables(role)
        if read_tables is None:                      # reads like a readonly role
            out += _table_privilege_findings(conn, role, s, allowed={"SELECT"}, required={"SELECT"},
                                             append_only=(), insert_tables=sub_tables if schema_installed else (),
                                             no_select=model.restricted_read)
        else:                                        # a narrow submitter: its allow-list, and nothing else anywhere
            out += _table_privilege_findings(conn, role, s, allowed=set(), required=set(),
                                             append_only=(), insert_tables=sub_tables if schema_installed else (),
                                             no_select=model.restricted_read,
                                             select_tables=read_tables if schema_installed else ())
            out += _narrow_submitter_findings(conn, role, s)
            for t in (read_tables if schema_installed else ()):
                if not _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
                    out.append(f"submitter read table {t} of {role} does not exist")
        for t in (sub_tables if schema_installed else ()):
            if not _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
                out.append(f"submitter table {t} of {role} does not exist")
    for t in (model.append_only if schema_installed else ()):
        if not _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
            out.append(f"append-only table {t} does not exist")
    for t in (model.migration_only if schema_installed else ()):
        if not _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
            out.append(f"migration-only table {t} does not exist")
    for t in (model.restricted_read if schema_installed else ()):
        if not _scalar(conn, "SELECT to_regclass(:t)", t=f"{s}.{t}"):
            out.append(f"restricted-read table {t} does not exist")
    # Default privileges: what the next migration's tables will grant.
    acl = {(r[0], r[1]) for r in _rows(conn, """
        SELECT d.defaclobjtype, pg_get_userbyid(a.grantee) || ':' || a.privilege_type
          FROM pg_default_acl d, aclexplode(d.defaclacl) a
         WHERE d.defaclrole = (SELECT oid FROM pg_roles WHERE rolname = :o)
           AND d.defaclnamespace = (SELECT oid FROM pg_namespace WHERE nspname = :s)""",
        o=model.owner, s=s)}
    for role in model.readwrite:
        for p in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            if ("r", f"{role}:{p}") not in acl:
                out.append(f"default privileges: new tables would not grant {p} to {role}")
        for p in ("USAGE", "SELECT"):
            if ("S", f"{role}:{p}") not in acl:
                out.append(f"default privileges: new sequences would not grant {p} to {role}")
    for role in (*model.readonly, *model.submitter_roles):
        if role in model.narrow_submitters:
            continue                              # reads its allow-list only: nothing by default (checked below)
        if ("r", f"{role}:SELECT") not in acl:
            out.append(f"default privileges: new tables would not grant SELECT to {role}")
    for objtype, kind in (("r", "tables"), ("S", "sequences")):
        if (objtype, f"{model.backup}:SELECT") not in acl:
            out.append(f"default privileges: {model.backup} would get no read access to new {kind} "
                       "(a future migration's objects would be absent in backups)")
    for objtype, entry in sorted(acl):
        grantee, priv = entry.split(":")
        if grantee in model.narrow_submitters:
            out.append(f"default privileges grant {priv} on new {'sequences' if objtype == 'S' else 'tables'} to "
                       f"{grantee} (it reads its allow-list only)")
        elif grantee in (*model.readonly, *model.submitter_roles, model.backup) and priv != "SELECT":
            out.append(f"default privileges grant {priv} to read-only {grantee}")
        elif grantee in model.readwrite and (priv in ("TRUNCATE", "REFERENCES", "TRIGGER")
                                             or (objtype == "S" and priv == "UPDATE")):
            out.append(f"default privileges grant {priv} to {grantee}")
    # SECURITY DEFINER code a runtime role may call runs with its owner's rights: an escalation path. The model's
    # definer_functions are the reviewed exceptions — each for the roles it names, owned by the owner role, with a
    # pinned search_path and no EXECUTE for PUBLIC. (A listed function that does not exist yet is not reported here:
    # the schema check of the version that adds it does.)
    allowed_definers = {}
    for f, roles in model.definer_functions:
        oid = _scalar(conn, "SELECT to_regprocedure(:f)::oid", f=f"{s}.{f}")
        if oid is not None:
            allowed_definers[int(oid)] = set(roles)
    for oid, fn, owner, pinned, public_exec in _rows(conn, """
            SELECT p.oid, p.oid::regprocedure::text, pg_get_userbyid(p.proowner),
                   coalesce(array_to_string(p.proconfig, ',') LIKE '%search_path=%', false),
                   has_function_privilege('public', p.oid, 'EXECUTE')
              FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE p.prosecdef AND n.nspname = :s
               AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')""", s=s):
        allowed = allowed_definers.get(int(oid), set())
        if int(oid) in allowed_definers:
            if owner != model.owner:
                out.append(f"SECURITY DEFINER function {fn} is owned by {owner}, not {model.owner}")
            if not pinned:
                out.append(f"SECURITY DEFINER function {fn} does not pin its search_path")
            if public_exec:
                out.append(f"PUBLIC may EXECUTE SECURITY DEFINER function {fn}")
        for role in model.runtime:
            if role not in allowed and _scalar(conn, "SELECT has_function_privilege(:r, CAST(:o AS oid), 'EXECUTE')",
                                               r=role, o=int(oid)):
                out.append(f"{role} may EXECUTE SECURITY DEFINER function {fn}")
    if model.verifier:
        from PE.ops.db import assertions
        out += assertions.findings(conn, verifier=model.verifier, presenters=(*model.runtime, model.owner))
    out += _public_findings(conn, s)
    out += _inherit_and_membership_findings(conn, model)
    out += _default_privilege_grantee_findings(conn, model)
    out += extension_findings(conn, model)
    if schema_installed:
        out += _guard_findings(conn, model.guards, s, owner=model.owner)
    return out


def _public_findings(conn, schema: str) -> list[str]:
    """PUBLIC (every role of the cluster, present and future) must hold nothing on this database
    or its schema: not CONNECT (any login of the cluster could open a session), not TEMPORARY, not
    USAGE or CREATE on the schema. Effective privileges, so an unset ACL (= the built-in defaults,
    which DO grant CONNECT and TEMPORARY) is reported too."""
    out = []
    for priv in ("CONNECT", "TEMPORARY", "CREATE"):
        if _scalar(conn, f"SELECT has_database_privilege('public', current_database(), '{priv}')"):
            out.append(f"PUBLIC has {priv} on the database")
    if _scalar(conn, "SELECT has_schema_privilege('public', :s, 'USAGE')", s=schema):
        out.append(f"PUBLIC has USAGE on schema {schema}")
    return out


def _inherit_and_membership_findings(conn, model: RoleModel) -> list[str]:
    """Every role of the model is NOINHERIT except the NOLOGIN owner, and nobody outside the model
    is a member of a model role: a login role made a member of weespas_app (or of the owner through
    an intermediate group) would silently share its credential's reach."""
    out = []
    for role in (model.migrator, *model.runtime, model.backup, *((model.verifier,) if model.verifier else ())):
        if _scalar(conn, "SELECT rolinherit FROM pg_roles WHERE rolname = :r", r=role):
            out.append(f"{role} INHERITs (every login role of the model is NOINHERIT)")
    for granted, member in _rows(conn, """
            SELECT g.rolname, u.rolname FROM pg_auth_members m
              JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
             WHERE g.rolname = ANY(:roles) ORDER BY 1, 2""", roles=list(model.all_roles)):
        if (granted, member) != (model.owner, model.migrator):
            out.append(f"unexpected membership: {member} is a member of {granted}")
    return out


def _default_privilege_grantee_findings(conn, model: RoleModel) -> list[str]:
    """The owner's default privileges in the schema may name only the model's runtime and backup
    roles (audit() checks WHAT they grant those); a grant to PUBLIC or to any other role would hand
    every table a future migration creates to it."""
    allowed = {*model.readwrite, *model.readonly, *model.submitter_roles, model.backup}
    out = []
    for objtype, grantee, priv in _rows(conn, """
            SELECT d.defaclobjtype, CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
                   a.privilege_type
              FROM pg_default_acl d, aclexplode(d.defaclacl) a
             WHERE d.defaclrole = (SELECT oid FROM pg_roles WHERE rolname = :o)
               AND (d.defaclnamespace = 0 OR d.defaclnamespace = (SELECT oid FROM pg_namespace WHERE nspname = :s))
             ORDER BY 1, 2, 3""", o=model.owner, s=model.schema):
        if grantee == model.owner:
            continue                      # the owner's own entry (its implicit full rights) is not a grant
        if objtype in ("r", "S") and grantee in allowed:
            continue
        kind = {"r": "tables", "S": "sequences", "f": "functions", "T": "types", "n": "schemas"}.get(objtype, objtype)
        if objtype == "f" and grantee == "PUBLIC" and priv == "EXECUTE":
            continue                      # PostgreSQL's built-in default for functions
        if objtype == "T" and grantee == "PUBLIC" and priv == "USAGE":
            continue                      # built-in default for types
        out.append(f"default privileges grant {priv} on new {kind} to {grantee} (outside the model)")
    return out


def extension_findings(conn, model: RoleModel) -> list[str]:
    """Every extension the model requires is installed in this database (provision creates them
    with the superuser credential; the owner role cannot)."""
    have = {r[0] for r in _rows(conn, "SELECT extname FROM pg_extension")}
    return [f"required extension {e} is not installed" for e in model.extensions if e not in have]
