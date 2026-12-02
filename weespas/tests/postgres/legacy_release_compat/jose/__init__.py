"""A stand-in for python-jose, for HISTORICAL release trees run by tests only (see ../README.md)."""
from .exceptions import ExpiredSignatureError, JOSEError, JWKError, JWTClaimsError, JWTError  # noqa: F401
from . import jwk, jwt  # noqa: F401

__version__ = "0+pe.legacy-release-compat"
