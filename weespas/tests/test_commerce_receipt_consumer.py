"""Commerce M10 / WP-C10 — the Weespas consumer of ``commerce.receipt.issued`` (routers/internal_commerce.py).

  * AC-C10-4 (the consumer's half): exactly ONE inbox notification per event, however often it is delivered — 100
    duplicate deliveries, and concurrent ones, file one row; every channel has a status in every answer;
  * service-to-service: only Commerce's own secret is accepted; nothing configured → 503;
  * the event is closed: an event that carries an amount, items or a payment detail is refused, so nothing of the
    sort can reach a preview;
  * the notification is the customer's own (the inbox scopes by user) and links into the app.

Synthetic users; no provider contacted.
"""
from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.notification import Notification
from PE.weespas.routers.internal_commerce import require_commerce_service
from PE.weespas.services import notification_service
from PE.weespas.services import receipt_channels as channels
from PE.weespas.services.auth_service import get_current_user
from tests.receipt_support import OTHER_SECRET, SECRET, URL, env, event, post, statuses, user  # noqa: F401
from tests.route_inventory import api_routes


def test_one_receipt_event_files_one_inbox_notification_and_every_channel_has_a_status(env):
    db, client = env
    buyer = user(db)
    body = event(buyer.id, shop_name="Mama Njeri Groceries")
    r = post(client, body)
    assert r.status_code == 200 and r.json()["event_id"] == body["event_id"]
    assert statuses(r) == {"in_app": "delivered", "push": "disabled", "sms": "disabled", "whatsapp": "disabled"}
    rows = db.query(Notification).filter_by(user_id=buyer.id).all()
    assert len(rows) == 1
    n = rows[0]
    assert n.kind == channels.KIND_COMMERCE_RECEIPT == "commerce_receipt" and n.read_at is None
    assert n.title == "Your receipt from Mama Njeri Groceries" and n.link == "/trade/orders/synthetic-order"
    assert n.id == channels.notification_id(body["event_id"])
    # it is in the customer's inbox, through the existing inbox API — and in nobody else's
    other = user(db, "synthetic-other")
    app.dependency_overrides[get_current_user] = lambda: buyer
    try:
        inbox = client.get("/api/v1/notifications").json()
        assert [i["id"] for i in inbox] == [n.id] and inbox[0]["kind"] == "commerce_receipt"
        assert client.get("/api/v1/notifications/unread-count").json() == {"count": 1}
        app.dependency_overrides[get_current_user] = lambda: other
        assert client.get("/api/v1/notifications").json() == []
        assert client.post(f"/api/v1/notifications/{n.id}/read").status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_ac_c10_4_one_hundred_duplicate_deliveries_file_exactly_one_notification(env):
    db, client = env
    buyer = user(db)
    body = event(buyer.id)
    seen = [statuses(post(client, body)) for _ in range(100)]
    assert seen[0]["in_app"] == "delivered" and all(s["in_app"] == "duplicate" for s in seen[1:])
    assert all(set(s) == set(channels.CHANNELS) for s in seen)             # every channel, every time
    assert db.query(Notification).count() == 1 and notification_service.unread_count(db, buyer.id) == 1
    # a second receipt of the same customer is its own event: one more, not one hundred more
    assert statuses(post(client, event(buyer.id)))["in_app"] == "delivered"
    assert db.query(Notification).count() == 2
    # the legacy receipt kind is an event like any other
    assert statuses(post(client, event(buyer.id, kind="order")))["in_app"] == "delivered"
    assert db.query(Notification).count() == 3


def test_a_delivery_that_loses_the_race_for_one_event_files_nothing(env):
    """Two deliveries of one event that both passed the "is it there yet?" read: the second INSERT meets the first
    one's row (the notification id is derived from the event id — the primary key is the arbiter) and is answered
    ``duplicate``. Simulated deterministically: the adapter's read is made blind, as it is for the loser of a race.
    (Real concurrency needs one database session per request: the cross-service run on PostgreSQL.)"""
    db, client = env
    buyer = user(db)
    body = event(buyer.id)
    assert statuses(post(client, body))["in_app"] == "delivered"

    class Blind:
        """The Notification query of a delivery that read before the winner committed: it sees no row."""
        def filter(self, *_a, **_k):
            return self

        def first(self):
            return None

    real_query = db.query

    def racing_query(*entities, **kw):
        if entities and entities[0] is Notification.id:
            return Blind()
        return real_query(*entities, **kw)

    db.query = racing_query
    try:
        r = post(client, body)
    finally:
        del db.query
    assert r.status_code == 200 and statuses(r)["in_app"] == "duplicate"
    assert db.query(Notification).count() == 1


def test_only_commerce_may_file_a_receipt_notice(env, monkeypatch):
    db, client = env
    buyer = user(db)
    body = event(buyer.id)
    assert post(client, body, secret=None).status_code == 401
    assert post(client, body, secret="wrong").status_code == 401
    assert post(client, body, secret=OTHER_SECRET).status_code == 401     # another service's credential
    assert db.query(Notification).count() == 0
    monkeypatch.setattr(settings, "commerce_introspection_secret", "")
    assert post(client, body).status_code == 503                          # not configured: fail closed
    assert db.query(Notification).count() == 0
    # the route depends on the service check, and is not under /api/v1 (the gateway does not route /internal/)
    route = next(d for m, p, d in api_routes(app) if p == URL)
    assert require_commerce_service in {dep.call for dep in route.dependencies} and not URL.startswith("/api/")


def test_the_event_is_closed_and_an_unknown_recipient_is_a_recorded_failure(env):
    db, client = env
    buyer = user(db)
    for extra in ({"amount_cents": 7500}, {"gross_cents": 1}, {"items": ["Milk 1l"]}, {"lines": []},
                  {"payment_method": "cash"}, {"rail_ref": "x"}, {"total": "KES 75.00"}):
        assert post(client, event(buyer.id, **extra)).status_code == 422, extra
    for bad in ({"link": "https://evil.example/x"}, {"link": "//evil.example"}, {"event": "commerce.other"},
                {"receipt_kind": "invoice"}, {"event_id": "shop_order:another-receipt"}):
        assert post(client, {**event(buyer.id), **bad}).status_code == 422, bad
    assert db.query(Notification).count() == 0
    r = post(client, event("no-such-user"))
    assert r.status_code == 200 and r.json()["channels"][0] == {"channel": "in_app", "status": "failed",
                                                                "failure_code": "recipient-unknown"}
    assert set(statuses(r)) == set(channels.CHANNELS) and db.query(Notification).count() == 0
