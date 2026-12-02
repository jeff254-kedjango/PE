"""jose.jwt for the historical trees, on PyJWT (see ../README.md)."""
import jwt as _pyjwt

from .exceptions import ExpiredSignatureError, JWTClaimsError, JWTError

_CLAIM_ERRORS = (_pyjwt.InvalidAudienceError, _pyjwt.InvalidIssuerError, _pyjwt.ImmatureSignatureError,
                 _pyjwt.InvalidIssuedAtError, _pyjwt.MissingRequiredClaimError)


def encode(claims, key, algorithm="HS256", headers=None, access_token=None):
    try:
        return _pyjwt.encode(dict(claims), key, algorithm=algorithm, headers=headers)
    except Exception as exc:
        raise JWTError(str(exc)) from exc


def decode(token, key, algorithms=None, options=None, audience=None, issuer=None, subject=None,
           access_token=None):
    if isinstance(algorithms, str):
        algorithms = [algorithms]
    try:
        claims = _pyjwt.decode(token, key, algorithms=algorithms, audience=audience, issuer=issuer)
    except _pyjwt.ExpiredSignatureError as exc:
        raise ExpiredSignatureError(str(exc)) from exc
    except _CLAIM_ERRORS as exc:
        raise JWTClaimsError(str(exc)) from exc
    except Exception as exc:
        raise JWTError(str(exc)) from exc
    if subject is not None and claims.get("sub") != subject:
        raise JWTClaimsError("Invalid subject")
    return claims


def get_unverified_header(token):
    try:
        return _pyjwt.get_unverified_header(token)
    except Exception as exc:
        raise JWTError(str(exc)) from exc


get_unverified_headers = get_unverified_header


def get_unverified_claims(token):
    try:
        return _pyjwt.decode(token, options={"verify_signature": False})
    except Exception as exc:
        raise JWTError(str(exc)) from exc
