"""Live voice calls between a customer and an authorised member of the shop they are talking to: SIGNALLING and
LIFECYCLE only.

    customer starts ──► ringing ──(a member with customers.call.answer accepts)──► accepted ──(media flows)──► connected
                          │  │                                                        │                          │
                          │  └─ member declines ► declined                            └─ 30 s without media      └─ either side ends ► ended
                          └─ nobody answers in 30 s ► missed ; customer cancels ► ended   ► failed                  (or the 60 min cap)

WHAT THE SERVER DOES: keeps the call's state (``sf_calls`` — metadata), and relays the two browsers' WebRTC
signalling blobs (SDP offer / answer, ICE candidates) through short-lived Redis lists that are deleted when the call
ends. It hands each browser the ICE / TURN servers to use (config.ice_servers — the integration boundary).

WHAT THE SERVER NEVER DOES — there is no code path for it: receive, relay, mix, transcode or store audio. Media
flows browser ↔ browser (or through a TURN relay, which forwards encrypted SRTP packets it cannot decrypt). There
is no recording API, no media upload endpoint for a call, no column or key that could hold call audio
(AC-C12-6 "no recording exists"; decision: no call recording).

OD-37 (OPEN) — the interim rule, in the code AND in the database: ONLY THE CUSTOMER STARTS A CALL
(``start`` refuses a member; ``sf_calls.initiated_by`` is CHECK-constrained to 'customer'; only a customer's
database principal can insert a call row). A member can only ACCEPT a call that is ringing. Staff-initiated calls
stay gated until the Owner decides.

Timeouts are evaluated whenever a call is read (no background job): what a client is told is always the state as of
now; the row is settled by the next party able to write it.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session

from PE.weespas.models.user import User
from PE.weespas.shopfloor import authority as auth
from PE.weespas.shopfloor import config as cfg
from PE.weespas.shopfloor import models as m
from PE.weespas.shopfloor import store

SIGNAL_TYPES = ("offer", "answer", "candidate")


def _svc():
    from PE.weespas.shopfloor import service
    return service


def _effective(call: m.Call) -> tuple[str, Optional[str]]:
    """(state, end_reason) of the call as of NOW."""
    svc = _svc()
    now = m.utcnow()
    if call.state == m.CALL_RINGING and svc._aware(call.ring_expires_at) <= now:
        return m.CALL_MISSED, "no-answer"
    if call.state == m.CALL_ACCEPTED and call.accepted_at is not None and \
            svc._aware(call.accepted_at) + timedelta(seconds=cfg.connect_timeout_s()) <= now:
        return m.CALL_FAILED, "connect-timeout"
    if call.state == m.CALL_CONNECTED and call.connected_at is not None and \
            svc._aware(call.connected_at) + timedelta(seconds=cfg.call_max_s()) <= now:
        return m.CALL_ENDED, "max-duration"
    return call.state, call.end_reason


def _finish(db: Session, call: m.Call, state: str, *, by: str, reason: str, actor_user_id: str) -> None:
    """Close the call: state, who, why, when; signalling deleted; one system line in the conversation."""
    svc = _svc()
    now = m.utcnow()
    call.state, call.ended_at, call.ended_by, call.end_reason = state, now, by, reason
    store.signal_clear(call.id)
    conv = db.get(m.Conversation, call.conversation_id)
    if conv is not None:
        if state == m.CALL_ENDED and call.connected_at is not None:
            seconds = max(0, int((now - svc._aware(call.connected_at)).total_seconds()))
            text = f"Voice call · {seconds // 60} min {seconds % 60:02d} s"
        else:
            text = {m.CALL_MISSED: "Missed voice call", m.CALL_DECLINED: "Voice call declined",
                    m.CALL_FAILED: "Voice call could not connect"}.get(state, "Voice call ended")
        svc._append(db, conv, sender_kind=m.SYSTEM, sender_user_id=actor_user_id, kind=m.MSG_CALL, body=text,
                    call_id=call.id)


def _settle(db: Session, call: m.Call, actor_user_id: str) -> m.Call:
    state, reason = _effective(call)
    if state != call.state:
        _finish(db, call, state, by=m.SYSTEM, reason=reason or "", actor_user_id=actor_user_id)
    return call


def out(call: m.Call, *, side: str, user_id: str) -> dict:
    state, reason = _effective(call)
    doc = {"id": call.id, "conversation_id": call.conversation_id, "shop_id": call.shop_id, "state": state,
           "created_at": _svc()._iso(call.created_at), "ring_expires_at": _svc()._iso(call.ring_expires_at),
           "accepted_at": _svc()._iso(call.accepted_at), "connected_at": _svc()._iso(call.connected_at),
           "ended_at": _svc()._iso(call.ended_at), "ended_by": call.ended_by, "end_reason": reason,
           "initiated_by": call.initiated_by, "recording": False,
           "answered_by": ({"name": call.accepted_by_name, "role_title": call.accepted_by_role_title}
                           if call.accepted_by_user_id else None)}
    if side == m.SHOP:
        doc["mine"] = call.accepted_by_user_id == user_id
        ref, label = store.pseudonym(call.shop_id, call.customer_user_id)
        doc["customer_label"] = label
    return doc


def start(db: Session, ctx) -> dict:
    """The CUSTOMER calls the shop of this conversation."""
    svc = _svc()
    if ctx.side != m.CUSTOMER:
        # OD-37 interim: staff-initiated calls are gated
        raise svc.Problem(403, "call-initiation-gated")
    conv = ctx.conversation
    db.refresh(conv)
    if svc._blocked(svc._blocks(db, conv.shop_id, conv.customer_user_id)):
        raise svc.Problem(403, "blocked")
    uid = str(ctx.user.id)
    for live in db.query(m.Call).filter(m.Call.customer_user_id == uid, m.Call.state.in_(m.CALL_LIVE)).all():
        _settle(db, live, uid)
        if live.state in m.CALL_LIVE:
            db.commit()
            raise svc.Problem(409, "call-in-progress", call_id=live.id)
    try:
        store.hit("call_customer", f"{conv.shop_id}:{uid}")
    except store.RateLimited as exc:
        db.commit()
        raise svc.Problem(429, "rate-limited", limit=exc.name, retry_after=exc.retry_after) from None
    if conv.state != m.CONV_OPEN:
        conv.state, conv.ended_by, conv.ended_at = m.CONV_OPEN, None, None
    now = m.utcnow()
    call = m.Call(conversation_id=conv.id, shop_id=conv.shop_id, customer_user_id=uid, initiated_by=m.CUSTOMER,
                  created_at=now, ring_expires_at=now + timedelta(seconds=cfg.ring_timeout_s()))
    db.add(call)
    db.commit()
    return out(call, side=m.CUSTOMER, user_id=uid)


def _customer_call(db: Session, user: User, call_id: str) -> m.Call:
    call = db.query(m.Call).filter(m.Call.id == call_id, m.Call.customer_user_id == str(user.id)
                                   ).populate_existing().with_for_update().first()
    if call is None:
        raise _svc().Problem(404, "not-found")
    return call


def _shop_call(db: Session, user: User, shop_id: str, call_id: str) -> m.Call:
    call = db.query(m.Call).filter(m.Call.id == call_id, m.Call.shop_id == str(shop_id)).populate_existing().with_for_update().first()
    if call is None:
        raise _svc().Problem(404, "not-found")
    return call


def accept(db: Session, user: User, shop_id: str, call_id: str) -> dict:
    """A member with customers.call.answer takes the ringing call. The first accept wins."""
    svc = _svc()
    svc.require(db, user, shop_id, auth.CONVERSATIONS)
    authority = svc.require(db, user, shop_id, auth.CALL)             # asked of Commerce NOW; attributed there
    call = _shop_call(db, user, shop_id, call_id)
    _settle(db, call, str(user.id))
    if call.state != m.CALL_RINGING:
        db.commit()
        raise svc.Problem(409, "call-not-ringing", state=call.state)
    if svc._blocked(svc._blocks(db, call.shop_id, call.customer_user_id)):
        _finish(db, call, m.CALL_ENDED, by=m.SYSTEM, reason="blocked", actor_user_id=str(user.id))
        db.commit()
        raise svc.Problem(403, "blocked")
    call.state, call.accepted_at = m.CALL_ACCEPTED, m.utcnow()
    call.accepted_by_user_id, call.accepted_by_name = str(user.id), user.name or ""
    call.accepted_by_role_title = authority.role_title
    db.commit()
    return out(call, side=m.SHOP, user_id=str(user.id))


def decline(db: Session, user: User, shop_id: str, call_id: str) -> dict:
    svc = _svc()
    svc.require(db, user, shop_id, auth.CONVERSATIONS)
    svc.require(db, user, shop_id, auth.CALL)
    call = _shop_call(db, user, shop_id, call_id)
    _settle(db, call, str(user.id))
    if call.state == m.CALL_RINGING:
        _finish(db, call, m.CALL_DECLINED, by=m.SHOP, reason="declined", actor_user_id=str(user.id))
    db.commit()
    return out(call, side=m.SHOP, user_id=str(user.id))


def _party(db: Session, user: User, call_id: str, shop_id: Optional[str]) -> tuple[m.Call, str]:
    """The call and the caller's side — the customer, or THE member who accepted it (nobody else)."""
    svc = _svc()
    if shop_id is None:
        return _customer_call(db, user, call_id), m.CUSTOMER
    svc.require(db, user, shop_id, auth.CONVERSATIONS)
    call = _shop_call(db, user, shop_id, call_id)
    if call.accepted_by_user_id != str(user.id):
        raise svc.Problem(403, "not-your-call")
    return call, m.SHOP


def connected(db: Session, user: User, call_id: str, shop_id: Optional[str] = None) -> dict:
    """A browser reports that media is flowing (ICE connected)."""
    call, side = _party(db, user, call_id, shop_id)
    _settle(db, call, str(user.id))
    if call.state == m.CALL_ACCEPTED:
        call.state, call.connected_at = m.CALL_CONNECTED, m.utcnow()
    db.commit()
    return out(call, side=side, user_id=str(user.id))


def end(db: Session, user: User, call_id: str, shop_id: Optional[str] = None, *, failed: bool = False) -> dict:
    """Either party ends the call (the customer may also cancel while it rings). ``failed``: the browser could not
    establish media."""
    svc = _svc()
    if shop_id is None:
        call, side = _customer_call(db, user, call_id), m.CUSTOMER
    else:
        call, side = _party(db, user, call_id, shop_id)
    _settle(db, call, str(user.id))
    if call.state in m.CALL_LIVE:
        if failed and call.state != m.CALL_CONNECTED:
            _finish(db, call, m.CALL_FAILED, by=side, reason="media-failed", actor_user_id=str(user.id))
        else:
            reason = "cancelled" if call.state == m.CALL_RINGING else "hung-up"
            _finish(db, call, m.CALL_ENDED, by=side, reason=reason, actor_user_id=str(user.id))
    db.commit()
    return out(call, side=side, user_id=str(user.id))


def end_live(db: Session, ctx, *, reason: str) -> None:
    """End every live call of the conversation (it was ended or blocked). No commit."""
    for call in db.query(m.Call).filter(m.Call.conversation_id == ctx.conversation.id,
                                        m.Call.state.in_(m.CALL_LIVE)).all():
        _finish(db, call, m.CALL_ENDED, by=ctx.side, reason=reason, actor_user_id=str(ctx.user.id))


def signal_send(db: Session, user: User, call_id: str, shop_id: Optional[str], *, type: str, payload: dict) -> dict:
    svc = _svc()
    if type not in SIGNAL_TYPES or not isinstance(payload, dict):
        raise svc.Problem(422, "signal-invalid")
    call, side = _party(db, user, call_id, shop_id)
    state, _ = _effective(call)
    db.commit()
    if state not in (m.CALL_ACCEPTED, m.CALL_CONNECTED):
        raise svc.Problem(409, "call-not-active", state=state)
    try:
        n = store.signal_push(call.id, m.SHOP if side == m.CUSTOMER else m.CUSTOMER, {"type": type, "payload": payload})
    except ValueError as exc:
        raise svc.Problem(413, str(exc)) from None
    return {"queued": n}


def signal_read(db: Session, user: User, call_id: str, shop_id: Optional[str], after: int) -> dict:
    call, side = _party(db, user, call_id, shop_id)
    _settle(db, call, str(user.id))
    db.commit()
    items = store.signal_read(call.id, side, after) if call.state in (m.CALL_ACCEPTED, m.CALL_CONNECTED) else []
    return {"call": out(call, side=side, user_id=str(user.id)), "signals": items, "next": int(after) + len(items)}


def customer_live(db: Session, user: User) -> list[dict]:
    uid = str(user.id)
    rows = db.query(m.Call).filter(m.Call.customer_user_id == uid, m.Call.state.in_(m.CALL_LIVE)).all()
    for call in rows:
        _settle(db, call, uid)
    return [out(c, side=m.CUSTOMER, user_id=uid) for c in rows if c.state in m.CALL_LIVE]


def shop_live(db: Session, user: User, shop_id: str) -> list[dict]:
    """Ringing calls (for every member who can see the shop's conversations) and this member's own active call."""
    uid = str(user.id)
    rows = db.query(m.Call).filter(m.Call.shop_id == str(shop_id), m.Call.state.in_(m.CALL_LIVE)).all()
    res = []
    for call in rows:
        state, _ = _effective(call)
        if state == m.CALL_RINGING or (state in m.CALL_LIVE and call.accepted_by_user_id == uid):
            res.append(out(call, side=m.SHOP, user_id=uid))
    return res


def ice_config(user: User) -> dict:
    servers = cfg.ice_servers(str(user.id))
    return {"ice_servers": servers, "relay_configured": any("turn" in str(s.get("urls")) for s in servers),
            "recording": False, "ring_timeout_s": cfg.ring_timeout_s(),
            "note": None if servers else "No STUN/TURN server is configured: calls connect only between browsers "
                                         "that can reach each other directly (one machine / one LAN)."}
