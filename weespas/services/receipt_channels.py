"""Receipt notifications (Commerce M10 / WP-C10; integration contracts IC-6 and IC-7): what Weespas does with a
``commerce.receipt.issued`` event.

Weespas owns the customer's account, the inbox and the channel credentials; Commerce owns the sale and the receipt.
Commerce sends an event that says WHO the receipt is for, WHICH receipt, the shop's name, when, and where the app
opens it — and nothing about the amount, the items or the payment (routers/internal_commerce.py refuses an event
that carries anything else).

  IN-APP (always). ONE inbox notification per event: its id is derived from the event id, so a repeated or
  concurrent delivery of the same event cannot create a second one — it is answered ``duplicate``. This is what
  makes Commerce's at-least-once outbox exactly-once for the customer.

  EXTERNAL CHANNELS behind ONE interface (``ChannelAdapter``): FCM push, SMS, WhatsApp Business. In force
  (owner-decision register OD-33, "proceeds meanwhile": in-app always; others off):
    * each is DISABLED BY CONFIGURATION (RECEIPT_CHANNEL_PUSH_ENABLED / _SMS_ENABLED / _WHATSAPP_ENABLED, all false)
      — a disabled channel is answered ``disabled`` and its provider is never called;
    * each requires the customer's RECORDED consent / preference (``ConsentSource``). The only preference recorded
      today is ``users.notify_push`` (default false) — it is what the push channel reads. NO receipt consent is
      recorded for SMS or WhatsApp (``notify_inquiries_sms`` is consent to inquiry alerts, not to receipts), so
      those two answer ``no_consent`` for everybody until a consent record exists (a schema addition that waits
      for OD-33: nothing is assumed, nothing is inferred from a phone number being on file);
    * NO PROVIDER IS WIRED: there is no FCM, SMS-receipt or WhatsApp client here, no credential, no device-token
      store. ``PROVIDERS`` is empty; an enabled channel without a provider answers ``failed`` /
      ``provider-not-configured``. The adapters are exercised with FAKE providers only (tests).
  PRECEDENCE / FALLBACK (OD-33, OPEN). No policy is invented: with more than one external channel enabled and no
  RECEIPT_CHANNEL_MODE chosen, NONE of them is attempted (``not_attempted``). The two options of the register are
  both implemented and neither is in force: ``first_success`` (the channels in the configured order, stopping at
  the first that delivers — option (a)) and ``all`` (every enabled, consented channel — option (b)).

PREVIEWS. Every template below is rendered from the shop's name ALONE: a notification title, body, push text or SMS
never carries an amount, an item or a payment detail (AC-C10-5; tests/test_preview_disclosure.py renders every
template of every channel). The receipt itself is read in the app, signed in.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Protocol

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.models.notification import Notification
from PE.weespas.models.user import User

logger = logging.getLogger(__name__)

EVENT_RECEIPT_ISSUED = "commerce.receipt.issued"
KIND_COMMERCE_RECEIPT = "commerce_receipt"            # notifications.kind (extensible: no migration)
IN_APP, PUSH, SMS, WHATSAPP = "in_app", "push", "sms", "whatsapp"
EXTERNAL = (PUSH, SMS, WHATSAPP)                      # the agreement's recommended order (plan 15 §8 item 5)
CHANNELS = (IN_APP,) + EXTERNAL
DELIVERED, DUPLICATE, FAILED, DISABLED, NO_CONSENT, NOT_ATTEMPTED = (
    "delivered", "duplicate", "failed", "disabled", "no_consent", "not_attempted")
MODE_FIRST_SUCCESS, MODE_ALL = "first_success", "all"
_NAMESPACE = uuid.UUID("6f1c7c1e-5a0d-5c3a-9b63-0c0ffee0c10a")
SHOP_NAME_MAX = 60


class ReceiptChannelSettings(BaseSettings):
    """The switches of the external receipt channels — all OFF. No credential and no policy value lives here."""
    receipt_channel_push_enabled: bool = False
    receipt_channel_sms_enabled: bool = False
    receipt_channel_whatsapp_enabled: bool = False
    # OD-33: "" (undecided) | first_success | all — and, for first_success, the order to try them in.
    receipt_channel_mode: str = ""
    receipt_channel_order: str = ""
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def enabled(self, channel: str) -> bool:
        return bool(getattr(self, f"receipt_channel_{channel}_enabled", False))

    def order(self) -> tuple[str, ...]:
        chosen = tuple(c.strip() for c in self.receipt_channel_order.split(",") if c.strip())
        return chosen if chosen and all(c in EXTERNAL for c in chosen) and len(set(chosen)) == len(chosen) else EXTERNAL


channel_settings = ReceiptChannelSettings()


# ----------------------------- previews: the shop's name, nothing else -----------------------------

@dataclass(frozen=True)
class Preview:
    title: str
    body: str


# {channel: (title template, body template)} — the ONLY texts a receipt notification can carry.
TEMPLATES: Mapping[str, tuple[str, str]] = {
    IN_APP: ("Your receipt from {shop}", "Your receipt is ready. Open it in your Weespas account."),
    PUSH: ("Receipt from {shop}", "Your receipt is ready in Weespas."),
    SMS: ("", "Weespas: your receipt from {shop} is ready. Sign in to Weespas to view it."),
    WHATSAPP: ("", "Your receipt from {shop} is ready. Open Weespas to view it."),
}
TEMPLATE_FIELDS = frozenset({"shop"})                 # what a template may interpolate


def _shop(name: str) -> str:
    name = " ".join(str(name or "").split())[:SHOP_NAME_MAX]
    return name or "a shop"


def render(channel: str, event: Mapping) -> Preview:
    """The preview of ``event`` for ``channel``. Reads ``shop_name`` and nothing else of the event."""
    title, body = TEMPLATES[channel]
    shop = _shop(event.get("shop_name", ""))
    return Preview(title=title.format(shop=shop), body=body.format(shop=shop))


# ----------------------------- consent -----------------------------

class ConsentSource(Protocol):
    def allows(self, user: User, channel: str) -> bool: ...


class RecordedConsent:
    """The customer's RECORDED preference — never an inference. Push: ``users.notify_push``. SMS / WhatsApp: no
    receipt consent is recorded anywhere, so nobody has given it."""

    def allows(self, user: User, channel: str) -> bool:
        if channel == PUSH:
            return bool(getattr(user, "notify_push", False))
        return False


# ----------------------------- the channels -----------------------------

@dataclass(frozen=True)
class ChannelResult:
    channel: str
    status: str
    failure_code: Optional[str] = None

    def as_dict(self) -> dict:
        out = {"channel": self.channel, "status": self.status}
        if self.failure_code:
            out["failure_code"] = self.failure_code
        return out


class ChannelAdapter(Protocol):
    channel: str

    def send(self, db: Session, user: User, preview: Preview, event: Mapping) -> ChannelResult: ...


def notification_id(event_id: str) -> str:
    """The inbox row of an event — derived, so the same event can never file two."""
    return str(uuid.uuid5(_NAMESPACE, f"{EVENT_RECEIPT_ISSUED}:{event_id}"))


class InAppAdapter:
    """The durable receipt notice in the customer's inbox. Idempotent on the event id (the primary key)."""
    channel = IN_APP

    def send(self, db: Session, user: User, preview: Preview, event: Mapping) -> ChannelResult:
        nid = notification_id(event["event_id"])
        if db.query(Notification.id).filter(Notification.id == nid).first() is not None:
            return ChannelResult(IN_APP, DUPLICATE)
        db.add(Notification(id=nid, user_id=user.id, kind=KIND_COMMERCE_RECEIPT, title=preview.title[:160],
                            body=preview.body, link=event.get("link")))
        try:
            db.commit()
        except IntegrityError:                            # a concurrent delivery of the same event filed it
            db.rollback()
            return ChannelResult(IN_APP, DUPLICATE)
        return ChannelResult(IN_APP, DELIVERED)


# A provider: (user, preview, event) -> True when the message was handed over. NONE is registered: no FCM, SMS-
# receipt or WhatsApp client exists in this repository. Tests register fakes.
Provider = Callable[[User, Preview, Mapping], bool]
PROVIDERS: dict[str, Provider] = {}


class ProviderAdapter:
    """An external channel: the provider registered for it, called only when the channel is enabled and the
    customer consented. A provider error is a failed attempt — never an exception for the caller, and never a
    message text or a credential in a log."""

    def __init__(self, channel: str):
        self.channel = channel

    def send(self, db: Session, user: User, preview: Preview, event: Mapping) -> ChannelResult:
        provider = PROVIDERS.get(self.channel)
        if provider is None:
            return ChannelResult(self.channel, FAILED, "provider-not-configured")
        try:
            handed_over = provider(user, preview, event)
        except Exception as exc:                          # noqa: BLE001
            logger.error("receipt_channel.provider_error channel=%s type=%s", self.channel, type(exc).__name__)
            return ChannelResult(self.channel, FAILED, "provider-error")
        return ChannelResult(self.channel, DELIVERED) if handed_over else ChannelResult(self.channel, FAILED,
                                                                                        "provider-refused")


ADAPTERS: dict[str, ChannelAdapter] = {IN_APP: InAppAdapter(), **{c: ProviderAdapter(c) for c in EXTERNAL}}


def deliver(db: Session, user: User, event: Mapping, *, config: Optional[ReceiptChannelSettings] = None,
            consent: Optional[ConsentSource] = None) -> list[ChannelResult]:
    """File the inbox notification (always, once), then the external channels as far as configuration, consent and
    the precedence rule allow. EVERY channel gets a status."""
    config, consent = config or channel_settings, consent or RecordedConsent()
    results = {IN_APP: ADAPTERS[IN_APP].send(db, user, render(IN_APP, event), event)}
    if results[IN_APP].status == DUPLICATE:
        # the event was delivered before: its external channels were handled then — never twice
        return [results[IN_APP]] + [ChannelResult(c, NOT_ATTEMPTED) for c in EXTERNAL]
    enabled = [c for c in config.order() if config.enabled(c)]
    mode = (config.receipt_channel_mode or "").strip().lower()
    undecided = len(enabled) > 1 and mode not in (MODE_FIRST_SUCCESS, MODE_ALL)
    delivered_one = False
    for channel in config.order():
        if not config.enabled(channel):
            results[channel] = ChannelResult(channel, DISABLED)
        elif not consent.allows(user, channel):
            results[channel] = ChannelResult(channel, NO_CONSENT)
        elif undecided or (mode == MODE_FIRST_SUCCESS and delivered_one):
            results[channel] = ChannelResult(channel, NOT_ATTEMPTED)
        else:
            results[channel] = ADAPTERS[channel].send(db, user, render(channel, event), event)
            delivered_one = delivered_one or results[channel].status == DELIVERED
    return [results[IN_APP]] + [results[c] for c in EXTERNAL]
