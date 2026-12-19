"""Adopt a PRE-ALEMBIC legacy Weespas database into the migration history (python -m
PE.weespas.scripts.db_migrate adopt-legacy --database NAME).

The problem it solves
---------------------
The first Alembic revision, 25fdd2cab350 "baseline_existing_schema", is EMPTY. It records an
assumption rather than creating anything: that the database already holds the legacy schema as the
initial import's `create_all` built it — 17 tables (users, properties, …, user_sessions, user_roles,
saved_searches, …), with every column of those models. Every later revision builds on that:
e15260c80e9d adds foreign keys to `users` / `properties`, b2c3d4e5f6a7 to `user_sessions`, and
c9d0e1f2a3b4 scrubs `users.pending_*` columns that no revision ever adds.

A database built EARLIER than that — by the ad-hoc scripts of the pre-repository era (the observed
`commercial` development database has 9 of the 17 tables, and its `users` lacks the five pending-
contact columns that add_profile_fields.py introduced) — does not satisfy the assumption.
`alembic stamp 25fdd2cab350 && alembic upgrade head` on it fails inside the chain (UndefinedTable /
UndefinedColumn), and rolls back. Nothing in the history can repair it without rewriting revisions
that deployed databases have already applied.

The repair: an explicit, separate, ONE-TRANSACTION transition that runs BEFORE the history
--------------------------------------------------------------------------------------------
  1. plan()  — read-only. Compares the database with the BASELINE CONTRACT = this release's models
     minus what the post-baseline revisions create (MIGRATION_CREATED_TABLES) or add
     (MIGRATION_ADDED_COLUMNS). It REFUSES (blockers; nothing is changed) when the database is not a
     pre-Alembic legacy database: already stamped, a migration-created table or column already
     present (an unknown intermediate state), the legacy core tables absent, a column stored with an
     incompatible type, or a missing NOT NULL column without a default to fill existing rows with.
  2. apply() — creates the missing legacy tables exactly as the models define them, and adds the
     missing legacy columns with the models' types and defaults (the same values the historical
     add_profile_fields.py used: notify_inquiries_sms TRUE, language 'en', …; nullable columns with
     no default stay NULL), then the models' indexes, unique and foreign-key constraints on them.
     Purely additive: no existing table, column, row or constraint is altered or removed.
  3. the caller (db_migrate adopt-legacy) then, IN THE SAME TRANSACTION, stamps 25fdd2cab350,
     runs `alembic upgrade head`, verifies that every pre-existing row and every pre-existing
     non-secret column value is unchanged (fingerprint(), before vs. after) and that the schema now
     matches the models completely — and only then commits. Any failure anywhere rolls the whole
     thing back: the database is exactly as it was.

The only intentional data change is the one c9d0e1f2a3b4 always made: legacy plaintext login codes
(users.otp_code / otp_expires_at) and pending-contact codes are cleared. They are excluded from the
fingerprint, COUNTED before the upgrade and verified to be NULL after it (otp_scrub_counts()).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from sqlalchemy import literal, text
from sqlalchemy.schema import AddConstraint, CreateColumn, ForeignKeyConstraint, UniqueConstraint

BASELINE_REVISION = "25fdd2cab350"

# Tables the post-baseline revisions create (op.create_table). Adoption never pre-creates them: the
# revision that creates them must find them absent (e15260c80e9d / a1b2c3d4e5f6 … do not check).
# auth_store_state / auth_revocation_workers are created by c5d6e7f8a9b0 and retired (unmapped) since.
MIGRATION_CREATED_TABLES = frozenset({
    "notification_audit", "building_link", "structural_flag",             # e15260c80e9d
    "payment_intent", "payment_ledger",                                    # a1b2c3d4e5f6
    "metering_event", "user_usage_profile",                                # b2c3d4e5f6a7
    "notifications",                                                       # d4e5f6a7b8c9
    "flag_review", "flag_review_view",                                     # f6a7b8c9d0e1
    "building_link_candidate",                                             # a7b8c9d0e1f2
    "auth_sessions",                                                       # b1c2d3e4f5a6
    "auth_revocation_events", "auth_store_state", "auth_revocation_workers",  # c5d6e7f8a9b0
    "listing_building_identity",                                           # f9a0b1c2d3e4 (M5.2 Workstream 2)
    "property_documents", "property_document_events",                      # a0b1c2d3e4f5 (owner-shared documents)
    "property_document_access_log",                                        # c1d2e3f4a5b6 (document row security)
    "sf_member_grants", "sf_conversations", "sf_prompts", "sf_messages",   # e3f4a5b6c7d8 (the shop floor, M12 /
    "sf_attachments", "sf_calls", "sf_blocks", "sf_reports", "sf_erased_files",   # WP-C12)
    "memos", "memo_dismissals",                                            # f4a5b6c7d8e9 (platform memos)
})
# Columns the post-baseline revisions add to LEGACY tables (op.add_column), with the revision.
MIGRATION_ADDED_COLUMNS = {
    ("properties", "verification_status"): "c3d4e5f6a7b8",
    ("properties", "verified_at"): "c3d4e5f6a7b8",
    ("users", "phone_verified_at"): "c9d0e1f2a3b4",
    ("users", "auth_epoch"): "a9b0c1d2e3f4",
    ("users", "shop_presence_visibility"): "e3f4a5b6c7d8",      # M12 / WP-C12: what a person lets shops see
    ("users", "share_phone_with_shops"): "e3f4a5b6c7d8",
}
# Without these a database is not a Weespas legacy database at all (refused, not "repaired").
REQUIRED_CORE_TABLES = frozenset({"users", "properties", "property_categories", "agents", "addresses"})
# Values c9d0e1f2a3b4 deliberately clears (short-lived secrets): excluded from the data fingerprint,
# counted and verified separately.
SCRUBBED_COLUMNS = {
    "users": ("otp_code", "otp_expires_at", "pending_phone", "pending_email",
              "pending_contact_otp_hash", "pending_contact_expires_at", "pending_contact_kind"),
}
PENDING_CONTACT_COLUMNS = ("pending_phone", "pending_email", "pending_contact_otp_hash",
                           "pending_contact_expires_at", "pending_contact_kind")


class AdoptionRefused(RuntimeError):
    def __init__(self, blockers: list[str]):
        self.blockers = list(blockers)
        super().__init__("legacy adoption refused, nothing was changed: " + "; ".join(self.blockers))


@dataclass
class ColumnAddition:
    table: str
    column: str
    ddl: str                    # the column definition (name, type, default, NOT NULL)
    backfill: str | None        # the value existing rows receive (None = NULL)


@dataclass
class AdoptionPlan:
    existing_tables: list[str] = field(default_factory=list)
    create_tables: list[str] = field(default_factory=list)
    add_columns: list[ColumnAddition] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def is_noop(self) -> bool:
        return not self.create_tables and not self.add_columns

    def summary(self) -> dict:
        return {"existing_legacy_tables": sorted(self.existing_tables),
                "tables_to_create": list(self.create_tables),
                "columns_to_add": [f"{a.table}.{a.column}" + (f" (existing rows: {a.backfill})" if a.backfill else "")
                                   for a in self.add_columns],
                "blockers": list(self.blockers), "notes": list(self.notes)}


def metadata():
    from PE.weespas.core.schema_check import _metadata
    return _metadata()


def baseline_tables(md=None) -> list:
    """The legacy tables of the baseline contract, in dependency order."""
    md = md if md is not None else metadata()
    return [t for t in md.sorted_tables if t.name not in MIGRATION_CREATED_TABLES]


def _tables(conn, schema: str = "public") -> set[str]:
    return {r[0] for r in conn.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = :s AND c.relkind IN ('r','p')"), {"s": schema})}


def _literal(conn, value, coltype) -> str:
    return str(literal(value, coltype).compile(dialect=conn.dialect, compile_kwargs={"literal_binds": True}))


def _column_addition(conn, table, col) -> tuple[ColumnAddition | None, str | None]:
    """(the addition, None) or (None, the reason it cannot be added safely)."""
    if col.primary_key:
        return None, f"{table.name}.{col.name} is part of the primary key and missing: not a legacy shape"
    ddl = str(CreateColumn(col).compile(dialect=conn.dialect)).strip()
    backfill = None
    if col.server_default is not None:
        backfill = "server default"
    elif col.default is not None and getattr(col.default, "is_scalar", False):
        lit = _literal(conn, col.default.arg, col.type)
        ddl += f" DEFAULT {lit}"
        backfill = lit
    elif not col.nullable:
        return None, (f"{table.name}.{col.name} is NOT NULL and has no default: existing rows cannot be "
                      "given a value without inventing data")
    return ColumnAddition(table.name, col.name, ddl, backfill), None


def plan(conn, schema: str = "public") -> AdoptionPlan:
    """Read-only: what adoption would do, or why it must not run (blockers)."""
    from PE.ops.db.schema_compare import compare
    md = metadata()
    p = AdoptionPlan()
    have = _tables(conn, schema)
    if "alembic_version" in have:
        rev = conn.execute(text("SELECT string_agg(version_num, ',') FROM alembic_version")).scalar()
        p.blockers.append(f"the database is already under Alembic (revision {rev}); use `db_migrate upgrade`")
        return p
    missing_core = sorted(REQUIRED_CORE_TABLES - have)
    if missing_core:
        p.blockers.append(f"not a Weespas legacy database: core table(s) {', '.join(missing_core)} absent "
                          "(an empty database is installed with `db_migrate install`)")
    present_managed = sorted(MIGRATION_CREATED_TABLES & have)
    if present_managed:
        p.blockers.append(f"table(s) {', '.join(present_managed)} — created by post-baseline revisions — already "
                          "exist without an Alembic stamp: an unknown intermediate state, not a pre-Alembic "
                          "legacy database (inspect it; a database built by create_all is stamped with "
                          "`alembic stamp head`, not adopted)")
    legacy = baseline_tables(md)
    cmp = compare(conn, md, schema, tables=[t for t in legacy if t.name in have])
    p.blockers += [f"{f} (adoption only adds; it never converts a column)" for f in cmp.incompatible]
    for (tname, cname), rev in sorted(MIGRATION_ADDED_COLUMNS.items()):
        if tname in have and cname not in cmp.missing_columns.get(tname, []):
            p.blockers.append(f"{tname}.{cname} (added by revision {rev}) already exists without an Alembic "
                              "stamp: an unknown intermediate state")
    p.existing_tables = sorted(t.name for t in legacy if t.name in have)
    p.create_tables = [t.name for t in legacy if t.name not in have]
    for t in legacy:
        if t.name not in have:
            continue
        for cname in cmp.missing_columns.get(t.name, []):
            if (t.name, cname) in MIGRATION_ADDED_COLUMNS:
                continue                                  # its revision adds it
            add, why = _column_addition(conn, t, t.c[cname])
            if why:
                p.blockers.append(why)
            else:
                p.add_columns.append(add)
    if p.is_noop and not p.blockers:
        p.notes.append("the legacy schema already satisfies the baseline contract: only stamp + upgrade")
    return p


def _index_exists(conn, name: str, schema: str) -> bool:
    return bool(conn.execute(text("SELECT to_regclass(:n)"), {"n": f"{schema}.{name}"}).scalar())


def _constraint_exists(conn, table: str, name: str) -> bool:
    return bool(conn.execute(text("SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = to_regclass(:t)"),
                             {"n": name, "t": table}).scalar())


def apply(conn, p: AdoptionPlan, schema: str = "public", log=print) -> dict:
    """Execute the plan on `conn` (inside the caller's transaction). Additive only."""
    if p.blockers:
        raise AdoptionRefused(p.blockers)
    md = metadata()
    q = conn.dialect.identifier_preparer.quote
    by_name = {t.name: t for t in md.sorted_tables}
    done = {"tables_created": [], "columns_added": [], "indexes_created": [], "constraints_added": []}
    for name in p.create_tables:                          # dependency order (sorted_tables)
        by_name[name].create(conn, checkfirst=True)
        done["tables_created"].append(name)
        log(f"created legacy table {name}")
    added: dict[str, set[str]] = {}
    for a in p.add_columns:
        col = by_name[a.table].c[a.column]
        if hasattr(col.type, "create"):                   # a named PostgreSQL type (ENUM) first
            col.type.create(conn, checkfirst=True)
        conn.execute(text(f"ALTER TABLE {q(schema)}.{q(a.table)} ADD COLUMN {a.ddl}"))
        added.setdefault(a.table, set()).add(a.column)
        done["columns_added"].append(f"{a.table}.{a.column}")
        log(f"added column {a.table}.{a.column}" + (f" (existing rows: {a.backfill})" if a.backfill else ""))
    # The models' indexes and constraints that involve an added column.
    for tname, cols in added.items():
        t = by_name[tname]
        for ix in sorted(t.indexes, key=lambda i: i.name or ""):
            if {c.name for c in ix.columns} & cols and ix.name and not _index_exists(conn, ix.name, schema):
                ix.create(conn)
                done["indexes_created"].append(ix.name)
        for con in sorted(t.constraints, key=lambda c: str(c.name or "")):
            if not isinstance(con, (UniqueConstraint, ForeignKeyConstraint)):
                continue
            if not ({c.name for c in con.columns} & cols):
                continue
            if con.name and _constraint_exists(conn, f"{schema}.{tname}", str(con.name)):
                continue
            conn.execute(AddConstraint(con))
            done["constraints_added"].append(f"{tname}:{con.name or type(con).__name__}")
    return done


# ---- evidence: data is preserved, the scrub is counted --------------------------------------------

def _primary_key(conn, table: str, schema: str) -> list[str]:
    return [r[0] for r in conn.execute(text("""
        SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
         WHERE i.indrelid = to_regclass(:t) AND i.indisprimary ORDER BY array_position(i.indkey, a.attnum)"""),
        {"t": f"{schema}.{table}"})]


def _columns(conn, table: str, schema: str) -> list[str]:
    return [r[0] for r in conn.execute(text("""
        SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(:t) AND attnum > 0 AND NOT attisdropped
         ORDER BY attnum"""), {"t": f"{schema}.{table}"})]


def fingerprint(conn, schema: str = "public", tables=None) -> dict:
    """{table: {"rows": n, "columns": [...], "digest": sha256}} over every PRE-EXISTING column of every
    table (the scrubbed secrets excluded), rows ordered by primary key. Taken before adoption and again
    after the upgrade with the SAME column lists: any deleted, added or changed row, or changed value,
    changes the digest. Reads each table once."""
    out = {}
    for t in sorted(tables if tables is not None else _tables(conn, schema)):
        cols = [c for c in _columns(conn, t, schema) if c not in SCRUBBED_COLUMNS.get(t, ())]
        out[t] = {"columns": cols}
    return refingerprint(conn, out, schema)


def refingerprint(conn, before: dict, schema: str = "public") -> dict:
    """The fingerprint of the same tables and columns as `before` (after adoption + upgrade)."""
    q = conn.dialect.identifier_preparer.quote
    out = {}
    for t, info in sorted(before.items()):
        cols = info["columns"]
        pk = _primary_key(conn, t, schema) or cols
        h, n = hashlib.sha256(), 0
        sel = ", ".join(f"{q(c)}::text" for c in cols)
        order = ", ".join(q(c) for c in pk)
        result = conn.execute(text(f"SELECT {sel} FROM {q(schema)}.{q(t)} ORDER BY {order}"))  # nosec B608  # schema, table and columns (pg_catalog names) each pass the dialect's identifier quote; no values
        for row in result:
            h.update(repr(tuple(row)).encode())
            h.update(b"\x1e")
            n += 1
        out[t] = {"columns": cols, "rows": n, "digest": h.hexdigest()}
    return out


def fingerprint_differences(before: dict, after: dict) -> list[str]:
    out = []
    for t, b in sorted(before.items()):
        a = after.get(t)
        if a is None:
            out.append(f"table {t} disappeared")
        elif a["rows"] != b["rows"]:
            out.append(f"table {t}: {b['rows']} rows before, {a['rows']} after")
        elif a["digest"] != b["digest"]:
            out.append(f"table {t}: row content changed")
    return out


def otp_scrub_counts(conn, schema: str = "public") -> dict:
    """Rows holding a value c9d0e1f2a3b4 clears (0 for a column the database lacks)."""
    have = set(_columns(conn, "users", schema))
    q = conn.dialect.identifier_preparer.quote
    counts = {}
    for c in SCRUBBED_COLUMNS["users"]:
        counts[c] = (conn.execute(text(f"SELECT count(*) FROM {q(schema)}.users WHERE {q(c)} IS NOT NULL")).scalar()  # nosec B608  # schema is identifier-quoted; c is a literal of SCRUBBED_COLUMNS, also quoted
                     if c in have else 0)
    return counts


def baseline_contract_findings(conn, schema: str = "public") -> list[str]:
    """For a database ALREADY under Alembic: the baseline contract every revision relies on. An
    `upgrade` of a database missing part of it would fail inside the chain; refuse up front."""
    from PE.ops.db.schema_compare import compare
    cmp = compare(conn, metadata(), schema, tables=baseline_tables())
    out = []
    if cmp.missing_tables:
        out.append(f"legacy table(s) of the baseline contract missing: {', '.join(sorted(cmp.missing_tables))}")
    for t, cols in sorted(cmp.missing_columns.items()):
        cols = [c for c in cols if (t, c) not in MIGRATION_ADDED_COLUMNS]
        if cols:
            out.append(f"legacy table {t} lacks baseline column(s) {', '.join(sorted(cols))}")
    return out
