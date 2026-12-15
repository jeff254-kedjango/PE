"""M8 / WP-C8 — shop governance enforced by PostgreSQL itself, with the REAL restricted roles and direct SQL.

A database provisioned exactly as production (ops/db/privileges.py COMMERCE) and installed by the migration path
(core/database.create_tables as the owner, with the model) — NO test-harness policy. It holds two businesses
(alice's A with two shops, bob's B with one), their Managers and Staff, invitations, approval requests and
permission decisions. Then, connected as each role, with the principal a database-verified assertion:

  AC-C8-2  as ``commerce_app`` with a member's verified context: its own shop's governance rows and nothing of
           another business — or of another SHOP of the same business; with no context, no row; cross-tenant writes
           touch 0 rows or are refused; nobody forges a membership, an invitation, an approval or a decision.
  AC-C8-4  1 000+ interleaved API requests of two shops through ONE shared pool of two connections: 0 leaks.
  AC-C8-5  a membership revoked or ended is refused by the database on the NEXT STATEMENT, inside an open
           transaction, while the principal's assertion (the Weespas session) stays valid.
  AC-C8-8  each cross-shop purpose records its purpose under its OWN role; the runtime role can write none.
  readiness  production start-up refuses a database that misses one of the new protections.

Reconciliation 2026-12-15 (OD-30, decided by the Project Owner on 2026-12-08: a Manager manages the STAFF of its own
scope). Three pins of this file encoded the superseded safe minimum "a Manager reaches no membership but its own" and
were changed to the decision — each is marked where it stands: the rows a Manager READS (``REACH``: + the Staff
memberships and Staff invitations of its scope, never a Manager's), two ``CROSS_ZERO`` statements and one
``FORGERIES`` statement in which a business-wide Manager acted on Staff of its own business (now legitimate; each
was replaced by the same statement from a Manager OUTSIDE the scope, and by one against a Manager). Nothing else
was loosened. What a Manager may and may not do at the database: tests/test_staff_management_postgres.py.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from PE.commerce.core import rls, rls_governance, tenancy
from PE.commerce.core.database import Base, apply_row_security, create_tables
from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .governance_support import API, auth
from .test_schema_postgis import _PG_URL, _admin
from .test_tenant_isolation_postgres import Iso

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ALICE, BOB = "alice-c8", "bob-c8"                          # the Owners of business A and business B
AMGR, ASTF, ASTF2, GINA = "amgr-c8", "astf-c8", "astf2-c8", "gina-c8"
BMGR, BSTF = "bmgr-c8", "bstf-c8"
CAROL, DORA, ERIN, FRANK = "carol-c8", "dora-c8", "erin-c8", "frank-c8"
GOVERNANCE = ("memberships", "membership_invitations", "permission_approvals", "permission_decisions",
              "service_purpose_records")
PURPOSE_ROLES = {"sweeper": "commerce_sweeper", "references": "commerce_references", "staff": "commerce_staff",
                 "ranking": "commerce_ranking", "weesstock": "commerce_weesstock"}


def _establish(gov, conn, principal):
    A.establish(conn, gov.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=principal,
                                      cnf=A.process_presenter().jwk()), A.AUD_COMMERCE)


def _ids(conn, table):
    return {r[0] for r in conn.execute(text(f"SELECT id FROM {table}"))}


def _grant(db, mid, business, shop, user, role, profile, by, *, ends_at=None, expires_in=timedelta(days=3)):
    """Seed a membership the only way the database admits one: its invitation, accepted as offered."""
    from PE.commerce.models.governance import Membership, MembershipInvitation
    now = datetime.now(timezone.utc)
    invitation = MembershipInvitation(
        id=f"inv-{mid}", business_id=business, shop_id=shop, business_name=f"Biz {business[-1]}",
        invitee_user_uuid=user, role=role, duty_profile=profile, invited_by=by, created_at=now,
        expires_at=now + expires_in, membership_ends_at=ends_at)
    db.add(invitation)
    db.flush()
    db.add(Membership(id=mid, business_id=business, shop_id=shop, user_uuid=user, role=role, duty_profile=profile,
                      invitation_id=invitation.id, granted_by=by, granted_at=now, ends_at=ends_at))
    db.flush()
    invitation.state, invitation.responded_at = "accepted", now
    db.flush()


def _seed(gov) -> None:
    from PE.commerce.models import Business, Seller, Shop
    from PE.commerce.models.governance import (
        Membership, MembershipInvitation, PermissionApproval, PermissionDecision,
    )
    from PE.commerce.services import proximity
    now = datetime.now(timezone.utc)
    with Session(bind=gov.engine("owner")) as db:
        for key, user in (("A", ALICE), ("B", BOB)):
            db.add_all([Seller(id=f"seller-{key}", user_uuid=user, display_name=f"Seller {key}"),
                        Business(id=f"biz-{key}", owner_user_uuid=user, trading_name=f"Biz {key}",
                                 legal_name=f"Legal {key} Ltd", registration_reference=f"REG-{key}",
                                 registration_reference_key=f"REG{key}")])
        db.flush()
        for sid, key in (("shop-A1", "A"), ("shop-A2", "A"), ("shop-B1", "B")):
            shop = Shop(id=sid, seller_id=f"seller-{key}", business_id=f"biz-{key}", name=sid)
            proximity.set_location(shop, -1.29, 36.82)
            db.add(shop)
        db.flush()
        _grant(db, "m-amgr", "biz-A", None, AMGR, "manager", None, ALICE)
        _grant(db, "m-astf", "biz-A", "shop-A1", ASTF, "staff", "cashier", ALICE)
        _grant(db, "m-astf2", "biz-A", "shop-A2", ASTF2, "staff", "sales_assistant", ALICE)
        _grant(db, "m-gina", "biz-A", "shop-A2", GINA, "manager", None, ALICE)
        _grant(db, "m-frank", "biz-A", "shop-A1", FRANK, "staff", "stock_assistant", ALICE)
        db.get(Membership, "m-frank").revoked_by = ALICE
        db.get(Membership, "m-frank").revoked_at = now
        db.get(Membership, "m-frank").revocation_reason = "left"
        _grant(db, "m-bmgr", "biz-B", None, BMGR, "manager", None, BOB)
        _grant(db, "m-bstf", "biz-B", "shop-B1", BSTF, "staff", "cashier", BOB)
        db.add_all([
            MembershipInvitation(id="inv-A-pending", business_id="biz-A", shop_id="shop-A1", business_name="Biz A",
                                 invitee_user_uuid=DORA, role="staff", duty_profile="cashier", invited_by=ALICE,
                                 created_at=now, expires_at=now + timedelta(days=3)),
            MembershipInvitation(id="inv-B-pending", business_id="biz-B", shop_id=None, business_name="Biz B",
                                 invitee_user_uuid=ERIN, role="staff", duty_profile="cashier", invited_by=BOB,
                                 created_at=now, expires_at=now + timedelta(days=3)),
        ])
        db.flush()
        for aid, business, shop, who, membership in (
                ("appr-A1", "biz-A", "shop-A1", ASTF, "m-astf"), ("appr-A1-ok", "biz-A", "shop-A1", ASTF, "m-astf"),
                ("appr-A2", "biz-A", "shop-A2", ASTF2, "m-astf2"), ("appr-B1", "biz-B", "shop-B1", BSTF, "m-bstf")):
            db.add(PermissionApproval(
                id=aid, business_id=business, shop_id=shop, permission="catalogue.listing.update",
                operation_ref=f"POST /probe/{aid}", operation_digest=(aid.encode().hex() * 8)[:64],
                operation_detail='{"price": 1}', requested_by=who, requested_membership_id=membership,
                requested_at=now, expires_at=now + timedelta(hours=6)))
        db.flush()
        ok = db.get(PermissionApproval, "appr-A1-ok")
        ok.state, ok.decided_by, ok.decided_role, ok.decided_membership_id, ok.decided_at = (
            "approved", AMGR, "manager", "m-amgr", now)
        db.flush()
        db.add_all([
            PermissionDecision(id="dec-A-owner", actor_user_uuid=ALICE, actor_role="owner", business_id="biz-A",
                               shop_id="shop-A1", permission="staff.staff.assign", outcome="allowed",
                               effect="performed", operation_ref="seed"),
            PermissionDecision(id="dec-A-staff", actor_user_uuid=ASTF, actor_role="staff", duty_profile="cashier",
                               membership_id="m-astf", business_id="biz-A", shop_id="shop-A1",
                               permission="catalogue.listing.update", outcome="denied", effect="refused",
                               operation_ref="seed"),
            PermissionDecision(id="dec-B-owner", actor_user_uuid=BOB, actor_role="owner", business_id="biz-B",
                               shop_id="shop-B1", permission="staff.staff.assign", outcome="allowed",
                               effect="performed", operation_ref="seed"),
        ])
        db.commit()


@pytest.fixture(scope="module")
def gov():
    tag = uuid.uuid4().hex[:8]
    it = Iso(f"cgov_{tag}", P.COMMERCE.with_prefix(f"g{tag}_"))
    _admin(f"CREATE DATABASE {it.name}")
    try:
        eng = create_engine(it.url())
        it.signer, public_pem = A.generate_signer(f"authority-{tag}", A.ISSUER_AUTHORITY)
        with eng.begin() as c:
            P.provision(c, it.model, log=lambda *_: None)
            A.register_key(c, kid=it.signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                           public_pem=public_pem, purposes=["tenant"], presenters=[it.role("commerce_app")],
                           max_lifetime_s=300)
        eng.dispose()
        owner = it.engine("owner")
        create_tables(bind=owner, model=it.model)              # the migration path, as db_migrate runs it
        with owner.begin() as c:
            P.apply_grants(c, it.model)
        _seed(it)
        yield it
    finally:
        it.dispose()
        _admin(f"DROP DATABASE IF EXISTS {it.name} WITH (FORCE)")
        for role in reversed(it.model.all_roles):
            _admin(f"DROP ROLE IF EXISTS {role}")


def _evidence(name: str, data: dict) -> None:
    root = os.environ.get("PE_REPORTS")
    if root:
        with open(os.path.join(root, f"commerce-c8-{name}.json"), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)


# ----------------------------- the model -----------------------------

def test_the_governance_tables_are_classified_guarded_and_the_role_model_is_clean(gov):
    assert set(GOVERNANCE) <= set(rls.TABLES) and set(GOVERNANCE) <= set(P.COMMERCE_ROW_SECURITY)
    assert set(rls.TABLES) == set(Base.metadata.tables) == set(P.COMMERCE_ROW_SECURITY)
    registered = {(g.table, g.trigger, g.function, g.tgtype) for g in P.COMMERCE.guards}
    assert set(rls_governance.GOVERNANCE_GUARDS) <= registered, "a governance guard start-up would not check"
    assert {"permission_decisions", "service_purpose_records"} <= set(P.COMMERCE.append_only)
    # WP-C8 adds no role: the same seven runtime identities, two of them now also write the purpose log only
    assert set(P.COMMERCE.runtime) == {"commerce_app", "commerce_sweeper", "commerce_references", "commerce_staff",
                                       "commerce_ranking", "commerce_weesstock"}
    assert dict(P.COMMERCE.submitters) == {"commerce_ranking": ("service_purpose_records",),
                                           "commerce_weesstock": ("service_purpose_records",)}
    with gov.engine(None).connect() as c:
        rows = {r[0]: (r[1], r[2]) for r in c.execute(text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND relkind = 'r' AND relname = ANY(:t)"),
            {"t": list(GOVERNANCE)})}
        assert rows == {t: (True, True) for t in GOVERNANCE}
        assert rls.findings(c) == []
        assert P.audit(c, gov.model) == []
        # the guards run with the CALLER's rights: no SECURITY DEFINER function was added to the schema
        definer = [r[0] for r in c.execute(text(
            "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prosecdef AND p.proname = ANY(:f)"),
            {"f": [g[2] for g in rls_governance.GOVERNANCE_GUARDS]})]
        assert definer == []
    for base in ("commerce_app", *PURPOSE_ROLES.values()):
        with gov.engine(base).connect() as c:
            assert P.runtime_self_check(c, append_only=gov.model.append_only, guards=gov.model.guards,
                                        migration_only=gov.model.migration_only) == [], base


# ----------------------------- AC-C8-2: what each verified principal reaches -----------------------------

A_MEMBERSHIPS = {"m-amgr", "m-astf", "m-astf2", "m-gina", "m-frank"}
A_INVITATIONS = {"inv-m-amgr", "inv-m-astf", "inv-m-astf2", "inv-m-gina", "inv-m-frank", "inv-A-pending"}
B_ROWS = {"memberships": {"m-bmgr", "m-bstf"},
          "membership_invitations": {"inv-m-bmgr", "inv-m-bstf", "inv-B-pending"},
          "permission_approvals": {"appr-B1"}, "permission_decisions": {"dec-B-owner"}}
REACH = {
    None: {},
    CAROL: {},
    ALICE: {"memberships": A_MEMBERSHIPS, "membership_invitations": A_INVITATIONS,
            "permission_approvals": {"appr-A1", "appr-A1-ok", "appr-A2"},
            "permission_decisions": {"dec-A-owner", "dec-A-staff"}},
    # OD-30 (2026-12-08): a Manager also reads the STAFF memberships and Staff invitations of its scope — the
    # business-wide Manager those of the business, the Manager of shop A2 those of shop A2 — and no Manager's.
    AMGR: {"memberships": {"m-amgr", "m-astf", "m-astf2", "m-frank"},
           "membership_invitations": {"inv-m-amgr", "inv-m-astf", "inv-m-astf2", "inv-m-frank", "inv-A-pending"},
           "permission_approvals": {"appr-A1", "appr-A1-ok", "appr-A2"}},        # the business-wide Manager
    GINA: {"memberships": {"m-gina", "m-astf2"}, "membership_invitations": {"inv-m-gina", "inv-m-astf2"},
           "permission_approvals": {"appr-A2"}},                                 # the Manager of shop A2 ONLY
    ASTF: {"memberships": {"m-astf"}, "membership_invitations": {"inv-m-astf"},
           "permission_approvals": {"appr-A1", "appr-A1-ok"}, "permission_decisions": {"dec-A-staff"}},
    ASTF2: {"memberships": {"m-astf2"}, "membership_invitations": {"inv-m-astf2"},
            "permission_approvals": {"appr-A2"}},
    FRANK: {"memberships": {"m-frank"}, "membership_invitations": {"inv-m-frank"}},      # revoked: own history only
    DORA: {"membership_invitations": {"inv-A-pending"}},
    BOB: B_ROWS,
    BMGR: {"memberships": {"m-bmgr", "m-bstf"},                                 # OD-30: + the Staff of its business
           "membership_invitations": {"inv-m-bmgr", "inv-m-bstf", "inv-B-pending"},
           "permission_approvals": {"appr-B1"}},
    BSTF: {"memberships": {"m-bstf"}, "membership_invitations": {"inv-m-bstf"},
           "permission_approvals": {"appr-B1"}},
}


@pytest.mark.parametrize("who", list(REACH), ids=lambda w: w or "no-context")
def test_ac_c8_2_commerce_app_reaches_exactly_the_principals_governance_rows(gov, who):
    with gov.engine("commerce_app").connect() as c:
        with c.begin():
            if who:
                _establish(gov, c, who)
            got = {t: _ids(c, t) for t in GOVERNANCE}
    assert got == {t: REACH[who].get(t, set()) for t in GOVERNANCE}
    if who in (ALICE, AMGR, GINA, ASTF, ASTF2, FRANK, DORA):                 # nothing of business B, ever
        assert not any(got[t] & ids for t, ids in B_ROWS.items())


def test_ac_c8_2_without_a_verified_context_no_governance_row_is_read_or_written(gov):
    """The application's layer bypassed entirely: plain SQL on the runtime credential, no assertion presented —
    and a caller-settable setting is read by nothing."""
    with gov.engine("commerce_app", isolation_level="AUTOCOMMIT").connect() as c:
        assert {t: len(_ids(c, t)) for t in GOVERNANCE} == {t: 0 for t in GOVERNANCE}
        c.execute(text("SELECT set_config('pe.principal', :p, false)"), {"p": ALICE})
        c.execute(text("SELECT set_config('pe.shop', 'shop-A1', false)"))
        assert {t: len(_ids(c, t)) for t in GOVERNANCE} == {t: 0 for t in GOVERNANCE}
        for stmt in ("UPDATE memberships SET revoked_by = 'x', revoked_at = now()",
                     "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'x', revoked_at = now()",
                     "UPDATE permission_approvals SET state = 'cancelled'", "DELETE FROM memberships",
                     "DELETE FROM membership_invitations", "DELETE FROM permission_approvals"):
            assert c.execute(text(stmt)).rowcount == 0, stmt
        for stmt in (
            "INSERT INTO membership_invitations (id, business_id, business_name, invitee_user_uuid, role, invited_by, "
            "expires_at) VALUES ('x', 'biz-A', 'x', 'mallory', 'manager', 'alice-c8', now() + interval '1 day')",
            "INSERT INTO memberships (id, business_id, user_uuid, role, invitation_id, granted_by) "
            "VALUES ('x', 'biz-A', 'dora-c8', 'manager', 'inv-A-pending', 'alice-c8')",
            "INSERT INTO permission_decisions (id, actor_user_uuid, actor_role, business_id, permission, outcome, "
            "effect, operation_ref) VALUES ('x', 'alice-c8', 'owner', 'biz-A', 'p', 'allowed', 'performed', 'r')",
        ):
            with pytest.raises(DBAPIError) as exc:
                c.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501", stmt
    with gov.engine(None).connect() as c:
        assert c.execute(text("SELECT count(*) FROM memberships WHERE revoked_by = 'x'")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM membership_invitations WHERE state = 'pending'")).scalar() == 2


CROSS_ZERO = [
    # (who, statement) — rows of another business, or of another shop, are INVISIBLE to the write: 0 rows
    (ALICE, "UPDATE memberships SET revoked_by = 'alice-c8', revoked_at = now() WHERE business_id = 'biz-B'"),
    (AMGR, "UPDATE memberships SET revoked_by = 'amgr-c8', revoked_at = now() WHERE business_id = 'biz-B'"),
    # OD-30 (2026-12-08): until 2026-12-15 the next statement was AMGR (the business-wide Manager) revoking m-astf —
    # now its right. The boundary it pinned is kept from OUTSIDE the scope, and against a Manager:
    (GINA, "UPDATE memberships SET revoked_by = 'gina-c8', revoked_at = now() WHERE id = 'm-astf'"),   # another shop
    (AMGR, "UPDATE memberships SET revoked_by = 'amgr-c8', revoked_at = now() WHERE id = 'm-gina'"),   # a Manager
    (AMGR, "UPDATE memberships SET revoked_by = 'amgr-c8', revoked_at = now() WHERE id = 'm-amgr'"),   # itself
    (BMGR, "UPDATE memberships SET revoked_by = 'bmgr-c8', revoked_at = now() WHERE id = 'm-astf'"),   # other business
    (ASTF, "UPDATE memberships SET revoked_by = 'astf-c8', revoked_at = now() WHERE id = 'm-astf2'"),
    (ALICE, "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'alice-c8', revoked_at = now() "
            "WHERE id = 'inv-B-pending'"),
    # OD-30: until 2026-12-15 this was AMGR on inv-A-pending (a Staff invitation of its business: now its right)
    (GINA, "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'gina-c8', revoked_at = now() "
           "WHERE id = 'inv-A-pending'"),                                         # a Staff invitation of shop A1
    (CAROL, "UPDATE membership_invitations SET state = 'accepted', responded_at = now() WHERE id = 'inv-A-pending'"),
    (AMGR, "UPDATE permission_approvals SET state = 'approved', decided_by = 'amgr-c8', decided_role = 'manager', "
           "decided_membership_id = 'm-amgr', decided_at = now() WHERE id = 'appr-B1'"),
    (GINA, "UPDATE permission_approvals SET state = 'approved', decided_by = 'gina-c8', decided_role = 'manager', "
           "decided_membership_id = 'm-gina', decided_at = now() WHERE id = 'appr-A1'"),      # another SHOP of A
    (ASTF2, "UPDATE permission_approvals SET state = 'cancelled' WHERE id = 'appr-A1'"),      # a colleague's
    (BSTF, "UPDATE permission_approvals SET state = 'cancelled' WHERE id = 'appr-A1'"),
    (ALICE, "DELETE FROM memberships WHERE business_id = 'biz-B'"),
    (ALICE, "DELETE FROM memberships WHERE id = 'm-astf'"),                   # nobody deletes: no policy admits it
    (ALICE, "DELETE FROM membership_invitations WHERE id = 'inv-A-pending'"),
    (ALICE, "DELETE FROM permission_approvals WHERE id = 'appr-A1'"),
]


@pytest.mark.parametrize("who,stmt", CROSS_ZERO, ids=[f"{w}-{i}" for i, (w, _s) in enumerate(CROSS_ZERO)])
def test_ac_c8_2_a_write_across_the_boundary_touches_no_row(gov, who, stmt):
    with gov.engine(None).connect() as c:
        before = {t: c.execute(text(f"SELECT md5(string_agg(x::text, '|' ORDER BY x::text)) FROM {t} x")).scalar()
                  for t in GOVERNANCE}
    with gov.engine("commerce_app").connect() as c:
        with c.begin():
            _establish(gov, c, who)
            assert c.execute(text(stmt)).rowcount == 0
    with gov.engine(None).connect() as c:
        after = {t: c.execute(text(f"SELECT md5(string_agg(x::text, '|' ORDER BY x::text)) FROM {t} x")).scalar()
                 for t in GOVERNANCE}
    assert after == before


_INVITE = ("INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, role, "
           "duty_profile, invited_by, expires_at) VALUES ('forged', {business}, {shop}, 'x', {invitee}, {role}, "
           "{profile}, {by}, now() + interval '1 day')")
_MEMBER = ("INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, duty_profile, invitation_id, "
           "granted_by) VALUES ('forged', {business}, {shop}, {user}, {role}, {profile}, {invitation}, {by})")
_REQUEST = ("INSERT INTO permission_approvals (id, business_id, shop_id, permission, operation_ref, operation_digest, "
            "requested_by, requested_membership_id, expires_at) VALUES ('forged', {business}, {shop}, "
            "'catalogue.listing.update', 'op', 'd', {by}, {membership}, now() + interval '1 hour')")
_DECISION = ("INSERT INTO permission_decisions (id, actor_user_uuid, actor_role, membership_id, business_id, shop_id, "
             "permission, outcome, effect, operation_ref, approval_id, approver_user_uuid) VALUES ('forged', {actor}, "
             "{role}, {membership}, {business}, {shop}, 'catalogue.listing.update', {outcome}, {effect}, {ref}, "
             "{approval}, {approver})")
FORGERIES = [
    # --- invitations: the Owner, as itself, in its own business; a Manager, as itself, Staff within its scope ---
    # OD-30 (2026-12-08): until 2026-12-15 the first case was "a-manager-invites" (AMGR, Staff, its whole business:
    # now its right). The boundary is kept from a Manager OUTSIDE the scope:
    ("a-shop-manager-invites-business-wide", GINA, _INVITE.format(
        business="'biz-A'", shop="NULL", invitee="'mallory'", role="'staff'", profile="'cashier'", by="'gina-c8'")),
    ("a-shop-manager-invites-into-another-shop", GINA, _INVITE.format(
        business="'biz-A'", shop="'shop-A1'", invitee="'mallory'", role="'staff'", profile="'cashier'",
        by="'gina-c8'")),
    ("a-manager-invites-in-the-owners-name", AMGR, _INVITE.format(
        business="'biz-A'", shop="NULL", invitee="'mallory'", role="'staff'", profile="'cashier'", by="'alice-c8'")),
    ("a-manager-invites-into-another-business", AMGR, _INVITE.format(
        business="'biz-B'", shop="NULL", invitee="'mallory'", role="'staff'", profile="'cashier'", by="'amgr-c8'")),
    ("a-manager-appoints-a-manager", AMGR, _INVITE.format(business="'biz-A'", shop="'shop-A1'", invitee="'mallory'",
                                                          role="'manager'", profile="NULL", by="'amgr-c8'")),
    ("staff-invites", ASTF, _INVITE.format(business="'biz-A'", shop="'shop-A1'", invitee="'mallory'", role="'staff'",
                                           profile="'cashier'", by="'astf-c8'")),
    ("an-owner-invites-into-another-business", ALICE, _INVITE.format(
        business="'biz-B'", shop="NULL", invitee="'mallory'", role="'manager'", profile="NULL", by="'alice-c8'")),
    ("an-owner-invites-in-somebody-elses-name", ALICE, _INVITE.format(
        business="'biz-A'", shop="NULL", invitee="'mallory'", role="'staff'", profile="'cashier'", by="'bob-c8'")),
    ("an-owner-scopes-to-another-businesss-shop", ALICE, _INVITE.format(
        business="'biz-A'", shop="'shop-B1'", invitee="'mallory'", role="'staff'", profile="'cashier'",
        by="'alice-c8'")),
    ("an-owner-invites-itself", ALICE, _INVITE.format(
        business="'biz-A'", shop="'shop-A2'", invitee="'alice-c8'", role="'staff'", profile="'cashier'",
        by="'alice-c8'")),
    ("an-owner-role-by-invitation", ALICE, _INVITE.format(
        business="'biz-A'", shop="'shop-A2'", invitee="'mallory'", role="'owner'", profile="NULL", by="'alice-c8'")),
    # --- memberships: only the invited person, exactly as offered ---
    ("a-stranger-joins-without-an-invitation", CAROL, _MEMBER.format(
        business="'biz-B'", shop="NULL", user="'carol-c8'", role="'manager'", profile="NULL", invitation="'none'",
        by="'bob-c8'")),
    ("a-stranger-takes-somebody-elses-invitation", CAROL, _MEMBER.format(
        business="'biz-A'", shop="'shop-A1'", user="'carol-c8'", role="'staff'", profile="'cashier'",
        invitation="'inv-A-pending'", by="'alice-c8'")),
    ("the-owner-accepts-for-the-invited-person", ALICE, _MEMBER.format(
        business="'biz-A'", shop="'shop-A1'", user="'dora-c8'", role="'staff'", profile="'cashier'",
        invitation="'inv-A-pending'", by="'alice-c8'")),
    ("the-invited-person-takes-a-higher-role", DORA, _MEMBER.format(
        business="'biz-A'", shop="'shop-A1'", user="'dora-c8'", role="'manager'", profile="NULL",
        invitation="'inv-A-pending'", by="'alice-c8'")),
    ("the-invited-person-widens-the-scope", DORA, _MEMBER.format(
        business="'biz-A'", shop="NULL", user="'dora-c8'", role="'staff'", profile="'cashier'",
        invitation="'inv-A-pending'", by="'alice-c8'")),
    ("the-invited-person-picks-another-profile", DORA, _MEMBER.format(
        business="'biz-A'", shop="'shop-A1'", user="'dora-c8'", role="'staff'", profile="'stock_assistant'",
        invitation="'inv-A-pending'", by="'alice-c8'")),
    ("an-accepted-invitation-is-used-twice", ASTF, _MEMBER.format(
        business="'biz-A'", shop="'shop-A1'", user="'astf-c8'", role="'staff'", profile="'cashier'",
        invitation="'inv-m-astf'", by="'alice-c8'")),
    ("a-manager-adds-a-member", AMGR, _MEMBER.format(
        business="'biz-A'", shop="'shop-A1'", user="'mallory'", role="'staff'", profile="'cashier'",
        invitation="'inv-A-pending'", by="'amgr-c8'")),
    # --- approval requests: an active member of THAT shop, as itself ---
    ("staff-of-shop-one-requests-in-shop-two", ASTF, _REQUEST.format(
        business="'biz-A'", shop="'shop-A2'", by="'astf-c8'", membership="'m-astf'")),
    ("staff-requests-in-another-business", ASTF, _REQUEST.format(
        business="'biz-B'", shop="'shop-B1'", by="'astf-c8'", membership="'m-astf'")),
    ("staff-requests-in-a-colleagues-name", ASTF, _REQUEST.format(
        business="'biz-A'", shop="'shop-A1'", by="'astf2-c8'", membership="'m-astf2'")),
    ("a-removed-member-requests", FRANK, _REQUEST.format(
        business="'biz-A'", shop="'shop-A1'", by="'frank-c8'", membership="'m-frank'")),
    ("a-stranger-requests", CAROL, _REQUEST.format(
        business="'biz-A'", shop="'shop-A1'", by="'carol-c8'", membership="'m-astf'")),
    # --- approvals: decided by another, verified person with authority over the shop ---
    ("the-requester-approves-its-own", ASTF,
     "UPDATE permission_approvals SET state = 'approved', decided_by = 'astf-c8', decided_role = 'manager', "
     "decided_membership_id = 'm-astf', decided_at = now() WHERE id = 'appr-A1'"),
    ("the-requester-writes-the-managers-approval", ASTF,
     "UPDATE permission_approvals SET state = 'approved', decided_by = 'amgr-c8', decided_role = 'manager', "
     "decided_membership_id = 'm-amgr', decided_at = now(), consumed_at = now() WHERE id = 'appr-A1'"),
    ("the-requester-writes-the-owners-approval", ASTF,
     "UPDATE permission_approvals SET state = 'approved', decided_by = 'alice-c8', decided_role = 'owner', "
     "decided_at = now() WHERE id = 'appr-A1'"),
    ("a-manager-claims-to-be-the-owner", AMGR,
     "UPDATE permission_approvals SET state = 'approved', decided_by = 'amgr-c8', decided_role = 'owner', "
     "decided_at = now() WHERE id = 'appr-A1'"),
    ("a-manager-decides-in-the-owners-name", AMGR,
     "UPDATE permission_approvals SET state = 'approved', decided_by = 'alice-c8', decided_role = 'owner', "
     "decided_at = now() WHERE id = 'appr-A1'"),
    ("a-manager-approves-and-uses-at-once", AMGR,
     "UPDATE permission_approvals SET state = 'approved', decided_by = 'amgr-c8', decided_role = 'manager', "
     "decided_membership_id = 'm-amgr', decided_at = now(), consumed_at = now() WHERE id = 'appr-A1'"),
    ("a-manager-rewrites-the-request", AMGR,
     "UPDATE permission_approvals SET operation_digest = 'other', state = 'approved', decided_by = 'amgr-c8', "
     "decided_role = 'manager', decided_membership_id = 'm-amgr', decided_at = now() WHERE id = 'appr-A1'"),
    ("a-decision-is-rewritten", AMGR,
     "UPDATE permission_approvals SET state = 'rejected' WHERE id = 'appr-A1-ok'"),
    ("the-requester-reopens-a-decided-request", ASTF,
     "UPDATE permission_approvals SET state = 'cancelled' WHERE id = 'appr-A1-ok'"),
    # --- decisions: the actor, as itself, where its authority reaches; an approval claimed must be valid ---
    ("a-decision-in-another-business", ASTF, _DECISION.format(
        actor="'astf-c8'", role="'staff'", membership="'m-astf'", business="'biz-B'", shop="'shop-B1'",
        outcome="'allowed'", effect="'performed'", ref="'op'", approval="NULL", approver="NULL")),
    ("a-decision-in-another-shop", ASTF, _DECISION.format(
        actor="'astf-c8'", role="'staff'", membership="'m-astf'", business="'biz-A'", shop="'shop-A2'",
        outcome="'allowed'", effect="'performed'", ref="'op'", approval="NULL", approver="NULL")),
    ("a-decision-in-somebody-elses-name", ASTF, _DECISION.format(
        actor="'amgr-c8'", role="'manager'", membership="'m-amgr'", business="'biz-A'", shop="'shop-A1'",
        outcome="'allowed'", effect="'performed'", ref="'op'", approval="NULL", approver="NULL")),
    ("an-approval-required-action-without-approval", ASTF, _DECISION.format(
        actor="'astf-c8'", role="'staff'", membership="'m-astf'", business="'biz-A'", shop="'shop-A1'",
        outcome="'approval_required'", effect="'performed'", ref="'op'", approval="NULL", approver="NULL")),
    ("a-pending-request-claimed-as-approval", ASTF, _DECISION.format(
        actor="'astf-c8'", role="'staff'", membership="'m-astf'", business="'biz-A'", shop="'shop-A1'",
        outcome="'approval_required'", effect="'performed'", ref="'POST /probe/appr-A1'", approval="'appr-A1'",
        approver="'amgr-c8'")),
    ("an-approval-of-another-operation", ASTF, _DECISION.format(
        actor="'astf-c8'", role="'staff'", membership="'m-astf'", business="'biz-A'", shop="'shop-A1'",
        outcome="'approval_required'", effect="'performed'", ref="'POST /something/else'", approval="'appr-A1-ok'",
        approver="'amgr-c8'")),
    ("an-approval-with-another-approver-named", ASTF, _DECISION.format(
        actor="'astf-c8'", role="'staff'", membership="'m-astf'", business="'biz-A'", shop="'shop-A1'",
        outcome="'approval_required'", effect="'performed'", ref="'POST /probe/appr-A1-ok'", approval="'appr-A1-ok'",
        approver="'alice-c8'")),
    ("the-log-is-rewritten", ALICE, "UPDATE permission_decisions SET actor_user_uuid = 'bob-c8'"),
    ("the-log-is-erased", ALICE, "DELETE FROM permission_decisions"),
    # --- history ---
    ("a-membership-is-edited", ALICE, "UPDATE memberships SET role = 'manager', duty_profile = NULL, "
                                      "revoked_by = 'alice-c8', revoked_at = now() WHERE id = 'm-astf2'"),
    ("a-revocation-is-undone", ALICE, "UPDATE memberships SET revoked_by = 'alice-c8', revoked_at = now(), "
                                      "revocation_reason = 'rewritten' WHERE id = 'm-frank'"),
    ("an-owner-revokes-in-somebody-elses-name", ALICE, "UPDATE memberships SET revoked_by = 'bob-c8', "
                                                       "revoked_at = now() WHERE id = 'm-astf2'"),
    ("an-offer-is-changed", ALICE, "UPDATE membership_invitations SET role = 'manager', duty_profile = NULL, "
                                   "state = 'revoked', revoked_by = 'alice-c8', revoked_at = now() "
                                   "WHERE id = 'inv-A-pending'"),
    ("an-invitation-is-accepted-without-a-membership", DORA,
     "UPDATE membership_invitations SET state = 'accepted', responded_at = now() WHERE id = 'inv-A-pending'"),
]


@pytest.mark.parametrize("who,stmt", [(w, s) for _n, w, s in FORGERIES], ids=[n for n, _w, _s in FORGERIES])
def test_ac_c8_2_nobody_forges_authority_with_direct_sql(gov, who, stmt):
    """Each statement is what a holder of the runtime credential with a member's VALID context could type. The
    database refuses every one: a policy (42501), a guard (42501 / 23514) or a constraint (23514 / 23505 / 23503)."""
    with gov.engine("commerce_app").connect() as c:
        with pytest.raises(DBAPIError) as exc:
            with c.begin():
                _establish(gov, c, who)
                c.execute(text(stmt))
        assert exc.value.orig.pgcode in ("42501", "23514", "23505", "23503"), (exc.value.orig.pgcode, str(exc.value.orig))
    with gov.engine(None).connect() as c:
        for table in GOVERNANCE:
            assert c.execute(text(f"SELECT count(*) FROM {table} WHERE id = 'forged'")).scalar() == 0
        assert c.execute(text("SELECT state FROM permission_approvals WHERE id = 'appr-A1'")).scalar() == "pending"
        assert c.execute(text("SELECT role FROM memberships WHERE id = 'm-astf2'")).scalar() == "staff"
        assert c.execute(text("SELECT count(*) FROM permission_decisions")).scalar() == 3


def test_ac_c8_2_what_the_rules_allow_works_with_the_same_credential(gov):
    """The counter-proof: the legitimate statements succeed (each rolled back) — the refusals above are the rules',
    not a database that refuses everything."""
    def attempt(who, *statements):
        with gov.engine("commerce_app").connect() as c:
            tx = c.begin()
            _establish(gov, c, who)
            counts = [c.execute(text(s)).rowcount for s in statements]
            tx.rollback()
            return counts

    assert attempt(DORA,                                      # the invited person accepts, exactly as offered
                   "INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, duty_profile, invitation_id, "
                   "granted_by) VALUES ('ok', 'biz-A', 'shop-A1', 'dora-c8', 'staff', 'cashier', 'inv-A-pending', "
                   "'alice-c8')",
                   "UPDATE membership_invitations SET state = 'accepted', responded_at = now() "
                   "WHERE id = 'inv-A-pending'") == [1, 1]
    assert attempt(ALICE, "UPDATE memberships SET revoked_by = 'alice-c8', revoked_at = now(), "
                          "revocation_reason = 'x' WHERE id = 'm-astf2'") == [1]
    assert attempt(ALICE, "UPDATE membership_invitations SET state = 'revoked', revoked_by = 'alice-c8', "
                          "revoked_at = now() WHERE id = 'inv-A-pending'") == [1]
    assert attempt(ALICE, "INSERT INTO membership_invitations (id, business_id, shop_id, business_name, "
                          "invitee_user_uuid, role, duty_profile, invited_by, expires_at) VALUES ('ok', 'biz-A', "
                          "'shop-A2', 'Biz A', 'mallory', 'staff', 'cashier', 'alice-c8', now() + interval '1 day')"
                   ) == [1]
    decide = ("UPDATE permission_approvals SET state = 'approved', decided_by = '{who}', decided_role = '{role}', "
              "decided_membership_id = {membership}, decided_at = now() WHERE id = '{approval}'")
    assert attempt(AMGR, decide.format(who=AMGR, role="manager", membership="'m-amgr'", approval="appr-A1")) == [1]
    assert attempt(GINA, decide.format(who=GINA, role="manager", membership="'m-gina'", approval="appr-A2")) == [1]
    assert attempt(ALICE, decide.format(who=ALICE, role="owner", membership="NULL", approval="appr-A1")) == [1]
    assert attempt(ASTF, "UPDATE permission_approvals SET state = 'cancelled' WHERE id = 'appr-A1'") == [1]
    assert attempt(ASTF, "INSERT INTO permission_approvals (id, business_id, shop_id, permission, operation_ref, "
                         "operation_digest, requested_by, requested_membership_id, expires_at) VALUES ('ok', 'biz-A', "
                         "'shop-A1', 'catalogue.listing.update', 'op', 'd', 'astf-c8', 'm-astf', "
                         "now() + interval '1 hour')") == [1]
    # the approved request is used once, by the person it was for, with both persons in the decision
    assert attempt(ASTF,
                   "INSERT INTO permission_decisions (id, actor_user_uuid, actor_role, membership_id, business_id, "
                   "shop_id, permission, outcome, effect, operation_ref, approval_id, approver_user_uuid) VALUES "
                   "('ok', 'astf-c8', 'staff', 'm-astf', 'biz-A', 'shop-A1', 'catalogue.listing.update', "
                   "'approval_required', 'performed', 'POST /probe/appr-A1-ok', 'appr-A1-ok', 'amgr-c8')",
                   "UPDATE permission_approvals SET consumed_at = now() WHERE id = 'appr-A1-ok'") == [1, 1]
    with gov.engine("commerce_app").connect() as c:           # … and not twice (the unique index)
        with pytest.raises(DBAPIError) as exc:
            with c.begin():
                _establish(gov, c, ASTF)
                for n in ("ok1", "ok2"):
                    c.execute(text(
                        "INSERT INTO permission_decisions (id, actor_user_uuid, actor_role, membership_id, "
                        "business_id, shop_id, permission, outcome, effect, operation_ref, approval_id, "
                        "approver_user_uuid) VALUES (:id, 'astf-c8', 'staff', 'm-astf', 'biz-A', 'shop-A1', "
                        "'catalogue.listing.update', 'approval_required', 'performed', 'POST /probe/appr-A1-ok', "
                        "'appr-A1-ok', 'amgr-c8')"), {"id": n})
        assert exc.value.orig.pgcode == "23505"


def test_the_backup_role_reads_the_governance_rows_and_writes_none(gov):
    with gov.engine("commerce_backup").connect() as c:
        assert len(_ids(c, "memberships")) == 7 and len(_ids(c, "permission_decisions")) == 3
        with pytest.raises(DBAPIError) as exc:
            c.execute(text("UPDATE memberships SET revoked_by = 'x', revoked_at = now()"))
        assert exc.value.orig.pgcode == "42501"


# ----------------------------- AC-C8-5: an ended membership fails closed on the next statement -----------------------------

def _temporary_manager(gov, mid, user, shop, *, lifetime_s=None):
    """A Manager of one shop, granted now (by the owner credential, through an invitation as always)."""
    with gov.engine("owner").begin() as c:
        ends = "now() + make_interval(secs => :life)" if lifetime_s else "NULL"
        c.execute(text(
            "INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, role, "
            "invited_by, created_at, expires_at, membership_ends_at) VALUES (:i, 'biz-A', :s, 'Biz A', :u, 'manager', "
            "'alice-c8', now(), now() + interval '500 milliseconds', " + ends + ")"),
            {"i": f"inv-{mid}", "s": shop, "u": user, **({"life": lifetime_s} if lifetime_s else {})})
        c.execute(text(
            "INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, invitation_id, granted_by, ends_at) "
            "SELECT :m, business_id, shop_id, invitee_user_uuid, role, id, invited_by, membership_ends_at "
            "FROM membership_invitations WHERE id = :i"), {"m": mid, "i": f"inv-{mid}"})
        c.execute(text("UPDATE membership_invitations SET state = 'accepted', responded_at = now() WHERE id = :i"),
                  {"i": f"inv-{mid}"})


def test_ac_c8_5_a_revoked_membership_is_refused_on_the_next_statement_of_an_open_transaction(gov):
    """The member's transaction is OPEN and its assertion valid throughout (the Weespas session is in force): the
    Owner revokes in another connection; the member's very next statement reaches nothing of the shop."""
    hugo = "hugo-c8"
    _temporary_manager(gov, "m-hugo", hugo, "shop-A1")
    member_conn = gov.engine("commerce_app").connect()
    owner_conn = gov.engine("commerce_app").connect()
    try:
        tx = member_conn.begin()
        _establish(gov, member_conn, hugo)
        assert _ids(member_conn, "permission_approvals") == {"appr-A1", "appr-A1-ok"}
        with owner_conn.begin():                                    # the Owner, through the same runtime role
            _establish(gov, owner_conn, ALICE)
            n = owner_conn.execute(text(
                "UPDATE memberships SET revoked_by = 'alice-c8', revoked_at = now(), revocation_reason = 'removed' "
                "WHERE id = 'm-hugo'")).rowcount
            assert n == 1
        # same transaction, same connection, same (still valid) principal — the next statement:
        assert member_conn.execute(text("SELECT commerce_principal()")).scalar() == hugo
        assert _ids(member_conn, "permission_approvals") == set()
        assert member_conn.execute(text(
            "UPDATE permission_approvals SET state = 'approved', decided_by = 'hugo-c8', decided_role = 'manager', "
            "decided_membership_id = 'm-hugo', decided_at = now() WHERE id = 'appr-A1'")).rowcount == 0
        with pytest.raises(DBAPIError) as exc:
            with member_conn.begin_nested():
                member_conn.execute(text(
                    "INSERT INTO permission_decisions (id, actor_user_uuid, actor_role, membership_id, business_id, "
                    "shop_id, permission, outcome, effect, operation_ref) VALUES ('late', 'hugo-c8', 'manager', "
                    "'m-hugo', 'biz-A', 'shop-A1', 'catalogue.listing.update', 'allowed', 'performed', 'op')"))
        assert exc.value.orig.pgcode == "42501"
        assert _ids(member_conn, "memberships") == {"m-hugo"}       # its own history stays readable
        tx.rollback()
    finally:
        member_conn.close()
        owner_conn.close()
    with gov.engine(None).connect() as c:
        assert c.execute(text("SELECT state FROM permission_approvals WHERE id = 'appr-A1'")).scalar() == "pending"


def test_ac_c8_5_a_membership_past_its_end_is_refused_on_the_next_statement(gov):
    """No write happens at all: the membership simply reaches its end date while the member's transaction is open."""
    ivy = "ivy-c8"
    with gov.engine(None).begin() as c:                              # shop A1's Manager slot was freed by the test above
        assert c.execute(text("SELECT count(*) FROM memberships WHERE shop_id = 'shop-A1' AND role = 'manager' "
                              "AND revoked_at IS NULL")).scalar() == 0
    _temporary_manager(gov, "m-ivy", ivy, "shop-A1", lifetime_s=2.5)
    with gov.engine("commerce_app").connect() as c:
        with c.begin():
            _establish(gov, c, ivy)
            assert _ids(c, "permission_approvals") == {"appr-A1", "appr-A1-ok"}
            time.sleep(3.0)
            assert c.execute(text("SELECT commerce_principal()")).scalar() == ivy     # the session is still valid
            assert _ids(c, "permission_approvals") == set()
            assert c.execute(text(
                "UPDATE permission_approvals SET state = 'rejected', decided_by = 'ivy-c8', decided_role = 'manager', "
                "decided_membership_id = 'm-ivy', decided_at = now() WHERE id = 'appr-A1'")).rowcount == 0
    with gov.engine("commerce_app").connect() as c:                  # … and in every later transaction
        with c.begin():
            _establish(gov, c, ivy)
            assert _ids(c, "permission_approvals") == set()
    with gov.engine("owner").begin() as c:                           # close it in the history (frees the slot)
        c.execute(text("UPDATE memberships SET revoked_by = 'alice-c8', revoked_at = now(), "
                       "revocation_reason = 'ended (expired)' WHERE id = 'm-ivy'"))


def test_an_expired_invitation_cannot_be_accepted_with_direct_sql(gov):
    with gov.engine("owner").begin() as c:
        c.execute(text(
            "INSERT INTO membership_invitations (id, business_id, shop_id, business_name, invitee_user_uuid, role, "
            "duty_profile, invited_by, created_at, expires_at) VALUES ('inv-late', 'biz-A', 'shop-A2', 'Biz A', "
            "'jack-c8', 'staff', 'cashier', 'alice-c8', now() - interval '2 days', now() - interval '1 day')"))
    with gov.engine("commerce_app").connect() as c:
        with pytest.raises(DBAPIError) as exc:
            with c.begin():
                _establish(gov, c, "jack-c8")
                c.execute(text(
                    "INSERT INTO memberships (id, business_id, shop_id, user_uuid, role, duty_profile, "
                    "invitation_id, granted_by) VALUES ('late', 'biz-A', 'shop-A2', 'jack-c8', 'staff', 'cashier', "
                    "'inv-late', 'alice-c8')"))
        assert exc.value.orig.pgcode == "42501"


# ----------------------------- AC-C8-4: the pool -----------------------------

def test_ac_c8_4_one_thousand_interleaved_requests_of_two_shops_on_a_shared_pool_leak_nothing(gov):
    """The REAL application (routes → scoped_db → the engine → the policies) on ``commerce_app`` through ONE pool of
    two connections, eight threads: the Manager of shop A2 (gina) and the Manager of business B (bmgr) interleave
    requests for their own shop, for each other's shop, and for their own authority. Every response is checked: an
    approval of the other shop anywhere, a 200 for the other shop, or anything but the caller's own authority is a
    leak. Afterwards no pooled connection carries a principal."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    eng = create_engine(gov.url(gov.role("commerce_app")), pool_size=2, max_overflow=0, pool_pre_ping=True)
    factory = sessionmaker(bind=eng, autoflush=False)

    def _db():
        db = tenancy.mark_request_session(factory())
        try:
            yield db
        finally:
            db.close()

    people = {GINA: {"shop": "shop-A2", "other": "shop-B1", "approvals": {"appr-A2"}, "business": "biz-A",
                     "membership": "m-gina"},
              BMGR: {"shop": "shop-B1", "other": "shop-A2", "approvals": {"appr-B1"}, "business": "biz-B",
                     "membership": "m-bmgr"}}
    headers = {who: auth(who) for who in people}
    total, per_thread = 1040, 130
    stats = {"requests": 0, "own_ok": 0, "cross_refused": 0, "authority_ok": 0, "leaks": 0, "errors": 0}
    problems: list[str] = []
    lock = threading.Lock()
    previous = tenancy.ASSERTION_SOURCE
    tenancy.ASSERTION_SOURCE = lambda sub: gov.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                                           cnf=A.process_presenter().jwk())
    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = _db

    def worker(k):
        client = TestClient(app, raise_server_exceptions=False)
        local = dict.fromkeys(stats, 0)
        issues = []
        for i in range(per_thread):
            who = (GINA, BMGR)[(k + i) % 2]
            me = people[who]
            kind = i % 3
            local["requests"] += 1
            try:
                if kind == 0:
                    r = client.get(f"{API}/shops/{me['shop']}/approvals", headers=headers[who])
                    got = {a["approval_id"] for a in r.json()["approvals"]} if r.status_code == 200 else None
                    if got == me["approvals"]:
                        local["own_ok"] += 1
                    else:
                        local["leaks"] += 1
                        issues.append(f"{who} own shop: {r.status_code} {got}")
                elif kind == 1:
                    r = client.get(f"{API}/shops/{me['other']}/approvals", headers=headers[who])
                    if r.status_code == 404 and "appr-" not in r.text:
                        local["cross_refused"] += 1
                    else:
                        local["leaks"] += 1
                        issues.append(f"{who} other shop: {r.status_code} {r.text[:120]}")
                else:
                    r = client.get(f"{API}/me/memberships", headers=headers[who])
                    seen = [(a["business_id"], a["membership_id"]) for a in r.json()["authorities"]] \
                        if r.status_code == 200 else None
                    if seen == [(me["business"], me["membership"])]:
                        local["authority_ok"] += 1
                    else:
                        local["leaks"] += 1
                        issues.append(f"{who} authority: {r.status_code} {seen}")
            except Exception as exc:                                    # noqa: BLE001 - counted, reported below
                local["errors"] += 1
                issues.append(f"{who}: {type(exc).__name__}: {exc}")
        with lock:
            for key, v in local.items():
                stats[key] += v
            problems.extend(issues[:5])

    try:
        threads = [threading.Thread(target=worker, args=(k,)) for k in range(total // per_thread)]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stats["seconds"] = round(time.perf_counter() - t0, 2)
        # no connection of the pool carries a context into its next use
        idle = []
        conns = [eng.connect() for _ in range(2)]
        for c in conns:
            idle.append(c.execute(text("SELECT commerce_principal()")).scalar())
            idle.append(c.execute(text("SELECT count(*) FROM memberships")).scalar())
        for c in conns:
            c.close()
        stats["idle_connections"] = idle
    finally:
        app.dependency_overrides.clear()
        tenancy.ASSERTION_SOURCE = previous
        eng.dispose()
    _evidence("pool-interleaved", stats)
    print("COMMERCE C8 POOL " + json.dumps(stats))
    assert problems == []
    assert stats["requests"] == total >= 1000
    assert (stats["leaks"], stats["errors"]) == (0, 0)
    assert stats["own_ok"] + stats["cross_refused"] + stats["authority_ok"] == total
    assert min(stats["own_ok"], stats["cross_refused"], stats["authority_ok"]) > 300
    assert stats["idle_connections"] == [None, 0, None, 0]


# ----------------------------- AC-C8-8: cross-shop purposes -----------------------------

def _purpose_rows(gov):
    with gov.engine(None).connect() as c:
        return [tuple(r) for r in c.execute(text(
            "SELECT purpose, operation, db_role FROM service_purpose_records ORDER BY recorded_at, id"))]


def test_ac_c8_8_each_purpose_records_its_purpose_under_its_own_role_and_nobody_elses(gov):
    before = len(_purpose_rows(gov))
    for purpose, base in PURPOSE_ROLES.items():
        with Session(bind=gov.engine(base)) as db:
            tenancy.record_purpose(db, purpose, f"test.{purpose}", {"n": 1})
    rows = _purpose_rows(gov)[before:]
    assert rows == [(p, f"test.{p}", gov.role(base)) for p, base in PURPOSE_ROLES.items()]
    for purpose, base in PURPOSE_ROLES.items():
        other = next(p for p in PURPOSE_ROLES if p != purpose)
        with gov.engine(base).connect() as c:
            for stmt, params in (
                # another purpose's name; another role's name; the runtime role's name
                ("INSERT INTO service_purpose_records (id, purpose, operation, db_role) "
                 "VALUES (:id, :p, 'x', session_user::text)", {"p": other}),
                ("INSERT INTO service_purpose_records (id, purpose, operation, db_role) VALUES (:id, :p, 'x', :r)",
                 {"p": purpose, "r": gov.role("commerce_app")}),
            ):
                with pytest.raises(DBAPIError) as exc:
                    with c.begin():
                        c.execute(text(stmt), {"id": str(uuid.uuid4()), **params})
                assert exc.value.orig.pgcode == "42501", (base, stmt)
            for stmt in ("UPDATE service_purpose_records SET operation = 'rewritten'",
                         "DELETE FROM service_purpose_records", "TRUNCATE service_purpose_records"):
                with pytest.raises(DBAPIError) as exc:
                    with c.begin():
                        c.execute(text(stmt))
                assert exc.value.orig.pgcode == "42501", (base, stmt)
            with c.begin():
                # a purpose role reads no governance row and not the log itself
                assert {t: len(_ids(c, t)) for t in GOVERNANCE} == {t: 0 for t in GOVERNANCE}
    assert len(_purpose_rows(gov)) == before + len(PURPOSE_ROLES)


def test_ac_c8_8_the_runtime_role_cannot_record_or_read_a_purpose_and_the_read_roles_write_nothing_else(gov):
    with gov.engine("commerce_app").connect() as c:
        for who in (None, ALICE, AMGR):
            for purpose in PURPOSE_ROLES:
                with pytest.raises(DBAPIError) as exc:
                    with c.begin():
                        if who:
                            _establish(gov, c, who)
                        c.execute(text("INSERT INTO service_purpose_records (id, purpose, operation, db_role) "
                                       "VALUES (:id, :p, 'x', session_user::text)"),
                                  {"id": str(uuid.uuid4()), "p": purpose})
                assert exc.value.orig.pgcode == "42501"
            with c.begin():
                if who:
                    _establish(gov, c, who)
                assert _ids(c, "service_purpose_records") == set()
        for role in ("commerce_sweeper", "commerce_ranking"):          # it cannot become a purpose role either
            with pytest.raises(DBAPIError):
                with c.begin():
                    c.execute(text(f"SET ROLE {gov.role(role)}"))
    # the two READ purposes gained INSERT on the purpose log and on nothing else
    for base in ("commerce_ranking", "commerce_weesstock"):
        with gov.engine(base).connect() as c:
            granted = {r[0] for r in c.execute(text(
                "SELECT table_name FROM information_schema.table_privileges WHERE grantee = session_user "
                "AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE') AND table_schema = 'public'"))}
            c.rollback()
            assert granted == {"service_purpose_records"}
            for stmt in ("INSERT INTO memberships (id, business_id, user_uuid, role, invitation_id, granted_by) "
                         "VALUES ('x', 'biz-A', 'x', 'manager', 'inv-A-pending', 'alice-c8')",
                         "UPDATE orders SET status = 'CANCELLED'", "DELETE FROM permission_decisions"):
                with pytest.raises(DBAPIError) as exc:
                    with c.begin():
                        c.execute(text(stmt))
                assert exc.value.orig.pgcode == "42501", (base, stmt)


def test_ac_c8_8_a_cross_shop_operation_of_the_application_runs_on_its_own_role_and_leaves_its_purpose(gov,
                                                                                                    monkeypatch):
    """Through the application's own entry (tenancy.purpose_session), and through a real route: the WeesStock market
    list runs on commerce_weesstock — never on the request's runtime session — and its purpose is in the log."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.config import settings
    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    engines = {p: gov.engine(base) for p, base in PURPOSE_ROLES.items()}
    tenancy.override_purpose_engines(engines)
    before = len(_purpose_rows(gov))
    try:
        with tenancy.purpose_session("ranking", operation="ranking.peer_signals") as db:
            assert db.execute(text("SELECT session_user::text")).scalar() == gov.role("commerce_ranking")
            assert tenancy.purpose_of(db) == "ranking"
        with tenancy.purpose_session("sweeper", record=False) as db:        # a tick that did nothing: no row
            assert db.execute(text("SELECT session_user::text")).scalar() == gov.role("commerce_sweeper")
        assert _purpose_rows(gov)[before:] == [("ranking", "ranking.peer_signals", gov.role("commerce_ranking"))]

        factory = sessionmaker(bind=gov.engine("commerce_app"), autoflush=False)

        def _db():
            db = tenancy.mark_request_session(factory())
            try:
                yield db
            finally:
                db.close()

        previous = tenancy.ASSERTION_SOURCE
        tenancy.ASSERTION_SOURCE = lambda sub: gov.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                                               cnf=A.process_presenter().jwk())
        app.dependency_overrides.clear()
        app.dependency_overrides[get_db] = _db
        try:
            r = TestClient(app, raise_server_exceptions=False).get(f"{API}/weesstock/markets", headers=auth(CAROL))
            assert r.status_code == 200, r.text
        finally:
            app.dependency_overrides.clear()
            tenancy.ASSERTION_SOURCE = previous
        assert _purpose_rows(gov)[before + 1:] == [("weesstock", "market.list", gov.role("commerce_weesstock"))]
    finally:
        tenancy.override_purpose_engines({})
    # production without the purpose's own credential: refused — never the runtime credential instead
    monkeypatch.setattr(settings, "commerce_env", "production", raising=False)
    if settings.is_production():
        with pytest.raises(tenancy.PurposeUnavailable):
            with tenancy.purpose_session("ranking"):
                pass


# ----------------------------- readiness -----------------------------

def _repair(gov):
    create_tables(bind=gov.engine("owner"), model=gov.model)
    with gov.engine("owner").begin() as c:
        P.apply_grants(c, gov.model)


READINESS = [
    ("ALTER TABLE memberships DISABLE ROW LEVEL SECURITY", "row security is not ENABLED on memberships"),
    ("ALTER TABLE permission_approvals NO FORCE ROW LEVEL SECURITY",
     "row security is not FORCED on permission_approvals"),
    ("ALTER TABLE service_purpose_records DISABLE ROW LEVEL SECURITY",
     "row security is not ENABLED on service_purpose_records"),
    ("DROP POLICY pe_member_select ON memberships", "row security policy pe_member_select on memberships is missing"),
    ("DROP POLICY pe_invitee_insert ON memberships",
     "row security policy pe_invitee_insert on memberships is missing"),
    ("DROP POLICY pe_owner_insert ON membership_invitations",
     "row security policy pe_owner_insert on membership_invitations is missing"),
    ("DROP POLICY pe_approver_decide ON permission_approvals",
     "row security policy pe_approver_decide on permission_approvals is missing"),
    ("DROP POLICY pe_actor_insert ON permission_decisions",
     "row security policy pe_actor_insert on permission_decisions is missing"),
    ("DROP TRIGGER trg_memberships_guard ON memberships", "guard trg_memberships_guard on memberships is MISSING"),
    ("DROP TRIGGER trg_membership_invitations_guard ON membership_invitations",
     "guard trg_membership_invitations_guard on membership_invitations is MISSING"),
    ("DROP TRIGGER trg_permission_approvals_guard ON permission_approvals",
     "guard trg_permission_approvals_guard on permission_approvals is MISSING"),
    ("DROP TRIGGER trg_permission_decisions_guard ON permission_decisions",
     "guard trg_permission_decisions_guard on permission_decisions is MISSING"),
    ("DROP TRIGGER trg_permission_decisions_append_only ON permission_decisions",
     "guard trg_permission_decisions_append_only on permission_decisions is MISSING"),
    ("DROP TRIGGER trg_service_purpose_records_append_only ON service_purpose_records",
     "guard trg_service_purpose_records_append_only on service_purpose_records is MISSING"),
    ("ALTER TABLE memberships DISABLE TRIGGER trg_memberships_guard",
     "guard trg_memberships_guard on memberships is DISABLED (tgenabled=D)"),
]


@pytest.mark.parametrize("change,expect", READINESS, ids=[c.split(" ON ")[0].replace(" ", "-")[:60] + f"-{i}"
                                                          for i, (c, _e) in enumerate(READINESS)])
def test_production_start_up_refuses_a_database_missing_a_governance_protection(gov, change, expect):
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    with gov.engine("owner").begin() as c:
        c.execute(text(change))
    try:
        with pytest.raises(DatabaseNotReady) as exc:
            verify_database(gov.engine("commerce_app"))
        assert expect in exc.value.findings, exc.value.findings
    finally:
        _repair(gov)                                             # the migration repairs it (idempotent) …
        with gov.engine("owner").begin() as c:                   # … but re-enabling a trigger is an operator's act
            c.execute(text("ALTER TABLE memberships ENABLE TRIGGER trg_memberships_guard"))
    verify_database(gov.engine("commerce_app"))
    with gov.engine("owner").connect() as c:
        assert rls.findings(c) == [] and P.audit(c, gov.model) == []


def test_start_up_refuses_a_runtime_role_that_could_rewrite_the_decision_log_or_a_missing_table(gov):
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    app_role = gov.role("commerce_app")
    with gov.engine("owner").begin() as c:
        c.execute(text(f"GRANT UPDATE, DELETE ON permission_decisions TO {app_role}"))
    try:
        with pytest.raises(DatabaseNotReady) as exc:
            verify_database(gov.engine("commerce_app"))
        assert any("permission_decisions" in f for f in exc.value.findings), exc.value.findings
    finally:
        _repair(gov)
    verify_database(gov.engine("commerce_app"))
    # a database of the previous release (no governance tables at all) is refused by name
    from PE.commerce.core.schema_check import schema_findings
    with gov.engine(None).connect() as c:
        tx = c.begin()
        c.execute(text("DROP TABLE permission_decisions, permission_approvals, memberships, membership_invitations, "
                       "service_purpose_records CASCADE"))
        missing = schema_findings(c)
        tx.rollback()
    assert {f"missing table {t}" for t in GOVERNANCE} <= set(missing)


def test_the_installation_is_idempotent_and_replaces_a_tampered_governance_policy(gov):
    create_tables(bind=gov.engine("owner"), model=gov.model)        # a whole second migration over the policies
    assert apply_row_security(gov.engine("owner"), gov.model)["policy_sets_replaced"] == 0
    with gov.engine("owner").begin() as c:
        c.execute(text("DROP POLICY pe_member_select ON memberships"))
        c.execute(text("CREATE POLICY pe_member_select ON memberships FOR SELECT TO PUBLIC USING (true)"))
    assert apply_row_security(gov.engine("owner"), gov.model)["policy_sets_replaced"] == 1
    with gov.engine("commerce_app").connect() as c:
        with c.begin():
            _establish(gov, c, CAROL)
            assert _ids(c, "memberships") == set()
