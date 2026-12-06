"""Create an issuer's database-assertion key pair (ops/db/assertions.py).

    python -m PE.ops.db.assertion_keys generate --private /secure/path/authority-db.pem --public authority-db.pub.pem

The PRIVATE key goes to the issuer process only (mode 0600, created exclusively — an existing file is never
overwritten): the Weespas session authority (AUTHORITY_DB_ASSERTION_KEY_PATH), the Weespas API or workers
(DB_ASSERTION_KEY_PATH). The PUBLIC key is registered in each database that must accept the issuer's assertions:

    python -m PE.ops.db assertion-key-register --service commerce --database commerce \\
        --profile commerce-tenant --kid authority-2026-12 --public-key authority-db.pub.pem

Rotation: create a new pair under a new kid, register it, switch the issuer to it, then revoke the old kid
(`assertion-key-revoke`) once assertions signed with it have expired (≤ the key's max lifetime).
"""
from __future__ import annotations

import argparse
import os
import sys

from PE.ops.db import assertions as A


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.ops.db.assertion_keys", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("generate",))
    ap.add_argument("--private", required=True, help="where to write the PRIVATE key (created 0600, never overwritten)")
    ap.add_argument("--public", required=True, help="where to write the PUBLIC key (what is registered)")
    ap.add_argument("--bits", type=int, default=3072, choices=(2048, 3072, 4096))
    a = ap.parse_args(argv)
    signer, public_pem = A.generate_signer("unregistered", "unregistered", bits=a.bits)
    try:
        fd = os.open(a.private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"error: {a.private} exists — a key file is never overwritten", file=sys.stderr)
        return 2
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(signer.private_pem)
    with open(a.public, "w", encoding="ascii") as fh:
        fh.write(public_pem)
    _n, _e, fp = A.public_numbers(public_pem)
    print(f"generated RSA-{a.bits}: private {a.private} (0600), public {a.public}, spki sha256 {fp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
