"""Persistent chat (M12 / WP-C12 §7.3, §7.8): text and emoji, location with per-use consent, history and reopening,
delivery states, sender identity + shop context on every shop message, orders / receipts by reference, moderation.
Component tests (tests/shopfloor_support.py: Commerce and the bearer are doubles)."""
from __future__ import annotations

from PE.weespas.models.user import UserRole
from PE.weespas.shopfloor import models as m

from tests.shopfloor_support import API, world  # noqa: F401


def _setup(world):
    shop = world.commerce.shop("shop-a", "Mama Njeri Fabrics")
    member = world.user("Wanjiru Kamau", avatar="/uploads/avatars/w.webp")
    customer = world.user("Achieng Otieno")
    world.commerce.member(shop, member, title="Customer assistant")
    return shop, member, customer


def test_a_conversation_starts_only_from_the_active_shop_context(world):
    shop, member, customer = _setup(world)
    r = world.client.post(f"{API}/shops/{shop}/conversation", headers=world.h(customer))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not-in-shop"
    assert world.client.post(f"{API}/shops/no-such-shop/conversation", headers=world.h(customer)).status_code == 404
    cid = world.conversation(customer, shop)
    # it is ONE conversation: starting again returns the same one, and it survives leaving the shop
    world.client.delete(f"{API}/shops/{shop}/presence/me", headers=world.h(customer))
    assert world.client.post(f"{API}/shops/{shop}/conversation", headers=world.h(customer)).json()["id"] == cid
    assert world.say(customer, cid, "still here after leaving the shop page").status_code == 201


def test_text_emoji_history_delivery_states_and_shop_identity(world):
    shop, member, customer = _setup(world)
    cid = world.conversation(customer, shop)
    r = world.say(customer, cid, "Habari! Do you have kitenge in blue? 💙🧵", client_id="c-1")
    assert r.status_code == 201 and r.json()["status"] == "sent" and r.json()["body"].endswith("💙🧵")
    # idempotent: the same client_id is the same message
    again = world.say(customer, cid, "Habari! Do you have kitenge in blue? 💙🧵", client_id="c-1")
    assert again.json()["id"] == r.json()["id"]
    # the member reads: the customer's message becomes delivered, then read
    seen = world.read(member, cid, shop)
    assert [x["body"] for x in seen] == ["Habari! Do you have kitenge in blue? 💙🧵"] and seen[0]["from"] == "customer"
    assert world.read(customer, cid)[0]["status"] == "delivered"
    world.client.post(f"{API}/shops/{shop}/conversations/{cid}/read", json={"seq": 1}, headers=world.h(member))
    assert world.read(customer, cid)[0]["status"] == "read"
    # the member replies: sender name, title in the shop, photo and the shop itself are on the message
    reply = world.say(member, cid, "Ndio 👍 three shades, come see", shop).json()
    assert reply["sender"] == {"name": "Wanjiru Kamau", "role_title": "Customer assistant",
                               "avatar": "/uploads/avatars/w.webp", "shop_name": "Mama Njeri Fabrics",
                               "shop_avatar": "/uploads/trade/images/shop-a.webp"}
    got = world.read(customer, cid, after_seq=1)
    assert len(got) == 1 and got[0]["sender"]["name"] == "Wanjiru Kamau" and got[0]["from"] == "shop"
    # the customer's list: one unread; history is there after "reopening" (a fresh fetch)
    convs = world.client.get(f"{API}/me/conversations", headers=world.h(customer)).json()["conversations"]
    assert convs[0]["unread"] == 1 and convs[0]["shop"]["development_data"] is True
    world.client.post(f"{API}/me/conversations/{cid}/read", json={"seq": 2}, headers=world.h(customer))
    assert world.client.get(f"{API}/me/conversations", headers=world.h(customer)).json()["conversations"][0]["unread"] == 0
    assert [x["seq"] for x in world.read(customer, cid)] == [1, 2]
    # an inbox notice was filed for the customer — without the message's text
    from PE.weespas.models.notification import Notification
    notes = world.db.query(Notification).filter(Notification.user_id == customer.id).all()
    assert len(notes) == 1 and "Ndio" not in (notes[0].title + notes[0].body) and "Mama Njeri" in notes[0].title


def test_empty_and_oversized_text_is_refused(world):
    shop, member, customer = _setup(world)
    cid = world.conversation(customer, shop)
    assert world.say(customer, cid, "   ").status_code == 422
    assert world.say(customer, cid, "x" * 2001).json()["detail"]["code"] == "message-too-long"
    r = world.client.post(f"{API}/me/conversations/{cid}/messages", json={"kind": "telepathy"},
                          headers=world.h(customer))
    assert r.status_code == 422


def test_location_needs_consent_for_every_message(world):
    shop, member, customer = _setup(world)
    cid = world.conversation(customer, shop)
    base = f"{API}/me/conversations/{cid}/messages"
    loc = {"kind": "location", "lat": -1.286389, "lng": 36.817223, "accuracy_m": 25}
    r = world.client.post(base, json=loc, headers=world.h(customer))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "location-consent-required"
    assert world.client.post(base, json={**loc, "consent": False}, headers=world.h(customer)).status_code == 422
    assert world.db.query(m.Message).filter(m.Message.kind == "location").count() == 0     # nothing was stored
    ok = world.client.post(base, json={**loc, "consent": True}, headers=world.h(customer))
    assert ok.status_code == 201 and ok.json()["location"] == {"lat": -1.286389, "lng": 36.817223, "accuracy_m": 25.0}
    # consent is not remembered: the next one needs it again
    assert world.client.post(base, json=loc, headers=world.h(customer)).status_code == 422
    assert world.client.post(base, json={**loc, "lat": 123.0, "consent": True},
                             headers=world.h(customer)).json()["detail"]["code"] == "location-invalid"
    assert world.read(member, cid, shop)[0]["location"]["lat"] == -1.286389


def test_orders_and_receipts_are_references_resolved_per_viewer_and_never_copied(world):
    shop, member, customer = _setup(world)
    other_shop = world.commerce.shop("shop-b", "Duka B")
    world.commerce.orders[("shop_order", "ord-1")] = {"shop_id": shop, "buyer": str(customer.id), "total_cents": 123456}
    world.commerce.orders[("shop_order", "ord-b")] = {"shop_id": other_shop, "buyer": str(customer.id)}
    cid = world.conversation(customer, shop)
    base = f"{API}/me/conversations/{cid}"
    send = lambda kind, rid: world.client.post(f"{base}/messages", json={  # noqa: E731
        "kind": "reference", "reference_kind": kind, "reference_id": rid}, headers=world.h(customer))
    assert send("shop_order", "ord-b").json()["detail"]["code"] == "reference-not-found"      # another shop's order
    assert send("shop_order", "nope").status_code == 422
    assert send("invoice", "ord-1").json()["detail"]["code"] == "reference-invalid"
    r = send("shop_order", "ord-1")
    assert r.status_code == 201 and r.json()["reference"] == {"kind": "shop_order", "id": "ord-1"}
    mid = r.json()["id"]
    # stored: the kind and the id — no amount, anywhere in the shop-floor tables
    row = world.db.get(m.Message, mid)
    assert (row.reference_kind, row.reference_id, row.body) == ("shop_order", "ord-1", None)
    from tests.shopfloor_support import every_row_text
    assert "123456" not in every_row_text(world.db)
    # resolved NOW, as the viewer
    card = world.client.get(f"{base}/references/{mid}", headers=world.h(customer)).json()
    assert card["available"] is True and card["summary"]["total_cents"] == 123456
    card = world.client.get(f"{API}/shops/{shop}/conversations/{cid}/references/{mid}", headers=world.h(member)).json()
    assert card["available"] is True
    # the order is gone / no longer theirs in Commerce: the card says so; the message keeps only the reference
    world.commerce.orders.clear()
    card = world.client.get(f"{base}/references/{mid}", headers=world.h(customer)).json()
    assert card == {"kind": "shop_order", "id": "ord-1", "available": False}


def test_a_shop_cannot_reopen_an_ended_conversation_but_the_customer_can(world):
    shop, member, customer = _setup(world)
    cid = world.conversation(customer, shop)
    world.say(customer, cid, "hello")
    r = world.client.post(f"{API}/me/conversations/{cid}/end", headers=world.h(customer))
    assert r.json()["state"] == "ended" and r.json()["ended_by"] == "customer"
    assert world.say(member, cid, "wait!", shop).json()["detail"]["code"] == "conversation-ended"
    assert world.say(customer, cid, "one more thing").status_code == 201          # the customer reopens by writing
    assert world.say(member, cid, "yes?", shop).status_code == 201
    assert [x["body"] for x in world.read(customer, cid)] == ["hello", "one more thing", "yes?"]


def test_moderation_queue_is_for_weespas_staff_only(world):
    shop, member, customer = _setup(world)
    cid = world.conversation(customer, shop)
    world.say(customer, cid, "hi")
    spam = world.say(member, cid, "BUY NOW!!!", shop).json()
    r = world.client.post(f"{API}/me/conversations/{cid}/report", headers=world.h(customer),
                          json={"reason": "spam", "note": "pushy", "message_id": spam["id"]})
    assert r.status_code == 201
    assert world.client.get(f"{API}/moderation/reports", headers=world.h(customer)).status_code == 403
    assert world.client.get(f"{API}/moderation/reports", headers=world.h(member)).status_code == 403
    staff = world.user("Moderator", role=UserRole.STAFF)
    queue = world.client.get(f"{API}/moderation/reports", headers=world.h(staff)).json()["reports"]
    assert len(queue) == 1 and queue[0]["reason"] == "spam" and queue[0]["message_id"] == spam["id"]
    assert world.client.post(f"{API}/moderation/reports/{queue[0]['id']}/resolve",
                             headers=world.h(staff)).json()["state"] == "resolved"
    assert world.client.get(f"{API}/moderation/reports", headers=world.h(staff)).json()["reports"] == []


def test_status_names_the_interim_decisions_and_marks_the_limits_as_the_owners(world):
    customer = world.user("Any")
    doc = world.client.get(f"{API}/status", headers=world.h(customer)).json()
    assert doc["prompt_ttl_ms"] == 10_000 and doc["call_recording"] is False
    assert set(doc["interim"]) == {"OD-35", "OD-36", "OD-37"}
    assert all(v["status"] == "NEEDS OWNER DECISION" for v in doc["limits"].values())
    assert world.client.get(f"{API}/status").status_code == 401


def test_retention_is_inventoried_and_identified_but_nothing_is_activated(world):
    """OD-24 is open: the per-category jobs are named and can be dry-run; none deletes, none is scheduled."""
    import pathlib

    import pytest

    from PE.weespas.shopfloor import retention

    stores = " ".join(c.store for c in retention.INVENTORY)
    for table in m.TABLES:
        assert table in stores, f"{table} is not in the data inventory"
    assert "users (two columns)" in stores and "sf:prompt:" in stores and "sf:presence:" in stores
    assert all(c.purpose and c.access and c.retention_now and c.job and c.decision for c in retention.INVENTORY)
    media = [c for c in retention.INVENTORY if c.key == "call_media"][0]
    assert media.store.startswith("NOWHERE") and "never stored" in media.retention_now
    shop, member, customer = _setup(world)
    cid = world.conversation(customer, shop)
    world.say(customer, cid, "keep me")
    before = world.db.query(m.Message).count()
    report = retention.plan(world.db, conversation_inactive_days=0, attachment_days=0, call_days=0, prompt_audit_days=0)
    assert report["dry_run"] is True and report["deletes_anything"] is False and report["conversations"] == 1
    assert world.db.query(m.Message).count() == before                    # a dry run changes nothing
    with pytest.raises(retention.RetentionNotApproved):
        retention.run(conversation_inactive_days=0)
    # nothing schedules it: no Celery task, beat entry or start-up hook names the module
    root = pathlib.Path(retention.__file__).resolve().parents[1]
    referrers = [str(p.relative_to(root)) for p in root.rglob("*.py")
                 if "shopfloor.retention" in p.read_text(errors="ignore") or "shopfloor import retention" in p.read_text(errors="ignore")]
    assert sorted(referrers) == ["shopfloor/retention.py", "tests/test_shop_floor_chat.py"]


def test_account_erasure_reaches_the_shop_floor_through_the_existing_admin_path(world):
    """The existing erasure path — an administrator deletes the account (routers/admin.py) — removes the person's
    shop-floor rows and attachment FILES; a shop member's messages stay in the customer's history without the
    person. (SQLite: the mapper event runs the statements the PostgreSQL trigger runs —
    tests/postgres/test_shop_floor_row_security.py covers the trigger under row security.)"""
    from PE.weespas.models.user import User
    from PE.weespas.shopfloor import erasure
    from tests.shopfloor_support import WEBM, every_row_text, png

    shop, member, customer = _setup(world)
    keeper = world.user("Other Customer")
    admin = world.user("Root", role=UserRole.ADMIN)
    cid = world.conversation(customer, shop)
    world.say(customer, cid, "ERASE-ME-text")
    world.say(member, cid, "member reply", shop)
    img = world.upload(customer, cid, png(), kind="image", content_type="image/png").json()["attachment"]["id"]
    world.client.post(f"{API}/me/conversations/{cid}/calls", headers=world.h(customer))
    world.client.post(f"{API}/me/conversations/{cid}/report", json={"reason": "spam"}, headers=world.h(customer))
    other_cid = world.conversation(keeper, shop)
    world.say(keeper, other_cid, "keep this")
    world.say(member, other_cid, "member in the other conversation", shop)
    voice = world.upload(member, other_cid, WEBM, kind="audio", content_type="audio/webm", shop_id=shop,
                         mic_consent="true").json()["attachment"]["id"]
    released = world.attachment_dir / "released"
    assert (released / img).is_file() and (released / voice).is_file()

    def sf_rows() -> str:                       # every value of every shop-floor table
        return "\n".join(line for line in every_row_text(world.db).splitlines() if line.startswith("sf_"))

    customer_id, member_id, keeper_id = str(customer.id), str(member.id), str(keeper.id)

    # the customer is erased by the administrator, through the existing route
    r = world.client.delete(f"/api/v1/admin/users/{customer_id}", headers=world.h(admin))
    assert r.status_code == 200, r.text
    assert world.db.get(User, customer_id) is None
    assert world.db.query(m.Conversation).filter(m.Conversation.customer_user_id == customer_id).count() == 0
    assert world.db.query(m.Message).filter(m.Message.conversation_id == cid).count() == 0
    assert world.db.query(m.Attachment).count() == 1 and world.db.query(m.Call).count() == 0
    assert world.db.query(m.Report).count() == 0 and world.db.query(m.Block).count() == 0
    text_now = sf_rows()
    assert customer_id not in text_now and "ERASE-ME-text" not in text_now
    assert not (released / img).exists() and (released / voice).is_file()          # their file is gone; others' stay
    assert world.db.query(m.ErasedFile).count() == 0                                # the to-do list is done
    assert [x["body"] for x in world.read(keeper, other_cid) if x["kind"] == "text"] == [
        "keep this", "member in the other conversation"]                            # nobody else's data was touched

    # the member is erased: their messages stay, without the person; their voice note (row and file) is gone
    r = world.client.delete(f"/api/v1/admin/users/{member_id}", headers=world.h(admin))
    assert r.status_code == 200, r.text
    kept = world.db.query(m.Message).filter(m.Message.conversation_id == other_cid, m.Message.sender_kind == "shop").all()
    assert kept and all((x.sender_user_id, x.sender_name, x.sender_avatar) == (None, erasure.FORMER_MEMBER, None)
                        for x in kept)
    assert world.db.query(m.Attachment).count() == 0 and not (released / voice).exists()
    assert member_id not in sf_rows()
    seen = world.read(keeper, other_cid)
    assert [x["body"] for x in seen if x["kind"] == "text"] == ["keep this", "member in the other conversation"]
    assert seen[1]["sender"]["name"] == erasure.FORMER_MEMBER and not [x for x in seen if x["kind"] == "voice_note"]
    assert keeper_id in sf_rows()
    # a purge with nothing to do is harmless
    assert erasure.purge_files(world.db.get_bind()) == 0


def test_the_shop_floor_models_are_registered_by_the_models_package_walk(tmp_path):
    """`db_migrate install`, production start-up's schema verification and Alembic's environment walk the package
    PE.weespas.models and nothing else. In a FRESH interpreter that never imports main.py or the router, that walk
    must register the nine sf_* tables and the hooks that install their row security and erasure trigger — or a
    fresh install stamps the head without creating them (the defect of 2026-12-17)."""
    import json
    import os
    import pathlib
    import re
    import subprocess
    import sys

    root = pathlib.Path(__file__).resolve().parents[3]
    code = """
import json, sys
from PE.weespas.core.schema_check import _metadata
md = _metadata()
from sqlalchemy import event
from PE.weespas.core.database import Base
import PE.weespas.shopfloor.security as s, PE.weespas.shopfloor.models as m
print(json.dumps({"tables": sorted(t for t in md.tables if t.startswith("sf_")),
                  "main_imported": "PE.weespas.main" in sys.modules,
                  "router_imported": "PE.weespas.routers.shopfloor" in sys.modules,
                  "install_hook": event.contains(Base.metadata, "after_create", s._install),
                  "pending_hooks": all(event.contains(md.tables[t], "after_create", s._mark_pending) for t in m.TABLES),
                  "user_columns": sorted(c for c in md.tables["users"].c.keys() if "shop" in c)}))
"""
    env = {**os.environ, "PYTHONPATH": str(root), "DATABASE_URL": f"sqlite:///{tmp_path}/walk.sqlite3",
           "SECRET_KEY": "x", "APP_ENV": "test", "CELERY_BROKER_URL": "memory://"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    doc = json.loads(out.stdout.strip().splitlines()[-1])
    assert doc["tables"] == sorted(m.TABLES) and len(doc["tables"]) == 9
    assert doc["main_imported"] is False and doc["router_imported"] is False
    assert doc["install_hook"] is True and doc["pending_hooks"] is True
    assert doc["user_columns"] == ["share_phone_with_shops", "shop_presence_visibility"]
    # Alembic's environment performs the same walk, and the tables are on its allow-list
    env_py = (root / "PE/weespas/migrations/env.py").read_text()
    managed = set(re.findall(r'"([a-z_]+)"', re.search(r"MANAGED_TABLES = \{(.*?)\}", env_py, re.S).group(1)))
    assert set(m.TABLES) <= managed
    assert "pkgutil.iter_modules(_models_pkg.__path__)" in env_py
