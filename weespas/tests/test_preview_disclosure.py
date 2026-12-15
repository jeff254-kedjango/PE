"""Commerce M10 / WP-C10 — AC-C10-5: no message preview carries an amount, items or payment details — a test over
EVERY template of every channel (services/receipt_channels.py TEMPLATES).

Three layers, each checked:
  1. the templates themselves interpolate the shop's name and nothing else, and contain no currency or number;
  2. rendered against a HOSTILE event — one that (against the contract) carries amounts, items and payment details
     in every field a renderer could reach — no preview shows any of it;
  3. the consumer refuses such an event before it reaches a template (tests/test_commerce_receipt_consumer.py), and
     what the inbox stores and what a provider is handed are exactly the rendered previews.
"""
import re
import string

import pytest

from PE.weespas.models.notification import Notification
from PE.weespas.services import receipt_channels as channels
from tests.receipt_support import env, event, post, user  # noqa: F401

SENSITIVE = {"amount_cents": 123456, "gross_cents": 987654, "total": "KES 1,234.56", "currency": "KES",
             "items": ["Sugar 2kg x3", "Unga 5kg"], "lines": [{"title": "Cooking oil 3l", "quantity": 2}],
             "payment_method": "mpesa", "rail_ref": "QK7XYZ12AB", "commission_cents": 3704,
             "receipt_hash": "deadbeefcafe", "buyer_phone": "+254712345678"}
FORBIDDEN_WORDS = ("123456", "987654", "1,234.56", "KES", "Sugar", "Unga", "Cooking oil", "mpesa", "QK7XYZ12AB",
                   "3704", "deadbeefcafe", "+254712345678", "cash", "paid", "total", "amount")
MONEY = re.compile(r"(KES|KSh|Ksh|USD|\$|€|£)\s*\d|\d+[.,]\d{2}\b|\d{3,}")


def test_the_templates_cover_every_channel_and_interpolate_the_shop_name_only():
    assert set(channels.TEMPLATES) == set(channels.CHANNELS) == {"in_app", "push", "sms", "whatsapp"}
    for channel, (title, body) in channels.TEMPLATES.items():
        for text in (title, body):
            fields = {name for _lit, name, _spec, _conv in string.Formatter().parse(text) if name}
            assert fields <= channels.TEMPLATE_FIELDS == {"shop"}, (channel, fields)
            assert not MONEY.search(text) and not any(ch.isdigit() for ch in text), (channel, text)
            for word in ("amount", "total", "paid", "price", "KES", "item", "cash", "M-Pesa", "balance"):
                assert word.lower() not in text.lower(), (channel, word)


@pytest.mark.parametrize("channel", channels.CHANNELS)
def test_ac_c10_5_no_preview_carries_amount_items_or_payment_details(channel):
    hostile = {**event("synthetic-recipient", shop_name="Duka la Wanjiku"), **SENSITIVE}
    preview = channels.render(channel, hostile)
    text = f"{preview.title}\n{preview.body}"
    assert "Duka la Wanjiku" in text
    for word in FORBIDDEN_WORDS:
        assert word.lower() not in text.lower(), (channel, word)
    assert not MONEY.search(text), (channel, text)
    # the receipt id, the order link and the recipient are not in a preview either
    for value in (hostile["receipt_id"], hostile["event_id"], hostile["link"], hostile["recipient_user_uuid"]):
        assert value not in text


@pytest.mark.parametrize("channel", channels.CHANNELS)
def test_a_shop_name_cannot_smuggle_a_long_message_into_a_preview(channel):
    name = "Shop " + "KES 9,999.00 paid for 3 items " * 20
    preview = channels.render(channel, event("synthetic-recipient", shop_name=name))
    assert len(preview.title) + len(preview.body) <= 160 + channels.SHOP_NAME_MAX
    assert channels.render(channel, event("x", shop_name="   ")).body.count("a shop") <= 1


def test_what_is_stored_and_what_a_provider_is_handed_are_the_rendered_previews(env):
    db, client = env
    handed = []
    channels.PROVIDERS["push"] = lambda u, preview, ev: handed.append((preview.title, preview.body)) or True
    buyer = user(db, notify_push=True)
    body = event(buyer.id, shop_name="Kiosk Mwangi")
    config = channels.ReceiptChannelSettings(_env_file=None, receipt_channel_push_enabled=True)
    channels.deliver(db, buyer, body, config=config)
    stored = db.query(Notification).filter_by(user_id=buyer.id).one()
    assert (stored.title, stored.body) == tuple(channels.render("in_app", body).__dict__.values())
    assert handed == [tuple(channels.render("push", body).__dict__.values())]
    for text in (stored.title, stored.body, *handed[0]):
        assert not MONEY.search(text)
    # … and the consumer never lets a sensitive field in
    for key, value in SENSITIVE.items():
        assert post(client, {**event(buyer.id), key: value}).status_code == 422, key
