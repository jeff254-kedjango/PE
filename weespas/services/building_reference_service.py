"""Listing → permanent building identity (M5.2 Workstream 2): export references, apply the twin's
result, and the read helpers the routes use.

The twin issues the permanent building identity (`wsp_id`); applications never write to it. The
boundary is two self-authenticating files (the authoritative formats are twin/identity/references.py):

  export  →  `pe-identity-reference-bundle/1`   every ACTIVE listing as `link` with its exact stored
             point; every INACTIVE (soft-deleted) listing that still holds a `wsp_id` as `unlink`
  twin    →  `python -m PE.twin.identity link-references BUNDLE.json --out RESULT.json`
  apply   →  `pe-identity-reference-result/1`   one local row per listing (models/building_identity.py)

Rules that are enforced here, not left to the caller:
  * a listing id is a reference, never an identity: nothing is minted, derived or guessed. An
    unresolved / ambiguous / invalid outcome is stored as exactly that, with no `wsp_id`;
  * only a canonical `wsp_id` is ever stored; a result is applied only if it verifies (format,
    SHA-256, source, not a dry run), in ONE transaction, and re-applying it changes nothing;
  * PRIVACY — a bundle carries listing ids with EXACT coordinates and a result says which building
    a listing is in: both are as sensitive as the exact location. Files are written 0600 and never
    inside the repository; summaries, log lines and error messages name counts and listing-free
    reasons only — never a `wsp_id`, never a coordinate.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from PE.weespas.models.building_identity import (
    ListingBuildingIdentity,
    STATUS_AMBIGUOUS, STATUS_CONFLICT, STATUS_INVALID, STATUS_LINKED, STATUS_UNLINKED,
    STATUS_UNRESOLVED, VALID_STATUSES,
)
from PE.weespas.models.property import Address, Property

BUNDLE_FORMAT = "pe-identity-reference-bundle/1"
RESULT_FORMAT = "pe-identity-reference-result/1"
SOURCE_ID = "weespas.property"
PRODUCER = "weespas"
# Weespas has no dataset generation for its listings; the twin accepts this literal for it.
SOURCE_VERSION = "UNKNOWN"
# The twin refuses a larger bundle (twin/identity/references.py MAX_REFERENCES).
MAX_REFERENCES = 200_000

# \Z, not $: `$` also matches before a trailing newline.
_CANONICAL_WSP_ID = re.compile(r"^wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
_EXTERNAL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")

# twin outcome → local status
_OUTCOME_LINKED = ("linked", "already_linked", "refreshed", "relinked")
_OUTCOME_UNLINKED = ("unlinked", "not_linked")
_OUTCOME_AS_IS = (STATUS_UNRESOLVED, STATUS_AMBIGUOUS, STATUS_INVALID)
_OUTCOMES = _OUTCOME_LINKED + _OUTCOME_UNLINKED + ("conflict",) + _OUTCOME_AS_IS

# What a caller may be told about a reference that did not resolve to a building.
RESOLUTION_RESOLVED = "resolved"
RESOLUTION_UNCHECKED = "unchecked"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CHUNK = 500


class Refused(RuntimeError):
    """The export or the result as a whole is not accepted (nothing was written). The message
    never carries an identifier of a building or a coordinate."""


def is_canonical_wsp_id(value) -> bool:
    return isinstance(value, str) and _CANONICAL_WSP_ID.match(value) is not None


def is_native_id(value) -> bool:
    """A native identifier the twin accepts as an `external_id` (and that is safe in a URL path)."""
    return isinstance(value, str) and _EXTERNAL_ID.match(value) is not None


def body_sha256(doc: dict, key: str) -> str:
    """The contract's canonical hash: SHA-256 of the document without `key`."""
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


# ---- export ----------------------------------------------------------------------------------

def build_bundle(db: Session, *, actor: str) -> tuple[dict, dict]:
    """(bundle, counts). The bundle is the document for the twin; `counts` is safe to print."""
    if not isinstance(actor, str) or not actor.strip():
        raise Refused("the bundle names no actor (--actor)")
    references: list[dict] = []
    skipped_id = skipped_point = 0

    # ACTIVE listings with an address → link, by the EXACT stored point (never the fuzzed one:
    # the fuzz would put the listing in a neighbour's footprint). Columns only — no ORM rows,
    # so the listing's joined media is not loaded.
    active = (
        db.query(Property.id, Address.latitude, Address.longitude)
        .join(Address, Address.property_id == Property.id)
        .filter(Property.is_active.is_(True))
        .order_by(Property.id, Address.id)
    )
    seen: set[str] = set()
    for listing_id, lat, lon in active:
        if listing_id in seen:           # a second address row: one reference per listing
            continue
        seen.add(listing_id)
        if not is_native_id(listing_id):
            skipped_id += 1
            continue
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            skipped_point += 1
            continue
        if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
            skipped_point += 1
            continue
        references.append({"external_id": listing_id, "action": "link", "lon": lon_f, "lat": lat_f})
    links = len(references)

    # INACTIVE (soft-deleted) listings that still hold an identity → unlink, so a withdrawn
    # listing stops referring to a building. Once the result is applied the row is `unlinked`
    # with no wsp_id and the listing is no longer exported.
    withdrawn = (
        db.query(Property.id)
        .join(ListingBuildingIdentity, ListingBuildingIdentity.listing_id == Property.id)
        .filter(Property.is_active.isnot(True), ListingBuildingIdentity.wsp_id.isnot(None))
        .order_by(Property.id)
    )
    for (listing_id,) in withdrawn:
        if listing_id in seen:
            continue
        seen.add(listing_id)
        if not is_native_id(listing_id):
            skipped_id += 1
            continue
        references.append({"external_id": listing_id, "action": "unlink"})

    references.sort(key=lambda r: r["external_id"])       # deterministic: by listing id
    if len(references) > MAX_REFERENCES:
        raise Refused(f"{len(references)} references exceed the twin's limit of {MAX_REFERENCES} per bundle")
    bundle = {
        "format": BUNDLE_FORMAT,
        "source_id": SOURCE_ID,
        "producer": PRODUCER,
        "source_version": SOURCE_VERSION,
        "actor": actor.strip(),
        "references": references,
    }
    bundle["bundle_sha256"] = body_sha256(bundle, "bundle_sha256")
    counts = {
        "format": BUNDLE_FORMAT,
        "source_id": SOURCE_ID,
        "bundle_sha256": bundle["bundle_sha256"],
        "references": len(references),
        "link": links,
        "unlink": len(references) - links,
        "skipped_invalid_listing_id": skipped_id,
        "skipped_invalid_point": skipped_point,
    }
    return bundle, counts


def private_output_path(path) -> Path:
    """The resolved path of a bundle to write — refused inside the repository (a bundle holds
    listing ids with exact coordinates: it must never be committed, served or archived with code)."""
    out = Path(path).expanduser()
    resolved = (out.parent.resolve() / out.name)
    if resolved.is_symlink():
        raise Refused("the output path is a symbolic link")
    if resolved == _REPO_ROOT or _REPO_ROOT in resolved.parents:
        raise Refused("the output path is inside the repository: a reference bundle holds exact "
                      "listing locations and is written outside it")
    if resolved.is_dir():
        raise Refused("the output path is a directory")
    return resolved


def write_private(path, doc: dict) -> Path:
    """Write `doc` as an owner-only (0600) file outside the repository. Returns the path written."""
    out = private_output_path(path)
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(out, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)          # an existing file keeps its old mode otherwise
        json.dump(doc, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    return out


def export_bundle(db: Session, out, *, actor: str) -> dict:
    """Build the bundle and write it 0600 to `out`. Returns the printable counts."""
    private_output_path(out)                  # refuse before reading a single listing
    bundle, counts = build_bundle(db, actor=actor)
    write_private(out, bundle)
    return counts


# ---- apply -----------------------------------------------------------------------------------

def load_result(path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"result unreadable ({type(exc).__name__})") from None
    return check_result(doc)


def check_result(doc) -> dict:
    """Refuse a document that is not a verifiable, final result for Weespas listings."""
    if not isinstance(doc, dict) or doc.get("format") != RESULT_FORMAT:
        raise Refused(f"not a {RESULT_FORMAT} document")
    declared = doc.get("result_sha256")
    if not isinstance(declared, str) or declared != body_sha256(doc, "result_sha256"):
        raise Refused("result content does not match its declared SHA-256 (edited after it was written?)")
    if doc.get("source_id") != SOURCE_ID:
        raise Refused(f"the result is not for {SOURCE_ID}: each application applies results of its own identifiers only")
    if doc.get("dry_run") is not False:
        raise Refused("the result is a dry run (or does not say): the twin registered nothing, so nothing is applied")
    results = doc.get("results")
    if not isinstance(results, list):
        raise Refused("the result carries no 'results' list")
    seen: set[str] = set()
    for entry in results:
        if not isinstance(entry, dict) or not isinstance(entry.get("external_id"), str) \
                or entry.get("status") not in _OUTCOMES:
            raise Refused("every result entry has an external_id and a known status")
        if entry["external_id"] in seen:
            raise Refused("a listing appears twice in the result")
        seen.add(entry["external_id"])
    return doc


def _local_outcome(entry: dict) -> tuple[str, Optional[str], bool]:
    """(local status, wsp_id to store, rejected) for one verified result entry."""
    status = entry["status"]
    if status in _OUTCOME_LINKED:
        if is_canonical_wsp_id(entry.get("wsp_id")):
            return STATUS_LINKED, entry["wsp_id"], False
        return STATUS_INVALID, None, True          # never store a non-canonical identifier
    if status in _OUTCOME_UNLINKED:
        return STATUS_UNLINKED, None, False
    if status == "conflict":
        # The twin left an open reference to ANOTHER building in force. Kept (in dispute) so the
        # next export can unlink it if the listing is withdrawn — never served as the building.
        open_ref = entry.get("open_reference")
        return STATUS_CONFLICT, (open_ref if is_canonical_wsp_id(open_ref) else None), False
    return status, None, False                     # unresolved | ambiguous | invalid


def apply_result(db: Session, doc: dict) -> dict:
    """Apply a result document in ONE transaction. Returns a printable summary (counts only).
    Listings the database does not know are skipped and counted — never created."""
    check_result(doc)
    sha = doc["result_sha256"]
    entries = doc["results"]
    applied = {s: 0 for s in VALID_STATUSES}
    changed = unchanged = skipped_unknown = rejected = 0
    now = datetime.now(timezone.utc)
    try:
        for start in range(0, len(entries), _CHUNK):
            chunk = entries[start:start + _CHUNK]
            ids = [e["external_id"] for e in chunk]
            known = {r[0] for r in db.query(Property.id).filter(Property.id.in_(ids))}
            rows = {r.listing_id: r for r in
                    db.query(ListingBuildingIdentity).filter(ListingBuildingIdentity.listing_id.in_(ids))}
            for entry in chunk:
                listing_id = entry["external_id"]
                if listing_id not in known:
                    skipped_unknown += 1
                    continue
                status, wsp_id, was_rejected = _local_outcome(entry)
                rejected += was_rejected
                method = entry.get("match_method")
                if not isinstance(method, str) or not 0 < len(method) <= 48 or status != STATUS_LINKED:
                    method = None
                applied[status] += 1
                row = rows.get(listing_id)
                if row is None:
                    db.add(ListingBuildingIdentity(
                        listing_id=listing_id, wsp_id=wsp_id, status=status,
                        match_method=method, result_sha256=sha, checked_at=now))
                    changed += 1
                elif (row.wsp_id, row.status, row.match_method, row.result_sha256) \
                        == (wsp_id, status, method, sha):
                    unchanged += 1                 # the same result again: nothing to do
                else:
                    row.wsp_id, row.status, row.match_method = wsp_id, status, method
                    row.result_sha256, row.checked_at = sha, now
                    changed += 1
            db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "format": RESULT_FORMAT,
        "source_id": SOURCE_ID,
        "result_sha256": sha,
        "entries": len(entries),
        "applied": {k: v for k, v in applied.items() if v},
        "changed": changed,
        "unchanged": unchanged,
        "skipped_unknown_listing": skipped_unknown,
        "rejected_non_canonical_wsp_id": rejected,
    }


# ---- reads -----------------------------------------------------------------------------------

def identity_row(db: Session, listing_id: str) -> Optional[ListingBuildingIdentity]:
    return (
        db.query(ListingBuildingIdentity)
        .filter(ListingBuildingIdentity.listing_id == listing_id)
        .first()
    )


def established_wsp_id(row: Optional[ListingBuildingIdentity]) -> Optional[str]:
    """The building a row ESTABLISHES — only `linked` with a canonical identifier does."""
    if row is not None and row.status == STATUS_LINKED and is_canonical_wsp_id(row.wsp_id):
        return row.wsp_id
    return None


def resolution_of(row: Optional[ListingBuildingIdentity]) -> str:
    """The lookup vocabulary for a listing's row: resolved | unresolved | ambiguous | conflict |
    invalid | unchecked. No row, or a closed (`unlinked`) reference ⇒ unchecked."""
    if row is None or row.status == STATUS_UNLINKED:
        return RESOLUTION_UNCHECKED
    if row.status == STATUS_LINKED:
        return RESOLUTION_RESOLVED if established_wsp_id(row) else STATUS_INVALID
    if row.status in (STATUS_UNRESOLVED, STATUS_AMBIGUOUS, STATUS_CONFLICT, STATUS_INVALID):
        return row.status
    return STATUS_INVALID


def linked_wsp_ids(db: Session, listing_ids: Iterable[str]) -> dict[str, str]:
    """listing_id → established `wsp_id`, for the given listings that are ACTIVE and `linked`.
    One indexed query (the primary key). Server-side use only: the caller must never serialize
    the values next to a listing."""
    ids = list(dict.fromkeys(listing_ids))
    if not ids:
        return {}
    rows = (
        db.query(ListingBuildingIdentity.listing_id, ListingBuildingIdentity.wsp_id)
        .join(Property, Property.id == ListingBuildingIdentity.listing_id)
        .filter(
            ListingBuildingIdentity.listing_id.in_(ids),
            ListingBuildingIdentity.status == STATUS_LINKED,
            ListingBuildingIdentity.wsp_id.isnot(None),
            Property.is_active.is_(True),
        )
        .all()
    )
    return {lid: wsp for lid, wsp in rows if is_canonical_wsp_id(wsp)}


def mark_stale(db: Session, listing_id: str) -> bool:
    """The listing's point changed: the stored identity no longer describes it. Sets the row (if
    any) to `unresolved` with no wsp_id; the caller commits. True if a row was changed.
    ORM writes to Address coordinates do this by themselves (models/building_identity.py)."""
    row = identity_row(db, listing_id)
    if row is None or (row.status == STATUS_UNRESOLVED and row.wsp_id is None):
        return False
    row.wsp_id, row.status, row.match_method, row.result_sha256 = None, STATUS_UNRESOLVED, None, None
    row.checked_at = datetime.now(timezone.utc)
    return True
