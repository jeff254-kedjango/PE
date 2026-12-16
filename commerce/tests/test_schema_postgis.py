"""Commerce's schema mechanism on real PostgreSQL + PostGIS.

Commerce has no Alembic: `core.database.create_tables()` — run by every worker at startup — IS its
fresh-install AND upgrade path (PostGIS provisioning, `create_all`, the additive `IF NOT EXISTS`
DDL, the `seq` backfills, the best-effort trigram indexes). None of that runs on the SQLite suite,
so it is proven here, each case on its own throwaway database:

  * a fresh install: PostGIS + pg_trgm, every model table and column, and a second boot (every
    restart) changes nothing and keeps the data;
  * an upgrade: a database built — and filled — by an EARLIER release's own code (`git archive`,
    read-only), then booted by the current code, ends with the same schema as a fresh install;
  * the seq backfill on a database provisioned before `seq` existed: existing threads keep their
    (created_at, id) order, the column ends NOT NULL and UNIQUE per scope.

Opt-in like test_proximity_postgis.py: COMMERCE_TEST_PG_URL must name a disposable PostgreSQL with
PostGIS installed, as a role that may CREATE DATABASE. CI provides one and forbids the skip.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

_PG_URL = os.getenv("COMMERCE_TEST_PG_URL")

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

REPO = Path(__file__).resolve().parents[2]
# The initial import, M2 — the previous release (the one weespas' migration test also uses) — and M7 / WP-C7
# as delivered (business identity; before shops.location_revision and its trigger: the WP-C7 hardening).
# … and M8 / WP-C8 as delivered (before the WP-C9 catalogue columns, the inventory ledger and its opening balances).
EARLIER_RELEASES = ("c6d44bd", "5653671", "3a43f04", "fa1fc89")
# Tables the database has that the models do not declare: PostGIS' own catalogue.
_NOT_OURS = {"spatial_ref_sys"}


def _current_root() -> str:
    """The sys.path entry that provides `PE` for the running tests (PE may be a symlink)."""
    for entry in sys.path:
        if entry and (Path(entry) / "PE" / "commerce" / "main.py").exists():
            return entry
    raise RuntimeError("cannot find the import root of PE.commerce")


def _admin(sql: str) -> None:
    eng = create_engine(_PG_URL, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text(sql))
    eng.dispose()


@pytest.fixture
def new_db():
    """Factory for empty databases on the COMMERCE_TEST_PG_URL server; all dropped afterwards."""
    made: list[str] = []

    def _make() -> str:
        name = "cschema_" + uuid.uuid4().hex[:10]
        _admin(f"CREATE DATABASE {name}")
        made.append(name)
        return make_url(_PG_URL).set(database=name).render_as_string(hide_password=False)

    yield _make
    for name in made:
        _admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _run(root: str, url: str, code: str) -> str:
    """Run `code` with the commerce package found under `root`, against `url`, in its own process
    (so each release imports ITS models into a fresh interpreter)."""
    env = {**os.environ, "PYTHONPATH": root, "DATABASE_URL": url, "COMMERCE_ENV": "development",
           "SESSION_AUTHORITY_MODE": "disabled", "PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=env, cwd=cwd,
                           capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout


_BOOT = """
    from PE.commerce.core.database import create_tables
    create_tables()
"""

# Representative data, written through the models of whichever release runs it.
_SEED = """
    from datetime import datetime, timedelta, timezone
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.engagement import SavedListing
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    seller = Seller(user_uuid="seller-1", display_name="Mama Mboga")
    db.add(seller); db.flush()
    shop = Shop(seller_id=seller.id, name="Kibanda")
    proximity.set_location(shop, -1.2921, 36.8219)
    db.add(shop); db.flush()
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    listings = []
    for i in range(3):
        li = Listing(shop_id=shop.id, seller_id=seller.id, title=f"sukuma {i}", price_cents=5000,
                     currency="KES", stock_qty=7, created_at=t0 + timedelta(minutes=i))
        proximity.set_location(li, -1.2921, 36.8219)
        listings.append(li)
    db.add_all(listings); db.flush()
    for i, li in enumerate(listings):
        db.add(SavedListing(user_uuid="buyer-1", listing_id=li.id, seq=i,
                            created_at=t0 + timedelta(hours=i)))
    db.commit()
    db.close()
"""


def _data(url: str):
    eng = create_engine(url)
    with eng.connect() as c:
        out = (
            c.execute(text("SELECT title, price_cents, stock_qty FROM listings ORDER BY title")).all(),
            c.execute(text("SELECT name FROM shops")).all(),
            c.execute(text("SELECT user_uuid, seq FROM saved_listings ORDER BY seq")).all(),
        )
    eng.dispose()
    return out


def _schema(url: str) -> dict:
    """Tables, columns, enforced uniqueness, other indexes, foreign keys and extensions. Uniqueness
    is compared as the set of unique column/expression tuples (pk, constraint or index alike) — what
    the database enforces — because the additive DDL creates a UNIQUE INDEX where create_all makes a
    UNIQUE CONSTRAINT."""
    eng = create_engine(url)
    insp = inspect(eng)
    out: dict = {}
    for t in sorted(set(insp.get_table_names()) - _NOT_OURS):
        def _key(i):
            exprs = i.get("expressions") or i["column_names"]
            where = (i.get("dialect_options") or {}).get("postgresql_where")
            return tuple(str(e) for e in exprs), str(where) if where is not None else None

        indexes = insp.get_indexes(t)
        pk = tuple(insp.get_pk_constraint(t)["constrained_columns"])
        out[t] = {
            "columns": sorted((c["name"], str(c["type"]), c["nullable"],
                               str(c["default"]) if c.get("default") is not None else None)
                              for c in insp.get_columns(t)),
            "unique_sets": sorted({(pk, None)}
                                  | {(tuple(u["column_names"]), None) for u in insp.get_unique_constraints(t)}
                                  | {_key(i) for i in indexes if i["unique"]}),
            "plain_indexes": sorted((i["name"],) + _key(i) for i in indexes if not i["unique"]),
            "fks": sorted((tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]))
                          for f in insp.get_foreign_keys(t)),
        }
    with eng.connect() as c:
        out["__extensions__"] = sorted(r[0] for r in c.execute(text("SELECT extname FROM pg_extension")))
        # Triggers and the functions they call (WP-C7 hardening: the shop location revision is counted by a
        # trigger — an upgraded database must have exactly the one a fresh install has, enabled, same body).
        out["__triggers__"] = sorted(tuple(r) for r in c.execute(text(
            "SELECT c.relname, t.tgname, t.tgenabled, t.tgtype, p.proname, p.prosrc FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_proc p ON p.oid = t.tgfoid WHERE n.nspname = 'public' AND NOT t.tgisinternal")))
    eng.dispose()
    return out


def _extract(rev: str, dest: Path) -> str:
    """`git archive <rev> commerce` (and `ops`, where that release has it) into dest/PE; returns the import root (dest)."""
    if not shutil.which("git") or not (REPO / ".git").exists():
        pytest.fail("git history is required for the upgrade test (CI checks out with fetch-depth: 0)")
    (dest / "PE").mkdir(parents=True)
    # A release that has the shared ``ops`` package imports it (database TLS policy, the privilege model).
    has_ops = subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", f"{rev}:ops"], capture_output=True).returncode == 0
    tar = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", rev, "commerce", *(["ops"] if has_ops else [])],
                         check=True, capture_output=True).stdout
    (dest / "src.tar").write_bytes(tar)
    with tarfile.open(dest / "src.tar") as tf:
        tf.extractall(dest / "PE")
    (dest / "src.tar").unlink()
    return str(dest)


def test_fresh_install_and_every_later_boot(new_db):
    from PE.commerce.core.database import Base
    import PE.commerce.models  # noqa: F401  (every table on Base.metadata)

    url = new_db()
    root = _current_root()
    _run(root, url, _BOOT)
    first = _schema(url)
    assert {"postgis", "pg_trgm"} <= set(first["__extensions__"])
    # 2026-12-05 (OD-27 / OD-30): three guards joined the location-revision trigger (commerce/core/rls.py,
    # core/database.py); every one is a registered guard of ops/db/privileges.py COMMERCE.
    # 2026-12-06 (OD-30 at the database, post-checkpoint): the two acceptance guards (core/rls.py REVIEW_GUARD_DDL).
    # M8 / WP-C8 (shop governance): six more guards (core/rls_governance.py GOVERNANCE_GUARD_DDL), registered too.
    # M9 / WP-C9 (core shop operations): ten more guards (core/rls_operations.py OPERATIONS_GUARD_DDL), registered too.
    assert [t[:2] for t in first["__triggers__"]] == [
        ("building_reviewer_designations", "trg_building_reviewer_designations_append_only"),
        ("business_identity_events", "trg_business_identity_events_acceptance"),
        ("catalogue_events", "trg_catalogue_events_append_only"),
        # 2026-12-16 (development-data contract, core/rls_development.py DEVELOPMENT_GUARDS): an append-only trigger
        # and the disposable-database insert guard on each of the three development tables, registered too
        ("dev_shop_placements", "trg_dev_shop_placements_append_only"),
        ("dev_shop_placements", "trg_dev_shop_placements_dev_guard"),
        ("dev_simulated_sales", "trg_dev_simulated_sales_append_only"),
        ("dev_simulated_sales", "trg_dev_simulated_sales_dev_guard"),
        # M10 / WP-C10 (orders to money): eleven more guards (core/rls_financial.py FINANCIAL_GUARD_DDL), registered
        # too — an append-only trigger on each of the seven financial tables, and four row guards (pin extended)
        ("financial_delegation_revocations", "trg_financial_delegation_revocations_append_only"),
        ("financial_delegation_revocations", "trg_financial_delegation_revocations_guard"),
        ("financial_delegations", "trg_financial_delegations_append_only"),
        ("financial_delegations", "trg_financial_delegations_guard"),
        ("financial_records", "trg_financial_records_append_only"),
        ("financial_records", "trg_financial_records_guard"),
        ("idempotency_keys", "trg_idempotency_keys_financial_guard"),
        ("inventory_ledger", "trg_inventory_ledger_append_only"),
        ("inventory_ledger", "trg_inventory_ledger_guard"),
        ("listing_variants", "trg_listing_variants_party_write_guard"),
        ("listings", "trg_listings_party_write_guard"),
        ("membership_invitations", "trg_membership_invitations_guard"),
        ("memberships", "trg_memberships_guard"),
        ("owner_decisions", "trg_owner_decisions_append_only"),
        ("owner_decisions", "trg_owner_decisions_guard"),
        ("permission_approvals", "trg_permission_approvals_guard"),
        ("permission_decisions", "trg_permission_decisions_append_only"),
        ("permission_decisions", "trg_permission_decisions_guard"),
        ("receipt_delivery_attempts", "trg_receipt_delivery_attempts_append_only"),
        ("receipt_outbox", "trg_receipt_outbox_append_only"),
        ("receipt_statutory_references", "trg_receipt_statutory_references_append_only"),
        ("service_purpose_records", "trg_service_purpose_records_append_only"),
        ("shop_building_reviews", "trg_shop_building_reviews_acceptance"),
        ("shop_order_events", "trg_shop_order_events_append_only"),
        ("shop_order_lines", "trg_shop_order_lines_append_only"),
        ("shop_orders", "trg_shop_orders_guard"),
        ("shop_receipts", "trg_shop_receipts_append_only"), ("shop_receipts", "trg_shop_receipts_guard"),
        ("shops", "trg_shops_business_immutable"), ("shops", "trg_shops_location_revision"),
        ("shops", "trg_shops_member_write_guard"),
        ("stock_transfers", "trg_stock_transfers_append_only"),
        ("stock_transfers", "trg_stock_transfers_guard"),
        ("synthetic_provenance", "trg_synthetic_provenance_append_only"),
        ("synthetic_provenance", "trg_synthetic_provenance_dev_guard")]
    for table in Base.metadata.sorted_tables:
        assert table.name in first, f"table {table.name!r} not created"
        have = {c[0] for c in first[table.name]["columns"]}
        assert {c.name for c in table.columns} <= have, (table.name, {c.name for c in table.columns} - have)

    _run(root, url, _SEED)
    before = _data(url)
    _run(root, url, _BOOT)            # every restart runs it again
    assert _schema(url) == first
    assert _data(url) == before


@pytest.mark.parametrize("rev", EARLIER_RELEASES)
def test_a_database_built_by_an_earlier_release_upgrades_to_the_fresh_schema(new_db, tmp_path, rev):
    old_root = _extract(rev, tmp_path / rev)
    upgraded = new_db()
    _run(old_root, upgraded, _BOOT)          # that release's own startup schema work …
    _run(old_root, upgraded, _SEED)          # … and its own models writing data
    before = _data(upgraded)

    _run(_current_root(), upgraded, _BOOT)   # the current release boots on it
    fresh = new_db()
    _run(_current_root(), fresh, _BOOT)

    assert _schema(upgraded) == _schema(fresh)
    assert _data(upgraded) == before


def test_seq_backfill_on_a_database_from_before_seq(new_db):
    """The three engagement threads gained a per-scope `seq`. A database provisioned before that has
    no column: the boot must add it, number existing rows in their old (created_at, id) order, and
    end NOT NULL + UNIQUE — with the data intact."""
    url = new_db()
    root = _current_root()
    _run(root, url, _BOOT)
    _run(root, url, _SEED)
    eng = create_engine(url)
    with eng.begin() as c:
        # Two more saves by a second user with deliberately REVERSED seqs and a created_at tie
        # (broken by id), so the backfill cannot just preserve the old values.
        listing_ids = [r[0] for r in c.execute(text("SELECT id FROM listings ORDER BY title"))]
        c.execute(text("INSERT INTO saved_listings (id, user_uuid, listing_id, seq, created_at) VALUES "
                       "('b', 'buyer-2', :l0, 1, '2026-02-01T00:00:00Z'), "
                       "('a', 'buyer-2', :l1, 0, '2026-02-01T00:00:00Z'), "
                       "('c', 'buyer-2', :l2, 5, '2026-01-01T00:00:00Z')"),
                  {"l0": listing_ids[0], "l1": listing_ids[1], "l2": listing_ids[2]})
        for table in ("saved_listings", "listing_inquiries", "listing_comments"):
            c.execute(text(f"ALTER TABLE {table} DROP COLUMN seq CASCADE"))   # "before seq existed"

    _run(root, url, _BOOT)

    with eng.connect() as c:
        assert c.execute(text("SELECT id FROM saved_listings WHERE user_uuid = 'buyer-2' ORDER BY seq")
                         ).scalars().all() == ["c", "a", "b"]          # created_at, then id
        assert c.execute(text("SELECT seq FROM saved_listings WHERE user_uuid = 'buyer-2' ORDER BY seq")
                         ).scalars().all() == [0, 1, 2]
        assert c.execute(text("SELECT seq FROM saved_listings WHERE user_uuid = 'buyer-1' ORDER BY seq")
                         ).scalars().all() == [0, 1, 2]
    for table in ("saved_listings", "listing_inquiries", "listing_comments"):
        cols = {c["name"]: c for c in inspect(eng).get_columns(table)}
        assert cols["seq"]["nullable"] is False, table
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        with eng.begin() as c:
            c.execute(text("UPDATE saved_listings SET seq = 0 WHERE id = 'b'"))   # duplicate per user
    eng.dispose()
