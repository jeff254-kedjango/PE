"""This process's database identity assertions (M7 security hardening; mechanism: ops/db/assertions.py).

Two signers, each from its own key file (core/config.py):

  * ``document_signer()``  — DB_ASSERTION_KEY_PATH, issuer DB_ASSERTION_ISSUER: the API (``weespas-api``: the
    signed-in user, the listing-state purpose) or the workers (``weespas-worker``: retention, listing state). The
    assertion tells PostgreSQL who a property-document transaction acts for (core/db_context.py);
  * ``authority_signer()`` — AUTHORITY_DB_ASSERTION_KEY_PATH, issuer ``weespas-authority``: the session authority's
    answer to Commerce and the twin API carries one (routers/internal_auth.py), which THEIR databases verify.

The private keys stay in this process. The database holds the public halves only, registered per purpose and per
presenting credential, so the API key is useless on the worker credential and the reverse, and neither can assert a
Commerce or twin principal.
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

from PE.ops.db import assertions as A
from PE.weespas.core.config import settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: dict[str, Optional[A.Signer]] = {}
# Tests: signers of a disposable database (override(document=…, authority=…); override() clears). A ``document``
# override may also be a callable(connection) -> Signer: one test process stands in for the API AND the workers, each
# of which has its own key in production (chosen here by the credential that presents it).
_overrides: dict[str, object] = {}


def override(**signers: Optional[A.Signer]) -> None:
    _overrides.clear()
    _overrides.update(signers)


def _load(name: str, path: str, kid: str, issuer: str, ttl: int, connection=None) -> Optional[A.Signer]:
    if name in _overrides:
        chosen = _overrides[name]
        return chosen(connection) if callable(chosen) else chosen
    with _lock:
        if name not in _cache:
            _cache[name] = A.load_signer(key_path=path, kid=kid, issuer=issuer, lifetime_s=ttl)
            if _cache[name] is None:
                logger.warning("db_assertions.%s_not_configured (the database will open no private row for it)", name)
        return _cache[name]


def document_signer(connection=None) -> Optional[A.Signer]:
    return _load("document", settings.db_assertion_key_path, settings.db_assertion_kid,
                 settings.db_assertion_issuer, int(settings.db_assertion_ttl_s), connection)


def authority_signer() -> Optional[A.Signer]:
    return _load("authority", settings.authority_db_assertion_key_path, settings.authority_db_assertion_kid,
                 A.ISSUER_AUTHORITY, int(settings.authority_db_assertion_ttl_s))
