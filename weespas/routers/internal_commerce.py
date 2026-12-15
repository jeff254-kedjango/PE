"""The Weespas consumer of Commerce's ``commerce.receipt.issued`` (Commerce M10 / WP-C10; integration contract
IC-6): POST /internal/commerce/receipt-issued.

Commerce's receipt outbox (commerce/services/receipt_outbox.py) calls it once per event — and again after any
failure, so it must be safe to call any number of times: the inbox notification is filed ONCE per event id
(services/receipt_channels.py) and a repeated delivery is answered ``duplicate``.

Trust boundary (the pattern of routers/internal_auth.py):
  * the caller authenticates with COMMERCE's own service secret (X-Service-Secret = COMMERCE_INTROSPECTION_SECRET —
    the credential that identifies the Commerce service to Weespas), compared in constant time. InSAR's or the
    twin's secret is refused: only Commerce files receipt notices. No secret configured → 503 (fail closed);
  * not under /api/v1: the gateway does not route /internal/ from the internet;
  * the event is CLOSED (extra fields are refused, 422): who, which receipt, the shop's name, when, where the app
    opens it. An event carrying an amount, items or a payment detail is not accepted — what Weespas never receives
    it cannot put in a preview;
  * ``link`` is a relative in-app path (never an external URL).

Answer: 200 {"event_id", "channels": [{"channel", "status"[, "failure_code"]} …]} — one entry for EVERY channel
(in_app, push, sms, whatsapp), which Commerce records as the attempt's per-channel status. An unknown recipient is
an ``in_app`` failure (``recipient-unknown``), not an error: Commerce records it and retries within its bound.
"""
from __future__ import annotations

import hmac
import logging
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.user import User
from PE.weespas.services import receipt_channels as channels

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/commerce", tags=["internal-commerce"])

_LINK = re.compile(r"^/[A-Za-z0-9/_\-]{0,200}$")


class ReceiptIssued(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: str = Field(pattern="^commerce\\.receipt\\.issued$")
    event_id: str = Field(min_length=3, max_length=64, pattern="^[A-Za-z0-9_:\\-]+$")
    receipt_kind: str = Field(pattern="^(shop_order|order)$")
    receipt_id: str = Field(min_length=1, max_length=64, pattern="^[A-Za-z0-9\\-]+$")
    recipient_user_uuid: str = Field(min_length=1, max_length=64)
    shop_name: str = Field(default="", max_length=255)
    issued_at: datetime
    link: Optional[str] = Field(default=None, max_length=201)

    @field_validator("link")
    @classmethod
    def _relative(cls, value):
        if value is not None and (not _LINK.fullmatch(value) or "//" in value):
            raise ValueError("link is a relative in-app path")
        return value


def require_commerce_service(x_service_secret: Optional[str] = Header(default=None)) -> None:
    """Commerce, by its own secret. 503 unset (fail closed), 401 otherwise."""
    expected = settings.commerce_introspection_secret
    if not expected:
        raise HTTPException(status_code=503, detail="Receipt consumer not configured")
    if not x_service_secret or not hmac.compare_digest(expected.encode(), x_service_secret.encode()):
        raise HTTPException(status_code=401, detail="Invalid service credentials")


@router.post("/receipt-issued", dependencies=[Depends(require_commerce_service)])
def receipt_issued(event: ReceiptIssued, db: Session = Depends(get_db)) -> dict:
    if event.event_id != f"{event.receipt_kind}:{event.receipt_id}":
        raise HTTPException(status_code=422, detail="event_id is <receipt_kind>:<receipt_id>")
    user = db.query(User).filter(User.id == event.recipient_user_uuid, User.is_active.is_(True)).first()
    if user is None:
        logger.warning("commerce.receipt_issued recipient unknown event=%s", event.event_id)
        return {"event_id": event.event_id, "channels": [
            channels.ChannelResult(channels.IN_APP, channels.FAILED, "recipient-unknown").as_dict(),
            *(channels.ChannelResult(c, channels.NOT_ATTEMPTED).as_dict() for c in channels.EXTERNAL)]}
    results = channels.deliver(db, user, event.model_dump(mode="json"))
    logger.info("commerce.receipt_issued event=%s %s", event.event_id,
                " ".join(f"{r.channel}={r.status}" for r in results))
    return {"event_id": event.event_id, "channels": [r.as_dict() for r in results]}
