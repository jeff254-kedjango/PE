"""Shop storefront hero media arrives ADDITIVELY on a database of the previous release.

A database built and filled by the baseline release ``dc6d55b`` (no ``shops.hero_media``) — that release's own code,
extracted read-only with ``git archive`` and run in its own interpreter (the method of
tests/test_staff_management_migration.py) — is upgraded by the current release's ``create_tables()``. On BOTH engines:

  * the column arrives NULL (= no slides) on every existing shop; every other value of every row is kept —
    ``banner_url`` / ``avatar_url`` included;
  * idempotent: a second boot changes nothing;
  * parity: the upgraded database and a fresh install hold the same tables, columns, indexes and triggers (and, on
    PostgreSQL, the same policies, functions, CHECK constraints and views).

SYNTHETIC rows in DISPOSABLE databases (a SQLite file under tmp_path; a database created and dropped on the test
server). No standing database is touched.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect

from .test_business_migration import ENGINES, _BOOT, _SQLITE_SHIM, _current_root, _extract, _run, database  # noqa: F401
from .test_governance_migration import _dump, _shape

BASELINE = "dc6d55b"        # "chore: checkpoint current PE work": shops without hero_media

_SEED = _SQLITE_SHIM + """
    from PE.commerce.models.business import Business, BusinessIdentityEvent
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    seller = Seller(id="seller-1", user_uuid="hero-owner", display_name="Hero Traders")
    db.add(seller); db.flush()
    db.add(Business(id="biz-1", owner_user_uuid="hero-owner", trading_name="Hero Traders", origin_seller_id=seller.id))
    db.flush()
    db.add(BusinessIdentityEvent(id="event-biz-1", business_id="biz-1", actor="hero-owner", actor_kind="owner",
                                 event="business_created"))
    for i, sid in enumerate(("shop-1", "shop-2")):
        shop = Shop(id=sid, seller_id=seller.id, business_id="biz-1", name=sid,
                    banner_url="/uploads/trade/images/banner-%d.png" % i if i == 0 else None,
                    avatar_url="/uploads/trade/images/logo.png")
        proximity.set_location(shop, -1.29 - i / 100, 36.82)
        db.add(shop)
    db.commit()
    db.close()
"""


@pytest.fixture
def baseline(database, tmp_path):  # noqa: F811 - the fixture of tests/test_business_migration.py
    old_root = _extract(BASELINE, tmp_path / BASELINE)
    _run(old_root, database, _BOOT)
    _run(old_root, database, _SEED)
    eng = create_engine(database)
    assert "hero_media" not in {c["name"] for c in inspect(eng).get_columns("shops")}       # really the baseline
    eng.dispose()
    return database


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_hero_media_arrives_additively_with_no_data_loss(baseline, tmp_path, request):
    before = _dump(baseline)
    assert len(before["shops"][1]) == 2

    _run(_current_root(), baseline, _BOOT)                             # the current release boots on it

    after = _dump(baseline)
    assert set(before) <= set(after)
    for table, (cols, rows) in before.items():
        after_cols, after_rows = after[table]
        added = {c for c in after_cols if c not in cols}
        if table == "shops":
            assert added == {"hero_media"}, f"shops: new column(s) {sorted(added)}"
            i = after_cols.index("hero_media")
            assert {r[i] for r in after_rows} == {None}                # no existing shop has slides
            banner = after_cols.index("banner_url")
            assert sorted(r[banner] for r in after_rows if r[banner]) == ["/uploads/trade/images/banner-0.png"]
        keep = [after_cols.index(c) for c in cols]
        projected = sorted(tuple(r[i] for i in keep) for r in after_rows)
        assert ([after_cols[i] for i in keep], projected) == (cols, rows), \
            f"{table}: a row or a column of the baseline release changed"

    _run(_current_root(), baseline, _BOOT)                             # idempotent
    assert _dump(baseline) == after

    # parity with a fresh install of the current release
    if baseline.startswith("sqlite"):
        fresh_url = f"sqlite:///{tmp_path / 'fresh.db'}"
    else:
        import uuid

        from sqlalchemy import text
        from sqlalchemy.engine import make_url

        from .test_business_migration import _PG_URL
        name = "cherofresh_" + uuid.uuid4().hex[:10]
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
    upgraded, fresh = _shape(baseline), _shape(fresh_url)
    assert sorted(upgraded) == sorted(fresh)
    for key in sorted(fresh):
        assert upgraded[key] == fresh[key], f"{key}: the upgraded database differs from a fresh install"
    assert "hero_media" in {c[0] for c in fresh["shops"]["columns"]}
