"""The receipt outbox (M10 / WP-C10, F-33, F-37; integration contract IC-6 ``commerce.receipt.issued``).

TRANSACTIONAL. ``enqueue_*`` adds ONE event row to the transaction that writes the receipt — for a shop order the
same transaction as its payment and settlement records (services/financial_records.py), for a legacy order the
settlement transaction (services/receipts.py). The sale, its receipt and the promise to tell the customer commit
together or not at all: there is no committed receipt without its event, and no event of a sale that rolled back.
The event id is derived from the receipt (``<kind>:<receipt id>``), so a receipt cannot have two events.

DELIVERY — at least once, made exactly-once by the consumer. A dispatcher (this module's loop: a standalone process,
like the expiry sweeper — no delivery depends on a browser session or on a staff action) hands each undelivered
event to Weespas, which OWNS the customer's inbox and the channel credentials: ``POST /internal/commerce/
receipt-issued``, authenticated service to service with Commerce's own secret (the existing X-Service-Secret
pattern of the session authority). Weespas files ONE inbox notification per event id — a repeated delivery is
answered ``duplicate`` and files nothing — runs whatever external channels are enabled, and answers with the status
of every channel. Commerce records them: one ``receipt_delivery_attempts`` row per channel per attempt, with a
failure code when it failed. An attempt that reached nobody is a ``transport`` row. Both tables are append-only: the
delivery state of an event is DERIVED (``state``), never a column somebody could set.

  delivered   an attempt reports the in-app channel ``delivered`` or ``duplicate`` — the durable receipt notice is in
              the customer's inbox. The event is done; external channels are never retried on their own.
  pending     not delivered, attempts left: retried after a backoff.
  failed      not delivered after ``receipt_outbox_max_attempts`` attempts: left for an operator (it is never
              deleted; ``python -m PE.commerce.services.receipt_outbox --status`` counts them).

OD-33 (OPEN: channel precedence, retry counts and windows, fallback, cost ceilings). In force: IN-APP ALWAYS, every
other channel OFF (they are Weespas's, disabled by configuration, and need the customer's recorded consent). The
retry bound and backoff here are ENGINEERING DEFAULTS (core/config.py) for the in-app channel only — not a channel
policy.

WHAT AN EVENT CARRIES: who the receipt is for, which receipt, the shop's name, when, and where the app opens it. NOT
the amount, the items or anything about the payment — a notification preview must not disclose them (AC-C10-5), and
what is not sent cannot leak.

Identity: the dispatcher is a cross-shop job. It runs on the background-job credential (purpose ``sweeper`` →
``commerce_sweeper``), whose policies let it read the outbox and append attempts — nothing else of these tables
(core/rls_financial.py) — and it records its purpose when it acted.
"""
from __future__ import annotations

import json
import logging
import signal
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional, Protocol

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.config import settings
from PE.commerce.core.database import SessionLocal, utcnow  # noqa: F401  (SessionLocal: tenancy's dev fallback)
from PE.commerce.models.finance import (
    ATTEMPT_DELIVERED, ATTEMPT_DUPLICATE, ATTEMPT_FAILED, ATTEMPT_STATUSES, CHANNEL_IN_APP, CHANNEL_TRANSPORT,
    CHANNELS, EVENT_RECEIPT_ISSUED, RECEIPT_KIND_ORDER, RECEIPT_KIND_SHOP_ORDER, ReceiptDeliveryAttempt,
    ReceiptOutbox,
)

logger = logging.getLogger(__name__)

STATE_PENDING, STATE_DELIVERED, STATE_FAILED = "pending", "delivered", "failed"
DONE = (ATTEMPT_DELIVERED, ATTEMPT_DUPLICATE)
CONSUMER_PATH = "/internal/commerce/receipt-issued"
_ADVISORY_LOCK_KEY = 0x0C0FFEE5E55E0002           # distinct from the expiry sweep's


def event_id(receipt_kind: str, receipt_id: str) -> str:
    return f"{receipt_kind}:{receipt_id}"


# ----------------------------- enqueue (in the receipt's transaction) -----------------------------

def _enqueue(db: Session, *, receipt_kind: str, receipt_id: str, recipient_user_uuid: str, shop_name: str,
             issued_at: datetime, link: str) -> ReceiptOutbox:
    eid = event_id(receipt_kind, receipt_id)
    existing = db.query(ReceiptOutbox).filter(ReceiptOutbox.id == eid).one_or_none()
    if existing is not None:
        return existing
    payload = {"event": EVENT_RECEIPT_ISSUED, "event_id": eid, "receipt_kind": receipt_kind,
               "receipt_id": receipt_id, "recipient_user_uuid": recipient_user_uuid,
               "shop_name": (shop_name or "")[:120], "issued_at": issued_at.isoformat(), "link": link}
    row = ReceiptOutbox(id=eid, event_type=EVENT_RECEIPT_ISSUED, receipt_kind=receipt_kind, receipt_id=receipt_id,
                        recipient_user_uuid=recipient_user_uuid, payload=json.dumps(payload, sort_keys=True),
                        created_at=utcnow())
    db.add(row)
    db.flush()
    return row


def enqueue_shop_receipt(db: Session, receipt) -> ReceiptOutbox:
    return _enqueue(db, receipt_kind=RECEIPT_KIND_SHOP_ORDER, receipt_id=str(receipt.id),
                    recipient_user_uuid=receipt.buyer_uuid, shop_name=receipt.shop_name,
                    issued_at=receipt.issued_at, link=f"/trade/orders/{receipt.shop_order_id}")


def enqueue_order_receipt(db: Session, receipt) -> ReceiptOutbox:
    """The receipt of a legacy single-listing order (models/receipt.py), from its settlement transaction."""
    from PE.commerce.models.seller import Seller
    name = db.query(Seller.display_name).filter(Seller.id == receipt.seller_id).scalar()
    return _enqueue(db, receipt_kind=RECEIPT_KIND_ORDER, receipt_id=str(receipt.id),
                    recipient_user_uuid=receipt.buyer_uuid, shop_name=name or "",
                    issued_at=receipt.issued_at or utcnow(), link="/trade")


# ----------------------------- the derived delivery state -----------------------------

def attempts_of(db: Session, outbox_id: str) -> list[ReceiptDeliveryAttempt]:
    return db.query(ReceiptDeliveryAttempt).filter(ReceiptDeliveryAttempt.outbox_id == outbox_id).order_by(
        ReceiptDeliveryAttempt.attempt, ReceiptDeliveryAttempt.channel).all()


def state(rows: list[ReceiptDeliveryAttempt], max_attempts: Optional[int] = None) -> str:
    if any(a.channel == CHANNEL_IN_APP and a.status in DONE for a in rows):
        return STATE_DELIVERED
    made = len({a.attempt for a in rows})
    return STATE_FAILED if made >= (max_attempts or settings.receipt_outbox_max_attempts) else STATE_PENDING


def status_of_receipt(db: Session, receipt_kind: str, receipt_id: str) -> Optional[dict]:
    """The delivery record of a receipt: its state, how many attempts, and every channel's latest status."""
    eid = event_id(receipt_kind, receipt_id)
    if db.query(ReceiptOutbox.id).filter(ReceiptOutbox.id == eid).first() is None:
        return None
    rows = attempts_of(db, eid)
    latest: dict[str, ReceiptDeliveryAttempt] = {}
    for a in rows:
        latest[a.channel] = a
    return {"event_id": eid, "state": state(rows), "attempts": len({a.attempt for a in rows}),
            "channels": [{"channel": a.channel, "status": a.status, "failure_code": a.failure_code,
                          "attempt": int(a.attempt), "at": a.attempted_at} for a in latest.values()]}


# ----------------------------- the transport (Commerce → Weespas) -----------------------------

@dataclass
class DeliveryResult:
    """What one delivery call came back with. ``ok`` False: nobody was reached (``failure_code`` says how)."""
    ok: bool
    channels: list = field(default_factory=list)          # [(channel, status, failure_code | None)]
    failure_code: Optional[str] = None


class Transport(Protocol):
    def deliver(self, event: dict) -> DeliveryResult: ...


def parse_answer(body) -> DeliveryResult:
    """The consumer's answer → DeliveryResult. Anything that is not the contract is a failed delivery."""
    try:
        channels = []
        for item in body["channels"]:
            channel, status = item["channel"], item["status"]
            if channel not in CHANNELS:
                return DeliveryResult(False, failure_code="answer-invalid")
            if status not in ATTEMPT_STATUSES:
                channel_status, code = ATTEMPT_FAILED, "status-unknown"
            else:
                channel_status = status
                code = (str(item.get("failure_code") or "failed")[:60]) if status == ATTEMPT_FAILED else None
            channels.append((channel, channel_status, code))
    except (KeyError, TypeError):
        return DeliveryResult(False, failure_code="answer-invalid")
    if not any(c == CHANNEL_IN_APP for c, _s, _f in channels):
        return DeliveryResult(False, failure_code="answer-invalid")
    return DeliveryResult(True, channels=channels)


class WeespasTransport:
    """POST the event to the Weespas consumer with Commerce's own service secret. Never raises.

    ``client``: the ``httpx.Client`` to send with (None: a one-off ``httpx.post``). The cross-service test
    (tests/test_receipt_integration_weespas.py) passes one whose transport is the REAL Weespas application in-process,
    behind a fault injector — the code path, the URL, the header and the answer handling are this class's own."""

    def __init__(self, client: Optional[httpx.Client] = None):
        self._client = client

    def deliver(self, event: dict) -> DeliveryResult:
        secret = settings.weespas_introspection_secret
        if not secret:
            return DeliveryResult(False, failure_code="not-configured")
        base = (settings.weespas_authority_url or settings.weespas_url or "").rstrip("/")
        post = self._client.post if self._client is not None else httpx.post
        try:
            r = post(base + CONSUMER_PATH, json=event, headers={"X-Service-Secret": secret},
                     timeout=settings.receipt_events_timeout_s)
        except httpx.TimeoutException:
            return DeliveryResult(False, failure_code="timeout")
        except httpx.HTTPError:
            return DeliveryResult(False, failure_code="unreachable")
        if r.status_code != 200:
            return DeliveryResult(False, failure_code=f"http-{r.status_code}")
        try:
            return parse_answer(r.json())
        except ValueError:
            return DeliveryResult(False, failure_code="answer-invalid")


_TRANSPORT: Optional[Transport] = None                    # tests install a fake; None = the Weespas transport


def get_transport() -> Transport:
    return _TRANSPORT if _TRANSPORT is not None else WeespasTransport()


def set_transport(transport: Optional[Transport]) -> Optional[Transport]:
    global _TRANSPORT
    previous, _TRANSPORT = _TRANSPORT, transport
    return previous


# ----------------------------- the dispatcher -----------------------------

def backoff(attempts_made: int) -> timedelta:
    """How long after attempt ``attempts_made`` the next one may run (engineering default: doubling, capped)."""
    seconds = settings.receipt_outbox_backoff_seconds * (2 ** max(0, attempts_made - 1))
    return timedelta(seconds=min(seconds, settings.receipt_outbox_backoff_max_seconds))


def _aware(value: datetime) -> datetime:
    from datetime import timezone
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def due(db: Session, now: datetime, limit: int) -> list[tuple[ReceiptOutbox, int]]:
    """[(event, attempts made)] of the events that are not delivered, have attempts left and whose backoff is over —
    oldest first."""
    A = ReceiptDeliveryAttempt
    delivered = select(A.id).where(A.outbox_id == ReceiptOutbox.id, A.channel == CHANNEL_IN_APP,
                                   A.status.in_(DONE)).exists()
    made = select(func.count(func.distinct(A.attempt))).where(A.outbox_id == ReceiptOutbox.id).scalar_subquery()
    last = select(func.max(A.attempted_at)).where(A.outbox_id == ReceiptOutbox.id).scalar_subquery()
    rows = db.execute(select(ReceiptOutbox, made, last).where(~delivered, made < settings.receipt_outbox_max_attempts)
                      .order_by(ReceiptOutbox.created_at, ReceiptOutbox.id).limit(limit * 4)).all()
    out = []
    for event, n, last_at in rows:
        if n and last_at is not None and _aware(last_at) + backoff(int(n)) > now:
            continue
        out.append((event, int(n)))
        if len(out) >= limit:
            break
    return out


def _record(db: Session, event: ReceiptOutbox, attempt: int, result: DeliveryResult, now: datetime) -> bool:
    """Append the rows of one attempt (every channel has a status; a failure has its code). False: another
    dispatcher recorded this attempt first — nothing was written."""
    rows = result.channels if result.ok else [(CHANNEL_TRANSPORT, ATTEMPT_FAILED, result.failure_code or "failed")]
    for channel, status, code in rows:
        db.add(ReceiptDeliveryAttempt(outbox_id=event.id, attempt=attempt, channel=channel, status=status,
                                      failure_code=code, attempted_at=now))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def dispatch_once(db: Session, *, transport: Optional[Transport] = None, now: Optional[datetime] = None,
                  limit: Optional[int] = None) -> dict:
    """One pass over the due events. Returns counts. Never raises for a delivery failure: it is a recorded attempt."""
    transport = transport or get_transport()
    now = now or utcnow()
    counts = {"due": 0, "delivered": 0, "failed_attempts": 0, "exhausted": 0}
    for event, made in due(db, now, limit or settings.receipt_outbox_batch):
        counts["due"] += 1
        try:
            result = transport.deliver(json.loads(event.payload))
        except Exception as exc:                          # noqa: BLE001 - a transport must not kill the pass
            logger.error("receipt_outbox.transport_error type=%s", type(exc).__name__)
            result = DeliveryResult(False, failure_code="transport-error")
        if not _record(db, event, made + 1, result, now):
            continue
        if result.ok and any(c == CHANNEL_IN_APP and s in DONE for c, s, _f in result.channels):
            counts["delivered"] += 1
        else:
            counts["failed_attempts"] += 1
            if made + 1 >= settings.receipt_outbox_max_attempts:
                counts["exhausted"] += 1
                logger.error("receipt_outbox.exhausted event=%s attempts=%d", event.id, made + 1)
    return counts


def backlog(db: Session) -> dict:
    """{pending, delivered, failed} over every event (operator status)."""
    out = {STATE_PENDING: 0, STATE_DELIVERED: 0, STATE_FAILED: 0}
    for (eid,) in db.query(ReceiptOutbox.id).all():
        out[state(attempts_of(db, eid))] += 1
    return out


def _try_lock(db: Session) -> bool:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return True
    return bool(db.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY}).scalar())


def _unlock(db: Session) -> None:
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})


def _tick() -> dict:
    """One self-contained pass on the dispatcher's own session and database role. Errors are logged, never raised."""
    try:
        with tenancy.purpose_session("sweeper", record=False) as db:
            try:
                if not _try_lock(db):
                    return {}
                try:
                    counts = dispatch_once(db)
                finally:
                    _unlock(db)
                if counts["due"]:
                    logger.info("receipt outbox: %s", counts)
                    if tenancy.purpose_of(db) == "sweeper":
                        tenancy.record_purpose(db, "sweeper", "receipt_outbox.dispatch", counts)
                return counts
            except Exception:                             # noqa: BLE001
                logger.exception("receipt outbox tick failed; will retry next interval")
                try:
                    db.rollback()
                except Exception:                         # noqa: BLE001  # pragma: no cover
                    logger.warning("receipt outbox: rollback after a failed tick failed", exc_info=True)
                return {}
    except tenancy.PurposeUnavailable as exc:
        logger.error("receipt outbox refused: %s", exc)
        return {}


def run_forever(interval_seconds: Optional[int] = None) -> None:        # pragma: no cover - process loop
    interval = interval_seconds or settings.receipt_outbox_interval_seconds
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    if not settings.receipt_outbox_enabled:
        logger.warning("receipt outbox dispatcher started but RECEIPT_OUTBOX_ENABLED is false — idling")
        stop.wait()
        return
    logger.info("receipt outbox dispatcher started (interval=%ds, max attempts=%d)", interval,
                settings.receipt_outbox_max_attempts)
    while not stop.is_set():
        _tick()
        stop.wait(interval)


def main(argv=None) -> int:                               # pragma: no cover - process entrypoint
    import argparse
    ap = argparse.ArgumentParser(prog="python -m PE.commerce.services.receipt_outbox", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true", help="one pass, then exit")
    ap.add_argument("--status", action="store_true", help="print the backlog counts, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.status:
        with tenancy.purpose_session("sweeper", record=False) as db:
            print(json.dumps(backlog(db)))
        return 0
    if a.once:
        print(json.dumps(_tick()))
        return 0
    run_forever()
    return 0


if __name__ == "__main__":                                # pragma: no cover
    import sys
    sys.exit(main())
