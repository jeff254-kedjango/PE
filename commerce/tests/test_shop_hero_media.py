"""Shop storefront hero media — up to six ordered slides (each an image OR a video) on ``shops.hero_media``.

Written through the existing branch-profile route (``PATCH /shops/{id}/branch/profile``, permission
``shop_profile.profile.update``), read back on the member branch view (``GET /shops/{id}/branch``) and on the public
shop profile (``GET /shops/{id}/profile``). Every slide url passes the SAME media-URL rule as ``avatar_url`` /
``banner_url`` (core/media_policy.py) — a video gets no looser rule than an image. ``banner_url`` is unchanged.

Runs on SQLite and on PostgreSQL (COMMERCE_TEST_DB=postgres: restricted runtime role, production row-level security
and guards). The member write guard of PostgreSQL is covered in tests/test_operations_isolation_postgres.py; the
upgrade of an existing database in tests/test_shop_hero_media_migration.py.
"""
import json

import pytest

from PE.commerce.main import app
from PE.commerce.models.governance import PermissionDecision
from PE.commerce.models.seller import Shop
from PE.commerce.schemas.catalog import decode_hero_media

from .governance_support import API, auth
from .operations_support import build_world, detail_code, ok, ops_client

IMG = {"kind": "image", "url": "/uploads/trade/images/hero-1.webp", "alt": "Fresh greens on the stall"}
VID = {"kind": "video", "url": "/uploads/trade/videos/hero-2.mp4", "alt": None}
IMG2 = {"kind": "image", "url": "/uploads/trade/images/hero-3.jpg", "alt": None}


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    return build_world(client, "hero")


def _patch(client, who, shop_id, body):
    return client.patch(f"{API}/shops/{shop_id}/branch/profile", json=body, headers=auth(who))


def _stored(db_session, shop_id):
    db_session.expire_all()
    raw = db_session.get(Shop, shop_id).hero_media
    db_session.rollback()
    return raw


def test_round_trip_in_order_on_the_branch_and_the_public_profile(client, world, db_session):
    w = world
    # a shop that never set slides has none — on both reads
    assert ok(client.get(f"{API}/shops/{w['a']}/branch", headers=auth(w["owner"])))["profile"]["hero_media"] == []
    assert ok(client.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))["hero_media"] == []

    got = ok(_patch(client, w["owner"], w["a"], {"hero_media": [IMG, VID, IMG2]}))
    assert got["profile"]["hero_media"] == [IMG, VID, IMG2]
    assert json.loads(_stored(db_session, w["a"])) == [IMG, VID, IMG2]
    card = ok(client.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))
    assert card["hero_media"] == [IMG, VID, IMG2]

    # reorder: the list is replaced as a whole, in the order sent; alt is trimmed / blank ⇒ null
    got = ok(_patch(client, w["manager_a"], w["a"],
                    {"hero_media": [VID, {**IMG, "alt": "  Fresh   greens  "}, {**IMG2, "alt": "   "}]}))
    assert got["profile"]["hero_media"] == [VID, {**IMG, "alt": "Fresh greens"}, IMG2]
    # the other branch is untouched
    assert ok(client.get(f"{API}/shops/{w['b']}/profile", headers=auth(w["customer"])))["hero_media"] == []

    # [] clears (stored NULL); a profile edit without hero_media leaves the slides as they are
    ok(_patch(client, w["owner"], w["a"], {"hero_media": [IMG]}))
    ok(_patch(client, w["owner"], w["a"], {"description": "fresh every day"}))
    assert ok(client.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))["hero_media"] == [IMG]
    got = ok(_patch(client, w["owner"], w["a"], {"hero_media": []}))
    assert got["profile"]["hero_media"] == [] and _stored(db_session, w["a"]) is None


def test_the_change_is_recorded_in_the_profile_update_attribution(client, world, db_session):
    w = world
    ok(_patch(client, w["manager_a"], w["a"], {"hero_media": [IMG]}))
    rows = db_session.query(PermissionDecision).filter(
        PermissionDecision.permission == "shop_profile.profile.update", PermissionDecision.shop_id == w["a"],
        PermissionDecision.actor_user_uuid == w["manager_a"]).all()
    db_session.rollback()
    assert [(r.outcome, r.effect) for r in rows] == [("allowed", "performed")]
    assert json.loads(rows[0].detail) == {"fields": ["hero_media"], "shop_id": w["a"]}


def test_banner_url_is_unchanged_and_independent(client, world):
    w = world
    got = ok(_patch(client, w["owner"], w["a"], {"banner_url": "/uploads/trade/images/banner.png",
                                                 "hero_media": [IMG]}))
    assert got["profile"]["banner_url"] == "/uploads/trade/images/banner.png"
    got = ok(_patch(client, w["owner"], w["a"], {"hero_media": []}))
    assert got["profile"]["banner_url"] == "/uploads/trade/images/banner.png"         # clearing slides keeps it
    got = ok(_patch(client, w["owner"], w["a"], {"banner_url": None}))
    assert got["profile"]["banner_url"] is None and got["profile"]["hero_media"] == []


@pytest.mark.parametrize("body", [
    pytest.param({"hero_media": [IMG] * 7}, id="more-than-six"),
    pytest.param({"hero_media": [{**IMG, "kind": "gif"}]}, id="bad-kind"),
    pytest.param({"hero_media": [{**IMG, "kind": "audio"}]}, id="bad-kind-audio"),
    pytest.param({"hero_media": [{"url": IMG["url"]}]}, id="no-kind"),
    pytest.param({"hero_media": [{"kind": "image"}]}, id="no-url"),
    pytest.param({"hero_media": [{**IMG, "url": "https://evil.example/x.png"}]}, id="untrusted-image-url"),
    pytest.param({"hero_media": [{**VID, "url": "https://evil.example/clip.mp4"}]}, id="untrusted-video-url"),
    pytest.param({"hero_media": [{**VID, "url": "//evil.example/clip.mp4"}]}, id="protocol-relative-video"),
    pytest.param({"hero_media": [{**VID, "url": "javascript:alert(1)"}]}, id="javascript-url"),
    pytest.param({"hero_media": [{**IMG, "url": "/uploads/../secret.png"}]}, id="dot-segments"),
    pytest.param({"hero_media": [{**IMG, "alt": "x" * 141}]}, id="alt-too-long"),
    pytest.param({"hero_media": [{**IMG, "poster": "/uploads/p.png"}]}, id="unknown-slide-field"),
    pytest.param({"hero_media": None}, id="null"),
    pytest.param({"hero_media": "not-a-list"}, id="not-a-list"),
])
def test_invalid_slides_are_refused_and_nothing_is_stored(client, world, db_session, body):
    w = world
    ok(_patch(client, w["owner"], w["a"], {"hero_media": [IMG2]}))
    r = _patch(client, w["owner"], w["a"], body)
    assert r.status_code == 422, r.text
    assert decode_hero_media(_stored(db_session, w["a"])) == [IMG2]


def test_six_slides_are_accepted(client, world):
    w = world
    six = [{"kind": "image" if i % 2 else "video", "url": f"/uploads/trade/x/{i}.bin", "alt": None} for i in range(6)]
    assert ok(_patch(client, w["owner"], w["a"], {"hero_media": six}))["profile"]["hero_media"] == six


def test_a_configured_media_origin_is_accepted_for_a_video_only_while_configured(client, world, monkeypatch):
    from PE.commerce.core.config import settings
    w = world
    cdn = {"kind": "video", "url": "https://cdn.example.com/v/clip.webm", "alt": None}
    monkeypatch.setattr(settings, "media_origins", "https://cdn.example.com")
    assert ok(_patch(client, w["owner"], w["a"], {"hero_media": [cdn]}))["profile"]["hero_media"] == [cdn]
    monkeypatch.setattr(settings, "media_origins", "")
    assert _patch(client, w["owner"], w["a"], {"hero_media": [cdn]}).status_code == 422


def test_a_member_without_the_profile_permission_is_refused(client, world, db_session):
    w = world
    ok(_patch(client, w["owner"], w["a"], {"hero_media": [IMG]}))
    r = _patch(client, w["staff_a"], w["a"], {"hero_media": [VID]})            # a Staff member (stock assistant)
    assert r.status_code == 403 and detail_code(r) == "permission-denied", r.text
    r = _patch(client, w["manager_b"], w["a"], {"hero_media": [VID]})          # a Manager of the OTHER branch
    assert r.status_code == 404 and detail_code(r) == "not-found"
    r = _patch(client, w["customer"], w["a"], {"hero_media": [VID]})           # not a member at all
    assert r.status_code == 404
    assert decode_hero_media(_stored(db_session, w["a"])) == [IMG]


def test_a_malformed_stored_value_reads_as_no_slides():
    assert decode_hero_media(None) == [] and decode_hero_media("") == [] and decode_hero_media("{oops") == []
    assert decode_hero_media(json.dumps({"kind": "image"})) == []
    assert decode_hero_media(json.dumps([{"kind": "gif", "url": "/uploads/a"}, IMG, "x", {"kind": "video"}])) == [IMG]
    assert decode_hero_media(json.dumps([IMG] * 9)) == [IMG] * 6
