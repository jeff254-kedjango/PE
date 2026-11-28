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

SOURCE_RECORD_KEY_RE = re.compile(r"^srk1:[0-9a-f]{32}$")
WSP_ID_RE = re.compile(r"^wsp:([a-z_]+):([0-9A-HJKMNP-TV-Z]{26})$")
CANDIDATE_ID_RE = re.compile(r"^m4cand:[0-9a-f]{12}:[0-9a-f]{20}$")
PROCESSING_RUN_ID_RE = re.compile(r"^m4run-[0-9a-f]{16}(\+sample-[0-9a-f]{12})?$")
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
