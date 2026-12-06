"""The key registrations the real-process stacks make in a Commerce database (dev/e2e/assertion_keys.py).

M7 release-gate failure, closed 2026-12-06: the WS2 stack registered the stand-in authority's key for the Commerce
REVIEW purpose only; the tenant assertion every shop-scoped request presents was refused ("unknown key") at the first
shop creation. This test registers what the stacks register — on a database provisioned exactly as production — and
proves, with the real roles: both key ids exist with the authoritative issuer, audience, purpose and presenter; the
tenant assertion opens the shop-creation flow; and the two bindings stay apart in both directions.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .test_schema_postgis import _PG_URL, _admin

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "dev" / "e2e"))
from assertion_keys import REVIEW_SUFFIX, commerce_registrations, register, registered  # noqa: E402

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

KID = "stack-authority"


def test_the_plan_is_the_two_authoritative_profiles_and_nothing_wider():
    tenant, review = commerce_registrations(KID)
    assert (tenant["kid"], review["kid"]) == (KID, KID + REVIEW_SUFFIX)
    for got, profile in ((tenant, "commerce-tenant"), (review, "commerce-review")):
        prof = A.PROFILES[profile]
        assert (got["issuer"], got["audience"], got["purposes"], got["presenters"]) == \
            (prof["issuer"], prof["audience"], tuple(prof["purposes"]), tuple(prof["presenters"]))
    assert tenant["purposes"] == ("tenant",) and tenant["presenters"] == ("commerce_app",)
    assert review["purposes"] == ("building_review",) and review["presenters"] == ("commerce_references",)
    # a single-role development stack names its one credential — for each binding, and still one purpose each
    dev = commerce_registrations(KID, presenter="pgtest")
    assert [(r["purposes"], r["presenters"]) for r in dev] == [(("tenant",), ("pgtest",)), (("building_review",), ("pgtest",))]
    assert [r["presenters"] for r in commerce_registrations(KID, prefix="x_")] == [("x_commerce_app",), ("x_commerce_references",)]


@pytest.fixture(scope="module")
def stack_db():
    """A Commerce database as production provisions and installs it, with the stack's two registrations."""
    import uuid

    from sqlalchemy import create_engine, event
    from sqlalchemy.engine import make_url

    from PE.commerce.core.database import create_tables
    tag = uuid.uuid4().hex[:8]
    name, model = f"ckeys_{tag}", P.COMMERCE.with_prefix(f"k{tag}_")
    _admin(f"CREATE DATABASE {name}")
    url = make_url(_PG_URL).set(database=name)
    engines = []

    def engine(role=None, owner=False):
        eng = create_engine(url.set(username=role, password=None) if role else url)
        if owner:
            @event.listens_for(eng, "connect")
            def _own(dbapi_conn, _rec):
                cur = dbapi_conn.cursor()
                cur.execute(f"SET ROLE {model.owner}")
                cur.close()
                dbapi_conn.commit()
        engines.append(eng)
        return eng
    try:
        signer, public = A.generate_signer(KID, A.ISSUER_AUTHORITY)
        su = engine()
        with su.begin() as c:
            P.provision(c, model, log=lambda *_: None)
        owner = engine(model.migrator, owner=True)
        create_tables(bind=owner, model=model)
        with owner.begin() as c:
            P.apply_grants(c, model)
        prefix = model.owner[: -len("commerce_owner")]
        with su.begin() as c:
            register(c, public, commerce_registrations(KID, prefix=prefix))
            register(c, public, commerce_registrations(KID, prefix=prefix))          # idempotent: a second run adds nothing
        yield {"su": su, "app": engine(prefix + "commerce_app"), "references": engine(prefix + "commerce_references"),
               "signer": signer, "prefix": prefix, "model": model}
    finally:
        for e in engines:
            e.dispose()
        _admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        for role in reversed(model.all_roles):
            _admin(f"DROP ROLE IF EXISTS {role}")


def _mint(db, kid, purpose, subject="stack-owner"):
    import dataclasses
    return dataclasses.replace(db["signer"], kid=kid).mint(audience=A.AUD_COMMERCE, purpose=purpose, subject=subject,
                                                           cnf=A.process_presenter().jwk())


def test_both_registrations_exist_with_their_own_issuer_audience_purpose_and_presenter(stack_db):
    db = stack_db
    with db["su"].connect() as c:
        got = registered(c, A.AUD_COMMERCE)
        assert P.audit(c, db["model"]) == []
    assert got == {
        KID: (A.ISSUER_AUTHORITY, A.AUD_COMMERCE, ("tenant",), (db["prefix"] + "commerce_app",), True),
        KID + REVIEW_SUFFIX: (A.ISSUER_AUTHORITY, A.AUD_COMMERCE, ("building_review",),
                              (db["prefix"] + "commerce_references",), True)}


def test_the_tenant_assertion_opens_the_shop_creation_flow_as_the_runtime_role(stack_db):
    """What failed in the WS2 stack: the first shop creation. Under the tenant key id, as commerce_app, the owner's
    business, seller and shop are written and read back; without the assertion the same statements are refused."""
    db = stack_db
    stmts = (
        "INSERT INTO businesses (id, owner_user_uuid, trading_name) VALUES ('b-stack', 'stack-owner', 'Stack Traders')",
        "INSERT INTO sellers (id, user_uuid, display_name) VALUES ('s-stack', 'stack-owner', 'Stack Seller')",
        "INSERT INTO shops (id, seller_id, business_id, name, location_status) VALUES ('sh-stack', 's-stack', 'b-stack', "
        "'Stack Duka', 'unmapped')",
    )
    with db["app"].connect() as c:
        with pytest.raises(DBAPIError) as exc:                       # no assertion: the database refuses the write
            with c.begin():
                c.execute(text(stmts[0]))
        assert exc.value.orig.pgcode == "42501"
        with c.begin():
            A.establish(c, _mint(db, KID, "tenant"), A.AUD_COMMERCE)
            assert c.execute(text("SELECT commerce_principal()")).scalar() == "stack-owner"
            for stmt in stmts:
                c.execute(text(stmt))
        with c.begin():
            A.establish(c, _mint(db, KID, "tenant"), A.AUD_COMMERCE)
            assert c.execute(text("SELECT count(*) FROM businesses")).scalar() == 1
            assert c.execute(text("SELECT business_id FROM shops WHERE id = 'sh-stack'")).scalar() == "b-stack"
        with c.begin():                                               # another account: none of it
            A.establish(c, _mint(db, KID, "tenant", subject="someone-else"), A.AUD_COMMERCE)
            assert c.execute(text("SELECT count(*) FROM businesses")).scalar() == 0


def test_the_two_bindings_stay_apart_in_both_directions(stack_db):
    db = stack_db
    cases = (
        ("app", KID, "building_review", "purpose"),                    # the tenant id cannot assert a review
        ("app", KID + REVIEW_SUFFIX, "building_review", "presenter"),  # the review id is not the app's to present
        ("app", KID + REVIEW_SUFFIX, "tenant", "purpose"),             # the review id cannot assert a tenant
        ("references", KID, "tenant", "presenter"),                    # the tenant id is not the references role's
        ("references", KID, "building_review", "purpose"),
        ("app", "stack-authority.other", "tenant", "unknown key"),     # an id nobody registered: the original failure
    )
    for role, kid, purpose, why in cases:
        with db[role].connect() as c:
            with c.begin():
                with pytest.raises(DBAPIError) as exc:
                    with c.begin_nested():
                        A.establish(c, _mint(db, kid, purpose), A.AUD_COMMERCE)
                assert exc.value.orig.pgcode == "28000" and why in str(exc.value.orig), (role, kid, purpose, str(exc.value.orig))
                assert c.execute(text("SELECT commerce_principal()")).scalar() is None
    with db["references"].connect() as c:                             # each binding works for its own presenter
        with c.begin():
            A.establish(c, _mint(db, KID + REVIEW_SUFFIX, "building_review"), A.AUD_COMMERCE)
            assert c.execute(text("SELECT pe_auth.claims('pe-db:commerce') ->> 'pur'")).scalar() == "building_review"
