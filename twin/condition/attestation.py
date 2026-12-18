"""The Weespas ownership attestation (M12).

Ownership of a property is Weespas's fact: the twin holds no owner. When the verified owner of a Weespas property that
is linked to a building acts on that building, the Weespas API signs — with the SAME RS256 key that signs the session
tokens the twin API already verifies — a short-lived statement:

    {"scope": "twin:property_owner", "sub": <the owner's Weespas subject>, "wsp": <wsp:building:…>,
     "prop": <the Weespas property id>, "iat", "exp" (at most 300 s after iat), "jti"}

The twin API verifies the signature and expiry with its configured public key, and that the attestation is for THIS
session's subject and THIS building, before it records an ownership link (twin 0028: twin_condition_owner_attest). A
session token is never an attestation and an attestation is never a session token (different scope). Nothing here is
an identity of the caller: WHO is asking is the session, verified by the session authority and, in the database, by
the authority's assertion.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import jwt

SCOPE = "twin:property_owner"
HEADER = "X-Weespas-Ownership-Attestation"
MAX_LIFETIME_S = 300
_PROPERTY_REF = re.compile(r"^[A-Za-z0-9_.:-]{1,100}\Z")


class AttestationRefused(Exception):
    """The attestation is not acceptable. `reason` is a machine code for the audit trail (never the token)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Attestation:
    subject: str
    wsp_id: str
    property_ref: str
    sha256: str
    expires_at: int


def verify(token: str, *, public_key: str, algorithm: str, subject: str, wsp_id: str) -> Attestation:
    """The verified attestation for (subject, wsp_id), or AttestationRefused."""
    if not token or len(token) > 4096:
        raise AttestationRefused("attestation_missing")
    try:
        claims = jwt.decode(token, public_key, algorithms=[algorithm],
                            options={"require": ["exp", "iat", "sub", "jti"], "verify_aud": False, "verify_iss": False})
    except jwt.ExpiredSignatureError:
        raise AttestationRefused("attestation_expired") from None
    except jwt.PyJWTError:
        raise AttestationRefused("attestation_invalid") from None
    if claims.get("scope") != SCOPE:
        raise AttestationRefused("attestation_wrong_scope")
    if not isinstance(claims.get("exp"), (int, float)) or not isinstance(claims.get("iat"), (int, float)) \
            or claims["exp"] - claims["iat"] > MAX_LIFETIME_S or claims["exp"] <= claims["iat"]:
        raise AttestationRefused("attestation_lifetime")
    if claims.get("sub") != subject:
        raise AttestationRefused("attestation_other_subject")
    if claims.get("wsp") != wsp_id:
        raise AttestationRefused("attestation_other_building")
    prop = claims.get("prop")
    if not isinstance(prop, str) or not _PROPERTY_REF.match(prop):
        raise AttestationRefused("attestation_property")
    return Attestation(subject=subject, wsp_id=wsp_id, property_ref=prop,
                       sha256=hashlib.sha256(token.encode()).hexdigest(), expires_at=int(claims["exp"]))
