"""The shop floor's rules: presence, quick prompts, conversations, customer controls, calls, references.

Every function takes the request's database session (already bound to the signed-in user's database principal —
routers/shopfloor.py) and the signed-in ``User``. A shop member's authority is asked of Commerce inside the function
that needs it (authority.verify) — reads may reuse a 3-second answer, actions never do.

Refusals are ``Problem(status, code)``: a fixed word, never a sentence that could carry content.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.models.user import User
from PE.weespas.shopfloor import authority as auth
from PE.weespas.shopfloor import config as cfg
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor import store

logger = logging.getLogger(__name__)

CUSTOMER, SHOP = m.CUSTOMER, m.SHOP


class Problem(Exception):
    def __init__(self, status: int, code: str, **extra):
        super().__init__(code)
        self.status, self.code, self.extra = status, code, extra


def _denied(exc: auth.Denied) -> Problem:
    if exc.unavailable:
        return Problem(503, "shop-authority-unavailable")
    if exc.reason in (auth.NOT_MEMBER, auth.NOT_FOUND):
        return Problem(404, "not-found")                 # another shop's member and a stranger look the same
    if exc.reason == auth.NO_SESSION:
        return Problem(401, "session-not-bound")
    return Problem(403, "permission-denied")


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _iso(value: Optional[datetime]) -> Optional[str]:
    value = _aware(value)
    return value.isoformat() if value else None


def require(db: Session, user: User, shop_id: str, capability: str) -> auth.Authority:
    """The member's authority for ``capability`` in ``shop_id`` — or the Problem. The database grant change of a
    refusal is committed (the access closes whatever else the request did)."""
    try:
        return auth.verify(db, user, shop_id, capability)
    except auth.Denied as exc:
        if not exc.unavailable:
            db.commit()
        raise _denied(exc) from None


def allowed(db: Session, user: User, shop_id: str, capability: str) -> Optional[auth.Authority]:
    try:
        return auth.verify(db, user, shop_id, capability)
    except auth.Denied as exc:
        if exc.unavailable:
            raise _denied(exc) from None
        return None


@dataclass
class Ctx:
    """Who is acting in a conversation: its customer, or a member of its shop (with the read authority)."""
    side: str
    user: User
    conversation: m.Conversation
    authority: Optional[auth.Authority] = None


def customer_ctx(db: Session, user: User, conversation_id: str) -> Ctx:
    conv = db.query(m.Conversation).filter(m.Conversation.id == conversation_id,
                                           m.Conversation.customer_user_id == str(user.id)).first()
    if conv is None:
        raise Problem(404, "not-found")
    return Ctx(CUSTOMER, user, conv)


def member_ctx(db: Session, user: User, shop_id: str, conversation_id: str) -> Ctx:
    authority = require(db, user, shop_id, auth.CONVERSATIONS)
    conv = db.query(m.Conversation).filter(m.Conversation.id == conversation_id,
                                           m.Conversation.shop_id == str(shop_id)).first()
    if conv is None:
        raise Problem(404, "not-found")
    return Ctx(SHOP, user, conv, authority)


# ----------------------------- customer settings -----------------------------

def settings_of(user: User) -> dict:
    return {"presence_visibility": user.shop_presence_visibility or m.VIS_PSEUDONYMOUS,
            "share_phone_with_shops": bool(user.share_phone_with_shops),
            "defaults": {"presence_visibility": m.VIS_PSEUDONYMOUS, "share_phone_with_shops": False},
            "status": "interim defaults — Owner decisions OD-36 / OD-25 are open"}


def update_settings(db: Session, user: User, *, presence_visibility: Optional[str],
                    share_phone_with_shops: Optional[bool]) -> dict:
    if presence_visibility is not None:
        if presence_visibility not in m.VISIBILITIES:
            raise Problem(422, "visibility-unknown")
        user.shop_presence_visibility = presence_visibility
        if presence_visibility == m.VIS_HIDDEN:
            store.presence_leave_all(str(user.id))       # hidden takes effect now, not at the next heartbeat
    if share_phone_with_shops is not None:
        user.share_phone_with_shops = bool(share_phone_with_shops)
    db.commit()
    return settings_of(user)


# ----------------------------- blocks -----------------------------

def _blocks(db: Session, shop_id: str, customer_user_id: str) -> set[tuple[str, str]]:
    rows = db.query(m.Block.blocked_by, m.Block.kind).filter(
        m.Block.shop_id == str(shop_id), m.Block.customer_user_id == str(customer_user_id)).all()
    return {(by, kind) for by, kind in rows}


def _blocked(blocks: set) -> bool:
    return (CUSTOMER, "block") in blocks or (SHOP, "block") in blocks


def _muted(blocks: set) -> bool:
    return (CUSTOMER, "mute") in blocks


# ----------------------------- presence -----------------------------

def heartbeat(db: Session, user: User, shop_id: str) -> dict:
    """The customer's open shop page says "I am here". The ONLY way onto a shop floor; it lapses by itself."""
    try:
        shop = auth.shop_context(user, shop_id)
    except auth.Denied as exc:
        raise _denied(exc) from None
    visibility = user.shop_presence_visibility or m.VIS_PSEUDONYMOUS
    uid = str(user.id)
    visible = visibility != m.VIS_HIDDEN and not _blocked(_blocks(db, shop_id, uid))
    if not visible:
        store.presence_leave(shop_id, uid)
    else:
        named = visibility == m.VIS_NAMED
        store.presence_touch(shop_id, uid, {
            "v": visibility, "name": user.name if named else None, "avatar": user.avatar if named else None})
    return {"shop": shop.as_dict(), "visible_to_shop": visible, "presence_visibility": visibility,
            "heartbeat_every_s": max(5, cfg.presence_ttl_s() // 3), "expires_in_s": cfg.presence_ttl_s()}


def leave(user: User, shop_id: str) -> None:
    store.presence_leave(str(shop_id), str(user.id))


def _customer_view(shop_id: str, customer_user_id: str, *, snapshot: Optional[dict] = None,
                   customer: Optional[User] = None, profile_allowed: bool) -> dict:
    """How ONE shop's member sees a customer: a per-shop pseudonym unless the customer chose 'named' AND the member
    holds customers.profile.read. Never an id, never a phone number."""
    ref, label = store.pseudonym(str(shop_id), str(customer_user_id))
    name = avatar = None
    if profile_allowed:
        if snapshot is not None and snapshot.get("v") == m.VIS_NAMED:
            name, avatar = snapshot.get("name"), snapshot.get("avatar")
        elif customer is not None and (customer.shop_presence_visibility or "") == m.VIS_NAMED:
            name, avatar = customer.name, customer.avatar
    return {"presence_ref": ref, "label": name or label, "avatar": avatar, "named": bool(name)}


def shop_presence(db: Session, user: User, shop_id: str) -> list[dict]:
    require(db, user, shop_id, auth.PRESENCE)
    profile = allowed(db, user, shop_id, auth.PROFILE) is not None
    conversations = {}
    if allowed(db, user, shop_id, auth.CONVERSATIONS) is not None:
        conversations = dict(db.query(m.Conversation.customer_user_id, m.Conversation.id).filter(
            m.Conversation.shop_id == str(shop_id)).all())
    out = []
    for customer_id, snapshot in store.presence_of_shop(str(shop_id)):
        if customer_id == str(user.id):
            continue
        out.append({**_customer_view(shop_id, customer_id, snapshot=snapshot, profile_allowed=profile),
                    "conversation_id": conversations.get(customer_id)})
    out.sort(key=lambda e: e["label"])
    return out


# ----------------------------- prompts -----------------------------

def _clean_text(value: Optional[str], limit: int, code: str) -> str:
    text = (value or "").replace("\x00", "").strip()
    if not text:
        raise Problem(422, f"{code}-empty")
    if len(text) > limit:
        raise Problem(422, f"{code}-too-long")
    return text


def send_prompt(db: Session, user: User, shop_id: str, presence_ref: str, body: str) -> dict:
    authority = require(db, user, shop_id, auth.PROMPT)               # asked of Commerce NOW; attributed there
    body = _clean_text(body, cfg.PROMPT_BODY_MAX, "prompt")
    customer_id = store.resolve_presence_ref(str(shop_id), presence_ref or "")
    if customer_id is None or customer_id == str(user.id):
        db.commit()
        raise Problem(409, "customer-not-present")                    # no offline queue (OD-35 interim)
    blocks = _blocks(db, shop_id, customer_id)
    if _blocked(blocks) or _muted(blocks):
        db.commit()
        # one word for "blocked" and "muted": a shop is not told which control the customer used
        raise Problem(403, "customer-not-accepting-prompts" if (SHOP, "block") not in blocks else "customer-blocked")
    try:
        store.hit_all([("prompt_pair", f"{shop_id}:{customer_id}"), ("prompt_pair_hour", f"{shop_id}:{customer_id}"),
                       ("prompt_member", f"{shop_id}:{user.id}"), ("prompt_member_hour", f"{shop_id}:{user.id}"),
                       ("prompt_customer", customer_id)])
    except store.RateLimited as exc:
        db.commit()
        raise Problem(429, "rate-limited", limit=exc.name, retry_after=exc.retry_after) from None
    if cfg.require_volatile_prompt_store():
        findings = store.volatile_findings()
        if findings:
            db.commit()
            logger.error("shopfloor.prompt refused: the prompt store could persist a body (%s)", "; ".join(findings))
            raise Problem(503, "prompts-unavailable")
    now = m.utcnow()
    row = m.Prompt(shop_id=str(shop_id), customer_user_id=customer_id, sender_user_id=str(user.id),
                   sender_name=user.name or "", sender_role_title=authority.role_title, sender_avatar=user.avatar,
                   shop_name=authority.shop.name, shop_avatar=authority.shop.avatar_url,
                   shop_development_data=authority.shop.development_data, created_at=now,
                   expires_at=now + timedelta(milliseconds=cfg.PROMPT_TTL_MS))
    db.add(row)
    db.flush()
    store.prompt_put(row.id, body)                                    # the ONLY place the body exists
    try:
        db.commit()
    except Exception:
        store.prompt_drop(row.id)
        raise
    logger.info("shopfloor.prompt sent id=%s shop=%s", row.id, shop_id)   # never the body, never the customer
    return _prompt_out(row, for_customer=False)


def _prompt_state(row: m.Prompt, now: Optional[datetime] = None) -> str:
    if row.state == m.PROMPT_PENDING and _aware(row.expires_at) <= (now or m.utcnow()):
        return m.PROMPT_EXPIRED
    return row.state


def _prompt_out(row: m.Prompt, *, for_customer: bool, body: Optional[str] = None, remaining_ms: int = 0) -> dict:
    out = {"id": row.id, "shop_id": row.shop_id, "state": _prompt_state(row), "created_at": _iso(row.created_at),
           "expires_at": _iso(row.expires_at), "conversation_id": row.conversation_id}
    if for_customer:
        out.update({
            "shop": {"shop_id": row.shop_id, "name": row.shop_name, "avatar_url": row.shop_avatar,
                     "development_data": row.shop_development_data},
            "sender": {"name": row.sender_name, "role_title": row.sender_role_title, "avatar": row.sender_avatar},
            "body": body, "remaining_ms": remaining_ms})
    else:
        ref, label = store.pseudonym(row.shop_id, row.customer_user_id)
        out.update({"presence_ref": ref, "customer_label": label})
    return out


def _expire_overdue(db: Session, rows: list[m.Prompt]) -> None:
    now = m.utcnow()
    for row in rows:
        if row.state == m.PROMPT_PENDING and _aware(row.expires_at) <= now:
            row.state, row.closed_at = m.PROMPT_EXPIRED, _aware(row.expires_at)
            store.prompt_drop(row.id)


def customer_prompts(db: Session, user: User) -> list[dict]:
    """The prompts on the customer's screen NOW, each with its body read live from the 10-second store and the
    milliseconds it has left. An expired one is marked and never returned."""
    rows = db.query(m.Prompt).filter(m.Prompt.customer_user_id == str(user.id),
                                     m.Prompt.state == m.PROMPT_PENDING).order_by(m.Prompt.created_at).all()
    out = []
    blocked_shops = {s for (s,) in db.query(m.Block.shop_id).filter(m.Block.customer_user_id == str(user.id),
                                                                    m.Block.blocked_by == CUSTOMER).all()}
    for row in rows:
        if row.shop_id in blocked_shops:
            store.prompt_drop(row.id)
            row.state, row.closed_at = m.PROMPT_DISMISSED, m.utcnow()
            continue
        body, remaining = store.prompt_peek(row.id)
        if body is None:
            row.state, row.closed_at = m.PROMPT_EXPIRED, min(m.utcnow(), _aware(row.expires_at))
            continue
        out.append(_prompt_out(row, for_customer=True, body=body, remaining_ms=remaining))
    return out


def _own_prompt(db: Session, user: User, prompt_id: str) -> m.Prompt:
    row = db.query(m.Prompt).filter(m.Prompt.id == prompt_id,
                                    m.Prompt.customer_user_id == str(user.id)).populate_existing().with_for_update().first()
    if row is None:
        raise Problem(404, "not-found")
    return row


def open_prompt(db: Session, user: User, prompt_id: str) -> dict:
    """The customer opened the prompt: its body leaves the 10-second store (once, atomically) and becomes the first
    message of the persistent conversation with that shop."""
    row = _own_prompt(db, user, prompt_id)
    if row.state == m.PROMPT_OPENED and row.conversation_id:
        return {"conversation_id": row.conversation_id, "state": m.PROMPT_OPENED}
    if row.state != m.PROMPT_PENDING:
        raise Problem(410, "prompt-expired")
    if _blocked(_blocks(db, row.shop_id, str(user.id))):
        store.prompt_drop(row.id)
        row.state, row.closed_at = m.PROMPT_DISMISSED, m.utcnow()
        db.commit()
        raise Problem(403, "blocked")
    body = store.prompt_take(row.id)
    if body is None:
        row.state, row.closed_at = m.PROMPT_EXPIRED, min(m.utcnow(), _aware(row.expires_at))
        db.commit()
        raise Problem(410, "prompt-expired")
    conv = _conversation_for(db, row.shop_id, str(user.id), shop_name=row.shop_name, shop_avatar=row.shop_avatar,
                             development=row.shop_development_data)
    _append(db, conv, sender_kind=SHOP, sender_user_id=row.sender_user_id, sender_name=row.sender_name,
            sender_role_title=row.sender_role_title, sender_avatar=row.sender_avatar, kind=m.MSG_TEXT, body=body,
            from_prompt_id=row.id)
    row.state, row.closed_at, row.conversation_id = m.PROMPT_OPENED, m.utcnow(), conv.id
    db.commit()
    return {"conversation_id": conv.id, "state": m.PROMPT_OPENED}


def dismiss_prompt(db: Session, user: User, prompt_id: str) -> dict:
    row = _own_prompt(db, user, prompt_id)
    if row.state == m.PROMPT_PENDING:
        store.prompt_drop(row.id)
        row.state, row.closed_at = m.PROMPT_DISMISSED, m.utcnow()
        db.commit()
    return {"state": _prompt_state(row)}


def member_prompts(db: Session, user: User, shop_id: str, minutes: int = 10) -> list[dict]:
    """What became of the prompts this member sent recently — state only; the text is not kept anywhere."""
    since = m.utcnow() - timedelta(minutes=minutes)
    rows = db.query(m.Prompt).filter(m.Prompt.shop_id == str(shop_id), m.Prompt.sender_user_id == str(user.id),
                                     m.Prompt.created_at >= since).order_by(m.Prompt.created_at.desc()).limit(30).all()
    _expire_overdue(db, rows)
    return [_prompt_out(r, for_customer=False) for r in rows]


# ----------------------------- conversations and messages -----------------------------

def _conversation_for(db: Session, shop_id: str, customer_user_id: str, *, shop_name: str,
                      shop_avatar: Optional[str], development: Optional[bool]) -> m.Conversation:
    """The one conversation of this customer and shop — created, or reopened if it had been ended."""
    conv = db.query(m.Conversation).filter(m.Conversation.shop_id == str(shop_id),
                                           m.Conversation.customer_user_id == customer_user_id
                                           ).populate_existing().with_for_update().first()
    if conv is None:
        conv = m.Conversation(shop_id=str(shop_id), customer_user_id=customer_user_id)
        db.add(conv)
    conv.state, conv.ended_by, conv.ended_at = m.CONV_OPEN, None, None
    conv.shop_name, conv.shop_avatar, conv.shop_development_data = shop_name or "", shop_avatar, development
    db.flush()
    return conv


def start_conversation(db: Session, user: User, shop_id: str) -> dict:
    """The customer opens a chat with the shop they are in NOW (an active shop context is required to start one)."""
    uid = str(user.id)
    try:
        shop = auth.shop_context(user, shop_id)
    except auth.Denied as exc:
        raise _denied(exc) from None
    if _blocked(_blocks(db, shop_id, uid)):
        raise Problem(403, "blocked")
    existing = db.query(m.Conversation).filter(m.Conversation.shop_id == str(shop_id),
                                               m.Conversation.customer_user_id == uid).first()
    if existing is None and not store.is_present(str(shop_id), uid) \
            and (user.shop_presence_visibility or "") != m.VIS_HIDDEN:
        raise Problem(409, "not-in-shop")
    try:
        conv = _conversation_for(db, shop_id, uid, shop_name=shop.name, shop_avatar=shop.avatar_url,
                                 development=shop.development_data)
        db.commit()
    except IntegrityError:                                # a concurrent start created it
        db.rollback()
        conv = db.query(m.Conversation).filter(m.Conversation.shop_id == str(shop_id),
                                               m.Conversation.customer_user_id == uid).first()
        if conv is None:
            raise
    return conversation_out(db, Ctx(CUSTOMER, user, conv))


def _append(db: Session, conv: m.Conversation, **fields) -> m.Message:
    # pending changes of this request (a reopened or just-ended conversation) are written BEFORE the row is locked and
    # re-read: the locking query refreshes the object from the database and must not discard them
    db.flush()
    locked = db.query(m.Conversation).filter(m.Conversation.id == conv.id).populate_existing().with_for_update().first() or conv
    seq = int(locked.last_seq or 0) + 1
    now = m.utcnow()
    msg = m.Message(conversation_id=conv.id, shop_id=conv.shop_id, seq=seq, created_at=now, **fields)
    db.add(msg)
    locked.last_seq, locked.last_message_at = seq, now
    db.flush()
    return msg


def _sender_fields(ctx: Ctx) -> dict:
    if ctx.side == CUSTOMER:
        return {"sender_kind": CUSTOMER, "sender_user_id": str(ctx.user.id)}
    return {"sender_kind": SHOP, "sender_user_id": str(ctx.user.id), "sender_name": ctx.user.name or "",
            "sender_role_title": ctx.authority.role_title if ctx.authority else "Staff",
            "sender_avatar": ctx.user.avatar}


def _may_send(db: Session, ctx: Ctx) -> None:
    """The gate of EVERY outgoing message, checked against the rows as they are now — so a block, an end or a lost
    permission stops the very next message."""
    conv = ctx.conversation
    db.refresh(conv)
    if _blocked(_blocks(db, conv.shop_id, conv.customer_user_id)):
        raise Problem(403, "blocked")
    if ctx.side == SHOP:
        if conv.state != m.CONV_OPEN:
            raise Problem(409, "conversation-ended")      # only the customer reopens a conversation
        reply = require(db, ctx.user, conv.shop_id, auth.REPLY)       # asked of Commerce NOW; attributed there
        ctx.authority = reply
    elif conv.state != m.CONV_OPEN:
        conv.state, conv.ended_by, conv.ended_at = m.CONV_OPEN, None, None
    try:
        store.hit_all([("message_conversation", f"{conv.id}:{ctx.user.id}"), ("message_user", str(ctx.user.id))])
    except store.RateLimited as exc:
        db.commit()
        raise Problem(429, "rate-limited", limit=exc.name, retry_after=exc.retry_after) from None


def _existing(db: Session, ctx: Ctx, client_id: Optional[str]) -> Optional[m.Message]:
    if not client_id:
        return None
    return db.query(m.Message).filter(m.Message.conversation_id == ctx.conversation.id,
                                      m.Message.sender_user_id == str(ctx.user.id),
                                      m.Message.client_id == client_id).first()


def send_message(db: Session, ctx: Ctx, *, kind: str, body: Optional[str] = None, lat: Optional[float] = None,
                 lng: Optional[float] = None, accuracy_m: Optional[float] = None, consent: bool = False,
                 reference_kind: Optional[str] = None, reference_id: Optional[str] = None,
                 client_id: Optional[str] = None) -> dict:
    again = _existing(db, ctx, client_id)
    if again is not None:
        return message_out(db, ctx, again)
    fields: dict = {"kind": kind, "client_id": client_id or None}
    if kind == m.MSG_TEXT:
        fields["body"] = _clean_text(body, cfg.MESSAGE_BODY_MAX, "message")
    elif kind == m.MSG_LOCATION:
        # consent is PER USE: the sender states it with every location message; nothing is remembered
        if consent is not True:
            raise Problem(422, "location-consent-required")
        if lat is None or lng is None or not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
            raise Problem(422, "location-invalid")
        fields.update(lat=round(float(lat), 6), lng=round(float(lng), 6),
                      accuracy_m=None if accuracy_m is None else max(0.0, min(float(accuracy_m), 100_000.0)))
    elif kind == m.MSG_REFERENCE:
        if reference_kind not in m.REFERENCE_KINDS or not reference_id or len(reference_id) > 64:
            raise Problem(422, "reference-invalid")
        from PE.weespas.shopfloor import references
        # the sender must be able to open it through Commerce's own authorised route — and it must be THIS shop's
        if references.resolve(ctx.user, ctx.side, ctx.conversation.shop_id, reference_kind, reference_id) is None:
            raise Problem(422, "reference-not-found")
        fields.update(reference_kind=reference_kind, reference_id=reference_id)
    else:
        raise Problem(422, "message-kind-unknown")
    _may_send(db, ctx)
    try:
        msg = _append(db, ctx.conversation, **_sender_fields(ctx), **fields)
        _notify(db, ctx, msg)
        db.commit()
    except IntegrityError:
        db.rollback()
        again = _existing(db, ctx, client_id)
        if again is None:
            raise
        return message_out(db, ctx, again)
    return message_out(db, ctx, msg)


def send_attachment(db: Session, ctx: Ctx, *, kind: str, content_type: str, data: bytes,
                    duration_ms: Optional[int] = None, mic_consent: bool = False,
                    client_id: Optional[str] = None) -> dict:
    """An image or a voice note: quarantined, scanned, and delivered only if clean. The message exists either way —
    its sender sees why it was not delivered; the recipient never sees a message whose attachment is not clean."""
    from PE.weespas.shopfloor import attachments
    again = _existing(db, ctx, client_id)
    if again is not None:
        return message_out(db, ctx, again)
    if kind == m.ATT_AUDIO:
        if mic_consent is not True:                       # the recorder states the user's consent with the upload
            raise Problem(422, "microphone-consent-required")
        if duration_ms is not None and duration_ms > cfg.voice_note_max_s() * 1000:
            raise Problem(422, "voice-note-too-long")
    _may_send(db, ctx)
    try:
        store.hit("attachment_user", str(ctx.user.id))
    except store.RateLimited as exc:
        db.commit()
        raise Problem(429, "rate-limited", limit=exc.name, retry_after=exc.retry_after) from None
    try:
        row = attachments.store_and_scan(db, conversation=ctx.conversation, uploader_user_id=str(ctx.user.id),
                                         kind=kind, declared_type=content_type, data=data, duration_ms=duration_ms)
    except attachments.Refused as exc:
        db.rollback()
        raise Problem(exc.status, exc.code) from None
    msg = _append(db, ctx.conversation, **_sender_fields(ctx), client_id=client_id or None,
                  kind=m.MSG_IMAGE if kind == m.ATT_IMAGE else m.MSG_VOICE, attachment_id=row.id)
    if row.state == m.ATT_CLEAN:
        _notify(db, ctx, msg)
    db.commit()
    logger.info("shopfloor.attachment id=%s kind=%s state=%s engine=%s", row.id, kind, row.state, row.scanner)
    return message_out(db, ctx, msg)


def _notify(db: Session, ctx: Ctx, msg: m.Message) -> None:
    """An inbox notice for the CUSTOMER about a shop's message — once per unread streak, never with the message's
    text, never when the customer muted the shop. (Push / SMS: not built — a production blocker, see the record.)"""
    conv = ctx.conversation
    if ctx.side != SHOP or _muted(_blocks(db, conv.shop_id, conv.customer_user_id)):
        return
    if _unread(db, conv, CUSTOMER) > 1:
        return                                            # an unread streak is already announced
    from PE.weespas.services import notification_service
    notification_service.create(db, user_id=conv.customer_user_id, kind="shop_floor_message",
                                title=f"New message from {conv.shop_name or 'a shop'}",
                                body="Open the conversation to read it.", link=f"/trade/shop/{conv.shop_id}")


def _attachments_of(db: Session, messages: list[m.Message]) -> dict[str, m.Attachment]:
    ids = [x.attachment_id for x in messages if x.attachment_id]
    if not ids:
        return {}
    return {a.id: a for a in db.query(m.Attachment).filter(m.Attachment.id.in_(ids)).all()}


def _deliverable(msg: m.Message, attachment: Optional[m.Attachment], viewer_side: str) -> bool:
    """A message with an attachment reaches the OTHER side only when the attachment is clean."""
    if not msg.attachment_id:
        return True
    if attachment is not None and attachment.state == m.ATT_CLEAN:
        return True
    return msg.sender_kind == viewer_side                 # its sender still sees it (as not delivered)


def message_out(db: Session, ctx: Ctx, msg: m.Message, attachment: Optional[m.Attachment] = None) -> dict:
    conv = ctx.conversation
    if msg.attachment_id and attachment is None:
        attachment = db.get(m.Attachment, msg.attachment_id)
    mine = msg.sender_kind == ctx.side and (ctx.side == SHOP or msg.sender_user_id == str(ctx.user.id))
    out = {"id": msg.id, "seq": int(msg.seq), "kind": msg.kind, "from": msg.sender_kind, "mine": mine,
           "created_at": _iso(msg.created_at), "body": msg.body, "client_id": msg.client_id if mine else None}
    if msg.sender_kind == SHOP:
        # every shop-originated message: who is speaking, their title in the shop, their photo, and the shop
        out["sender"] = {"name": msg.sender_name, "role_title": msg.sender_role_title, "avatar": msg.sender_avatar,
                         "shop_name": conv.shop_name, "shop_avatar": conv.shop_avatar}
    if msg.kind == m.MSG_LOCATION:
        out["location"] = {"lat": msg.lat, "lng": msg.lng, "accuracy_m": msg.accuracy_m}
    if msg.kind == m.MSG_REFERENCE:
        out["reference"] = {"kind": msg.reference_kind, "id": msg.reference_id}
    if msg.kind == m.MSG_CALL:
        out["call_id"] = msg.call_id
    status = None
    if msg.sender_kind == ctx.side:
        other_read = conv.shop_read_seq if ctx.side == CUSTOMER else conv.customer_read_seq
        other_delivered = conv.shop_delivered_seq if ctx.side == CUSTOMER else conv.customer_delivered_seq
        status = "read" if int(other_read or 0) >= msg.seq else (
            "delivered" if int(other_delivered or 0) >= msg.seq else "sent")
    if msg.attachment_id:
        state = attachment.state if attachment is not None else m.ATT_SCAN_FAILED
        out["attachment"] = {"id": msg.attachment_id, "kind": attachment.kind if attachment else None,
                             "content_type": attachment.content_type if attachment else None,
                             "size_bytes": attachment.size_bytes if attachment else None,
                             "duration_ms": attachment.duration_ms if attachment else None,
                             "available": state == m.ATT_CLEAN, "scan": state}
        if state != m.ATT_CLEAN and status is not None:
            status = "failed"
            out["failure"] = "attachment-unsafe" if state == m.ATT_INFECTED else "attachment-not-scanned"
    out["status"] = status
    return out


def messages(db: Session, ctx: Ctx, *, after_seq: int = 0, before_seq: Optional[int] = None,
             limit: int = 50) -> dict:
    conv = ctx.conversation
    limit = max(1, min(int(limit), 200))
    q = db.query(m.Message).filter(m.Message.conversation_id == conv.id)
    if before_seq is not None:
        rows = q.filter(m.Message.seq < int(before_seq)).order_by(m.Message.seq.desc()).limit(limit).all()[::-1]
    elif after_seq:
        rows = q.filter(m.Message.seq > int(after_seq)).order_by(m.Message.seq).limit(limit).all()
    else:
        rows = q.order_by(m.Message.seq.desc()).limit(limit).all()[::-1]
    atts = _attachments_of(db, rows)
    out = [message_out(db, ctx, r, atts.get(r.attachment_id)) for r in rows
           if _deliverable(r, atts.get(r.attachment_id), ctx.side)]
    if rows:                                              # what this side has now received
        top = int(rows[-1].seq)
        if ctx.side == CUSTOMER and top > int(conv.customer_delivered_seq or 0):
            conv.customer_delivered_seq = top
        elif ctx.side == SHOP and top > int(conv.shop_delivered_seq or 0):
            conv.shop_delivered_seq = top
        db.commit()
    return {"conversation": conversation_out(db, ctx), "messages": out}


def mark_read(db: Session, ctx: Ctx, seq: int) -> dict:
    conv = ctx.conversation
    seq = max(0, min(int(seq), int(conv.last_seq or 0)))
    if ctx.side == CUSTOMER:
        conv.customer_read_seq = max(int(conv.customer_read_seq or 0), seq)
        conv.customer_delivered_seq = max(int(conv.customer_delivered_seq or 0), seq)
    else:
        conv.shop_read_seq = max(int(conv.shop_read_seq or 0), seq)
        conv.shop_delivered_seq = max(int(conv.shop_delivered_seq or 0), seq)
    db.commit()
    return conversation_out(db, ctx)


def _unread(db: Session, conv: m.Conversation, side: str) -> int:
    read = int((conv.customer_read_seq if side == CUSTOMER else conv.shop_read_seq) or 0)
    if int(conv.last_seq or 0) <= read:
        return 0
    q = db.query(func.count(m.Message.id)).outerjoin(m.Attachment, m.Attachment.id == m.Message.attachment_id).filter(
        m.Message.conversation_id == conv.id, m.Message.seq > read, m.Message.sender_kind != side,
        or_(m.Message.attachment_id.is_(None), m.Attachment.state == m.ATT_CLEAN))
    return int(q.scalar() or 0)


def conversation_out(db: Session, ctx: Ctx, *, profile_allowed: Optional[bool] = None) -> dict:
    conv = ctx.conversation
    blocks = _blocks(db, conv.shop_id, conv.customer_user_id)
    out = {"id": conv.id, "shop_id": conv.shop_id, "state": conv.state, "ended_by": conv.ended_by,
           "side": ctx.side, "last_seq": int(conv.last_seq or 0), "last_message_at": _iso(conv.last_message_at),
           "unread": _unread(db, conv, ctx.side),
           "blocked": _blocked(blocks),
           "shop": {"shop_id": conv.shop_id, "name": conv.shop_name, "avatar_url": conv.shop_avatar,
                    "development_data": conv.shop_development_data}}
    if ctx.side == CUSTOMER:
        out["muted"] = _muted(blocks)
        out["blocked_by_me"] = (CUSTOMER, "block") in blocks
        out["read_seq"] = int(conv.customer_read_seq or 0)
    else:
        if profile_allowed is None:
            profile_allowed = allowed(db, ctx.user, conv.shop_id, auth.PROFILE) is not None
        customer = db.get(User, conv.customer_user_id) if profile_allowed else None
        out["customer"] = _customer_view(conv.shop_id, conv.customer_user_id, customer=customer,
                                         profile_allowed=bool(profile_allowed))
        out["customer"]["present"] = store.is_present(conv.shop_id, conv.customer_user_id)
        out["blocked_by_shop"] = (SHOP, "block") in blocks
        out["read_seq"] = int(conv.shop_read_seq or 0)
    return out


def customer_conversations(db: Session, user: User) -> list[dict]:
    rows = db.query(m.Conversation).filter(m.Conversation.customer_user_id == str(user.id)).order_by(
        m.Conversation.last_message_at.desc().nullslast(), m.Conversation.created_at.desc()).limit(100).all()
    return [conversation_out(db, Ctx(CUSTOMER, user, c)) for c in rows]


def shop_conversations(db: Session, user: User, shop_id: str) -> list[dict]:
    authority = require(db, user, shop_id, auth.CONVERSATIONS)
    profile = allowed(db, user, shop_id, auth.PROFILE) is not None
    rows = db.query(m.Conversation).filter(m.Conversation.shop_id == str(shop_id)).order_by(
        m.Conversation.last_message_at.desc().nullslast(), m.Conversation.created_at.desc()).limit(100).all()
    return [conversation_out(db, Ctx(SHOP, user, c, authority), profile_allowed=profile) for c in rows]


def customer_profile(db: Session, ctx: Ctx) -> dict:
    """What THIS shop's member may know about the customer of a conversation: the per-shop pseudonym, or the name
    and photo if the customer chose 'named' — and the phone number ONLY with the customer's explicit setting."""
    conv = ctx.conversation
    require(db, ctx.user, conv.shop_id, auth.PROFILE)
    customer = db.get(User, conv.customer_user_id)
    view = _customer_view(conv.shop_id, conv.customer_user_id, customer=customer, profile_allowed=True)
    shared = bool(customer is not None and customer.share_phone_with_shops)
    return {**view, "phone_shared": shared, "phone": customer.phone if shared else None,
            "note": None if shared else "This customer has not chosen to share a phone number with shops."}


# ----------------------------- customer controls: mute, block, report, end -----------------------------

def _set_block(db: Session, shop_id: str, customer_user_id: str, by: str, kind: str, actor: str, on: bool) -> None:
    key = (str(shop_id), str(customer_user_id), by, kind)
    row = db.get(m.Block, key)
    if on and row is None:
        db.add(m.Block(shop_id=key[0], customer_user_id=key[1], blocked_by=by, kind=kind, actor_user_id=actor))
    elif not on and row is not None:
        db.delete(row)
    db.flush()


def _drop_pending_prompts(db: Session, shop_id: str, customer_user_id: str) -> None:
    for row in db.query(m.Prompt).filter(m.Prompt.shop_id == str(shop_id),
                                         m.Prompt.customer_user_id == str(customer_user_id),
                                         m.Prompt.state == m.PROMPT_PENDING).all():
        store.prompt_drop(row.id)
        row.state, row.closed_at = m.PROMPT_DISMISSED, m.utcnow()


def _end(db: Session, ctx: Ctx) -> None:
    conv = ctx.conversation
    if conv.state != m.CONV_ENDED:
        conv.state, conv.ended_by, conv.ended_at = m.CONV_ENDED, ctx.side, m.utcnow()
    from PE.weespas.shopfloor import calls
    calls.end_live(db, ctx, reason="conversation-ended")


def mute(db: Session, ctx: Ctx, on: bool) -> dict:
    if ctx.side != CUSTOMER:
        raise Problem(403, "customer-only")
    conv = ctx.conversation
    _set_block(db, conv.shop_id, conv.customer_user_id, CUSTOMER, "mute", str(ctx.user.id), on)
    if on:
        _drop_pending_prompts(db, conv.shop_id, conv.customer_user_id)
    db.commit()
    return conversation_out(db, ctx)


def block(db: Session, ctx: Ctx, on: bool) -> dict:
    """Either side blocks the other. It ends the conversation and any call, removes the customer from the shop's
    floor and discards the shop's pending prompts — all in this transaction, so the next message is refused."""
    conv = ctx.conversation
    if ctx.side == SHOP:
        require(db, ctx.user, conv.shop_id, auth.REPLY)
    _set_block(db, conv.shop_id, conv.customer_user_id, ctx.side, "block", str(ctx.user.id), on)
    if on:
        _drop_pending_prompts(db, conv.shop_id, conv.customer_user_id)
        _end(db, ctx)
        store.presence_leave(conv.shop_id, conv.customer_user_id)
    db.commit()
    return conversation_out(db, ctx)


def end(db: Session, ctx: Ctx) -> dict:
    _end(db, ctx)
    db.commit()
    return conversation_out(db, ctx)


def report(db: Session, ctx: Ctx, *, reason: str, note: Optional[str] = None, message_id: Optional[str] = None,
           also_block: bool = False) -> dict:
    if reason not in m.REPORT_REASONS:
        raise Problem(422, "report-reason-unknown")
    try:
        store.hit("report_user", str(ctx.user.id))
    except store.RateLimited as exc:
        raise Problem(429, "rate-limited", limit=exc.name, retry_after=exc.retry_after) from None
    conv = ctx.conversation
    if message_id and db.query(m.Message.id).filter(m.Message.id == message_id,
                                                    m.Message.conversation_id == conv.id).first() is None:
        raise Problem(422, "message-not-in-conversation")
    row = m.Report(conversation_id=conv.id, message_id=message_id, shop_id=conv.shop_id,
                   customer_user_id=conv.customer_user_id, reporter_user_id=str(ctx.user.id),
                   reporter_side=ctx.side, reason=reason,
                   note=(note or "").replace("\x00", "").strip()[:cfg.REPORT_NOTE_MAX] or None)
    db.add(row)
    db.flush()
    if also_block:
        if ctx.side == SHOP:
            require(db, ctx.user, conv.shop_id, auth.REPLY)
        _set_block(db, conv.shop_id, conv.customer_user_id, ctx.side, "block", str(ctx.user.id), True)
        _drop_pending_prompts(db, conv.shop_id, conv.customer_user_id)
        _end(db, ctx)
        store.presence_leave(conv.shop_id, conv.customer_user_id)
    db.commit()
    return {"report_id": row.id, "state": row.state, "conversation": conversation_out(db, ctx)}


def report_prompt(db: Session, user: User, prompt_id: str, *, reason: str, also_block: bool = True) -> dict:
    """Report (and by default block) the shop behind a prompt, without opening it. The prompt's text is NOT kept:
    the report names the prompt record, the shop and the sender."""
    if reason not in m.REPORT_REASONS:
        raise Problem(422, "report-reason-unknown")
    row = _own_prompt(db, user, prompt_id)
    try:
        store.hit("report_user", str(user.id))
    except store.RateLimited as exc:
        raise Problem(429, "rate-limited", limit=exc.name, retry_after=exc.retry_after) from None
    rep = m.Report(prompt_id=row.id, shop_id=row.shop_id, customer_user_id=str(user.id),
                   reporter_user_id=str(user.id), reporter_side=CUSTOMER, reason=reason)
    db.add(rep)
    if row.state == m.PROMPT_PENDING:
        store.prompt_drop(row.id)
        row.state, row.closed_at = m.PROMPT_DISMISSED, m.utcnow()
    if also_block:
        _set_block(db, row.shop_id, str(user.id), CUSTOMER, "block", str(user.id), True)
        _drop_pending_prompts(db, row.shop_id, str(user.id))
        store.presence_leave(row.shop_id, str(user.id))
    db.commit()
    return {"report_id": rep.id, "state": rep.state, "blocked": also_block}


def blocked_shops(db: Session, user: User) -> list[dict]:
    rows = db.query(m.Block).filter(m.Block.customer_user_id == str(user.id), m.Block.blocked_by == CUSTOMER).all()
    return [{"shop_id": r.shop_id, "kind": r.kind, "since": _iso(r.created_at)} for r in rows]


def unblock_shop(db: Session, user: User, shop_id: str) -> None:
    _set_block(db, shop_id, str(user.id), CUSTOMER, "block", str(user.id), False)
    _set_block(db, shop_id, str(user.id), CUSTOMER, "mute", str(user.id), False)
    db.commit()


# ----------------------------- moderation (Weespas staff / admin) -----------------------------

def reports_queue(db: Session, state: str = "open") -> list[dict]:
    rows = db.query(m.Report).filter(m.Report.state == state).order_by(m.Report.created_at.desc()).limit(200).all()
    return [{"id": r.id, "shop_id": r.shop_id, "reporter_side": r.reporter_side, "reason": r.reason, "note": r.note,
             "conversation_id": r.conversation_id, "prompt_id": r.prompt_id, "message_id": r.message_id,
             "state": r.state, "created_at": _iso(r.created_at)} for r in rows]


def resolve_report(db: Session, moderator: User, report_id: str) -> dict:
    row = db.get(m.Report, report_id)
    if row is None:
        raise Problem(404, "not-found")
    row.state, row.resolved_at, row.resolved_by = "resolved", m.utcnow(), str(moderator.id)
    db.commit()
    return {"id": row.id, "state": row.state}


# ----------------------------- sync (what a client polls) -----------------------------

def customer_sync(db: Session, user: User) -> dict:
    from PE.weespas.shopfloor import calls
    prompts = customer_prompts(db, user)
    live = calls.customer_live(db, user)
    db.commit()
    return {"server_time": _iso(m.utcnow()), "server_time_ms": int(time.time() * 1000), "prompts": prompts,
            "conversations": customer_conversations(db, user), "calls": live,
            "settings": settings_of(user)}


def shop_sync(db: Session, user: User, shop_id: str) -> dict:
    """One shop's floor for one member: what each read permission opens — and nothing for a permission not held."""
    from PE.weespas.shopfloor import calls
    presence_ok = allowed(db, user, shop_id, auth.PRESENCE)
    conv_ok = allowed(db, user, shop_id, auth.CONVERSATIONS)
    if presence_ok is None and conv_ok is None:
        db.commit()
        # not a member (404 from Commerce) or a member with neither permission: the shop floor does not exist for them
        try:
            auth.verify(db, user, shop_id, auth.PRESENCE)
        except auth.Denied as exc:
            raise _denied(exc) from None
    shop = (presence_ok or conv_ok).shop
    out = {"server_time": _iso(m.utcnow()), "shop": shop.as_dict(),
           "role_title": (presence_ok or conv_ok).role_title,
           "capabilities": {"presence": presence_ok is not None, "conversations": conv_ok is not None,
                            "profile": allowed(db, user, shop_id, auth.PROFILE) is not None},
           "presence": shop_presence(db, user, shop_id) if presence_ok is not None else [],
           "conversations": shop_conversations(db, user, shop_id) if conv_ok is not None else [],
           "calls": calls.shop_live(db, user, shop_id) if conv_ok is not None else [],
           "prompts": member_prompts(db, user, shop_id),
           "interim": {"staff_initiated_calls": "gated (OD-37 open)", "offline_prompts": "not queued (OD-35 open)"}}
    db.commit()
    return out
