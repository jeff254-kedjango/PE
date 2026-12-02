"""Permanent building identity for shops (M5.2 Workstream 2) — export references, apply the twin's result.

The twin issues the permanent building identity (``wsp_id``, ``wsp:building:<ULID>``). Commerce never
writes to the twin and holds no credential of its database. The boundary is two files:

  1. ``export_bundle``  — a ``pe-identity-reference-bundle/1``: one ``link`` reference per shop, its
     native ``shops.id`` and its stored point (lon = ``lng``, lat = ``lat``).
  2. the twin's worker registers the references (``python -m PE.twin.identity link-references``) and
     writes a ``pe-identity-reference-result/1``.
  3. ``apply_result``   — stores each shop's ``wsp_id`` and outcome next to the shop, in ONE transaction.

What this module never does: derive a ``wsp_id``, pick a "nearest" building, or treat a shop id as an
identity. A shop id is a REFERENCE to a building; ``shops.id`` stays the shop's identifier and several
shops may share one ``wsp_id``. A reference the twin did not link stays explicitly not linked:

    twin outcome                                   → stored wsp_id            local status
    linked · already_linked · refreshed · relinked → the result's wsp_id      linked
    unlinked · not_linked                          → NULL                     unlinked
    conflict                                       → the twin's open_reference (or NULL)   conflict
    unresolved · ambiguous · invalid               → NULL                     the same word
    any of the above with a NON-canonical wsp_id   → NULL                     invalid

A result is refused as a whole (nothing written) when its format is wrong, its ``result_sha256`` does
not verify, it is another application's (``source_id``), it is a dry run, or an entry is malformed.
Shop ids in a result that commerce does not have are skipped and counted — never created. Applying the
same result again changes nothing. The formats and outcome names are those of
``twin/identity/references.py`` (authoritative).

Privacy: a bundle holds shop ids and points — it is written owner-only (mode 0600). Nothing here logs
a coordinate.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path

from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.models.seller import Shop

BUNDLE_FORMAT = "pe-identity-reference-bundle/1"
RESULT_FORMAT = "pe-identity-reference-result/1"
SOURCE_ID = "commerce.shop"
PRODUCER = "commerce"
SOURCE_VERSION = "UNKNOWN"          # commerce has no dataset generations
EXPORT_ACTOR = "commerce building_references export"
MAX_REFERENCES = 200_000            # the twin refuses a larger bundle

# One spelling per identifier (twin/identity/keys.py): kind, then a 26-character Crockford ULID
# whose first character is 0-7.
_CANONICAL_WSP_ID = re.compile(r"wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}")
# What the twin accepts as a native identifier (twin/identity/references.py EXTERNAL_ID).
_EXTERNAL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")

# Local statuses (Shop.building_identity_status). UNCHECKED is the API's word for NULL, never stored.
LINKED, UNLINKED, CONFLICT = "linked", "unlinked", "conflict"
UNRESOLVED, AMBIGUOUS, INVALID = "unresolved", "ambiguous", "invalid"
UNCHECKED = "unchecked"
LOCAL_STATUSES = (LINKED, UNLINKED, CONFLICT, UNRESOLVED, AMBIGUOUS, INVALID)

_LINKED_OUTCOMES = frozenset({"linked", "already_linked", "refreshed", "relinked"})
_UNLINKED_OUTCOMES = frozenset({"unlinked", "not_linked"})
_NOT_LINKED_OUTCOMES = frozenset({UNRESOLVED, AMBIGUOUS, INVALID})
_OUTCOMES = _LINKED_OUTCOMES | _UNLINKED_OUTCOMES | _NOT_LINKED_OUTCOMES | {CONFLICT}

_IN_CHUNK = 500                     # shop ids per IN (...) when applying a result
_SKIPPED_SAMPLE = 20                # unknown shop ids listed in the summary (the count is exact)


class Refused(RuntimeError):
    """The document as a whole is not accepted — nothing was written."""


def is_canonical_wsp_id(value) -> bool:
    return isinstance(value, str) and _CANONICAL_WSP_ID.fullmatch(value) is not None


def body_sha256(doc: dict, key: str) -> str:
    """SHA-256 of the document without ``key``, in the twin's canonical JSON."""
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def write_private(path: Path, doc: dict) -> None:
    """Write ``doc`` as an owner-only (0600) JSON file: a bundle says where every shop is."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.chmod(path, 0o600)           # an existing file keeps its old mode through O_CREAT


# ----------------------------- export -----------------------------

def _exportable(shop_id, lat, lng) -> bool:
    """A reference the twin can read at all: a native id in its grammar and a finite point. (Whether
    the point lies in a building is the twin's decision, not ours.)"""
    if not isinstance(shop_id, str) or shop_id.startswith("srk1:") or not _EXTERNAL_ID.fullmatch(shop_id):
        return False
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lat, lng))


def export_bundle(db: Session, *, actor: str = EXPORT_ACTOR) -> tuple[dict, dict]:
    """(bundle, stats) — one ``link`` reference per shop, ordered by shop id, each with the shop's
    stored point. Read-only.

    Every shop is exported as ``link``: commerce has no closed / deactivated / deleted shop state, so
    there is nothing to ``unlink`` today. A shop whose id the twin's grammar cannot carry, or whose
    point is not finite, is left out and counted in ``stats["skipped_unexportable"]`` (it stays
    unchecked) — never exported under another id."""
    references, skipped = [], 0
    rows = db.query(Shop.id, Shop.lat, Shop.lng).order_by(Shop.id).yield_per(1000)
    for shop_id, lat, lng in rows:
        if not _exportable(shop_id, lat, lng):
            skipped += 1
            continue
        references.append({"external_id": shop_id, "action": "link", "lon": float(lng), "lat": float(lat)})
    if len(references) > MAX_REFERENCES:
        raise Refused(f"{len(references)} shops exceed the twin's limit of {MAX_REFERENCES} references per bundle")
    doc = {
        "format": BUNDLE_FORMAT,
        "source_id": SOURCE_ID,
        "producer": PRODUCER,
        "source_version": SOURCE_VERSION,
        "actor": actor,
        "references": references,
    }
    doc["bundle_sha256"] = body_sha256(doc, "bundle_sha256")
    return doc, {"references": len(references), "skipped_unexportable": skipped}


# ----------------------------- apply -----------------------------

def load_result(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"result unreadable: {exc}") from exc
    return check_result(doc)


def check_result(doc) -> dict:
    """The result document, or Refused. Checks the whole document BEFORE anything is written."""
    if not isinstance(doc, dict) or doc.get("format") != RESULT_FORMAT:
        raise Refused(f"not a {RESULT_FORMAT} document")
    declared = doc.get("result_sha256")
    if not isinstance(declared, str) or declared != body_sha256(doc, "result_sha256"):
        raise Refused("result content does not match its declared SHA-256 (edited after the twin wrote it?)")
    if doc.get("source_id") != SOURCE_ID:
        raise Refused(f"source {doc.get('source_id')!r}: commerce applies results for {SOURCE_ID!r} only")
    if doc.get("dry_run") is not False:
        raise Refused("a dry-run result registered nothing in the twin and is not applied")
    results = doc.get("results")
    if not isinstance(results, list):
        raise Refused("results is not a list")
    seen = set()
    for r in results:
        if not isinstance(r, dict) or not isinstance(r.get("external_id"), str):
            raise Refused("every result entry has an external_id")
        if r.get("status") not in _OUTCOMES:
            raise Refused(f"unknown outcome {str(r.get('status'))[:40]!r} in the result")
        if r["external_id"] in seen:
            raise Refused(f"external_id {r['external_id'][:60]!r} appears twice in the result")
        seen.add(r["external_id"])
    return doc


def _decide(entry: dict) -> tuple[str | None, str, bool]:
    """(wsp_id to store, local status, was a non-canonical wsp_id refused) for one result entry."""
    outcome = entry["status"]
    if outcome in _LINKED_OUTCOMES:
        wsp_id = entry.get("wsp_id")
        return (wsp_id, LINKED, False) if is_canonical_wsp_id(wsp_id) else (None, INVALID, True)
    if outcome in _UNLINKED_OUTCOMES:
        return None, UNLINKED, False
    if outcome == CONFLICT:
        held = entry.get("open_reference")       # what the twin still holds open; absent on a race
        if held is None:
            return None, CONFLICT, False
        return (held, CONFLICT, False) if is_canonical_wsp_id(held) else (None, INVALID, True)
    return None, outcome, False                  # unresolved | ambiguous | invalid: no building


def apply_result(db: Session, doc: dict) -> dict:
    """Store the outcome of every entry of a twin result next to its shop — one transaction, committed
    here; any error rolls everything back. Returns the summary the CLI prints (counts only, plus a
    bounded sample of unknown shop ids — shop ids are public, points are not included)."""
    check_result(doc)
    entries = doc["results"]
    counts = {s: 0 for s in LOCAL_STATUSES}
    changed = unchanged = non_canonical = 0
    unknown: list[str] = []
    now = utcnow()
    try:
        for start in range(0, len(entries), _IN_CHUNK):
            chunk = entries[start:start + _IN_CHUNK]
            shops = {
                s.id: s
                for s in db.query(Shop).filter(Shop.id.in_([e["external_id"] for e in chunk])).all()
            }
            for entry in chunk:
                shop = shops.get(entry["external_id"])
                if shop is None:                 # not ours (or since removed): never created
                    unknown.append(entry["external_id"])
                    continue
                wsp_id, status, refused = _decide(entry)
                non_canonical += refused
                counts[status] += 1
                if shop.wsp_id == wsp_id and shop.building_identity_status == status:
                    unchanged += 1               # a re-apply: nothing is written, not even the time
                    continue
                shop.wsp_id = wsp_id
                shop.building_identity_status = status
                shop.building_identity_checked_at = now
                changed += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "applied": True,
        "result_sha256": doc["result_sha256"],
        "source_id": SOURCE_ID,
        "entries": len(entries),
        "counts": {k: v for k, v in counts.items() if v},
        "changed": changed,
        "unchanged": unchanged,
        "rejected_non_canonical_wsp_id": non_canonical,
        "skipped_unknown_shops": len(unknown),
        "skipped_unknown_shop_ids": unknown[:_SKIPPED_SAMPLE],
    }


# ----------------------------- reads -----------------------------

def linked_wsp_id(shop) -> str | None:
    """The shop's building — only when the twin LINKED it. A reference in conflict or not linked is
    never presented as the shop's building."""
    return shop.wsp_id if shop.building_identity_status == LINKED else None


def shops_by_building(db: Session, wsp_ids: list[str], *, limit: int) -> tuple[list[Shop], bool]:
    """(shops LINKED to any of ``wsp_ids``, truncated?) — one indexed IN (``Shop.wsp_id``), exact
    match only, ordered (wsp_id, shop id) and cut at ``limit`` rows. The caller validates and caps the
    batch (schemas.SHOPS_BY_BUILDING_BATCH_MAX). ``wsp_id`` is not unique: every shop of a building
    comes back."""
    unique = list(dict.fromkeys(wsp_ids))
    if not unique:
        return [], False
    rows = (
        db.query(Shop)
        .filter(Shop.wsp_id.in_(unique), Shop.building_identity_status == LINKED)
        .order_by(Shop.wsp_id, Shop.id)
        .limit(limit + 1)
        .all()
    )
    return rows[:limit], len(rows) > limit
