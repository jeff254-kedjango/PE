#!/usr/bin/env python3
"""M7 / WP-C7 — Commerce tenant-isolation DESIGN SPIKE (evidence for owner decisions OD-27 / OD-28).

NOT part of the product and NOT an M8 implementation: nothing here is imported by commerce, and it
only ever touches a database and roles it creates on a DISPOSABLE PostgreSQL server (and drops again).
It builds the REAL commerce schema there the way production does (ops/db/privileges.py role model: provisioned by a superuser,
migrated as the owner role, exercised as the restricted runtime role `commerce_app`), fills it with
SYNTHETIC rows, and prototypes two isolation mechanisms on it:

  A. PostgreSQL row-level security with a TRANSACTION-LOCAL context
     (`SELECT set_config('pe.business_id', …, true)` — the function form of `SET LOCAL`);
  B. an application-scoped repository layer (a SQLAlchemy session that adds the tenant predicate to
     every ORM statement and refuses to run without a tenant).

It measures cost (latency per transaction, throughput), proves or disproves isolation for cross-shop
reads and writes, attacks the connection pool (context leaking between pooled connections), records
what happens when the context is missing, and looks at the roles that bypass or need to cross tenants.
Results are measurements of THIS machine at THIS load on synthetic data: evidence for a decision,
not a performance target.

It needs a disposable PostgreSQL 14 + PostGIS server with trust authentication and a superuser URL
(roles are created and logged in as) — a throwaway cluster, never a developer's or a deployed one:

    B=/usr/lib/postgresql/14/bin; D=$(mktemp -d)
    $B/initdb -D $D/data -U spike --auth=trust >/dev/null
    $B/pg_ctl -D $D/data -w -l $D/log -o "-p 55439 -c listen_addresses=127.0.0.1 -k $D -c max_connections=120" start
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"
    PYTHONPATH=$ALIAS .ci-work/venvs/commerce/bin/python dev/bench/commerce_isolation_spike.py \
        --pg-url postgresql+psycopg2://spike@127.0.0.1:55439/postgres --out EVIDENCE_DIR
    $B/pg_ctl -D $D/data -m immediate stop; rm -rf $D

Exit 0 when every isolation expectation held (the numbers are reported either way), 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import platform
import statistics
import sys
import threading
import time
import uuid
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")          # commerce.core.database builds an engine at import
os.environ.setdefault("COMMERCE_ENV", "development")
os.environ.setdefault("SESSION_AUTHORITY_MODE", "disabled")

from sqlalchemy import Column, DateTime, String, create_engine, event, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import DBAPIError  # noqa: E402
from sqlalchemy.orm import DeclarativeBase, Session, with_loader_criteria  # noqa: E402

from PE.ops.db import privileges as P  # noqa: E402

BUSINESSES, SHOPS_PER_BUSINESS, LISTINGS_PER_SHOP, ORDERS = 200, 3, 40, 100_000
DB_NAME = "commerce_spike_" + uuid.uuid4().hex[:8]
ROLE_PREFIX = "spk" + uuid.uuid4().hex[:6] + "_"
checks: list[dict] = []


class Sequence:
    """A fixed, repeatable sequence of workload choices (which tenant, which listing, which order of variants):
    a linear congruential generator. Not randomness in any security sense — the runs only have to be the same
    every time and spread over the tenants."""

    def __init__(self, seed: int):
        self.state = (seed * 2654435761 + 1) % 2 ** 32

    def _next(self) -> int:
        self.state = (1664525 * self.state + 1013904223) % 2 ** 32
        return self.state

    def random(self) -> float:
        return self._next() / 2 ** 32

    def randint(self, lo: int, hi: int) -> int:
        return lo + self._next() % (hi - lo + 1)

    def shuffle(self, items: list) -> None:
        for i in range(len(items) - 1, 0, -1):
            j = self._next() % (i + 1)
            items[i], items[j] = items[j], items[i]


def check(name: str, ok: bool, detail="") -> bool:
    checks.append({"check": name, "result": "PASS" if ok else "FAIL", "detail": str(detail)[:400]})
    print(f"  {'✓' if ok else '✗'} {name}{'' if ok else '  — ' + str(detail)[:300]}", flush=True)
    return ok


# ---- the disposable server ------------------------------------------------------------------------------------
class Cluster:
    """A database and a set of roles of this run on the server at --pg-url; both are dropped by stop()."""

    def __init__(self, pg_url: str):
        self.base = make_url(pg_url)
        self.roles: list[str] = []

    def url(self, db: str | None = None, user: str | None = None):
        u = self.base.set(database=db or DB_NAME)
        return u.set(username=user, password=None) if user else u

    def start(self):
        admin = create_engine(self.base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("CREATE DATABASE " + DB_NAME))
        admin.dispose()

    def stop(self):
        admin = create_engine(self.base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("DROP DATABASE IF EXISTS " + DB_NAME + " WITH (FORCE)"))
            for role in reversed(self.roles):
                c.execute(text("DROP ROLE IF EXISTS " + role))
        admin.dispose()


def build(cluster: Cluster):
    """The commerce database as production builds it; returns the role model."""
    model = P.COMMERCE.with_prefix(ROLE_PREFIX)
    cluster.roles = [*model.all_roles, PLATFORM_ROLE]
    su = create_engine(cluster.url())
    with su.begin() as c:
        P.provision(c, model, log=lambda *_: None)
    su.dispose()
    owner = create_engine(cluster.url(user=model.migrator))

    @event.listens_for(owner, "connect")
    def _as_owner(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {model.owner}")
        cur.close()
        dbapi_conn.commit()

    from PE.commerce.core.database import create_tables
    create_tables(bind=owner)
    with owner.begin() as c:
        P.apply_grants(c, model)
        findings = P.audit(c, model)
    check("the spike database is the production schema under the production role model (audit clean)", findings == [], findings)
    return model, owner


def seed(owner, model):
    """Synthetic tenants. Orders get a spike-only denormalised scope key (orders has none today)."""
    _seed(owner)
    with owner.begin() as c:
        P.apply_grants(c, model)                    # the runtime role's DML on the spike's copies, as on every table


def _seed(owner):
    with owner.begin() as c:
        c.execute(text("""
            INSERT INTO sellers (id, user_uuid, display_name)
            SELECT 'seller-' || g, 'user-' || g, 'Seller ' || g FROM generate_series(1, :b) g"""), {"b": BUSINESSES})
        c.execute(text("""
            INSERT INTO businesses (id, owner_user_uuid, trading_name, origin_seller_id)
            SELECT 'biz-' || g, 'user-' || g, 'Business ' || g, 'seller-' || g FROM generate_series(1, :b) g"""),
                  {"b": BUSINESSES})
        c.execute(text("""
            INSERT INTO shops (id, seller_id, business_id, name, lat, lng, geog, location_status)
            SELECT 'shop-' || b || '-' || s, 'seller-' || b, 'biz-' || b, 'Shop ' || b || '/' || s,
                   -1.30 + (b % 50) * 0.002, 36.80 + (s + b % 40) * 0.002,
                   ST_SetSRID(ST_MakePoint(36.80 + (s + b % 40) * 0.002, -1.30 + (b % 50) * 0.002), 4326)::geography,
                   'mapped'
              FROM generate_series(1, :b) b, generate_series(1, :s) s"""), {"b": BUSINESSES, "s": SHOPS_PER_BUSINESS})
        c.execute(text("""
            INSERT INTO listings (id, shop_id, seller_id, title, price_cents, currency, lat, lng, geog, is_active,
                                  stock_qty, low_stock_threshold, pricing_mode, post_kind, is_short_video, intent_weight)
            SELECT sh.id || '-l' || n, sh.id, sh.seller_id, 'item ' || n, 1000 + n, 'KES', sh.lat, sh.lng, sh.geog, true,
                   10, 0, 'fixed', 'product', false, 1.0
              FROM shops sh, generate_series(1, :n) n"""), {"n": LISTINGS_PER_SHOP})
        c.execute(text("ALTER TABLE orders ADD COLUMN spike_business_id VARCHAR"))
        c.execute(text("""
            INSERT INTO orders (id, listing_id, seller_id, buyer_uuid, pricing_mode, status, reference_price_cents,
                                round_count, version, created_at, spike_business_id)
            SELECT 'order-' || g, 'shop-' || b || '-' || s || '-l' || (1 + g % :n), 'seller-' || b, 'buyer-' || (g % 5000),
                   'fixed', 'SETTLED', 1000, 0, 0, now() - (g || ' seconds')::interval, 'biz-' || b
              FROM (SELECT g, 1 + (g * 7919) % :b AS b, 1 + g % :s AS s FROM generate_series(1, :o) g) x"""),
                  {"n": LISTINGS_PER_SHOP, "b": BUSINESSES, "s": SHOPS_PER_BUSINESS, "o": ORDERS})
        c.execute(text("CREATE INDEX spike_orders_business_created ON orders (spike_business_id, created_at DESC)"))
        c.execute(text("CREATE INDEX spike_orders_seller_created ON orders (seller_id, created_at DESC)"))
        # The prototypes live on COPIES of the two tables (same rows, same indexes), so that "today" and each
        # RLS variant can be measured in the SAME moment, one transaction after the other — the only way to
        # compare them on a machine other work is loading. `orders` and `listings` themselves stay as today.
        for stmt in COPIES + (POLICY_DENORMALISED, POLICY_BUSINESS_ONLY, POLICY_JOIN) + LISTING_POLICIES + ENABLE_RLS:
            c.execute(text(stmt))
        c.execute(text("ANALYZE"))


# ---- the two prototypes ---------------------------------------------------------------------------------------
COPIES = (
    "CREATE TABLE orders_rls_d (LIKE orders INCLUDING ALL)", "INSERT INTO orders_rls_d SELECT * FROM orders",
    "CREATE TABLE orders_rls_b (LIKE orders INCLUDING ALL)", "INSERT INTO orders_rls_b SELECT * FROM orders",
    "CREATE TABLE orders_rls_j (LIKE orders INCLUDING ALL)", "INSERT INTO orders_rls_j SELECT * FROM orders",
    "CREATE TABLE listings_rls (LIKE listings INCLUDING ALL)", "INSERT INTO listings_rls SELECT * FROM listings",
)
ENABLE_RLS = tuple("ALTER TABLE " + t + " ENABLE ROW LEVEL SECURITY"
                   for t in ("orders_rls_d", "orders_rls_b", "orders_rls_j", "listings_rls"))
# The context is two transaction-local settings: the business the request acts for, and the acting person.
POLICY_DENORMALISED = """
    CREATE POLICY spike_orders_tenant ON orders_rls_d USING (
        spike_business_id = current_setting('pe.business_id', true) OR buyer_uuid = current_setting('pe.user_uuid', true))
      WITH CHECK (spike_business_id = current_setting('pe.business_id', true))"""
# The same without the buyer's side: what the policy costs when it is ONE equality on the scope key (the buyer —
# a party of the order who is not a member of the shop — would then read through another path).
POLICY_BUSINESS_ONLY = """
    CREATE POLICY spike_orders_tenant ON orders_rls_b USING (spike_business_id = current_setting('pe.business_id', true))"""
# No scope key on the row: the tenant is found through listing → shop → business (what today's schema allows).
POLICY_JOIN = """
    CREATE POLICY spike_orders_tenant ON orders_rls_j USING (
        listing_id IN (SELECT l.id FROM listings l JOIN shops s ON s.id = l.shop_id
                        WHERE s.business_id = current_setting('pe.business_id', true))
        OR buyer_uuid = current_setting('pe.user_uuid', true))"""
# The catalogue is PUBLIC to read (the feed, discovery) and tenant-scoped to write.
LISTING_POLICIES = (
    "CREATE POLICY spike_listings_read ON listings_rls FOR SELECT USING (true)",
    """CREATE POLICY spike_listings_write ON listings_rls FOR UPDATE USING (
           shop_id IN (SELECT id FROM shops WHERE business_id = current_setting('pe.business_id', true)))""",
)
PLATFORM_ROLE = ROLE_PREFIX + "commerce_platform"


class SpikeBase(DeclarativeBase):
    pass


class SpikeOrder(SpikeBase):                    # the orders table, as a scoped entity of the repository prototype
    __tablename__ = "orders"
    id = Column(String, primary_key=True)
    seller_id = Column(String)
    buyer_uuid = Column(String)
    status = Column(String)
    created_at = Column(DateTime(timezone=True))
    spike_business_id = Column(String)


class MissingTenant(RuntimeError):
    pass


class ScopedSession(Session):
    """Prototype B: every ORM SELECT of a scoped entity gets the tenant predicate; no tenant ⇒ refused."""
    def __init__(self, *a, business_id: str | None = None, **kw):
        super().__init__(*a, **kw)
        self.business_id = business_id


@event.listens_for(ScopedSession, "do_orm_execute")
def _scope(state):
    if not state.is_select:
        return
    if state.session.business_id is None:
        raise MissingTenant("no tenant context: refused before any SQL is sent")
    bid = state.session.business_id
    state.statement = state.statement.options(
        with_loader_criteria(SpikeOrder, lambda cls: cls.spike_business_id == bid, include_aliases=True))


# ---- measurement ----------------------------------------------------------------------------------------------
# Every statement is a complete literal (no SQL is assembled from parts anywhere in this script).
ORDERS_SQL = {      # (table, with the application's own predicate?)
    ("orders", True):
        "SELECT id, status, created_at FROM orders WHERE spike_business_id = %(b)s ORDER BY created_at DESC LIMIT 20",
    ("orders_rls_d", True):
        "SELECT id, status, created_at FROM orders_rls_d WHERE spike_business_id = %(b)s ORDER BY created_at DESC LIMIT 20",
    ("orders_rls_d", False):
        "SELECT id, status, created_at FROM orders_rls_d ORDER BY created_at DESC LIMIT 20",
    ("orders_rls_b", True):
        "SELECT id, status, created_at FROM orders_rls_b WHERE spike_business_id = %(b)s ORDER BY created_at DESC LIMIT 20",
    ("orders_rls_b", False):
        "SELECT id, status, created_at FROM orders_rls_b ORDER BY created_at DESC LIMIT 20",
    ("orders_rls_j", True):
        "SELECT id, status, created_at FROM orders_rls_j WHERE spike_business_id = %(b)s ORDER BY created_at DESC LIMIT 20",
    ("orders_rls_j", False):
        "SELECT id, status, created_at FROM orders_rls_j ORDER BY created_at DESC LIMIT 20",
}
FEED_SQL = {
    "listings": "SELECT id FROM listings WHERE is_active AND ST_DWithin(geog, ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), "
                "4326)::geography, 400) LIMIT 50",
    "listings_rls": "SELECT id FROM listings_rls WHERE is_active AND ST_DWithin(geog, ST_SetSRID(ST_MakePoint(%(lng)s, "
                    "%(lat)s), 4326)::geography, 400) LIMIT 50",
}
WRITE_SQL = {"listings": "UPDATE listings SET stock_qty = stock_qty WHERE id = %(l)s",
             "listings_rls": "UPDATE listings_rls SET stock_qty = stock_qty WHERE id = %(l)s"}


def q_orders(table: str, predicate: bool = True) -> str:
    return ORDERS_SQL[(table, predicate)]


def q_feed(table: str) -> str:
    return FEED_SQL[table]


def q_write(table: str) -> str:
    return WRITE_SQL[table]


Q_ORDERS_SELLER = "SELECT id, status, created_at FROM orders WHERE seller_id = %(s)s ORDER BY created_at DESC LIMIT 20"
SET_CTX = "SELECT set_config('pe.business_id', %(b)s, true)"
GET_CTX = "SELECT current_setting('pe.business_id', true)"


def app_engine(cluster, model, **kw):
    """The runtime role, with the pool settings of commerce/core/database.py unless overridden."""
    kw = {"pool_size": 10, "max_overflow": 20, "pool_pre_ping": True, **kw}
    return create_engine(cluster.url(user=model.readwrite[0]), **kw)


def _params(b, rng):
    return {"b": f"biz-{b}", "s": f"seller-{b}", "lng": 36.80 + rng.random() * 0.08, "lat": -1.30 + rng.random() * 0.1,
            "l": f"shop-{b}-1-l{rng.randint(1, LISTINGS_PER_SHOP)}"}


def _sql_variant(sql: str, ctx: bool):
    def run(engine, p):
        with engine.connect() as c:              # checked out of the pool and returned: the request model
            with c.begin():
                if ctx:
                    c.exec_driver_sql(SET_CTX, p)
                r = c.exec_driver_sql(sql, p)
                if r.returns_rows:
                    r.fetchall()
    return run


def _orm_variant(scoped: bool):
    from sqlalchemy import select

    def run(engine, p):
        if scoped:
            with ScopedSession(engine, business_id=p["b"]) as s:
                s.execute(select(SpikeOrder).order_by(SpikeOrder.created_at.desc()).limit(20)).scalars().all()
        else:
            with Session(engine) as s:
                s.execute(select(SpikeOrder).where(SpikeOrder.spike_business_id == p["b"])
                          .order_by(SpikeOrder.created_at.desc()).limit(20)).scalars().all()
    return run


VARIANTS = {
    # the 20 latest orders of one business — a PRIVATE, tenant-scoped read
    "orders_private_read/1_today_seller_predicate": _sql_variant(Q_ORDERS_SELLER, False),
    "orders_private_read/2_today_business_predicate": _sql_variant(q_orders("orders"), False),
    "orders_private_read/3_today+context_statement_only": _sql_variant(q_orders("orders"), True),
    "orders_private_read/4_rls_scope_key_on_row+predicate": _sql_variant(q_orders("orders_rls_d"), True),
    "orders_private_read/5_rls_scope_key_on_row_policy_only": _sql_variant(q_orders("orders_rls_d", False), True),
    "orders_private_read/5b_rls_scope_key_only_no_buyer_branch+predicate": _sql_variant(q_orders("orders_rls_b"), True),
    "orders_private_read/5c_rls_scope_key_only_no_buyer_branch_policy_only": _sql_variant(q_orders("orders_rls_b", False), True),
    "orders_private_read/6_rls_join_policy+predicate": _sql_variant(q_orders("orders_rls_j"), True),
    "orders_private_read/7_rls_join_policy_only": _sql_variant(q_orders("orders_rls_j", False), True),
    "orders_private_read/8_orm_explicit_predicate": _orm_variant(False),
    "orders_private_read/9_orm_scoped_repository": _orm_variant(True),
    # the proximity feed — a PUBLIC PostGIS read, no tenant context
    "feed_postgis_public_read/1_today": _sql_variant(q_feed("listings"), False),
    "feed_postgis_public_read/2_rls_public_read_policy": _sql_variant(q_feed("listings_rls"), False),
    # a stock write on one's own listing
    "listing_write/1_today": _sql_variant(q_write("listings"), False),
    "listing_write/2_rls_write_policy": _sql_variant(q_write("listings_rls"), True),
}
BASELINE = {"orders_private_read": "orders_private_read/2_today_business_predicate",
            "feed_postgis_public_read": "feed_postgis_public_read/1_today", "listing_write": "listing_write/1_today"}


def latency(engine, n: int) -> dict:
    """n rounds; in every round each variant runs ONE transaction with the same tenant and parameters, in a
    shuffled order. A variant's overhead is the median of its per-round difference to the baseline of its
    group — paired, so that the load of the machine at that moment is in both."""
    rng = Sequence(7)
    names = list(VARIANTS)
    lat = {name: [] for name in names}
    for name in names:                           # warm the pool, the plan caches and the ORM
        for _ in range(5):
            VARIANTS[name](engine, _params(1, rng))
    for _ in range(n):
        p = _params(rng.randint(1, BUSINESSES), rng)
        order = names[:]
        rng.shuffle(order)
        for name in order:
            t0 = time.perf_counter()
            VARIANTS[name](engine, p)
            lat[name].append((time.perf_counter() - t0) * 1000)
    out = {}
    for name in names:
        v = sorted(lat[name])
        base = lat[BASELINE[name.split("/")[0]]]
        diff = sorted(a - b for a, b in zip(lat[name], base))
        out[name] = {"n": n, "p50_ms": round(v[n // 2], 4), "p95_ms": round(v[int(n * 0.95)], 4),
                     "mean_ms": round(statistics.fmean(v), 4),
                     "paired_overhead_vs_baseline_ms": {"median": round(diff[n // 2], 4),
                                                        "p25": round(diff[n // 4], 4), "p75": round(diff[3 * n // 4], 4)},
                     "baseline": BASELINE[name.split("/")[0]]}
    return out


def server_side(owner_engine, app, n: int = 150) -> dict:
    """PostgreSQL's own planning + execution time (EXPLAIN ANALYZE) of the private read, as the runtime role:
    no client, no pool, no round trip in the number. Interleaved like latency()."""
    rng = Sequence(3)
    cases = {"today": ("orders", True), "rls_scope_key_on_row": ("orders_rls_d", True),
             "rls_scope_key_on_row_policy_only": ("orders_rls_d", False),
             "rls_scope_key_only_no_buyer_branch": ("orders_rls_b", True),
             "rls_scope_key_only_no_buyer_branch_policy_only": ("orders_rls_b", False),
             "rls_join_policy": ("orders_rls_j", True),
             "rls_join_policy_only": ("orders_rls_j", False)}
    got = {k: [] for k in cases}
    with app.connect() as c:
        for _ in range(n):
            p = {"b": f"biz-{rng.randint(1, BUSINESSES)}"}
            for name, (table, predicate) in cases.items():
                with c.begin():
                    c.exec_driver_sql(SET_CTX, p)
                    plan = c.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + q_orders(table, predicate), p).scalar()
                got[name].append(plan[0]["Planning Time"] + plan[0]["Execution Time"])
    return {name: {"n": n, "median_planning_plus_execution_ms": round(statistics.median(v), 4),
                   "p95_ms": round(sorted(v)[int(n * 0.95)], 4)} for name, v in got.items()}


def throughput(engine, seconds: float, threads: int, use_ctx: bool) -> float:
    sql = q_orders("orders_rls_d" if use_ctx else "orders")
    done = [0] * threads
    stop = time.perf_counter() + seconds

    def work(i):
        rng = Sequence(i)
        while time.perf_counter() < stop:
            p = {"b": f"biz-{rng.randint(1, BUSINESSES)}"}
            with engine.connect() as c:
                with c.begin():
                    if use_ctx:
                        c.exec_driver_sql(SET_CTX, p)
                    c.exec_driver_sql(sql, p).fetchall()
            done[i] += 1

    ts = [threading.Thread(target=work, args=(i,)) for i in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return round(sum(done) / seconds, 1)


# ---- isolation and failure behaviour --------------------------------------------------------------------------
def sqlstate(engine, sql, params=None, ctx=None):
    try:
        with engine.connect() as c:
            with c.begin():
                if ctx:
                    c.exec_driver_sql(SET_CTX, {"b": ctx})
                r = c.exec_driver_sql(sql, params or {})
                return ("rows", r.rowcount if not r.returns_rows else r.fetchall())
    except DBAPIError as exc:
        return ("error", exc.orig.pgcode)


def isolation_checks(app, owner, cluster, model) -> dict:
    out = {}
    insert = ("INSERT INTO orders_rls_d (id, listing_id, seller_id, buyer_uuid, pricing_mode, status, reference_price_cents, "
              "round_count, version, spike_business_id) VALUES (%(id)s, 'shop-2-1-l1', 'seller-2', 'buyer-x', 'fixed', "
              "'REQUESTED', 1, 0, 0, %(b)s)")
    total = sqlstate(owner, "SELECT count(*) FROM orders_rls_d")[1][0][0]

    seen = sqlstate(app, "SELECT count(DISTINCT spike_business_id) FROM orders")[1][0][0]
    out["today_runtime_role_reads_every_tenant"] = seen
    check("TODAY (no RLS): the one runtime role reads the orders of every business (database level)", seen == BUSINESSES, seen)
    cross = sqlstate(app, "UPDATE orders SET version = version WHERE spike_business_id = 'biz-2'")
    check("TODAY (no RLS): the runtime role can write another tenant's orders (only the application prevents it)",
          cross[0] == "rows" and cross[1] > 0, cross)

    a = sqlstate(app, "SELECT DISTINCT spike_business_id FROM orders_rls_d", ctx="biz-1")
    check("RLS, context biz-1: only biz-1's orders are visible", a == ("rows", [("biz-1",)]), a)
    w = sqlstate(app, "UPDATE orders_rls_d SET version = version WHERE spike_business_id = 'biz-2'", ctx="biz-1")
    check("RLS, context biz-1: an UPDATE of biz-2's orders touches 0 rows", w == ("rows", 0), w)
    d = sqlstate(app, "DELETE FROM orders_rls_d WHERE spike_business_id = 'biz-2'", ctx="biz-1")
    check("RLS, context biz-1: a DELETE of biz-2's orders touches 0 rows", d == ("rows", 0), d)
    i = sqlstate(app, insert, {"id": "spike-x1", "b": "biz-2"}, ctx="biz-1")
    check("RLS, context biz-1: an INSERT for biz-2 is refused (42501)", i == ("error", "42501"), i)
    ok = sqlstate(app, insert, {"id": "spike-x2", "b": "biz-2"}, ctx="biz-2")
    check("RLS, context biz-2: its own INSERT succeeds", ok == ("rows", 1), ok)
    none = sqlstate(app, "SELECT count(*) FROM orders_rls_d")
    check("RLS, NO context: 0 rows — fail closed, not an error and not everything", none == ("rows", [(0,)]), none)
    ni = sqlstate(app, insert, {"id": "spike-x3", "b": "biz-2"})
    check("RLS, NO context: an INSERT is refused (42501)", ni == ("error", "42501"), ni)
    empty = sqlstate(app, "SELECT count(*) FROM orders_rls_d", ctx="")
    check("RLS, EMPTY context: 0 rows", empty == ("rows", [(0,)]), empty)
    ghost = sqlstate(app, "SELECT count(*) FROM orders_rls_d", ctx="biz-does-not-exist")
    check("RLS, context of a tenant that does not exist: 0 rows", ghost == ("rows", [(0,)]), ghost)
    feed = sqlstate(app, q_feed("listings_rls"), {"lng": 36.82, "lat": -1.29})
    check("RLS on listings with a public read policy: the PostGIS feed query works WITHOUT any context",
          feed[0] == "rows" and len(feed[1]) > 0, feed[0])
    lw = sqlstate(app, "UPDATE listings_rls SET stock_qty = stock_qty WHERE shop_id = 'shop-2-1'", ctx="biz-1")
    check("RLS on listings: a write to another business's listing touches 0 rows", lw == ("rows", 0), lw)
    with app.connect() as c:
        plan = "\n".join(r[0] for r in c.exec_driver_sql("EXPLAIN " + q_feed("listings_rls"), {"lng": 36.82, "lat": -1.29}))
        gist = {r[0] for r in c.exec_driver_sql(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'listings_rls' AND indexdef LIKE '%%USING gist%%'")}
    out["feed_plan_uses_gist_under_rls"] = any(f"Index Scan on {name}" in plan for name in gist)
    out["feed_plan_under_rls"] = plan[:600]
    check("RLS on listings: the feed still uses the GiST index", out["feed_plan_uses_gist_under_rls"], plan[:300])

    # the context cannot be set outside a transaction, and does not survive one
    auto = create_engine(cluster.url(user=model.readwrite[0]), isolation_level="AUTOCOMMIT")
    with auto.connect() as c:
        c.exec_driver_sql(SET_CTX, {"b": "biz-1"})
        after = c.exec_driver_sql("SELECT count(*) FROM orders_rls_d").scalar()
    auto.dispose()
    check("transaction-local context set in AUTOCOMMIT (no transaction) protects nothing and exposes nothing: 0 rows",
          after == 0, after)

    # roles that are NOT bound by the policies
    as_owner = sqlstate(owner, "SELECT count(*) FROM orders_rls_d")[1][0][0]
    out["table_owner_bypasses_rls_without_force"] = as_owner == total + 1
    check("the table OWNER (the migrator's role) is not bound by RLS unless FORCE ROW LEVEL SECURITY is set",
          as_owner == total + 1, (as_owner, total))
    with owner.connect() as c:
        roles = {r[0]: (r[1], r[2]) for r in c.exec_driver_sql(
            "SELECT rolname, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = ANY (%(r)s)", {"r": list(model.all_roles)})}
    out["roles_bypassrls_super"] = roles
    check("the runtime role has neither BYPASSRLS nor SUPERUSER", roles[model.readwrite[0]] == (False, False), roles)
    check("the backup role has BYPASSRLS (it must dump every row) — it stays a cross-tenant identity by design",
          roles[model.backup][0] is True, roles)
    # a named cross-shop service identity: its own role, its own SELECT-only policy
    su = create_engine(cluster.url())
    with su.begin() as c:
        c.exec_driver_sql("CREATE ROLE " + PLATFORM_ROLE + " LOGIN")
        c.exec_driver_sql("GRANT CONNECT ON DATABASE " + DB_NAME + " TO " + PLATFORM_ROLE)
        c.exec_driver_sql("GRANT USAGE ON SCHEMA public TO " + PLATFORM_ROLE)
        c.exec_driver_sql("GRANT SELECT ON orders_rls_d TO " + PLATFORM_ROLE)
    su.dispose()
    with owner.begin() as c:
        c.exec_driver_sql("CREATE POLICY spike_orders_platform ON orders_rls_d FOR SELECT TO " + PLATFORM_ROLE + " USING (true)")
    platform_role = create_engine(cluster.url(user=PLATFORM_ROLE))
    p_read = sqlstate(platform_role, "SELECT count(DISTINCT spike_business_id) FROM orders_rls_d")
    p_write = sqlstate(platform_role, "UPDATE orders_rls_d SET version = version")
    platform_role.dispose()
    check("a separate service role with its own SELECT policy reads across tenants without any tenant context",
          p_read == ("rows", [(BUSINESSES,)]), p_read)
    check("… and cannot write (42501)", p_write == ("error", "42501"), p_write)
    esc = sqlstate(app, "SET ROLE " + PLATFORM_ROLE)
    check("the runtime role cannot become that service role (42501)", esc == ("error", "42501"), esc)
    return out


def pool_attack(cluster, model, *, session_level: bool, always_set: bool, threads=8, per_thread=250) -> dict:
    """Two tenants interleaved on a pool of TWO connections. Every transaction first looks at what context
    it inherited, then (unless it is the 'forgetful' one in ten, when always_set is off) sets its own, then
    reads. A leak = rows of a tenant other than the one this transaction belongs to."""
    eng = app_engine(cluster, model, pool_size=2, max_overflow=0, pool_pre_ping=False)
    stale = leaks = forgot_rows = n = 0
    lock = threading.Lock()

    def work(i):
        nonlocal stale, leaks, forgot_rows, n
        rng = Sequence(100 + i)
        for k in range(per_thread):
            me = "biz-1" if (i + k) % 2 == 0 else "biz-2"
            forgetful = (not always_set) and rng.random() < 0.1
            with eng.connect() as c:
                with c.begin():
                    inherited = c.exec_driver_sql(GET_CTX).scalar()
                    if not forgetful:
                        c.exec_driver_sql("SELECT set_config('pe.business_id', %(b)s, %(local)s)",
                                          {"b": me, "local": not session_level})
                    seen = {r[0] for r in c.exec_driver_sql(
                        "SELECT DISTINCT spike_business_id FROM orders_rls_d WHERE spike_business_id IN ('biz-1', 'biz-2')")}
            with lock:
                n += 1
                stale += bool(inherited)
                if forgetful:
                    forgot_rows += bool(seen)
                else:
                    leaks += bool(seen - {me})

    ts = [threading.Thread(target=work, args=(i,)) for i in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    eng.dispose()
    return {"transactions": n, "inherited_a_context_from_the_pool": stale, "saw_another_tenants_rows": leaks,
            "a_transaction_that_forgot_the_context_saw_rows": forgot_rows}


def _process_worker(url, idx, q):
    eng = create_engine(url, pool_size=2, max_overflow=0)
    leaks = stale = 0
    for k in range(300):
        me = f"biz-{1 + (idx + k) % 4}"
        with eng.connect() as c:
            with c.begin():
                stale += bool(c.exec_driver_sql(GET_CTX).scalar())
                c.exec_driver_sql(SET_CTX, {"b": me})
                seen = {r[0] for r in c.exec_driver_sql("SELECT DISTINCT spike_business_id FROM orders_rls_d")}
        leaks += bool(seen - {me})
    eng.dispose()
    q.put((300, stale, leaks))


def worker_processes(cluster, model, workers=4) -> dict:
    """uvicorn --workers N: separate processes, each with its own pool."""
    mp = multiprocessing.get_context("spawn")          # fresh interpreters, like separate uvicorn workers
    q = mp.Queue()
    url = cluster.url(user=model.readwrite[0])
    procs = [mp.Process(target=_process_worker, args=(url, i, q)) for i in range(workers)]
    [p.start() for p in procs]
    [p.join(timeout=240) for p in procs]
    if any(p.exitcode != 0 for p in procs):
        raise RuntimeError(f"a worker process failed: exit codes {[p.exitcode for p in procs]}")
    got = [q.get(timeout=30) for _ in procs]
    return {"processes": workers, "transactions": sum(g[0] for g in got),
            "inherited_a_context": sum(g[1] for g in got), "saw_another_tenants_rows": sum(g[2] for g in got)}


def session_handling(app) -> dict:
    """commerce services COMMIT and then refresh() the row inside ONE request (services/catalog.py,
    services/businesses.py): the refresh runs in a NEW transaction. A context set once per request is gone."""
    out = {}
    with Session(app) as s:                                   # context set once, at the start of the request
        s.execute(text(SET_CTX.replace("%(b)s", ":b")), {"b": "biz-1"})
        first = s.execute(text("SELECT count(*) FROM orders_rls_d")).scalar()
        s.commit()
        second = s.execute(text("SELECT count(*) FROM orders_rls_d")).scalar()
    out["context_set_once_per_request"] = {"visible_before_commit": first, "visible_after_commit": second}
    check("a context set ONCE per request is lost at the first commit: the same request then sees 0 rows (fails closed)",
          first > 0 and second == 0, out["context_set_once_per_request"])

    class TenantSession(Session):
        business_id = "biz-1"

    @event.listens_for(TenantSession, "after_begin")
    def _ctx(session, _tx, connection):
        connection.exec_driver_sql(SET_CTX, {"b": session.business_id})

    with TenantSession(app) as s:
        first = s.execute(text("SELECT count(*) FROM orders_rls_d")).scalar()
        s.commit()
        second = s.execute(text("SELECT count(*) FROM orders_rls_d")).scalar()
    out["context_set_on_every_transaction_begin"] = {"visible_before_commit": first, "visible_after_commit": second}
    check("a context set at EVERY transaction begin (session after_begin hook) survives commit-then-refresh",
          first > 0 and second == first, out["context_set_on_every_transaction_begin"])
    return out


def repository_checks(app) -> dict:
    from sqlalchemy import select
    out = {}
    with ScopedSession(app, business_id="biz-1") as s:
        got = {o.spike_business_id for o in s.execute(select(SpikeOrder).limit(500)).scalars()}
    check("repository layer, tenant biz-1: an ORM query without any predicate returns only biz-1's orders", got == {"biz-1"}, got)
    try:
        with ScopedSession(app) as s:
            s.execute(select(SpikeOrder).limit(1)).all()
        refused = False
    except MissingTenant:
        refused = True
    check("repository layer, NO tenant: the ORM query is refused in the application (fail closed)", refused)
    with ScopedSession(app, business_id="biz-1") as s:
        raw = s.execute(text("SELECT count(DISTINCT spike_business_id) FROM orders")).scalar()
        core = s.connection().exec_driver_sql("SELECT count(DISTINCT spike_business_id) FROM orders").scalar()
    out["repository_bypass_textual_sql_tenants_visible"] = raw
    out["repository_bypass_connection_sql_tenants_visible"] = core
    check("repository layer: textual SQL on the same session BYPASSES it — every tenant is visible (the database enforces nothing)",
          raw == BUSINESSES and core == BUSINESSES, (raw, core))
    with ScopedSession(app, business_id="biz-1") as s:
        n = s.execute(text("UPDATE orders SET version = version WHERE spike_business_id = 'biz-2'")).rowcount
        s.rollback()
    out["repository_bypass_cross_tenant_update_rows"] = n
    check("repository layer: a cross-tenant UPDATE through the same session is not stopped by anything", n > 0, n)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pg-url", required=True,
                    help="superuser URL of a DISPOSABLE PostgreSQL 14 + PostGIS server with trust authentication")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--iterations", type=int, default=1000, help="rounds of the latency measurement")
    ap.add_argument("--cycles", type=int, default=3, help="alternating throughput runs")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    cluster = Cluster(a.pg_url)
    doc: dict = {"what": "Commerce tenant-isolation design spike (WP-C7; evidence for OD-27 / OD-28)",
                 "evidence_class": "synthetic rows on the real commerce schema; a database and roles created on a "
                                   "disposable PostgreSQL server and dropped afterwards",
                 "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "machine": {"cpus": os.cpu_count(), "platform": platform.platform(),
                             "loadavg_start": os.getloadavg()},
                 "data": {"businesses": BUSINESSES, "shops": BUSINESSES * SHOPS_PER_BUSINESS,
                          "listings": BUSINESSES * SHOPS_PER_BUSINESS * LISTINGS_PER_SHOP, "orders": ORDERS},
                 "pool": {"pool_size": 10, "max_overflow": 20, "pool_pre_ping": True,
                          "source": "commerce/core/database.py"}}
    t0 = time.time()
    try:
        cluster.start()
        model, owner = build(cluster)
        with owner.connect() as c:
            doc["postgresql"] = c.exec_driver_sql("SHOW server_version").scalar()
            doc["postgis"] = c.exec_driver_sql("SELECT postgis_lib_version()").scalar()
        print(f"[spike] PostgreSQL {doc['postgresql']}, PostGIS {doc['postgis']}; seeding", flush=True)
        seed(owner, model)
        app = app_engine(cluster, model)

        print("[spike] isolation, failure behaviour, roles", flush=True)
        doc["isolation"] = isolation_checks(app, owner, cluster, model)

        print("[spike] session handling", flush=True)
        doc["session_handling"] = session_handling(app)

        print("[spike] connection pool under attack (pool of 2, 8 threads, 2 tenants)", flush=True)
        doc["pool"]["attack"] = {
            "transaction_local_context": pool_attack(cluster, model, session_level=False, always_set=False),
            "SESSION_level_context_misuse": pool_attack(cluster, model, session_level=True, always_set=False),
            "SESSION_level_context_but_always_set": pool_attack(cluster, model, session_level=True, always_set=True),
        }
        tl, sl = doc["pool"]["attack"]["transaction_local_context"], doc["pool"]["attack"]["SESSION_level_context_misuse"]
        check(f"pool, transaction-local context: {tl['transactions']} interleaved transactions inherited no context and saw no other tenant",
              tl["inherited_a_context_from_the_pool"] == 0 and tl["saw_another_tenants_rows"] == 0
              and tl["a_transaction_that_forgot_the_context_saw_rows"] == 0, tl)
        check("pool, SESSION-level context (the mistake to avoid): contexts DO leak between pooled connections",
              sl["inherited_a_context_from_the_pool"] > 0 and sl["a_transaction_that_forgot_the_context_saw_rows"] > 0, sl)
        doc["worker_processes"] = worker_processes(cluster, model)
        wp = doc["worker_processes"]
        check(f"{wp['processes']} worker processes, {wp['transactions']} transactions: no inherited context, no other tenant's rows",
              wp["inherited_a_context"] == 0 and wp["saw_another_tenants_rows"] == 0, wp)

        print("[spike] repository layer", flush=True)
        doc["repository"] = repository_checks(app)

        print(f"[spike] latency: {a.iterations} rounds, every variant once per round (paired)", flush=True)
        doc["latency_ms"] = latency(app, a.iterations)
        doc["latency_method"] = ("each round runs every variant once — same tenant, same parameters, shuffled order — as one "
                                 "transaction on a connection checked out of the application pool (pool_pre_ping on) and "
                                 "returned; overhead = median of the per-round difference to the group's baseline")
        doc["server_side_ms"] = server_side(owner, app)

        print("[spike] throughput (8 threads, pool 10 + 20)", flush=True)
        tp = {"today": [], "rls_scope_key_on_row": []}
        for _ in range(a.cycles):
            tp["today"].append(throughput(app, 4.0, 8, use_ctx=False))
            tp["rls_scope_key_on_row"].append(throughput(app, 4.0, 8, use_ctx=True))
        doc["throughput_tx_per_s"] = {k: {"runs": v, "median": statistics.median(v)} for k, v in tp.items()}
        doc["throughput_tx_per_s"]["method"] = (f"{a.cycles} alternating runs of 4 s, 8 threads, orders_private_read; "
                                                "the RLS run sends one more statement (the context) per transaction")
        app.dispose()
        owner.dispose()
    finally:
        cluster.stop()
    failed = [c for c in checks if c["result"] != "PASS"]
    doc.update(machine={**doc["machine"], "loadavg_end": os.getloadavg()}, seconds=round(time.time() - t0, 1),
               checks=checks, passed=len(checks) - len(failed), failed=len(failed), exit=1 if failed else 0)
    (a.out / "isolation-spike.json").write_text(json.dumps(doc, indent=1, default=str) + "\n")
    print(f"[spike] {len(checks) - len(failed)} / {len(checks)} expectations held in {doc['seconds']} s → "
          f"{a.out / 'isolation-spike.json'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
