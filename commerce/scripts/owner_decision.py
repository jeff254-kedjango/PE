"""Project-Owner decisions — the operator's tool (2026-12-15). It signs NOTHING and decides NOTHING.

    python -m PE.commerce.scripts.owner_decision digest FILE
        print the SHA-256 (claim ``dsh``) of a decision document, byte-exact, for the Owner to sign
    python -m PE.commerce.scripts.owner_decision presenter-key OUT.pem
        generate the presenting process's ephemeral key (private half to OUT.pem, mode 0600) and print the public JWK
        the Owner binds into the assertion (claim ``cnf``)
    python -m PE.commerce.scripts.owner_decision record --kind financial_authority --document FILE \
            --owner-kid KID --assertion FILE --presenter-key OUT.pem
        present the Owner's signed assertion and append the decision (COMMERCE_MIGRATION_DATABASE_URL, SET ROLE the
        owner): PostgreSQL verifies the signature and every claim; a refusal writes nothing
    python -m PE.commerce.scripts.owner_decision status
        read-only: the latest decision, the authority in force, the Project-Owner keys registered

Exit: 0 done, 2 refused / failed. See docs/commerce/financial-authority.md for the Owner's steps.
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def _engine():
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool
    url = os.environ.get("COMMERCE_MIGRATION_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("COMMERCE_MIGRATION_DATABASE_URL is required (the migration credential)")
    role = os.environ.get("COMMERCE_MIGRATION_SET_ROLE", "").strip() or "commerce_owner"
    eng = create_engine(url, poolclass=NullPool)

    @event.listens_for(eng, "connect")
    def _set_role(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f'SET ROLE "{role}"')
        cur.close()
        dbapi_conn.commit()
    return eng


def main(argv=None) -> int:
    from PE.commerce.core import owner_decisions as OD
    from PE.ops.db import assertions as A
    ap = argparse.ArgumentParser(prog="python -m PE.commerce.scripts.owner_decision", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    d = sub.add_parser("digest")
    d.add_argument("file")
    k = sub.add_parser("presenter-key")
    k.add_argument("out")
    r = sub.add_parser("record")
    r.add_argument("--kind", required=True, choices=("financial_authority",))
    r.add_argument("--document", required=True)
    r.add_argument("--owner-kid", required=True)
    r.add_argument("--assertion", required=True)
    r.add_argument("--presenter-key", required=True)
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.command == "digest":
        with open(a.file, "rb") as fh:
            print(OD.digest(fh.read().decode("utf-8")))
        return 0
    if a.command == "presenter-key":
        from cryptography.hazmat.primitives import serialization
        p = A.Presenter()
        fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(p._key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        print(json.dumps(p.jwk()))
        return 0
    eng = _engine()
    try:
        if a.command == "status":
            with eng.connect() as c:
                print(json.dumps(OD.status(c), default=str, indent=2))
            return 0
        from cryptography.hazmat.primitives import serialization
        with open(a.presenter_key, "rb") as fh:
            presenter = A.Presenter(serialization.load_pem_private_key(fh.read(), password=None))
        with open(a.document, "rb") as fh:
            document_text = fh.read().decode("utf-8")
        with open(a.assertion, "r", encoding="ascii") as fh:
            assertion = fh.read().strip()
        try:
            with eng.begin() as c:
                decision_id = OD.record(c, kind=a.kind, document_text=document_text, owner_kid=a.owner_kid,
                                        assertion=assertion, presenter=presenter)
        except Exception as exc:  # noqa: BLE001 — the database's refusal, reported and nothing written
            print(f"refused: {exc.__class__.__name__}: {str(exc).splitlines()[0]}", file=sys.stderr)
            return 2
        print(json.dumps({"recorded": decision_id, "document_sha256": OD.digest(document_text)}))
        return 0
    finally:
        eng.dispose()


if __name__ == "__main__":
    sys.exit(main())
