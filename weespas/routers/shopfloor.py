"""The digital shop floor — HTTP contract ``pe-shop-floor/1`` (Commerce M12 / WP-C12; weespas/shopfloor/**).

Every route requires the Weespas session (get_current_user: the session authority decides the token NOW). The
request's database session is bound to that user's database principal before any shop-floor row is touched
(core/db_context.py → weespas/shopfloor/security.py). A shop member's authority is asked of Commerce per action
(shopfloor/authority.py).

Transport: plain HTTPS request / response. A client POLLS its ``sync`` document (1 s while a chat window, a shop page
or the shop console is open; 300 ms for a call's signalling while it is being set up). There is no WebSocket, no SSE
stream and no server-side event queue — deliberately: nothing exists in which the body of a 10-second prompt could
wait, be replayed or be logged (see shopfloor/store.py). The cost is latency of up to one polling interval; a prompt's
10 s are counted on the SERVER and the client is told the milliseconds remaining, so the expiry itself does not
depend on the poll.

THE CUSTOMER
  GET    /shopfloor/me/settings                         presence visibility, phone sharing (interim defaults)
  PUT    /shopfloor/me/settings
  GET    /shopfloor/me/sync                             prompts on screen now (with ms left), conversations, calls
  GET    /shopfloor/me/conversations
  GET    /shopfloor/me/blocks                           shops I blocked / muted
  DELETE /shopfloor/me/blocks/{shop_id}
  POST   /shopfloor/shops/{shop_id}/presence/heartbeat  "I am in this shop now" (the open shop page; lapses by itself)
  DELETE /shopfloor/shops/{shop_id}/presence/me         "I left"
  POST   /shopfloor/shops/{shop_id}/conversation        open the chat with the shop I am in
  POST   /shopfloor/prompts/{id}/open | /dismiss | /report
  …      /shopfloor/me/conversations/{cid}/…            see CONVERSATION below; plus /mute, /unmute, /calls
  POST   /shopfloor/me/calls/{id}/connected | /end | /failed | /signal ; GET …/signal?after=

A SHOP MEMBER (each needs the Commerce permission named; anything else is 404 / 403)
  GET    /shopfloor/shops/{shop_id}/sync                presence, conversations, ringing calls, my recent prompts
  GET    /shopfloor/shops/{shop_id}/presence            customers.presence.read
  POST   /shopfloor/shops/{shop_id}/prompts             customers.prompt.send — only to a customer on the floor NOW
  …      /shopfloor/shops/{shop_id}/conversations/{cid}/…   customers.conversation.read (+ .reply to write)
  GET    /shopfloor/shops/{shop_id}/conversations/{cid}/customer   customers.profile.read
  POST   /shopfloor/shops/{shop_id}/calls/{id}/accept | /decline   customers.call.answer
  POST   /shopfloor/shops/{shop_id}/calls/{id}/connected | /end | /failed | /signal ; GET …/signal?after=

CONVERSATION (both sides, under their prefix)
  GET  …/messages?after_seq=&before_seq=&limit=         POST …/messages   {kind: text | location | reference, …}
  POST …/attachments  (multipart: file, kind=image|audio, duration_ms, mic_consent)      GET …/attachments/{aid}
  POST …/read {seq}   POST …/end   POST …/block   POST …/unblock   POST …/report   GET …/references/{message_id}

OTHER
  GET  /shopfloor/ice-config        the ICE / TURN servers for a call (the TURN integration boundary)
  GET  /shopfloor/status            scanner, limits in force, interim decisions — for the UI and for operations
  GET  /shopfloor/moderation/reports ; POST /shopfloor/moderation/reports/{id}/resolve      Weespas staff / admin

Errors: ``detail`` is ``{"code": "<word>", …}``. A prompt's or a message's text never appears in an error, a log
line or a notification.
"""
from __future__ import annotations

import functools
import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from PE.weespas.core import db_context
from PE.weespas.core.database import get_db
from PE.weespas.models.user import User
from PE.weespas.services.auth_service import get_current_user, require_staff
from PE.weespas.shopfloor import attachments, calls, config as cfg, models as m, references, scanner, service, store
from PE.weespas.shopfloor import security as _security  # noqa: F401 — registers the row-security install hook
from PE.weespas.shopfloor import erasure as _erasure  # noqa: F401 — account erasure reaches the shop floor
from PE.weespas.shopfloor.service import Ctx, Problem

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/shopfloor", tags=["shop-floor"])

FORMAT = "pe-shop-floor/1"
ME = "/me/conversations/{conversation_id}"
SHOP = "/shops/{shop_id}/conversations/{conversation_id}"


def bound_db(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> Session:
    """The request's session, acting in the DATABASE as the signed-in user from here on."""
    db_context.bind(db, db_context.for_user(user))
    return db


def handled(fn):
    """Problem → {"code": …}; an unavailable volatile store → 503 (fail closed)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Problem as exc:
            headers = {"Retry-After": str(exc.extra["retry_after"])} if "retry_after" in exc.extra else None
            raise HTTPException(status_code=exc.status, detail={"code": exc.code, **exc.extra}, headers=headers)
        except store.StoreUnavailable:
            raise HTTPException(status_code=503, detail={"code": "shop-floor-unavailable"},
                                headers={"Retry-After": "2"})
    return wrapper


def _customer_ctx(conversation_id: str, db: Session = Depends(bound_db),
                  user: User = Depends(get_current_user)) -> Ctx:
    try:
        return service.customer_ctx(db, user, conversation_id)
    except Problem as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code})


def _member_ctx(shop_id: str, conversation_id: str, db: Session = Depends(bound_db),
                user: User = Depends(get_current_user)) -> Ctx:
    try:
        return service.member_ctx(db, user, shop_id, conversation_id)
    except Problem as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code})


def both(suffix: str, method: str, **kw):
    """Register one conversation operation for both sides: the customer's prefix and the member's."""
    def register(factory):
        for prefix, dep, tag in ((ME, _customer_ctx, "customer"), (SHOP, _member_ctx, "member")):
            endpoint = factory(dep)
            endpoint.__name__ = f"{endpoint.__name__}_{tag}"
            router.add_api_route(prefix + suffix, endpoint, methods=[method], **kw)
        return factory
    return register


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ----------------------------- status -----------------------------

@router.get("/status")
@handled
def status(_user: User = Depends(get_current_user)) -> dict:
    return {"format": FORMAT, "prompt_ttl_ms": cfg.PROMPT_TTL_MS, "scanner": scanner.status(),
            "limits": {name: {"limit": str(cfg.limit(name)), "bounds": what, "status": "NEEDS OWNER DECISION"}
                       for name, (_default, what, _why) in cfg.LIMIT_DEFAULTS.items()},
            "interim": {"OD-35": "no offline prompt queue; the prompt record keeps no content",
                        "OD-36": "customers are pseudonymous to shops unless they choose otherwise; no phone number "
                                 "without the explicit setting",
                        "OD-37": "only the customer starts a call; no recording"},
            "call_recording": False, "transport": "polling"}


@router.get("/ice-config")
@handled
def ice_config(user: User = Depends(get_current_user)) -> dict:
    return calls.ice_config(user)


# ----------------------------- the customer -----------------------------

class SettingsIn(_Body):
    presence_visibility: Optional[str] = Field(default=None, max_length=16)
    share_phone_with_shops: Optional[bool] = None


@router.get("/me/settings")
@handled
def my_settings(user: User = Depends(get_current_user)) -> dict:
    return service.settings_of(user)


@router.put("/me/settings")
@handled
def put_my_settings(body: SettingsIn, db: Session = Depends(bound_db),
                    user: User = Depends(get_current_user)) -> dict:
    return service.update_settings(db, user, presence_visibility=body.presence_visibility,
                                   share_phone_with_shops=body.share_phone_with_shops)


@router.get("/me/sync")
@handled
def my_sync(response: Response, db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
    response.headers["Cache-Control"] = "no-store"       # it may carry a prompt body: never cached anywhere
    return service.customer_sync(db, user)


@router.get("/me/conversations")
@handled
def my_conversations(db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
    return {"conversations": service.customer_conversations(db, user)}


@router.get("/me/blocks")
@handled
def my_blocks(db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
    return {"blocks": service.blocked_shops(db, user)}


@router.delete("/me/blocks/{shop_id}", status_code=204)
@handled
def my_unblock(shop_id: str, db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> Response:
    service.unblock_shop(db, user, shop_id)
    return Response(status_code=204)


@router.post("/shops/{shop_id}/presence/heartbeat")
@handled
def presence_heartbeat(shop_id: str, db: Session = Depends(bound_db),
                       user: User = Depends(get_current_user)) -> dict:
    return service.heartbeat(db, user, shop_id)


@router.delete("/shops/{shop_id}/presence/me", status_code=204)
@handled
def presence_leave(shop_id: str, user: User = Depends(get_current_user)) -> Response:
    service.leave(user, shop_id)
    return Response(status_code=204)


@router.post("/shops/{shop_id}/conversation")
@handled
def start_conversation(shop_id: str, db: Session = Depends(bound_db),
                       user: User = Depends(get_current_user)) -> dict:
    return service.start_conversation(db, user, shop_id)


@router.post("/prompts/{prompt_id}/open")
@handled
def prompt_open(prompt_id: str, db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
    return service.open_prompt(db, user, prompt_id)


@router.post("/prompts/{prompt_id}/dismiss")
@handled
def prompt_dismiss(prompt_id: str, db: Session = Depends(bound_db),
                   user: User = Depends(get_current_user)) -> dict:
    return service.dismiss_prompt(db, user, prompt_id)


class PromptReportIn(_Body):
    reason: str = Field(max_length=16)
    also_block: bool = True


@router.post("/prompts/{prompt_id}/report")
@handled
def prompt_report(prompt_id: str, body: PromptReportIn, db: Session = Depends(bound_db),
                  user: User = Depends(get_current_user)) -> dict:
    return service.report_prompt(db, user, prompt_id, reason=body.reason, also_block=body.also_block)


# ----------------------------- a shop member -----------------------------

@router.get("/shops/{shop_id}/sync")
@handled
def shop_sync(shop_id: str, response: Response, db: Session = Depends(bound_db),
              user: User = Depends(get_current_user)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return service.shop_sync(db, user, shop_id)


@router.get("/shops/{shop_id}/presence")
@handled
def shop_presence(shop_id: str, db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
    entries = service.shop_presence(db, user, shop_id)
    db.commit()
    return {"presence": entries}


class PromptIn(_Body):
    presence_ref: str = Field(min_length=8, max_length=64)
    body: str = Field(min_length=1, max_length=cfg.PROMPT_BODY_MAX * 2)


@router.post("/shops/{shop_id}/prompts", status_code=201)
@handled
def send_prompt(shop_id: str, body: PromptIn, db: Session = Depends(bound_db),
                user: User = Depends(get_current_user)) -> dict:
    return service.send_prompt(db, user, shop_id, body.presence_ref, body.body)


@router.get(SHOP + "/customer")
@handled
def conversation_customer(ctx: Ctx = Depends(_member_ctx), db: Session = Depends(bound_db)) -> dict:
    out = service.customer_profile(db, ctx)
    db.commit()
    return out


# ----------------------------- conversations: both sides -----------------------------

class MessageIn(_Body):
    kind: str = Field(max_length=12)
    body: Optional[str] = Field(default=None, max_length=cfg.MESSAGE_BODY_MAX * 2)
    lat: Optional[float] = None
    lng: Optional[float] = None
    accuracy_m: Optional[float] = None
    consent: bool = False                               # location: the sender's consent FOR THIS message
    reference_kind: Optional[str] = Field(default=None, max_length=16)
    reference_id: Optional[str] = Field(default=None, max_length=64)
    client_id: Optional[str] = Field(default=None, max_length=64, pattern="^[A-Za-z0-9_\\-]+$")


class ReadIn(_Body):
    seq: int = Field(ge=0)


class ReportIn(_Body):
    reason: str = Field(max_length=16)
    note: Optional[str] = Field(default=None, max_length=cfg.REPORT_NOTE_MAX)
    message_id: Optional[str] = Field(default=None, max_length=64)
    also_block: bool = False


@both("/messages", "GET")
def _messages(dep):
    @handled
    def list_messages(after_seq: int = Query(default=0, ge=0), before_seq: Optional[int] = Query(default=None, ge=1),
                      limit: int = Query(default=50, ge=1, le=200), ctx: Ctx = Depends(dep),
                      db: Session = Depends(bound_db)) -> dict:
        return service.messages(db, ctx, after_seq=after_seq, before_seq=before_seq, limit=limit)
    return list_messages


@both("/messages", "POST", status_code=201)
def _send(dep):
    @handled
    def send_message(body: MessageIn, ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        return service.send_message(db, ctx, kind=body.kind, body=body.body, lat=body.lat, lng=body.lng,
                                    accuracy_m=body.accuracy_m, consent=body.consent,
                                    reference_kind=body.reference_kind, reference_id=body.reference_id,
                                    client_id=body.client_id)
    return send_message


@both("/attachments", "POST", status_code=201)
def _attach(dep):
    @handled
    def send_attachment(file: UploadFile = File(...), kind: str = Form(...),
                        duration_ms: Optional[int] = Form(default=None, ge=0, le=3_600_000),
                        mic_consent: bool = Form(default=False),
                        client_id: Optional[str] = Form(default=None, max_length=64, pattern="^[A-Za-z0-9_\\-]+$"),
                        ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        if kind not in (m.ATT_IMAGE, m.ATT_AUDIO):
            raise Problem(422, "attachment-kind-unknown")
        limit = cfg.image_max_bytes() if kind == m.ATT_IMAGE else cfg.audio_max_bytes()
        try:
            data = attachments.read_upload(file.file, limit)
        except attachments.Refused as exc:
            raise Problem(exc.status, exc.code) from None
        return service.send_attachment(db, ctx, kind=kind, content_type=file.content_type or "", data=data,
                                       duration_ms=duration_ms, mic_consent=mic_consent, client_id=client_id)
    return send_attachment


@both("/attachments/{attachment_id}", "GET", response_class=FileResponse)
def _download(dep):
    @handled
    def get_attachment(attachment_id: str, ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)):
        row = db.query(m.Attachment).filter(m.Attachment.id == attachment_id,
                                            m.Attachment.conversation_id == ctx.conversation.id).first()
        path = attachments.released_path(row) if row is not None else None
        db.commit()
        if path is None:
            # unknown, another conversation's, quarantined, infected, unscanned: one answer
            raise Problem(404, "attachment-unavailable")
        return FileResponse(path, media_type=row.content_type, headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
            "Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'; sandbox"})
    return get_attachment


@both("/read", "POST")
def _read(dep):
    @handled
    def mark_read(body: ReadIn, ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        return service.mark_read(db, ctx, body.seq)
    return mark_read


@both("/end", "POST")
def _end(dep):
    @handled
    def end_conversation(ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        return service.end(db, ctx)
    return end_conversation


@both("/block", "POST")
def _block(dep):
    @handled
    def block_other_side(ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        return service.block(db, ctx, True)
    return block_other_side


@both("/unblock", "POST")
def _unblock(dep):
    @handled
    def unblock_other_side(ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        return service.block(db, ctx, False)
    return unblock_other_side


@both("/report", "POST", status_code=201)
def _report(dep):
    @handled
    def report_conversation(body: ReportIn, ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        return service.report(db, ctx, reason=body.reason, note=body.note, message_id=body.message_id,
                              also_block=body.also_block)
    return report_conversation


@both("/references/{message_id}", "GET")
def _reference(dep):
    @handled
    def resolve_reference(message_id: str, ctx: Ctx = Depends(dep), db: Session = Depends(bound_db)) -> dict:
        msg = db.query(m.Message).filter(m.Message.id == message_id,
                                         m.Message.conversation_id == ctx.conversation.id,
                                         m.Message.kind == m.MSG_REFERENCE).first()
        db.commit()
        if msg is None:
            raise Problem(404, "not-found")
        card = references.resolve(ctx.user, ctx.side, ctx.conversation.shop_id, msg.reference_kind, msg.reference_id)
        if card is None:
            # resolved as THIS viewer: not theirs, not permitted, gone, or Commerce unavailable
            return {"kind": msg.reference_kind, "id": msg.reference_id, "available": False}
        return {**card, "available": True}
    return resolve_reference


@router.post(ME + "/mute")
@handled
def mute(ctx: Ctx = Depends(_customer_ctx), db: Session = Depends(bound_db)) -> dict:
    return service.mute(db, ctx, True)


@router.post(ME + "/unmute")
@handled
def unmute(ctx: Ctx = Depends(_customer_ctx), db: Session = Depends(bound_db)) -> dict:
    return service.mute(db, ctx, False)


# ----------------------------- calls -----------------------------

class SignalIn(_Body):
    type: str = Field(max_length=12)
    payload: dict


@router.post(ME + "/calls", status_code=201)
@handled
def start_call(ctx: Ctx = Depends(_customer_ctx), db: Session = Depends(bound_db)) -> dict:
    """Only the customer starts a call (OD-37 interim)."""
    return calls.start(db, ctx)


@router.post(SHOP + "/calls", status_code=201)
@handled
def start_call_as_member(ctx: Ctx = Depends(_member_ctx), db: Session = Depends(bound_db)) -> dict:
    """Staff-initiated calls are GATED (OD-37 open): always 403 ``call-initiation-gated``."""
    return calls.start(db, ctx)


@router.post("/shops/{shop_id}/calls/{call_id}/accept")
@handled
def call_accept(shop_id: str, call_id: str, db: Session = Depends(bound_db),
                user: User = Depends(get_current_user)) -> dict:
    return calls.accept(db, user, shop_id, call_id)


@router.post("/shops/{shop_id}/calls/{call_id}/decline")
@handled
def call_decline(shop_id: str, call_id: str, db: Session = Depends(bound_db),
                 user: User = Depends(get_current_user)) -> dict:
    return calls.decline(db, user, shop_id, call_id)


def _call_routes(prefix: str, with_shop: bool, tag: str) -> None:
    def shop_of(kwargs):
        return kwargs.get("shop_id") if with_shop else None

    def make(name, fn):
        if with_shop:
            @handled
            def endpoint(shop_id: str, call_id: str, db: Session = Depends(bound_db),
                         user: User = Depends(get_current_user)) -> dict:
                return fn(db, user, call_id, shop_id)
        else:
            @handled
            def endpoint(call_id: str, db: Session = Depends(bound_db),
                         user: User = Depends(get_current_user)) -> dict:
                return fn(db, user, call_id, None)
        endpoint.__name__ = f"call_{name}_{tag}"
        return endpoint

    router.add_api_route(prefix + "/connected", make("connected", calls.connected), methods=["POST"])
    router.add_api_route(prefix + "/end", make("end", calls.end), methods=["POST"])
    router.add_api_route(prefix + "/failed", make(
        "failed", lambda db, user, call_id, shop_id: calls.end(db, user, call_id, shop_id, failed=True)),
        methods=["POST"])

    if with_shop:
        @handled
        def send(shop_id: str, call_id: str, body: SignalIn, db: Session = Depends(bound_db),
                 user: User = Depends(get_current_user)) -> dict:
            return calls.signal_send(db, user, call_id, shop_id, type=body.type, payload=body.payload)

        @handled
        def read(shop_id: str, call_id: str, response: Response, after: int = Query(default=0, ge=0),
                 db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
            response.headers["Cache-Control"] = "no-store"
            return calls.signal_read(db, user, call_id, shop_id, after)
    else:
        @handled
        def send(call_id: str, body: SignalIn, db: Session = Depends(bound_db),
                 user: User = Depends(get_current_user)) -> dict:
            return calls.signal_send(db, user, call_id, None, type=body.type, payload=body.payload)

        @handled
        def read(call_id: str, response: Response, after: int = Query(default=0, ge=0),
                 db: Session = Depends(bound_db), user: User = Depends(get_current_user)) -> dict:
            response.headers["Cache-Control"] = "no-store"
            return calls.signal_read(db, user, call_id, None, after)
    send.__name__, read.__name__ = f"call_signal_send_{tag}", f"call_signal_read_{tag}"
    router.add_api_route(prefix + "/signal", send, methods=["POST"])
    router.add_api_route(prefix + "/signal", read, methods=["GET"])


_call_routes("/me/calls/{call_id}", False, "customer")
_call_routes("/shops/{shop_id}/calls/{call_id}", True, "member")


# ----------------------------- moderation -----------------------------

@router.get("/moderation/reports")
@handled
def moderation_reports(state: str = Query(default="open", pattern="^(open|resolved)$"),
                       db: Session = Depends(bound_db), _staff: User = Depends(require_staff)) -> dict:
    return {"reports": service.reports_queue(db, state)}


@router.post("/moderation/reports/{report_id}/resolve")
@handled
def moderation_resolve(report_id: str, db: Session = Depends(bound_db),
                       staff: User = Depends(require_staff)) -> dict:
    return service.resolve_report(db, staff, report_id)
