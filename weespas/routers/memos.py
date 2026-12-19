"""Platform memos — staff write short notices; every signed-in user sees the active ones as dismissible banners.

Authority: the existing session authority and role model only. Writing / withdrawing / listing every memo is
``require_staff`` (platform staff or admin — services/auth_service.py); reading the caller's active memos and
dismissing one is ``get_current_user``. Every dismissal read or write is scoped by the caller's own id: there is
no parameter that names another user.

  POST /admin/memos                 create                       (staff / admin)
  GET  /admin/memos                 every memo, withdrawn too     (staff / admin)
  POST /admin/memos/{id}/withdraw   withdraw (idempotent)         (staff / admin)
  GET  /memos?placement=…           the caller's active memos     (signed in)
  POST /memos/{id}/dismiss          close one for the caller      (signed in; idempotent, 204)

ACTIVE = started (starts_at <= now), not ended (ends_at NULL or > now), not withdrawn, not dismissed by the caller.
Newest first (starts_at, then created_at), at most five.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import exists, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.core.database import get_db
from PE.weespas.models.memo import (
    BODY_MAX, LINK_LABEL_MAX, LINK_URL_MAX, TITLE_MAX, Memo, MemoDismissal,
)
from PE.weespas.models.user import User
from PE.weespas.services.auth_service import get_current_user, require_staff

router = APIRouter(tags=["memos"])

ACTIVE_LIMIT = 5
Severity = Literal["info", "important", "critical"]
Placement = Literal["workspace", "everywhere"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """Aware UTC. A naive value is read as UTC (SQLite hands stored values back naive)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _check_link_url(value: str) -> str:
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value) or "\\" in value:
        raise ValueError("link_url must not contain whitespace, control characters or backslashes")
    if value.startswith("/"):
        if value.startswith("//"):
            raise ValueError("link_url must be a relative path beginning with a single '/' or an https URL")
        return value
    parts = urlsplit(value)
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("link_url must be a relative path beginning with '/' or an https URL")
    return value


class MemoCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=TITLE_MAX)
    body: str = Field(..., min_length=1, max_length=BODY_MAX)
    severity: Severity = "info"
    placement: Placement = "everywhere"
    link_url: Optional[str] = Field(None, max_length=LINK_URL_MAX)
    link_label: Optional[str] = Field(None, max_length=LINK_LABEL_MAX)
    starts_at: Optional[datetime] = None      # default: now
    ends_at: Optional[datetime] = None        # default: until withdrawn

    @field_validator("title", "body")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v

    @field_validator("link_url", "link_label")
    @classmethod
    def _blank_is_none(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("link_url")
    @classmethod
    def _link(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else _check_link_url(v)

    @model_validator(mode="after")
    def _window_and_link(self) -> "MemoCreate":
        if self.link_label and not self.link_url:
            raise ValueError("link_label needs a link_url")
        self.starts_at = _utc(self.starts_at) or _now()
        self.ends_at = _utc(self.ends_at)
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        return self


class MemoOut(BaseModel):
    id: str
    title: str
    body: str
    severity: str
    placement: str
    link_url: Optional[str] = None
    link_label: Optional[str] = None
    starts_at: datetime
    ends_at: Optional[datetime] = None


class MemoAdminOut(MemoOut):
    created_by: Optional[str] = None
    created_at: Optional[datetime] = None
    withdrawn_at: Optional[datetime] = None
    status: Literal["scheduled", "active", "ended", "withdrawn"]


def _status(m: Memo, now: datetime) -> str:
    if m.withdrawn_at is not None:
        return "withdrawn"
    if _utc(m.starts_at) > now:
        return "scheduled"
    if m.ends_at is not None and _utc(m.ends_at) <= now:
        return "ended"
    return "active"


def _out(m: Memo) -> MemoOut:
    return MemoOut(id=m.id, title=m.title, body=m.body, severity=m.severity, placement=m.placement,
                   link_url=m.link_url, link_label=m.link_label,
                   starts_at=_utc(m.starts_at), ends_at=_utc(m.ends_at))


def _admin_out(m: Memo, now: datetime) -> MemoAdminOut:
    return MemoAdminOut(**_out(m).model_dump(), created_by=m.created_by, created_at=_utc(m.created_at),
                        withdrawn_at=_utc(m.withdrawn_at), status=_status(m, now))


# ---- staff / admin --------------------------------------------------------------------------------

@router.post("/admin/memos", response_model=MemoAdminOut, status_code=status.HTTP_201_CREATED,
             summary="Create a platform memo (staff / admin)")
def create_memo(payload: MemoCreate, db: Session = Depends(get_db),
                current_user: User = Depends(require_staff)):
    m = Memo(title=payload.title, body=payload.body, severity=payload.severity, placement=payload.placement,
             link_url=payload.link_url, link_label=payload.link_label,
             starts_at=payload.starts_at, ends_at=payload.ends_at,
             created_by=current_user.id, created_at=_now())
    db.add(m)
    db.commit()
    db.refresh(m)
    return _admin_out(m, _now())


@router.get("/admin/memos", response_model=List[MemoAdminOut],
            summary="Every platform memo, withdrawn ones included (staff / admin)")
def list_all_memos(limit: int = Query(100, ge=1, le=200), db: Session = Depends(get_db),
                   current_user: User = Depends(require_staff)):
    rows = db.query(Memo).order_by(Memo.created_at.desc(), Memo.id.desc()).limit(limit).all()
    now = _now()
    return [_admin_out(m, now) for m in rows]


@router.post("/admin/memos/{memo_id}/withdraw", response_model=MemoAdminOut,
             summary="Withdraw a platform memo (staff / admin; idempotent)")
def withdraw_memo(memo_id: str, db: Session = Depends(get_db),
                  current_user: User = Depends(require_staff)):
    m = db.query(Memo).filter(Memo.id == memo_id).first()
    if m is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memo not found")
    if m.withdrawn_at is None:
        m.withdrawn_at = _now()
        db.commit()
        db.refresh(m)
    return _admin_out(m, _now())


# ---- every signed-in user ---------------------------------------------------------------------------

@router.get("/memos", response_model=List[MemoOut], summary="The caller's active memos for one placement")
def list_active_memos(placement: Placement = Query("everywhere"), db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)):
    now = _now()
    dismissed = exists().where(MemoDismissal.memo_id == Memo.id, MemoDismissal.user_id == current_user.id)
    rows = (db.query(Memo)
            .filter(Memo.placement == placement,
                    Memo.withdrawn_at.is_(None),
                    Memo.starts_at <= now,
                    or_(Memo.ends_at.is_(None), Memo.ends_at > now),
                    ~dismissed)
            .order_by(Memo.starts_at.desc(), Memo.created_at.desc(), Memo.id.desc())
            .limit(ACTIVE_LIMIT)
            .all())
    return [_out(m) for m in rows]


@router.post("/memos/{memo_id}/dismiss", status_code=status.HTTP_204_NO_CONTENT,
             summary="Close a memo for the caller (idempotent)")
def dismiss_memo(memo_id: str, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)):
    if db.query(Memo.id).filter(Memo.id == memo_id).first() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Memo not found")
    already = (db.query(MemoDismissal.memo_id)
               .filter(MemoDismissal.memo_id == memo_id, MemoDismissal.user_id == current_user.id).first())
    if already is None:
        db.add(MemoDismissal(memo_id=memo_id, user_id=current_user.id, dismissed_at=_now()))
        try:
            db.commit()
        except IntegrityError:          # a concurrent dismiss of the same memo by the same user won
            db.rollback()
    return None
