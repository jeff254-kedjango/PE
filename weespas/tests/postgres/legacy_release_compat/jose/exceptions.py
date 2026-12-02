"""The exception names of python-jose (see ../README.md)."""


class JOSEError(Exception):
    pass


class JWTError(JOSEError):
    pass


class ExpiredSignatureError(JWTError):
    pass


class JWTClaimsError(JWTError):
    pass


class JWKError(JOSEError):
    pass
