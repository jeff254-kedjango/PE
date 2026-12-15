"""OD-30 (decided 2026-12-08; built 2026-12-15) — the deactivation of a Staff membership arrives ADDITIVELY on a
database of the previous release.

A database built and filled by the baseline release ``10b4fa9`` — that release's own code, extracted read-only with
``git archive`` and run in its own interpreter (the method of tests/test_business_migration.py and
tests/test_governance_migration.py) — already holds the governance tables, WITHOUT ``memberships.suspended_*``. It is
upgraded by the current release's ``create_tables()`` (what ``db_migrate apply`` runs). On BOTH engines:

  * no data loss: every row of every table is what it was — the only difference is three new, NULL columns on
    ``memberships`` (every existing membership is "not deactivated");
  * the new rule is in force on the upgraded database: a Manager of the previous release now manages the Staff of
    its scope (invites, deactivates, reactivates, removes), still appoints no Manager, and a deactivated membership
    is not in force; the database's own guard admits the deactivation of a Staff membership and refuses a Manager's;
  * idempotent: a second boot changes nothing;
  * parity: an upgraded database and a fresh install hold the same tables, columns, indexes, triggers — and, on
    PostgreSQL, the same policies, functions, CHECK constraints and views.

SYNTHETIC rows in DISPOSABLE databases (a SQLite file under tmp_path; a database created and dropped on the test
server). The real ``commerce`` database is never touched by this test.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, inspect, text

from .test_business_migration import ENGINES, _BOOT, _SQLITE_SHIM, _current_root, _extract, _run, database  # noqa: F401
from .test_governance_migration import _dump, _shape

BASELINE = "10b4fa9"        # "Implement PE security and experience hardening": governance without deactivation
NEW_COLUMNS = {"suspended_by", "suspended_at", "suspension_reason"}

# One business with two shops, written through the BASELINE release's own services: a Manager of shop 1, a Staff
# member of shop 1 and one of shop 2 (all invited by the Owner, as that release required), one of them removed, and
# one pending invitation.
_SEED = _SQLITE_SHIM + """
    from PE.commerce.core import tenancy
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.business import Business, BusinessIdentityEvent
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import memberships, proximity

    db = SessionLocal()
    seller = Seller(id="seller-1", user_uuid="od30-owner", display_name="OD30 Traders")
    db.add(seller); db.flush()
    db.add(Business(id="biz-1", owner_user_uuid="od30-owner", trading_name="OD30 Traders", origin_seller_id=seller.id))
    db.flush()
    # (a business is written with its creation event, as every release does: the M7 backfill then has nothing to add)
    db.add(BusinessIdentityEvent(id="event-biz-1", business_id="biz-1", actor="od30-owner", actor_kind="owner",
                                 event="business_created"))
    for i, sid in enumerate(("shop-1", "shop-2")):
        shop = Shop(id=sid, seller_id=seller.id, business_id="biz-1", name=sid)
        proximity.set_location(shop, -1.29 - i / 100, 36.82)
        db.add(shop)
    db.commit()

    def grant(person, role, profile, shop):
        with tenancy.acting(db, tenancy.principal_scope("od30-owner")):
            owner = memberships.business_authority(db, "od30-owner", "biz-1")
            invitation_id = str(memberships.invite(db, owner, invitee_user_uuid=person, role=role,
                                                   duty_profile=profile, shop_id=shop).id)
        with tenancy.acting(db, tenancy.principal_scope(person)):
            return str(memberships.accept_invitation(db, person, invitation_id).id)

    grant("od30-manager", "manager", None, "shop-1")
    grant("od30-staff-1", "staff", "cashier", "shop-1")
    grant("od30-staff-2", "staff", "stock_assistant", "shop-2")
    gone = grant("od30-staff-gone", "staff", "cashier", "shop-1")
    with tenancy.acting(db, tenancy.principal_scope("od30-owner")):
        owner = memberships.business_authority(db, "od30-owner", "biz-1")
        memberships.revoke_membership(db, owner, gone, "left")
        memberships.invite(db, owner, invitee_user_uuid="od30-pending", role="staff", duty_profile="cashier",
                           shop_id="shop-2")
    db.close()
"""

# The CURRENT release on the upgraded database: the Manager the previous release appointed manages the Staff of its
# shop — and only that.
_MANAGE = _SQLITE_SHIM + """
    import json
    from PE.commerce.core import tenancy
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.governance import Membership
    from PE.commerce.services import memberships

    out = {}
    db = SessionLocal()
    ids = {m.user_uuid: str(m.id) for m in db.query(Membership).filter(Membership.revoked_at.is_(None))}

    def refused(call):
        try:
            call()
            return None
        except memberships.GovernanceError as exc:
            db.rollback()
            return [exc.status_code, exc.detail]

    with tenancy.acting(db, tenancy.principal_scope("od30-manager")):
        mgr = memberships.business_authority(db, "od30-manager", "biz-1")
        out["manager"] = [mgr.role, mgr.membership_shop_id]
        out["sees"] = sorted(m.user_uuid for m in memberships.business_members(db, mgr, True)[1])
        out["appoints_manager"] = refused(lambda: memberships.invite(
            db, mgr, invitee_user_uuid="od30-x", role="manager", shop_id="shop-1"))
        out["invites_other_shop"] = refused(lambda: memberships.invite(
            db, mgr, invitee_user_uuid="od30-x", role="staff", duty_profile="cashier", shop_id="shop-2"))
        out["deactivates_other_shop"] = refused(lambda: memberships.deactivate_membership(db, mgr, ids["od30-staff-2"]))
        out["removes_itself"] = refused(lambda: memberships.revoke_membership(db, mgr, ids["od30-manager"]))
        invitation = memberships.invite(db, mgr, invitee_user_uuid="od30-new", role="staff",
                                        duty_profile="fulfilment_assistant", shop_id="shop-1")
        invitation_id = str(invitation.id)
        out["invited"] = [invitation.role, invitation.duty_profile, invitation.shop_id, invitation.invited_by,
                          invitation.business_name]
        m = memberships.deactivate_membership(db, mgr, ids["od30-staff-1"], "on leave")
        out["deactivated"] = [memberships.membership_state(m), m.suspended_by, m.suspension_reason]
    with tenancy.acting(db, tenancy.principal_scope("od30-staff-1")):
        out["deactivated_authority"] = memberships.shop_authority(db, "od30-staff-1", "shop-1") is None
    with tenancy.acting(db, tenancy.principal_scope("od30-new")):
        m = memberships.accept_invitation(db, "od30-new", invitation_id)
        out["accepted"] = [m.role, m.duty_profile, m.shop_id, m.granted_by]
    with tenancy.acting(db, tenancy.principal_scope("od30-manager")):
        mgr = memberships.business_authority(db, "od30-manager", "biz-1")
        m = memberships.reactivate_membership(db, mgr, ids["od30-staff-1"])
        out["reactivated"] = [memberships.membership_state(m), m.suspended_by, m.suspended_at, m.duty_profile,
                              m.shop_id, m.granted_by]
        m = memberships.revoke_membership(db, mgr, str(m.id), "left")
        out["removed"] = [memberships.membership_state(m), m.revoked_by]
    with tenancy.acting(db, tenancy.principal_scope("od30-staff-1")):
        out["removed_authority"] = memberships.shop_authority(db, "od30-staff-1", "shop-1") is None
    db.close()
    print("RESULT " + json.dumps(out))
"""


@pytest.fixture
def baseline(database, tmp_path):  # noqa: F811 - the fixture of tests/test_business_migration.py
    """``database`` as the baseline release built and filled it."""
    old_root = _extract(BASELINE, tmp_path / BASELINE)
    _run(old_root, database, _BOOT)
    _run(old_root, database, _SEED)
    eng = create_engine(database)
    columns = {c["name"] for c in inspect(eng).get_columns("memberships")}
    assert "revoked_at" in columns and not columns & NEW_COLUMNS                       # really the baseline
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM memberships")).scalar() == 4
    eng.dispose()
    return database


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_od30_the_deactivation_columns_arrive_additively_with_no_data_loss(baseline):
    before = _dump(baseline)
    assert len(before["memberships"][1]) == 4 and len(before["membership_invitations"][1]) == 5
    assert len(before["permission_decisions"][1]) >= 6

    _run(_current_root(), baseline, _BOOT)                             # the current release boots on it

    after = _dump(baseline)
    assert set(before) <= set(after)                                   # nothing gone (later packages may add tables)
    for table, (cols, rows) in before.items():
        after_cols, after_rows = after[table]
        added = {c for c in after_cols if c not in cols}
        if table == "memberships":
            assert added == NEW_COLUMNS, f"memberships: new column(s) {sorted(added)}"
            new = [after_cols.index(c) for c in sorted(NEW_COLUMNS)]
            assert {tuple(r[i] for i in new) for r in after_rows} == {(None, None, None)}   # nobody is deactivated
        keep = [after_cols.index(c) for c in cols]
        projected = sorted(tuple(r[i] for i in keep) for r in after_rows)
        assert ([after_cols[i] for i in keep], projected) == (cols, rows), \
            f"{table}: a row or a column of the baseline release changed"

    _run(_current_root(), baseline, _BOOT)                             # idempotent: a later boot changes nothing
    assert _dump(baseline) == after


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_od30_a_manager_of_the_previous_release_manages_the_staff_of_its_scope_after_the_upgrade(baseline):
    _run(_current_root(), baseline, _BOOT)
    out = _run(_current_root(), baseline, _MANAGE)
    result = json.loads(out.split("RESULT ", 1)[1])
    assert result == {
        "manager": ["manager", "shop-1"],
        "sees": ["od30-staff-1", "od30-staff-gone"],                   # the Staff of shop 1, with their history
        "appoints_manager": [403, "permission-denied"],
        "invites_other_shop": [403, "outside-scope"],
        "deactivates_other_shop": [404, "not-found"],
        "removes_itself": [404, "not-found"],
        "invited": ["staff", "fulfilment_assistant", "shop-1", "od30-manager", "OD30 Traders"],
        "deactivated": ["deactivated", "od30-manager", "on leave"],
        "deactivated_authority": True,
        "accepted": ["staff", "fulfilment_assistant", "shop-1", "od30-manager"],
        "reactivated": ["active", None, None, "cashier", "shop-1", "od30-owner"],
        "removed": ["revoked", "od30-manager"],
        "removed_authority": True,
    }
    eng = create_engine(baseline)
    with eng.connect() as c:
        log = c.execute(text(
            "SELECT actor_user_uuid, actor_role, permission, effect, reason FROM permission_decisions "
            "WHERE actor_user_uuid = 'od30-manager' ORDER BY created_at, id")).all()
        assert sorted(tuple(r) for r in log) == sorted([
            ("od30-manager", "manager", "staff.manager.appoint", "refused", "permission-denied"),
            ("od30-manager", "manager", "staff.staff.assign", "refused", "outside-scope"),
            ("od30-manager", "manager", "staff.member.deactivate", "refused", "outside-scope"),
            ("od30-manager", "manager", "staff.member.remove", "refused", "outside-scope"),
            ("od30-manager", "manager", "staff.staff.assign", "performed", None),
            ("od30-manager", "manager", "staff.staff.deactivate", "performed", None),
            ("od30-manager", "manager", "staff.staff.reactivate", "performed", None),
            ("od30-manager", "manager", "staff.staff.remove", "performed", None),
        ])
    # the database's own rule, for every writer: Staff may be deactivated, a Manager may not, nothing granted moves
    with eng.connect() as c:
        tx = c.begin()
        assert c.execute(text("UPDATE memberships SET suspended_by = 'od30-owner', suspended_at = CURRENT_TIMESTAMP "
                              "WHERE user_uuid = 'od30-staff-2'")).rowcount == 1
        tx.rollback()
    for stmt in ("UPDATE memberships SET suspended_by = 'od30-owner', suspended_at = CURRENT_TIMESTAMP "
                 "WHERE user_uuid = 'od30-manager'",
                 "UPDATE memberships SET suspended_at = CURRENT_TIMESTAMP WHERE user_uuid = 'od30-staff-2'",
                 "UPDATE memberships SET duty_profile = 'cashier', suspended_by = 'x', "
                 "suspended_at = CURRENT_TIMESTAMP WHERE user_uuid = 'od30-staff-2'"):
        with eng.connect() as c:
            tx = c.begin()
            with pytest.raises(Exception) as exc:
                c.execute(text(stmt))
            tx.rollback()
            assert "memberships" in str(exc.value), stmt
    eng.dispose()


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_od30_an_upgraded_database_and_a_fresh_install_are_the_same_schema(baseline, tmp_path, request):
    _run(_current_root(), baseline, _BOOT)

    if baseline.startswith("sqlite"):
        fresh_url = f"sqlite:///{tmp_path / 'fresh.db'}"
    else:
        import uuid

        from sqlalchemy.engine import make_url

        from .test_business_migration import _PG_URL
        name = "cod30fresh_" + uuid.uuid4().hex[:10]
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

    def shape(url):
        out = _shape(url)
        if not url.startswith("sqlite"):
            eng = create_engine(url)
            with eng.connect() as c:
                out["__checks__"] = sorted(tuple(r) for r in c.execute(text(
                    "SELECT c.relname, k.conname, pg_get_constraintdef(k.oid) FROM pg_constraint k "
                    "JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND k.contype = 'c' AND c.relname IN ('memberships', "
                    "'membership_invitations')")))
                out["__views__"] = sorted(tuple(r) for r in c.execute(text(
                    "SELECT c.relname, c.reloptions::text, pg_get_viewdef(c.oid) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace LEFT JOIN pg_depend d ON d.objid = c.oid "
                    "AND d.deptype = 'e' WHERE n.nspname = 'public' AND c.relkind = 'v' AND d.objid IS NULL")))
            eng.dispose()
        return out

    upgraded, fresh = shape(baseline), shape(fresh_url)
    assert sorted(upgraded) == sorted(fresh)
    for key in sorted(fresh):
        assert upgraded[key] == fresh[key], f"{key}: the upgraded database differs from a fresh install"
    assert NEW_COLUMNS <= {c[0] for c in fresh["memberships"]["columns"]}
    names = json.dumps(fresh)
    for needle in ("trg_memberships_guard", "uq_memberships_active_scope", "uq_memberships_active_manager"):
        assert needle in names, needle
    if not baseline.startswith("sqlite"):
        assert "ck_memberships_suspension" in names
        assert {v[0] for v in fresh["__views__"]} >= {"commerce_manager_scopes", "commerce_acceptable_invitations"}
        assert all(v[1] == "{security_barrier=true}" for v in fresh["__views__"] if v[0].startswith("commerce_"))
