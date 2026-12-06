"""The database-assertion key registrations of the real-process stacks (dev/e2e) — ONE definition, tested.

A stack that stands in for the Weespas session authority must register the authority's PUBLIC key in each database
that verifies its assertions, once per PURPOSE BINDING (ops/db/assertions.py PROFILES): one key id = one
(issuer, audience, purposes, presenters). For the Commerce database that is TWO registrations of the same public key:

    <kid>           profile commerce-tenant   purpose tenant            presented by commerce_app
    <kid>.review    profile commerce-review   purpose building_review   presented by commerce_references

Registering only the review id (the WS2 stack did, after OD-30 was enforced by the database) leaves every tenant
assertion refused — "database assertion refused: unknown key" on the first shop creation (M7 release-gate failure,
closed 2026-12-06). The two stay separate: neither registration is given the other's purpose or presenter.

`presenter`: a single-role DEVELOPMENT database (the WS2 stack runs Commerce on one role) has one credential that
presents everything — name it. None (a production-provisioned database): each profile's own presenters, with `prefix`.
"""
from __future__ import annotations

from typing import Optional

from PE.ops.db import assertions as A

REVIEW_SUFFIX = ".review"


def commerce_registrations(kid: str, *, presenter: Optional[str] = None, prefix: str = "") -> list[dict]:
    """What to register in a Commerce database for an authority key `kid` (no key material)."""
    out = []
    for key_id, profile in ((kid, "commerce-tenant"), (kid + REVIEW_SUFFIX, "commerce-review")):
        prof = A.PROFILES[profile]
        out.append({"kid": key_id, "profile": profile, "issuer": prof["issuer"], "audience": prof["audience"],
                    "purposes": tuple(prof["purposes"]),
                    "presenters": (presenter,) if presenter else tuple(prefix + r for r in prof["presenters"])})
    return out


def register(conn, public_pem: str, registrations: list[dict], *, max_lifetime_s: int = 300) -> None:
    """Register `registrations` on `conn` (the provisioning / owning credential), skipping ids already present."""
    from sqlalchemy import text
    for r in registrations:
        if conn.execute(text("SELECT 1 FROM pe_auth.issuer_key WHERE kid = :k"), {"k": r["kid"]}).first():
            continue
        A.register_key(conn, kid=r["kid"], issuer=r["issuer"], audience=r["audience"], public_pem=public_pem,
                       purposes=list(r["purposes"]), presenters=list(r["presenters"]), max_lifetime_s=max_lifetime_s)


def registered(conn, audience: str) -> dict:
    """kid → (issuer, audience, purposes, presenters, in force) as the DATABASE holds them."""
    from sqlalchemy import text
    return {r[0]: (r[1], r[2], tuple(r[3]), tuple(r[4]), r[5]) for r in conn.execute(text(
        "SELECT kid, issuer, audience, purposes, presenters, revoked_at IS NULL AND (not_after IS NULL OR not_after > now()) "
        "FROM pe_auth.issuer_key WHERE audience = :a ORDER BY kid"), {"a": audience})}
