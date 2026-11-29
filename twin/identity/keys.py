"""Identifier rules of the three identity levels — the Python side of what the database enforces.

`source_record_key` is computed by the DATABASE (twin_source_record_key, migration 0006) when evidence is
imported; the function here is the same rule, used to verify it independently and to address a record from
outside the database. Stability, per identifier:

  source_record_key   stable for a re-import of the SAME release and file (it hashes the file's SHA-256, the
                      locator and the record hash). A new release, or a re-ordered / edited file, has other
                      keys: it identifies an occurrence, not a building, and says nothing across releases.
  M4 footprint_id     content-derived within a source (Google: plus code + WKT; Microsoft: geometry text; OSM:
                      element type/id). Survives a release only while that content is unchanged — and an OSM
                      element keeps its id when its geometry changes. Scoped to a run when stored.
  line / row number   a locator inside one file. Never an identity.
  candidate_id        scoped to one M4 processing run. The same id in another run is NOT the same building.
  wsp_id              permanent. Issued once, by an admission; never changed, never reused.
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional

# \Z, not $: in Python `$` also matches before a trailing newline, so "wsp:building:…\n" would pass as an identifier.
SOURCE_RECORD_KEY_RE = re.compile(r"^srk1:[0-9a-f]{32}\Z")
WSP_ID_RE = re.compile(r"^wsp:([a-z_]+):([0-9A-HJKMNP-TV-Z]{26})\Z")
CANDIDATE_ID_RE = re.compile(r"^m4cand:[0-9a-f]{12}:[0-9a-f]{20}\Z")
PROCESSING_RUN_ID_RE = re.compile(r"^m4run-[0-9a-f]{16}(\+sample-[0-9a-f]{12})?\Z")
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def source_record_key(source_id: str, source_release: str, file_sha256: str, source_locator: str,
                      record_sha256: Optional[str]) -> str:
    """The rule of twin_source_record_key(): the source, its release, the file's content hash, the locator in
    the file and the record's own hash where the source gives one (OSM: none — the element is the locator)."""
    text = "\n".join((source_id, source_release, file_sha256, source_locator, record_sha256 or ""))
    return "srk1:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def ulid_timestamp_ms(wsp_id: str) -> int:
    """Milliseconds since the epoch encoded in the ULID of a wsp: identifier (when it was minted)."""
    m = WSP_ID_RE.match(wsp_id)
    if not m:
        raise ValueError(f"not a wsp: identifier: {wsp_id!r}")
    ms = 0
    for ch in m.group(2)[:10]:
        ms = ms * 32 + _CROCKFORD.index(ch)
    return ms


# ---- ULID (the 26 characters after wsp:<kind>:) — M5.1b ----------------------------------------------------------
# A ULID is a 128-bit value: 48 bits of milliseconds since the Unix epoch, then 80 random bits, written as 26
# Crockford base32 characters (26 × 5 = 130 bits, so the first character carries only 3 bits: it is 0–7).
# twin_mint_wsp_id() (migration 0007) mints them in the database; these functions are the same rule in Python,
# used to validate an identifier and to verify what the database minted. Minting is NOT deterministic and must
# not be: the random part is what makes an identifier unguessable and independent of geography, source and run.
# What is deterministic is the encoding — one value, one text — and the source_record_key above.
ULID_MAX_TIMESTAMP_MS = (1 << 48) - 1
CANONICAL_WSP_ID_RE = re.compile(r"^wsp:([a-z_]+):([0-7][0-9A-HJKMNP-TV-Z]{25})\Z")


def encode_ulid(timestamp_ms: int, randomness: bytes) -> str:
    """The canonical text of (timestamp, 80 random bits). Deterministic: the same inputs give the same text."""
    if not 0 <= timestamp_ms <= ULID_MAX_TIMESTAMP_MS:
        raise ValueError(f"a ULID timestamp is 0..{ULID_MAX_TIMESTAMP_MS} ms, got {timestamp_ms}")
    if len(randomness) != 10:
        raise ValueError("a ULID carries exactly 80 random bits (10 bytes)")
    value = (timestamp_ms << 80) | int.from_bytes(randomness, "big")
    return "".join(_CROCKFORD[(value >> (5 * (25 - i))) & 31] for i in range(26))


def decode_ulid(ulid: str) -> tuple[int, bytes]:
    """(timestamp in ms, the 10 random bytes) of a canonical ULID. Refuses anything that is not one: another
    length, a character outside the Crockford alphabet (I, L, O, U and lower case are not accepted — an
    identifier has ONE spelling), or a first character above 7 (more than 128 bits)."""
    if len(ulid) != 26:
        raise ValueError(f"a ULID has 26 characters, got {len(ulid)}")
    value = 0
    for ch in ulid:
        i = _CROCKFORD.find(ch)
        if i < 0:
            raise ValueError(f"{ch!r} is not a canonical Crockford base32 character")
        value = value * 32 + i
    if value >> 128:
        raise ValueError("the first character of a ULID is 0-7: this text encodes more than 128 bits")
    return value >> 80, (value & ((1 << 80) - 1)).to_bytes(10, "big")


def parse_wsp_id(wsp_id: str) -> dict:
    """{'kind', 'ulid', 'timestamp_ms'} of a canonical wsp: identifier; ValueError otherwise."""
    m = CANONICAL_WSP_ID_RE.match(wsp_id or "")
    if not m:
        raise ValueError(f"not a canonical wsp: identifier: {wsp_id!r}")
    ms, _ = decode_ulid(m.group(2))
    return {"kind": m.group(1), "ulid": m.group(2), "timestamp_ms": ms}


def is_canonical_wsp_id(wsp_id: str) -> bool:
    try:
        parse_wsp_id(wsp_id)
        return True
    except ValueError:
        return False
