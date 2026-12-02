"""jose.jwk.construct for the historical trees: the parsed key, which jose.jwt.encode (this package) accepts."""
from cryptography.hazmat.primitives import serialization

from .exceptions import JWKError


def construct(key_data, algorithm=None):
    raw = key_data.encode() if isinstance(key_data, str) else key_data
    try:
        if b"PRIVATE KEY" in raw:
            return serialization.load_pem_private_key(raw, password=None)
        if b"PUBLIC KEY" in raw:
            return serialization.load_pem_public_key(raw)
    except Exception as exc:
        raise JWKError(str(exc)) from exc
    return key_data          # an HMAC secret
