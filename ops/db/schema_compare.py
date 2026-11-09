"""Compare the SQLAlchemy model metadata of a service with the live PostgreSQL schema (read-only).

Used by both services' start-up verification (weespas/core/schema_check.py,
commerce/core/schema_check.py), by the Weespas legacy-adoption planner and by the migration tests.
It reads `pg_catalog` only, so the restricted runtime role can run it.

What counts as a finding (the application must refuse to serve on any):
  * a model table that does not exist;
  * a model column that does not exist;
  * a column whose stored type belongs to a DIFFERENT type family than the model declares
    (text stored where the model reads an integer, a boolean stored as text, …): the ORM would
    misread or fail on it. Width / precision / time-zone differences inside one family are NOT
    findings — e.g. `varchar(16)` vs `varchar(32)` or `timestamp` vs `timestamptz` — they were
    produced historically by the hand-written column scripts and the application handles them.

Extra tables and columns in the database are not findings: retired tables (auth_store_state,
auth_revocation_workers) are kept on purpose, and an expand / contract rollout adds columns first.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy import types as sat

# information_schema-style families of the PostgreSQL catalog types.
_PG_FAMILY = {
    "varchar": "string", "text": "string", "bpchar": "string", "name": "string", "citext": "string",
    "int2": "integer", "int4": "integer", "int8": "integer",
    "numeric": "numeric", "float4": "float", "float8": "float",
    "bool": "boolean",
    "timestamp": "timestamp", "timestamptz": "timestamp", "date": "date",
    "time": "time", "timetz": "time", "interval": "interval",
    "json": "json", "jsonb": "json", "uuid": "uuid", "bytea": "binary",
    "geography": "geography", "geometry": "geometry",
}
# Families a model type accepts in the database.
_COMPATIBLE = {
    "string": {"string"},
    "enum": {"enum", "string"},
    "integer": {"integer"},
    "numeric": {"numeric"},
    "float": {"float", "numeric"},
    "boolean": {"boolean"},
    "timestamp": {"timestamp"},
    "date": {"date"},
    "time": {"time"},
    "interval": {"interval"},
    "json": {"json"},
    "uuid": {"uuid", "string"},
    "binary": {"binary"},
    "geography": {"geography"},
    "geometry": {"geometry"},
    "array": {"array"},
}


@dataclass
class DbColumn:
    name: str
    family: str
    type_name: str           # format_type(): e.g. "character varying(255)"
    not_null: bool


@dataclass
class Comparison:
    missing_tables: list[str] = field(default_factory=list)
    missing_columns: dict[str, list[str]] = field(default_factory=dict)
    incompatible: list[str] = field(default_factory=list)
    tables_checked: int = 0
    columns_checked: int = 0

    def findings(self) -> list[str]:
        out = []
        if self.missing_tables:
            out.append(f"missing table(s): {', '.join(sorted(self.missing_tables))}")
        for t in sorted(self.missing_columns):
            out.append(f"table {t} lacks column(s) {', '.join(sorted(self.missing_columns[t]))}")
        out += self.incompatible
        return out


def model_family(coltype, dialect) -> str | None:
    """The family of a model column type as PostgreSQL stores it (dialect variants resolved).
    None = not checked (a custom type this module does not know)."""
    # The DECLARED type, with a dialect variant (with_variant) resolved — not dialect_impl(), whose
    # PostgreSQL implementation of Float is a Numeric subclass (it would read every float as numeric).
    t = getattr(coltype, "_variant_mapping", {}).get(getattr(dialect, "name", None), coltype)
    name = type(t).__name__.lower()
    if "geography" in name:
        return "geography"
    if "geometry" in name:
        return "geometry"
    if isinstance(t, sat.ARRAY):
        return "array"
    if isinstance(t, sat.Enum):
        return "enum"
    if isinstance(t, sat.Boolean):
        return "boolean"
    if isinstance(t, sat.Integer):
        return "integer"
    if isinstance(t, sat.Float):
        return "float"
    if isinstance(t, sat.Numeric):
        return "numeric"
    if isinstance(t, sat.DateTime):
        return "timestamp"
    if isinstance(t, sat.Date):
        return "date"
    if isinstance(t, sat.Time):
        return "time"
    if isinstance(t, sat.Interval):
        return "interval"
    if isinstance(t, sat.JSON):
        return "json"
    if isinstance(t, sat.Uuid):
        return "uuid"
    if isinstance(t, sat.LargeBinary):
        return "binary"
    if isinstance(t, sat.String):
        return "string"
    return None


def db_columns(conn, schema: str = "public") -> dict[str, dict[str, DbColumn]]:
    """{table: {column: DbColumn}} of every ordinary / partitioned table of `schema`."""
    out: dict[str, dict[str, DbColumn]] = {}
    for table, col, typname, typtype, elem, fmt, notnull in conn.execute(text("""
            SELECT c.relname, a.attname, t.typname, t.typtype, t.typelem <> 0 AND t.typcategory = 'A',
                   format_type(a.atttypid, a.atttypmod), a.attnotnull
              FROM pg_attribute a
              JOIN pg_class c ON c.oid = a.attrelid
              JOIN pg_namespace n ON n.oid = c.relnamespace
              JOIN pg_type t ON t.oid = a.atttypid
             WHERE n.nspname = :s AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
             ORDER BY 1, a.attnum"""), {"s": schema}):
        if elem:
            fam = "array"
        elif typtype == "e":
            fam = "enum"
        elif typtype == "d":
            fam = "domain"
        else:
            fam = _PG_FAMILY.get(typname, typname)
        out.setdefault(table, {})[col] = DbColumn(col, fam, fmt, bool(notnull))
    return out


def compare(conn, metadata, schema: str = "public", *, tables=None) -> Comparison:
    """Every model table of `metadata` (or just `tables`) against the live schema."""
    have = db_columns(conn, schema)
    res = Comparison()
    for t in (tables if tables is not None else metadata.sorted_tables):
        res.tables_checked += 1
        cols = have.get(t.name)
        if cols is None:
            res.missing_tables.append(t.name)
            continue
        for c in t.columns:
            res.columns_checked += 1
            dbc = cols.get(c.name)
            if dbc is None:
                res.missing_columns.setdefault(t.name, []).append(c.name)
                continue
            fam = model_family(c.type, conn.dialect)
            if fam is None or dbc.family == "domain":
                continue
            if dbc.family not in _COMPATIBLE.get(fam, {fam}):
                res.incompatible.append(f"column {t.name}.{c.name} is stored as {dbc.type_name}, "
                                        f"incompatible with the model's {fam} type")
    return res
