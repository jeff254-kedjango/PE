"""M8 / WP-C8 — the shop-governance schema arrives ADDITIVELY on an existing Commerce database.

A database built and filled by the last release before WP-C8 — that release's own code, extracted read-only with
``git archive`` and run in its own interpreter (the method of tests/test_business_migration.py) — is upgraded by the
current release's ``create_tables()`` (what ``db_migrate apply`` runs). On BOTH engines:

  * no data loss: every row of every table that existed is byte-for-byte what it was (all columns);
  * the five governance tables appear, EMPTY — no membership row is invented, because none is needed: the Owner of
    every existing business is already where the Owner is read from (``businesses.owner_user_uuid``);
  * existing businesses keep working: each owner is resolved as the Owner at once, and can invite a Manager who
    accepts;
  * idempotent: a second boot changes nothing;
  * parity: an upgraded database and a fresh install hold the same tables, columns, indexes and triggers — and, on
    PostgreSQL, the same row-security flags and policies.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, inspect, text

from .test_business_migration import ENGINES, _BOOT, _SQLITE_SHIM, _current_root, _extract, _run, database  # noqa: F401

PRE_C8 = "7b1ace5"          # the last commit before WP-C8: businesses and shops, no membership of any kind
GOVERNANCE = ("memberships", "membership_invitations", "permission_approvals", "permission_decisions",
              "service_purpose_records")

# Two owners — one with two businesses (a migrated seller business and a registered one) — written through the
# PREVIOUS release's own models and services.
_SEED = _SQLITE_SHIM + """
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.business import Business, BusinessIdentityEvent
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    mama = Seller(id="seller-mama", user_uuid="user-mama", display_name="Mama Mboga")
    baba = Seller(id="seller-baba", user_uuid="user-baba", display_name="Baba Nyama")
    db.add_all([mama, baba]); db.flush()
    businesses = [
        Business(id="biz-mama", owner_user_uuid="user-mama", trading_name="Mama Mboga", origin_seller_id=mama.id),
        Business(id="biz-mama-2", owner_user_uuid="user-mama", trading_name="Mama Wholesale",
                 legal_name="Mama Wholesale Ltd", registration_reference="PVT-1", registration_reference_key="PVT1"),
        Business(id="biz-baba", owner_user_uuid="user-baba", trading_name="Baba Nyama", origin_seller_id=baba.id),
    ]
    db.add_all(businesses); db.flush()
    shops = [Shop(id="shop-1", seller_id=mama.id, business_id="biz-mama", name="Kibanda", handle="kibanda"),
             Shop(id="shop-2", seller_id=mama.id, business_id="biz-mama-2", name="Depot", floor="1", unit="B2"),
             Shop(id="shop-3", seller_id=baba.id, business_id="biz-baba", name="Butchery")]
    for i, shop in enumerate(shops):
        proximity.set_location(shop, -1.29 - i / 100, 36.82 + i / 100)
    db.add_all(shops); db.flush()
    for i, shop in enumerate(shops):
        li = Listing(id=f"listing-{i}", shop_id=shop.id, seller_id=shop.seller_id, title=f"item {i}",
                     price_cents=5000 + i, currency="KES", stock_qty=3 + i)
        proximity.set_location(li, shop.lat, shop.lng)
        db.add(li)
    for b in businesses:
        db.add(BusinessIdentityEvent(id=f"event-{b.id}", business_id=b.id, actor=b.owner_user_uuid,
                                     actor_kind="owner", event="business_created"))
    db.commit(); db.close()
"""

# The current release on the upgraded database: every existing owner IS the Owner, without any data having been
# written for it; an Owner invites a Manager for one shop, that person accepts, and holds authority there only.
_GOVERN = _SQLITE_SHIM + """
    import json
    from PE.commerce.core import tenancy
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.governance import Membership
    from PE.commerce.services import memberships

    out = {}
    db = SessionLocal()
    out["memberships_before"] = db.query(Membership).count()
    for user, business in (("user-mama", "biz-mama"), ("user-mama", "biz-mama-2"), ("user-baba", "biz-baba")):
        with tenancy.acting(db, tenancy.principal_scope(user)):
            a = memberships.business_authority(db, user, business)
            out[business] = [a.role, a.membership_id]
    with tenancy.acting(db, tenancy.principal_scope("user-baba")):
        out["baba_in_mamas"] = memberships.business_authority(db, "user-baba", "biz-mama") is None
    with tenancy.acting(db, tenancy.principal_scope("user-mama")):
        owner = memberships.shop_authority(db, "user-mama", "shop-1")
        invitation = memberships.invite(db, owner, invitee_user_uuid="user-new-manager", role="manager",
                                        shop_id="shop-1")
        invitation_id = str(invitation.id)
    with tenancy.acting(db, tenancy.principal_scope("user-new-manager")):
        m = memberships.accept_invitation(db, "user-new-manager", invitation_id)
        out["manager"] = [m.role, m.shop_id, m.granted_by]
        out["manager_in_shop_1"] = memberships.shop_authority(db, "user-new-manager", "shop-1").role
        out["manager_in_shop_2"] = memberships.shop_authority(db, "user-new-manager", "shop-2") is None
    db.close()
    print("RESULT " + json.dumps(out))
"""


@pytest.fixture
def pre_c8(database, tmp_path):  # noqa: F811 - the fixture of tests/test_business_migration.py
    """``database`` as the last release before WP-C8 built and filled it."""
    old_root = _extract(PRE_C8, tmp_path / PRE_C8)
    _run(old_root, database, _BOOT)
    _run(old_root, database, _SEED)
    eng = create_engine(database)
    tables = set(inspect(eng).get_table_names())
    assert {"businesses", "shops"} <= tables and not tables & set(GOVERNANCE)            # really pre-C8
    eng.dispose()
    return database


def _dump(url: str) -> dict:
    """Every row of every table, every column, as the database prints it."""
    eng = create_engine(url)
    out = {}
    with eng.connect() as c:
        for table in sorted(set(inspect(eng).get_table_names()) - {"spatial_ref_sys"}):
            cols = [col["name"] for col in inspect(eng).get_columns(table)]
            cast = "CAST({} AS TEXT)" if eng.dialect.name == "sqlite" else "{}::text"
            select = ", ".join(cast.format(f'"{col}"') for col in cols)
            out[table] = (cols, sorted(tuple(r) for r in c.execute(text(f"SELECT {select} FROM {table}"))))
    eng.dispose()
    return out


def _shape(url: str) -> dict:
    """Tables → columns, indexes, triggers; PostgreSQL: + row-security flags and policies."""
    eng = create_engine(url)
    insp = inspect(eng)
    out: dict = {}
    with eng.connect() as c:
        for table in sorted(set(insp.get_table_names()) - {"spatial_ref_sys"}):
            out[table] = {
                "columns": sorted((col["name"], str(col["type"]), bool(col["nullable"])) for col in insp.get_columns(table)),
                "primary_key": insp.get_pk_constraint(table)["constrained_columns"],
                "foreign_keys": sorted((tuple(f["constrained_columns"]), f["referred_table"])
                                       for f in insp.get_foreign_keys(table)),
            }
        if eng.dialect.name == "sqlite":
            rows = c.execute(text("SELECT type, name, tbl_name, sql FROM sqlite_master "
                                  "WHERE type IN ('index', 'trigger', 'view') AND name NOT LIKE 'sqlite_%'")).all()
            out["__objects__"] = sorted((r[0], r[1], r[2], " ".join((r[3] or "").split())) for r in rows)
        else:
            out["__indexes__"] = sorted(tuple(r) for r in c.execute(text(
                "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
                "AND tablename <> 'spatial_ref_sys'")))
            out["__triggers__"] = sorted(tuple(r) for r in c.execute(text(
                "SELECT c.relname, t.tgname, t.tgtype, p.proname, t.tgenabled::text FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND NOT t.tgisinternal")))
            out["__row_security__"] = sorted(tuple(r) for r in c.execute(text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r' "
                "AND c.relname <> 'spatial_ref_sys'")))
            out["__policies__"] = sorted(tuple(r) for r in c.execute(text(
                "SELECT tablename, policyname, cmd, roles::text, qual, with_check FROM pg_policies "
                "WHERE schemaname = 'public'")))
            out["__functions__"] = sorted(tuple(r) for r in c.execute(text(
                "SELECT p.proname, md5(p.prosrc), p.prosecdef FROM pg_proc p JOIN pg_namespace n "
                "ON n.oid = p.pronamespace LEFT JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e' "
                "WHERE n.nspname = 'public' AND d.objid IS NULL")))
    eng.dispose()
    return out


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_the_governance_schema_arrives_additively_with_no_data_loss(pre_c8):
    before = _dump(pre_c8)
    assert len(before["businesses"][1]) == 3 and len(before["shops"][1]) == 3 and len(before["listings"][1]) == 3
    assert len(before["business_identity_events"][1]) == 3

    _run(_current_root(), pre_c8, _BOOT)                               # the WP-C8 release boots on it

    after = _dump(pre_c8)
    # the five governance tables, plus — since M9 / WP-C9 (retained) — the core shop-operations tables the current
    # release's create_tables() also installs (models/operations.py); nothing else, nothing gone
    from PE.commerce.models import operations as _ops
    m9 = {m.__tablename__ for m in vars(_ops).values() if isinstance(m, type) and hasattr(m, "__tablename__")}
    # … and — since M10 / WP-C10 — the seven financial tables (models/finance.py): new tables only, no column of an
    # existing table (pin extended; their own upgrade proof: tests/test_financial_records_append_only_postgres.py)
    from PE.commerce.models import finance as _fin
    m10 = {m.__tablename__ for m in vars(_fin).values() if isinstance(m, type) and hasattr(m, "__tablename__")}
    assert len(m10) == 7
    assert set(after) - set(before) == set(GOVERNANCE) | m9 | m10
    # M9 (retained) also ADDS columns to existing tables (core/rls_operations.py OPERATIONS_ADDITIVE_DDL — e.g.
    # listings.catalogue_status DEFAULT 'published'). The rule stays exact: every column and every value of the
    # previous release survives unchanged, and the only new columns are the ones that DDL declares.
    import re as _re
    from PE.commerce.core.rls_operations import OPERATIONS_ADDITIVE_DDL
    m9_columns: dict = {}
    for stmt in OPERATIONS_ADDITIVE_DDL:
        m = _re.match(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+)", stmt)
        if m:
            m9_columns.setdefault(m.group(1), set()).add(m.group(2))
    for table, (cols, rows) in before.items():
        after_cols, after_rows = after[table]
        added = [c for c in after_cols if c not in cols]
        assert set(added) <= m9_columns.get(table, set()), f"{table}: unexpected new column(s) {added}"
        keep = [after_cols.index(c) for c in cols]
        projected = sorted(tuple(r[i] for i in keep) for r in after_rows)
        assert (after_cols[:0] + [after_cols[i] for i in keep], projected) == (cols, rows), \
            f"{table}: a row or a column of the previous release changed"
    for table in GOVERNANCE:
        assert after[table][1] == [], f"{table}: the upgrade wrote rows"
    # the Owner authority is untouched and is still the only one
    owners = [(r[0], r[1]) for r in after["businesses"][1]]
    assert sorted(owners) == [("biz-baba", "user-baba"), ("biz-mama", "user-mama"), ("biz-mama-2", "user-mama")]

    _run(_current_root(), pre_c8, _BOOT)                               # idempotent: a later boot changes nothing
    assert _dump(pre_c8) == after


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_existing_businesses_keep_working_and_their_owners_govern_at_once(pre_c8):
    _run(_current_root(), pre_c8, _BOOT)
    out = _run(_current_root(), pre_c8, _GOVERN)
    result = json.loads(out.split("RESULT ", 1)[1])
    assert result == {
        "memberships_before": 0,
        "biz-mama": ["owner", None], "biz-mama-2": ["owner", None], "biz-baba": ["owner", None],
        "baba_in_mamas": True,
        "manager": ["manager", "shop-1", "user-mama"],
        "manager_in_shop_1": "manager", "manager_in_shop_2": True,
    }
    eng = create_engine(pre_c8)
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM memberships")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM memberships WHERE role = 'owner'")).scalar() == 0
        assert c.execute(text("SELECT owner_user_uuid FROM businesses WHERE id = 'biz-mama'")).scalar() == "user-mama"
        # the Owner's invitation was attributed
        assert c.execute(text("SELECT actor_user_uuid, permission, shop_id FROM permission_decisions")).all() == [
            ("user-mama", "staff.manager.appoint", "shop-1")]
    eng.dispose()


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_an_upgraded_database_and_a_fresh_install_are_the_same_schema(pre_c8, tmp_path, request):
    _run(_current_root(), pre_c8, _BOOT)
    upgraded = _shape(pre_c8)

    if pre_c8.startswith("sqlite"):
        fresh_url, cleanup = f"sqlite:///{tmp_path / 'fresh.db'}", None
    else:
        import uuid

        from sqlalchemy.engine import make_url

        from .test_business_migration import _PG_URL
        name = "cfresh_" + uuid.uuid4().hex[:10]
        admin = create_engine(_PG_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE {name}"))
        fresh_url = make_url(_PG_URL).set(database=name).render_as_string(hide_password=False)

        def cleanup():
            with admin.connect() as c:
                c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            admin.dispose()
        request.addfinalizer(cleanup)
    _run(_current_root(), fresh_url, _BOOT)
    fresh = _shape(fresh_url)

    assert set(GOVERNANCE) <= set(fresh)
    assert sorted(upgraded) == sorted(fresh)
    for key in sorted(fresh):
        assert upgraded[key] == fresh[key], f"{key}: the upgraded database differs from a fresh install"
    names = json.dumps(fresh)
    for needle in ("uq_memberships_active_scope", "uq_memberships_active_manager",
                   "uq_membership_invitations_pending", "uq_permission_approvals_pending",
                   "uq_permission_decisions_approval", "trg_memberships_guard",
                   "trg_permission_decisions_append_only", "trg_service_purpose_records_append_only"):
        assert needle in names, needle
