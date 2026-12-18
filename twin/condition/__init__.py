"""M12 — building condition and property intelligence (twin migration 0028).

Condition attributes are ASSERTIONS (04 §5): rows of the existing ``attribute_assertion`` table for the attributes of a
controlled vocabulary (``condition_attribute``), each with its provenance, confidence (``None`` = UNKNOWN, never 1),
evidence state and two time dimensions. The current value is the existing precedence view ``v_attribute_current``;
conflicting live values are all kept and shown.

    vocabulary.py    the contract texts: what every payload says, the precedence, the source categories
    attestation.py   the Weespas ownership attestation the twin API verifies before it records an ownership link
    service.py       the database operations (public read; the audited owner path) and the shape of a payload
    insar.py         the M7 dependency: which InSAR outputs exist, and remote-sensing assertions from measured ones

An owner-submitted assertion is NOT a professional certification, a regulatory determination or a safety guarantee;
professional verification (M13: verified credential + active assignment) is not installed.
"""
from .vocabulary import CONTRACT, DEVELOPMENT_LABEL, DISCLAIMER, PROVENANCE_MISSING  # noqa: F401
