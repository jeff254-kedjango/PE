"""The persistent shop-floor store (tables ``sf_*``): what must survive — and nothing that must not.

NOT here, by design:
  * presence — Redis only, expiring (presence.py). There is no presence history;
  * the BODY of an unopened prompt — Redis only, 10 s (prompts.py). ``sf_prompts`` has no content column: it is the
    minimal audit record without content (OD-35 interim): who prompted whom, in which shop, when, and what became of
    it. A prompt's text reaches PostgreSQL only when the customer OPENS it — as the first message of a conversation;
  * call media, SDP and ICE candidates — never stored; signalling is relayed through Redis and deleted with the
    call (calls.py). ``sf_calls`` is call metadata: no column could hold audio;
  * a phone number or any contact detail — never copied into a shop-floor row;
  * an order or a receipt — a message may carry a REFERENCE (kind + id), resolved through Commerce's own authorised
    order / receipt routes when it is displayed (references.py). Nothing financial is copied, recreated or changed.

Identifiers of people are Weespas user ids; of shops, Commerce shop ids (no foreign key: another service's record).
Row-level security: security.py.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func,
)

from PE.weespas.core.database import Base

CUSTOMER, SHOP, SYSTEM = "customer", "shop", "system"

CONV_OPEN, CONV_ENDED = "open", "ended"

PROMPT_PENDING, PROMPT_OPENED, PROMPT_EXPIRED, PROMPT_DISMISSED = "pending", "opened", "expired", "dismissed"

MSG_TEXT, MSG_IMAGE, MSG_VOICE, MSG_LOCATION, MSG_REFERENCE, MSG_CALL = (
    "text", "image", "voice_note", "location", "reference", "call")
MESSAGE_KINDS = (MSG_TEXT, MSG_IMAGE, MSG_VOICE, MSG_LOCATION, MSG_REFERENCE, MSG_CALL)

ATT_QUARANTINED, ATT_CLEAN, ATT_INFECTED, ATT_SCAN_FAILED = "quarantined", "clean", "infected", "scan_failed"
ATT_IMAGE, ATT_AUDIO = "image", "audio"

CALL_RINGING, CALL_ACCEPTED, CALL_CONNECTED, CALL_ENDED, CALL_MISSED, CALL_DECLINED, CALL_FAILED = (
    "ringing", "accepted", "connected", "ended", "missed", "declined", "failed")
CALL_LIVE = (CALL_RINGING, CALL_ACCEPTED, CALL_CONNECTED)

REF_SHOP_ORDER, REF_SHOP_RECEIPT = "shop_order", "shop_receipt"
REFERENCE_KINDS = (REF_SHOP_ORDER, REF_SHOP_RECEIPT)

VIS_HIDDEN, VIS_PSEUDONYMOUS, VIS_NAMED = "hidden", "pseudonymous", "named"
VISIBILITIES = (VIS_HIDDEN, VIS_PSEUDONYMOUS, VIS_NAMED)

REPORT_REASONS = ("spam", "harassment", "scam", "inappropriate", "other")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _id() -> str:
    return str(uuid.uuid4())


def _in(column: str, values) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class MemberGrant(Base):
    """A shop member's verified access, for the DATABASE (security.py): one row per right, written by the server
    right after Commerce answered "allowed" for this person, this shop and that permission; short-lived; removed
    when Commerce refuses. It carries no authority in the application — every request still asks Commerce."""
    __tablename__ = "sf_member_grants"

    shop_id = Column(String(64), primary_key=True)
    user_id = Column(String, primary_key=True)
    right = Column("right_name", String(8), primary_key=True)      # read | reply | prompt | answer
    verified_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (CheckConstraint(_in("right_name", ("read", "reply", "prompt", "answer")),
                                      name="ck_sf_grant_right"),)


class Conversation(Base):
    """ONE persistent conversation per customer and shop: ended and reopened, it is the same conversation."""
    __tablename__ = "sf_conversations"

    id = Column(String, primary_key=True, default=_id)
    shop_id = Column(String(64), nullable=False, index=True)
    customer_user_id = Column(String, nullable=False, index=True)
    state = Column(String(8), nullable=False, default=CONV_OPEN, server_default=CONV_OPEN)
    ended_by = Column(String(8), nullable=True)                    # customer | shop
    ended_at = Column(DateTime(timezone=True), nullable=True)
    # the shop's published identity when the conversation was last opened (a display snapshot; Commerce is the source)
    shop_name = Column(String(160), nullable=False, default="")
    shop_avatar = Column(String(512), nullable=True)
    shop_development_data = Column(Boolean, nullable=True)         # None: provenance unknown
    last_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    customer_read_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    shop_read_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    customer_delivered_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    shop_delivered_seq = Column(BigInteger, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_message_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("shop_id", "customer_user_id", name="uq_sf_conversation_pair"),
        CheckConstraint(_in("state", (CONV_OPEN, CONV_ENDED)), name="ck_sf_conversation_state"),
    )


class Prompt(Base):
    """The audit record of a quick prompt — WITHOUT its content (there is no body column, on purpose)."""
    __tablename__ = "sf_prompts"

    id = Column(String, primary_key=True, default=_id)
    shop_id = Column(String(64), nullable=False, index=True)
    customer_user_id = Column(String, nullable=False, index=True)
    sender_user_id = Column(String, nullable=False)
    sender_name = Column(String(255), nullable=False, default="")
    sender_role_title = Column(String(64), nullable=False, default="")
    sender_avatar = Column(String(500), nullable=True)
    shop_name = Column(String(160), nullable=False, default="")
    shop_avatar = Column(String(512), nullable=True)
    shop_development_data = Column(Boolean, nullable=True)
    state = Column(String(12), nullable=False, default=PROMPT_PENDING, server_default=PROMPT_PENDING)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    closed_at = Column(DateTime(timezone=True), nullable=True)
    conversation_id = Column(String, nullable=True)

    __table_args__ = (
        CheckConstraint(_in("state", (PROMPT_PENDING, PROMPT_OPENED, PROMPT_EXPIRED, PROMPT_DISMISSED)),
                        name="ck_sf_prompt_state"),
        Index("ix_sf_prompts_customer_state", "customer_user_id", "state"),
    )


class Message(Base):
    __tablename__ = "sf_messages"

    id = Column(String, primary_key=True, default=_id)
    conversation_id = Column(String, ForeignKey("sf_conversations.id", ondelete="CASCADE"), nullable=False)
    shop_id = Column(String(64), nullable=False)
    seq = Column(BigInteger, nullable=False)                        # per conversation, from 1
    sender_kind = Column(String(8), nullable=False)                 # customer | shop | system
    sender_user_id = Column(String, nullable=True)
    # shop-originated: who is speaking, as the customer sees it — name, title in the shop, profile photo
    sender_name = Column(String(255), nullable=True)
    sender_role_title = Column(String(64), nullable=True)
    sender_avatar = Column(String(500), nullable=True)
    kind = Column(String(12), nullable=False, default=MSG_TEXT)
    body = Column(Text, nullable=True)
    attachment_id = Column(String, nullable=True)
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    accuracy_m = Column(Float, nullable=True)
    reference_kind = Column(String(16), nullable=True)
    reference_id = Column(String(64), nullable=True)
    call_id = Column(String, nullable=True)
    from_prompt_id = Column(String, nullable=True)                  # the prompt the customer opened (first message)
    client_id = Column(String(64), nullable=True)                   # the sender's idempotency key
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_sf_message_seq"),
        UniqueConstraint("conversation_id", "sender_user_id", "client_id", name="uq_sf_message_client"),
        CheckConstraint(_in("sender_kind", (CUSTOMER, SHOP, SYSTEM)), name="ck_sf_message_sender"),
        CheckConstraint(_in("kind", MESSAGE_KINDS), name="ck_sf_message_kind"),
    )


class Attachment(Base):
    """An image or a voice note. ``state`` is the gate: only ``clean`` is ever served (attachments.py)."""
    __tablename__ = "sf_attachments"

    id = Column(String, primary_key=True, default=_id)
    conversation_id = Column(String, ForeignKey("sf_conversations.id", ondelete="CASCADE"), nullable=False,
                             index=True)
    shop_id = Column(String(64), nullable=False)
    uploader_user_id = Column(String, nullable=False)
    kind = Column(String(8), nullable=False)                        # image | audio
    content_type = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    duration_ms = Column(Integer, nullable=True)                    # voice note (declared by the recorder)
    state = Column(String(12), nullable=False, default=ATT_QUARANTINED, server_default=ATT_QUARANTINED)
    scanner = Column(String(64), nullable=True)                     # engine that decided
    scan_detail = Column(String(128), nullable=True)                # signature name / failure code — never content
    scanned_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        CheckConstraint(_in("kind", (ATT_IMAGE, ATT_AUDIO)), name="ck_sf_attachment_kind"),
        CheckConstraint(_in("state", (ATT_QUARANTINED, ATT_CLEAN, ATT_INFECTED, ATT_SCAN_FAILED)),
                        name="ck_sf_attachment_state"),
    )


class Call(Base):
    """Call METADATA only: who, when, how it ended. No media, no SDP, no ICE candidate, no recording — no column
    here can hold one (tests/test_shop_floor_calls.py asserts it)."""
    __tablename__ = "sf_calls"

    id = Column(String, primary_key=True, default=_id)
    conversation_id = Column(String, ForeignKey("sf_conversations.id", ondelete="CASCADE"), nullable=False,
                             index=True)
    shop_id = Column(String(64), nullable=False, index=True)
    customer_user_id = Column(String, nullable=False)
    initiated_by = Column(String(8), nullable=False, default=CUSTOMER)
    state = Column(String(12), nullable=False, default=CALL_RINGING, server_default=CALL_RINGING)
    accepted_by_user_id = Column(String, nullable=True)
    accepted_by_name = Column(String(255), nullable=True)
    accepted_by_role_title = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    ring_expires_at = Column(DateTime(timezone=True), nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    connected_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    ended_by = Column(String(8), nullable=True)                     # customer | shop | system
    end_reason = Column(String(24), nullable=True)

    __table_args__ = (
        # OD-37 interim, held by the database too: only a customer starts a call
        CheckConstraint("initiated_by = 'customer'", name="ck_sf_call_customer_initiated"),
        CheckConstraint(_in("state", (CALL_RINGING, CALL_ACCEPTED, CALL_CONNECTED, CALL_ENDED, CALL_MISSED,
                                      CALL_DECLINED, CALL_FAILED)), name="ck_sf_call_state"),
    )


class Block(Base):
    """A block between one customer and one shop, by either side — while it stands: no prompt, no message, no call.
    ``kind = mute`` (a customer's): the shop's prompts are refused and its messages arrive silently."""
    __tablename__ = "sf_blocks"

    shop_id = Column(String(64), primary_key=True)
    customer_user_id = Column(String, primary_key=True)
    blocked_by = Column(String(8), primary_key=True)                # customer | shop
    kind = Column(String(8), primary_key=True, default="block")     # block | mute (a customer's mute of a shop)
    actor_user_id = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (CheckConstraint(_in("blocked_by", (CUSTOMER, SHOP)), name="ck_sf_block_side"),
                      CheckConstraint(_in("kind", ("block", "mute")), name="ck_sf_block_kind"))


class Report(Base):
    __tablename__ = "sf_reports"

    id = Column(String, primary_key=True, default=_id)
    conversation_id = Column(String, nullable=True)
    prompt_id = Column(String, nullable=True)
    message_id = Column(String, nullable=True)
    shop_id = Column(String(64), nullable=False, index=True)
    customer_user_id = Column(String, nullable=False)
    reporter_user_id = Column(String, nullable=False, index=True)
    reporter_side = Column(String(8), nullable=False)               # customer | shop
    reason = Column(String(16), nullable=False)
    note = Column(String(500), nullable=True)
    state = Column(String(8), nullable=False, default="open", server_default="open")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolved_by = Column(String, nullable=True)

    __table_args__ = (
        CheckConstraint(_in("reason", REPORT_REASONS), name="ck_sf_report_reason"),
        CheckConstraint(_in("state", ("open", "resolved")), name="ck_sf_report_state"),
    )


class ErasedFile(Base):
    """The to-do list of account erasure (erasure.py): ids of attachment rows that were deleted with an account and
    whose FILES are still to be removed. Ids only — no personal data. Only the erasure trigger inserts here."""
    __tablename__ = "sf_erased_files"

    attachment_id = Column(String, primary_key=True)
    erased_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())


TABLES = ("sf_member_grants", "sf_conversations", "sf_prompts", "sf_messages",
          "sf_attachments", "sf_calls", "sf_blocks", "sf_reports", "sf_erased_files")
