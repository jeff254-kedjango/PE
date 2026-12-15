"""A SYNTHETIC Project Owner — for DISPOSABLE test databases only (2026-12-15).

Production holds no key of issuer ``pe-project-owner``: no Owner decision can be recorded there, and every dependent
authority is default-deny. The suites prove the mechanism with a key generated HERE, in memory, per test database,
registered ONLY in that disposable database (exactly as the Owner's real public key would be registered by the
provisioning credential), and signing SYNTHETIC decisions. Nothing here is written to a file, a seed, a migration or a
configuration; the key dies with the test process.

``RECORDER`` is the active harness's way of recording a decision into ITS database (set by tests/conftest.py
``db_session`` for SQLite and the PostgreSQL template mode, and by tests/operations_pg_support.py ``serving``):
    RECORDER(kind, document_text) -> decision id
"""
from __future__ import annotations

import json
from typing import Callable, Optional

from sqlalchemy import create_engine, event, text

from PE.commerce.core import owner_decisions as OD
from PE.ops.db import assertions as A

SUBJECT = "test-project-owner-SYNTHETIC"
RECORDER: Optional[Callable[[str, str], int]] = None


class TestOwner:
    """A synthetic Project-Owner key: TEST-ONLY, never policy."""
    __test__ = False                                       # not a pytest class

    def __init__(self, tag: str):
        self.signer, self.public_pem = A.generate_signer(f"test-owner-{tag}", A.ISSUER_PROJECT_OWNER)

    @property
    def kid(self) -> str:
        return self.signer.kid

    def register(self, conn, presenter_role: str) -> None:
        """Register the PUBLIC key in a disposable database (superuser / provisioning connection)."""
        A.register_key(conn, kid=self.signer.kid, issuer=A.ISSUER_PROJECT_OWNER, audience=A.AUD_COMMERCE,
                       public_pem=self.public_pem, purposes=[A.PURPOSE_OWNER_DECISION], presenters=[presenter_role],
                       max_lifetime_s=300)

    def sign(self, kind: str, document_text: str, *, presenter: Optional[A.Presenter] = None, **claims) -> str:
        extra = {"dkd": kind, "dsh": OD.digest(document_text), "okid": self.signer.kid, **claims}
        return self.signer.mint(audience=A.AUD_COMMERCE, purpose=A.PURPOSE_OWNER_DECISION, subject=SUBJECT,
                                cnf=(presenter or A.process_presenter()).jwk(), extra=extra)


def text_of(document: dict) -> str:
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def owner_engine(url, migrator: str, owner_role: str):
    """The MIGRATION credential on ``url``: log in as the migrator, SET ROLE the owner (as db_migrate does)."""
    eng = create_engine(url.set(username=migrator, password=None))

    @event.listens_for(eng, "connect")
    def _own(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {owner_role}")
        cur.close()
        dbapi_conn.commit()
    return eng


def pg_recorder(engine, owner: TestOwner) -> Callable[[str, str], int]:
    def record(kind: str, document_text: str) -> int:
        with engine.begin() as c:
            return OD.record(c, kind=kind, document_text=document_text, owner_kid=owner.kid,
                             assertion=owner.sign(kind, document_text))
    return record


def sqlite_recorder(session) -> Callable[[str, str], int]:
    """SQLite has no verifier: the row is written as given (the service honours it only outside production)."""
    def record(kind: str, document_text: str) -> int:
        decision_id = session.execute(text(
            "INSERT INTO owner_decisions (kind, document, document_sha256, owner_kid, recorded_at) "
            "VALUES (:k, :d, :h, 'sqlite-test-owner-SYNTHETIC', CURRENT_TIMESTAMP)"),
            {"k": kind, "d": document_text, "h": OD.digest(document_text)}).lastrowid
        session.commit()
        return decision_id
    return record
