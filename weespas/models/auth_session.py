"""One authenticated device session — what "Sign out" on a device actually ends.

Created by the server at every sign-in (password, phone code, completed sign-up). Its id is
the `sid` claim of every token minted for that sign-in — the Weespas access token and the
commerce / InSAR tokens derived from it — so revoking this one row ends exactly that device:
`get_current_user` refuses a token whose session is revoked (or unknown), and the shared
store tells commerce / InSAR (services/session_store.py).

Not the same thing as `user_sessions` (models/analytics.py): that table is anonymous-visitor
analytics keyed by a cookie, never bound to a credential, so deleting one of its rows never
signed anything out.

Account-wide revocation (users.auth_epoch) is independent and unchanged: an epoch bump ends
every token of the account whatever its session; revoking a session leaves the epoch alone.
"""
import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, String
from sqlalchemy.sql import func

from PE.weespas.core.database import Base


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    # Server-generated (uuid4): a client can never choose or supply it.
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    user_agent = Column(String(500), nullable=True)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=True)
    # Set once, never cleared: a revoked session stays revoked; signing in again creates a new one.
    revoked_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("idx_auth_sessions_user_active", "user_id", "revoked_at"),)


from PE.weespas.models import auth_invariants as _auth_invariants  # noqa: E402

_auth_invariants.install(Base.metadata)
