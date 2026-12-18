"""The development-data writer and the reconciliation reader (Commerce virtualenv or any with SQLAlchemy + psycopg2).

The ONLY code that writes the development-data tables (commerce/models/development.py): synthetic_provenance,
dev_shop_placements, dev_simulated_sales — and the only code that deletes anything (the browsing simulator's own
view events, ``cleanup_simulator_views``). It connects with the MIGRATION credential of the DISPOSABLE Commerce
database (PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL, e.g. commerce_migrator, then SET ROLE commerce_owner) —
the runtime role may only read those tables (ops/db/privileges.py COMMERCE.migration_only).

Refusals, all before a write: COMMERCE_ENV / APP_ENV / TWIN_ENV production (safety.refuse_production); the URL not
loopback, on a standing port without the operator's opt-in, or not the SAME database as the Commerce target; the login
SUPERUSER / BYPASSRLS / CREATEROLE; the database without a development-data marker (disposable, or — standing
development environment — ``pe-demo-seed:development`` with the opt-in); SET ROLE not landing on a role that owns
``synthetic_provenance``. And the database refuses every insert into the three tables of a database without such a
marker (core/rls_development.py ``commerce_dev_data_guard``) — for every credential.

Reads (``read``) run in READ ONLY transactions: the reconciliation of what already exists (create-or-verify with
deterministic ids) is done in bulk here instead of one API round-trip per item.
"""
from __future__ import annotations

import re
import uuid

from PE.dev.seed import NAMESPACE_VERSION, ids, safety

_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
PROVENANCE_KINDS = ("account", "business", "shop", "shop_placement", "listing", "order", "simulated_sale", "review",
                    "browsing_session", "view_event", "shop_building_link")


def provenance_id(kind: str, entity_id: str) -> str:
    return str(uuid.uuid5(ids.DEMO_NAMESPACE, f"provenance:{kind}:{entity_id}"))


def sale_id(order_id: str) -> str:
    return str(uuid.uuid5(ids.DEMO_NAMESPACE, f"simulated-sale:{order_id}"))


class DevData:
    def __init__(self, env, *, run_id: str, application_name: str = "pe-dev-seed:devdata"):
        safety.refuse_production()
        if not env.commerce_migration_url:
            raise safety.Refused("PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL is required: the development-data tables "
                                 "are written only through the migration credential of the disposable Commerce database")
        self.spec = safety.parse_target("commerce", env.commerce_migration_url)
        app = safety.parse_target("commerce", env.commerce_url)
        if (self.spec.host, self.spec.port, self.spec.database) != (app.host, app.port, app.database):
            raise safety.Refused("the Commerce migration URL must name the same database as the Commerce target")
        safety.refuse_for_apply(self.spec, env)
        self._env = env
        role = env.commerce_migration_set_role
        if not _ROLE.match(role or ""):
            raise safety.Refused("PE_DEMO_SEED_COMMERCE_MIGRATION_SET_ROLE is not a plain role name")
        self.role, self.run_id = role, run_id
        from sqlalchemy import create_engine, event
        self.engine = create_engine(self.spec.url, pool_size=1, max_overflow=1, pool_pre_ping=True,
                                    connect_args={"application_name": application_name, "connect_timeout": 5,
                                                  "options": "-c statement_timeout=120000"})

        @event.listens_for(self.engine, "connect")
        def _set_role(dbapi_conn, _rec):
            cur = dbapi_conn.cursor()
            cur.execute(f"SET ROLE {role}")                 # validated plain identifier
            cur.close()
            dbapi_conn.commit()     # psycopg2 opened a transaction for the SET: commit it, or the pool's
            #                         reset-on-return (ROLLBACK) would undo the role for every later use
        self._check()

    def _check(self) -> None:
        from sqlalchemy import text
        with self.engine.connect() as c:
            row = c.execute(text(
                "SELECT session_user, current_user, r.rolsuper, r.rolbypassrls, r.rolcreaterole, "
                "shobj_description(d.oid, 'pg_database'), pg_get_userbyid(cl.relowner) "
                "FROM pg_roles r, pg_database d, pg_class cl WHERE r.rolname = session_user "
                "AND d.datname = current_database() AND cl.oid = to_regclass('public.synthetic_provenance')")).first()
            c.rollback()
        if row is None:
            raise safety.Refused(f"{self.spec.label}: the development-data tables do not exist — apply the current "
                                 "Commerce schema first (python -m PE.commerce.scripts.db_migrate apply)")
        session, current, superuser, bypass, createrole, marker, owner = row
        if superuser or bypass or createrole:
            raise safety.Refused(f"{self.spec.label}: the migration login {session} is SUPERUSER / BYPASSRLS / "
                                 "CREATEROLE — refused")
        why = safety.marker_refusal(self.spec, marker, self._env)
        if why:
            raise safety.Refused(f"{self.spec.label}: {why} — the development-data tables are written only in a "
                                 "database marked for development data")
        if current != owner:
            raise safety.Refused(f"{self.spec.label}: SET ROLE {self.role} does not own the development-data tables")
        self.marker = marker

    # ----------------------------- reads (READ ONLY) -----------------------------
    def read(self, sql: str, params=None) -> list:
        from sqlalchemy import text
        with self.engine.connect() as c:
            c.execute(text("SET TRANSACTION READ ONLY"))
            rows = c.execute(text(sql), params or {}).all()
            c.rollback()
        return rows

    def scalar(self, sql: str, params=None):
        rows = self.read(sql, params)
        return rows[0][0] if rows else None

    # ----------------------------- writes (append-only tables) -----------------------------
    def provenance(self, kind: str, entity_ids) -> int:
        """One row per entity (ON CONFLICT DO NOTHING: a rerun adds nothing). Returns the rows inserted."""
        if kind not in PROVENANCE_KINDS:
            raise ValueError(kind)
        rows = [{"id": provenance_id(kind, e), "k": kind, "e": str(e), "ns": NAMESPACE_VERSION, "r": self.run_id}
                for e in dict.fromkeys(entity_ids)]
        return self._insert("INSERT INTO synthetic_provenance (id, entity_kind, entity_id, seed_namespace, seed_run_id) "
                            "VALUES (:id, :k, :e, :ns, :r) ON CONFLICT (entity_kind, entity_id) DO NOTHING", rows)

    def placements(self, rows: list) -> int:
        """rows: dicts with shop_id, m4_processing_run_id, candidate_id, county_code, lat, lng, placement_method,
        tile_ref. ON CONFLICT (shop_id) DO NOTHING (a placement is never rewritten)."""
        for r in rows:
            r["seed_run_id"] = self.run_id
        return self._insert(
            "INSERT INTO dev_shop_placements (shop_id, m4_processing_run_id, candidate_id, county_code, lat, lng, "
            "placement_method, tile_ref, seed_run_id) VALUES (:shop_id, :m4_processing_run_id, :candidate_id, "
            ":county_code, :lat, :lng, :placement_method, :tile_ref, :seed_run_id) ON CONFLICT (shop_id) DO NOTHING",
            rows)

    def simulated_sales(self, rows: list) -> int:
        """rows: dicts with order_id, amount_cents, currency. Only for a seeded order (provenance 'order') that the
        database holds; one per order (UNIQUE order_id)."""
        for r in rows:
            r["id"], r["seed_run_id"] = sale_id(r["order_id"]), self.run_id
        return self._insert(
            "INSERT INTO dev_simulated_sales (id, order_id, amount_cents, currency, outcome, seed_run_id) "
            "SELECT :id, o.id, :amount_cents, :currency, 'simulated_paid', :seed_run_id FROM shop_orders o "
            "WHERE o.id = :order_id AND EXISTS (SELECT 1 FROM synthetic_provenance p WHERE p.entity_kind = 'order' "
            "AND p.entity_id = o.id) ON CONFLICT (order_id) DO NOTHING", rows)

    def _insert(self, sql: str, rows: list) -> int:
        if not rows:
            return 0
        from sqlalchemy import text
        n = 0
        with self.engine.begin() as c:
            for lo in range(0, len(rows), 1000):
                res = c.execute(text(sql), rows[lo:lo + 1000])
                n += max(res.rowcount, 0)
        return n

    # ----------------------------- the simulator's retention -----------------------------
    def cleanup_simulator_views(self, *, prefix: str, older_than_s: float, limit: int) -> int:
        """Delete at most ``limit`` shop_view_events rows that the browsing SIMULATOR created and that have not been
        refreshed for ``older_than_s`` seconds. A row qualifies only if ALL hold: its session id carries the
        simulator prefix, its id is recorded in synthetic_provenance as a 'view_event', its session id is recorded as
        a 'browsing_session', and the database carries the disposable marker (evaluated BY THE DATABASE in the same
        statement). A genuine viewer's row has no provenance and is never touched."""
        if not prefix.startswith("pe-demo-sim-") or limit < 1 or older_than_s < 0:
            raise ValueError("cleanup: the simulator prefix, a positive limit and a non-negative age are required")
        from sqlalchemy import text
        with self.engine.begin() as c:
            res = c.execute(text(
                "DELETE FROM shop_view_events e WHERE e.id IN ("
                " SELECT v.id FROM shop_view_events v"
                " WHERE starts_with(v.session_id, :prefix)"
                "   AND v.last_heartbeat_at < now() - make_interval(secs => :age)"
                "   AND EXISTS (SELECT 1 FROM synthetic_provenance p WHERE p.entity_kind = 'view_event' AND p.entity_id = v.id)"
                "   AND EXISTS (SELECT 1 FROM synthetic_provenance s WHERE s.entity_kind = 'browsing_session'"
                "               AND s.entity_id = v.session_id)"
                "   AND COALESCE((SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d"
                "                 WHERE d.datname = current_database()), '') ~ '^pe-demo-seed:(disposable.*|development)$'"
                " ORDER BY v.last_heartbeat_at LIMIT :limit)"),
                {"prefix": prefix, "age": float(older_than_s), "limit": int(limit)})
            return max(res.rowcount, 0)

    def dispose(self) -> None:
        self.engine.dispose()
