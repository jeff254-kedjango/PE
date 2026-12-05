"""M5.2 Workstream 2 — native application references: Weespas listings, Commerce shops and InSAR building records are
tied to the permanent building identity (`wsp_id`) through `asset_xref` (12 §11; ADR-0003; migration 0013).

What a reference is — and is not
  * A native identifier (a listing id, a shop id, an InSAR building record key) is a REFERENCE to a building. It is
    never a permanent identity. Registering one creates, changes, merges or retires NO asset: an unmatched listing
    does not mint a building.
  * One identifier refers to at most one building at a time (the database enforces it); many identifiers may refer
    to the same building — several shops and listings in one building is the normal case.
  * Only an ACTIVE BUILDING can be referenced: never a dwelling (restricted, OD-12), never an ended identity.

How a reference is established — nothing is guessed
  * `wsp_id` given by the application ("application_asserted"): the identity must exist, be a building and be active.
  * a point given by the application ("point_in_footprint"): the point must lie inside the current footprint of
    EXACTLY ONE active building. No footprint → `unresolved`. Several → `ambiguous`. Neither is linked, and no
    nearest-building fallback exists: a plausible neighbour is not the building.
  * Every registered reference is `review_state = 'unreviewed'`: no person reviewed it here, and nothing in this module
    accepts a match automatically as reviewed (OD-4).

Outcomes (one per reference)
  linked · already_linked (the open reference stands: a retry, or a point that does not override a named building) ·
  refreshed (same building, new source version) ·
  relinked (replace=True; or an InSAR record key in a NEW dataset generation, which is another record) ·
  unlinked · not_linked (nothing to unlink) ·
  conflict (an open reference to ANOTHER building exists; left as it is, reported as `open_reference`) ·
  unresolved · ambiguous (nothing is linked; a point-derived open reference the point no longer establishes is
  CLOSED and reported as `closed_reference` — the registry never keeps serving a building that is no longer
  established) · invalid (nothing changes)

Who runs it: `twin_worker` (the only runtime credential that can write `asset_xref`), from a reference bundle an
application exported — the same producer → twin boundary as the InSAR, M3 and rainfall publications. Applications
hold no credential of the twin database and write nothing here themselves.

    python -m PE.twin.identity link-references BUNDLE.json --out RESULT.json [--dry-run] [--replace]

Bundle (`pe-identity-reference-bundle/1`) — one source per bundle, self-authenticating:
    {"format": …, "source_id": "commerce.shop", "source_version": "UNKNOWN" | <generation id>, "producer": "commerce",
     "actor": "<who exported it>", "references": [{"external_id": …, "action": "link" | "unlink",
        "wsp_id": …            (link, asserted)        — or —
        "lon": …, "lat": …     (link, by point),
        "source_state": …      (optional — see below)}, …], "bundle_sha256": sha256 of the document without this key}
Result (`pe-identity-reference-result/1`): per reference its `external_id`, the `action` that was requested, its
outcome, the `wsp_id` (or null) and a reason — and the reference's `source_state`, when it gave one.

Which state of the application a result answers for (`source_state`)
  A result is processed and applied later than its bundle was exported, and the application may have changed in
  between (a shop was moved, placed or closed). `result_sha256` proves the document was not edited; it says nothing
  about that. An application may therefore name, per reference, the state of ITS record that the reference was
  exported for: `source_state`, an opaque token (the grammar of a source version). The twin never interprets it and
  decides nothing by it; it is checked for shape with the bundle and ECHOED UNCHANGED in the result entry, next to
  the `action`, so the application can refuse an answer that is no longer about the record as it now is
  (commerce/services/building_identity.py does: `mapped:<revision>` / `unmapped:<revision>`). An outcome can never
  overwrite the echoed `external_id`, `action` or `source_state`.

Privacy: a `weespas.property` bundle and its result say which building a listing is in — private by default
(PRIV-DEF-02). The files are written with mode 0600; the twin API shows such references to identity reviewers only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Optional

import psycopg2

from . import keys as K
from .lifecycle import _evidence_ref, _lineage, _run

BUNDLE_FORMAT = "pe-identity-reference-bundle/1"
RESULT_FORMAT = "pe-identity-reference-result/1"
MAX_REFERENCES = 200_000
# source_id -> the application that may export references for it
NATIVE_SOURCES = {"weespas.property": "weespas", "commerce.shop": "commerce", "insar.building_id": "insar"}
# References that are shown to identity reviewers only (twin/api): where a listing is, is private by default.
RESTRICTED_SOURCES = ("weespas.property",)
# Identifiers that mean something in ONE dataset generation only (an InSAR building number is a row index of its
# generation): a reference of another generation is superseded by whatever is decided for the new one.
GENERATION_SCOPED = ("insar.building_id",)
ASSERTED, BY_POINT = "ws2:application_asserted", "ws2:point_in_footprint"
EXTERNAL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")
INSAR_ID = re.compile(r"insar:[a-z0-9_]+:building:[0-9]+")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,199}")
# A reference's optional `source_state`: an opaque token of the exporting application, echoed in the result.
SOURCE_STATE = VERSION
CHANGED = ("linked", "refreshed", "relinked", "unlinked")
OUTCOMES = CHANGED + ("already_linked", "not_linked", "conflict", "unresolved", "ambiguous", "invalid")


class Refused(RuntimeError):
    """The bundle as a whole is not accepted (nothing was written)."""


def body_sha256(doc: dict, key: str = "bundle_sha256") -> str:
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _invalid(reason: str) -> dict:
    return {"status": "invalid", "wsp_id": None, "reason": reason}


def _check_identifier(source_id: str, external_id, source_version) -> Optional[str]:
    if source_id not in NATIVE_SOURCES:
        return f"{source_id!r} is not a native reference source"
    if not isinstance(external_id, str) or external_id.startswith("srk1:") or not EXTERNAL_ID.fullmatch(external_id):
        return "external_id is not a native identifier"
    if not isinstance(source_version, str) or not VERSION.fullmatch(source_version):
        return "source_version is missing or malformed"
    if source_id == "insar.building_id" and (not INSAR_ID.fullmatch(external_id) or source_version == "UNKNOWN"):
        return "an InSAR building reference is insar:<aoi>:building:<n> and names its dataset generation"
    return None


def _open(cur, source_id: str, external_id: str) -> Optional[dict]:
    cur.execute("""SELECT x.asset_uid::text, s.wsp_id, x.source_version, x.match_method
                     FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
                    WHERE x.source_id = %s AND x.external_id = %s AND x.valid_to IS NULL""", (source_id, external_id))
    r = cur.fetchone()
    return None if r is None else {"asset_uid": r[0], "wsp_id": r[1], "source_version": r[2], "method": r[3]}


def _close(cur, source_id: str, external_id: str, asset_uid: str, actor: str, reason: str, detail: dict) -> None:
    cur.execute("UPDATE asset_xref SET valid_to = clock_timestamp() WHERE source_id = %s AND external_id = %s AND valid_to IS NULL",
                (source_id, external_id))
    _lineage(cur, "source_reference_removed", [asset_uid], [asset_uid],
             _evidence_ref(actor, reason, json.dumps({"source_id": source_id, "external_id": external_id, **detail}, sort_keys=True)), None)


def _insert(cur, asset_uid: str, source_id: str, external_id: str, source_version: str, method: str,
            confidence: Optional[float], actor: str, reason: str) -> None:
    cur.execute("""INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence,
                                           review_state, valid_from)
                   VALUES (%s, %s, %s, %s, %s, %s, 'unreviewed', clock_timestamp())""",
                (asset_uid, source_id, external_id, source_version, method, confidence))
    _lineage(cur, "source_reference_added", [asset_uid], [asset_uid],
             _evidence_ref(actor, reason, json.dumps({"source_id": source_id, "external_id": external_id, "source_version": source_version,
                                                      "match_method": method}, sort_keys=True)), None)


def _target(cur, *, wsp_id: Optional[str], lon, lat) -> dict:
    """The building the reference is to name: {"asset_uid", "wsp_id", "method"} — or an outcome that is not a link."""
    if wsp_id is not None:
        if not isinstance(wsp_id, str) or not K.is_canonical_wsp_id(wsp_id):
            return _invalid("wsp_id is not a canonical permanent identifier")
        cur.execute("SELECT asset_uid::text, kind, status FROM asset WHERE wsp_id = %s FOR SHARE", (wsp_id,))
        r = cur.fetchone()
        if r is None:
            return _invalid("no such identity")
        if r[1] != "building":
            return _invalid("the identity is not a building")           # the kind is not echoed: a dwelling is not confirmed to exist
        if r[2] != "active":
            return {"status": "invalid", "wsp_id": None, "reason": f"the identity is {r[2]}: a reference is opened on an active identity only"}
        return {"asset_uid": r[0], "wsp_id": wsp_id, "method": ASSERTED}
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lon, lat)) \
            or not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return _invalid("a link needs a wsp_id or a valid lon / lat")
    cur.execute("""SELECT s.asset_uid::text, s.wsp_id
                     FROM asset s JOIN v_asset_current_geometry v ON v.asset_uid = s.asset_uid
                    WHERE s.kind = 'building' AND s.status = 'active'
                      AND v.geom && ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)
                      AND ST_Covers(v.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326))
                    ORDER BY s.wsp_id LIMIT 6""", {"lon": float(lon), "lat": float(lat)})
    rows = cur.fetchall()
    if not rows:
        return {"status": "unresolved", "wsp_id": None, "reason": "the point lies in no active building footprint"}
    if len(rows) > 1:
        return {"status": "ambiguous", "wsp_id": None, "candidates": [r[1] for r in rows][:5],
                "reason": f"the point lies in {'more than 5' if len(rows) > 5 else len(rows)} active building footprints"}
    return {"asset_uid": rows[0][0], "wsp_id": rows[0][1], "method": BY_POINT}


def link_tx(cur, *, source_id: str, external_id: str, source_version: str, actor: str, reason: str,
            wsp_id: Optional[str] = None, lon=None, lat=None, match_confidence: Optional[float] = None,
            replace: bool = False) -> dict:
    """Open the reference `source_id` / `external_id` → one active building, inside the caller's transaction."""
    bad = _check_identifier(source_id, external_id, source_version)
    if bad:
        return _invalid(bad)
    if match_confidence is not None and not (isinstance(match_confidence, (int, float)) and 0 <= match_confidence <= 1):
        return _invalid("match_confidence is a number in [0, 1] or absent")
    # one registration of an identifier at a time: a concurrent retry waits here and then finds the open reference
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"twin.reference:{source_id}:{external_id}",))
    target = _target(cur, wsp_id=wsp_id, lon=lon, lat=lat)
    current = _open(cur, source_id, external_id)
    new_generation = (current is not None and source_id in GENERATION_SCOPED and current["source_version"] != source_version)
    by_point = wsp_id is None
    if current is not None and by_point and current["method"] == ASSERTED and not new_generation \
            and target.get("status") != "invalid":
        # The building was NAMED for this identifier (by the application or a person). A point never overrides that:
        # the assertion stands until it is unlinked or another building is asserted.
        return {"status": "already_linked", "wsp_id": current["wsp_id"], "match_method": ASSERTED}
    if "asset_uid" not in target:
        if current is not None and by_point and target["status"] in ("unresolved", "ambiguous"):
            # The open reference was derived from a point (or belongs to another generation) and the identifier's
            # point no longer establishes that building: the reference is closed — kept on record, no longer in
            # force — so that nothing is served for a building that is no longer established. Nothing is linked.
            _close(cur, source_id, external_id, current["asset_uid"], actor, reason, {"no_longer_established": target["status"]})
            target["closed_reference"] = current["wsp_id"]
        elif current is not None:
            target["open_reference"] = current["wsp_id"]            # what stays in force; nothing was changed
        return target
    if current is not None and current["asset_uid"] == target["asset_uid"]:
        if current["source_version"] == source_version:
            return {"status": "already_linked", "wsp_id": target["wsp_id"], "match_method": current["method"]}
        _close(cur, source_id, external_id, current["asset_uid"], actor, reason, {"superseded_by_version": source_version})
        _insert(cur, target["asset_uid"], source_id, external_id, source_version, target["method"], match_confidence, actor, reason)
        return {"status": "refreshed", "wsp_id": target["wsp_id"], "match_method": target["method"],
                "previous_source_version": current["source_version"]}
    if current is not None:
        if not replace and not new_generation:
            return {"status": "conflict", "wsp_id": None, "open_reference": current["wsp_id"], "requested": target["wsp_id"],
                    "reason": "an open reference to another building exists; it was left as it is (replace it explicitly)"}
        # replace=True — or the same record key in ANOTHER dataset generation, which is another record
        _close(cur, source_id, external_id, current["asset_uid"], actor, reason,
               {"replaced_by": target["wsp_id"], **({"superseded_by_version": source_version} if new_generation else {})})
        _insert(cur, target["asset_uid"], source_id, external_id, source_version, target["method"], match_confidence, actor, reason)
        return {"status": "relinked", "wsp_id": target["wsp_id"], "match_method": target["method"], "previous": current["wsp_id"]}
    _insert(cur, target["asset_uid"], source_id, external_id, source_version, target["method"], match_confidence, actor, reason)
    return {"status": "linked", "wsp_id": target["wsp_id"], "match_method": target["method"]}


def unlink_tx(cur, *, source_id: str, external_id: str, actor: str, reason: str) -> dict:
    """Close the open reference (the listing was withdrawn, the shop closed, the link was wrong). It stays on record."""
    if source_id not in NATIVE_SOURCES or not isinstance(external_id, str) or not EXTERNAL_ID.fullmatch(external_id):
        return _invalid("not a native reference")
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"twin.reference:{source_id}:{external_id}",))
    current = _open(cur, source_id, external_id)
    if current is None:
        return {"status": "not_linked", "wsp_id": None}
    _close(cur, source_id, external_id, current["asset_uid"], actor, reason, {})
    return {"status": "unlinked", "wsp_id": current["wsp_id"]}


def _guarded(engine, fn) -> dict:
    """One reference, one transaction. A refusal of the DATABASE (the 0013 trigger, the one-open-reference index) is
    an outcome of that reference — `invalid` or `conflict` — never a crash of the bundle."""
    try:
        return _run(engine, fn)
    except psycopg2.errors.UniqueViolation:
        return {"status": "conflict", "wsp_id": None, "reason": "an open reference was registered concurrently"}
    except psycopg2.Error as exc:
        msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or type(exc).__name__
        return _invalid(msg[:300])
    except RuntimeError as exc:                     # LifecycleRefused: the database said "twin …"
        return _invalid(str(exc)[:300])


def link(engine, **kw) -> dict:
    return _guarded(engine, lambda cur: link_tx(cur, **kw))


def unlink(engine, **kw) -> dict:
    return _guarded(engine, lambda cur: unlink_tx(cur, **kw))


def resolve(conn, source_id: str, external_id: str) -> Optional[str]:
    """The `wsp_id` of the building a native identifier currently refers to — or None. Never a guess."""
    row = conn.exec_driver_sql("""SELECT s.wsp_id FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
                                   WHERE x.source_id = %s AND x.external_id = %s AND x.valid_to IS NULL""",
                               (source_id, external_id)).fetchone()
    return None if row is None else row[0]


# ---- bundles ---------------------------------------------------------------------------------------------------------
def load_bundle(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"bundle unreadable: {exc}") from exc
    return check_bundle(doc)


def check_bundle(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("format") != BUNDLE_FORMAT:
        raise Refused(f"not a {BUNDLE_FORMAT} document")
    if doc.get("bundle_sha256") != body_sha256(doc):
        raise Refused("bundle content does not match its declared SHA-256 (edited after export?)")
    src = doc.get("source_id")
    if src not in NATIVE_SOURCES or doc.get("producer") != NATIVE_SOURCES[src]:
        raise Refused(f"source {src!r} / producer {doc.get('producer')!r}: each application exports references of its own identifiers only")
    if not isinstance(doc.get("actor"), str) or not doc["actor"].strip():
        raise Refused("the bundle names no actor")
    if not isinstance(doc.get("source_version"), str) or not VERSION.fullmatch(doc["source_version"]):
        raise Refused("the bundle names no source_version ('UNKNOWN' is allowed where the application has none)")
    refs = doc.get("references")
    if not isinstance(refs, list) or len(refs) > MAX_REFERENCES:
        raise Refused(f"references is a list of at most {MAX_REFERENCES} entries")
    seen = set()
    for r in refs:
        if not isinstance(r, dict) or r.get("action") not in ("link", "unlink") or not isinstance(r.get("external_id"), str):
            raise Refused("every reference has an external_id and an action (link | unlink)")
        if r["external_id"] in seen:
            raise Refused(f"external_id {r['external_id'][:60]!r} appears twice in the bundle")
        seen.add(r["external_id"])
        if "source_state" in r and (not isinstance(r["source_state"], str) or not SOURCE_STATE.fullmatch(r["source_state"])):
            # echoed verbatim into the result: a malformed token is refused here, never repaired or dropped
            raise Refused(f"source_state of {r['external_id'][:60]!r} is not a token (letters, digits and _ . : + -, at most 200)")
    return doc


def _identity_status(cur, wsp_id: str) -> Optional[str]:
    """The lifecycle status of an identity (active | retired | demolished | split | merged), or None if unknown."""
    cur.execute("SELECT status FROM asset WHERE wsp_id = %s", (wsp_id,))
    row = cur.fetchone()
    return row[0] if row else None


def apply_bundle(engine, doc: dict, *, dry_run: bool = False, replace: bool = False) -> dict:
    """Register every reference of a checked bundle, each in its own transaction, in the bundle's order. Idempotent:
    applying the same bundle again changes nothing (`already_linked` / `not_linked`). `dry_run` decides every outcome
    and rolls every transaction back."""
    check_bundle(doc)
    src, version, actor = doc["source_id"], doc["source_version"], doc["actor"].strip()
    reason = f"reference bundle {doc['bundle_sha256'][:16]} of {doc['producer']}"

    class _Rollback(Exception):
        pass

    results = []
    for r in doc["references"]:
        def fn(cur, r=r):
            if r["action"] == "unlink":
                out = unlink_tx(cur, source_id=src, external_id=r["external_id"], actor=actor, reason=reason)
            else:
                out = link_tx(cur, source_id=src, external_id=r["external_id"], source_version=version, actor=actor, reason=reason,
                              wsp_id=r.get("wsp_id"), lon=r.get("lon"), lat=r.get("lat"),
                              match_confidence=r.get("match_confidence"), replace=replace)
            # The lifecycle status of every identity an outcome names, read in the same transaction: an identity can
            # have ended (retired — incl. a D-1 withdrawal —, demolished, split, merged) while a reference to it stays
            # open, and a consumer must not present an ended identity as a building's current one (InSAR
            # building_references honours `asset_status`; 2026-12-05).
            for key, status_key in (("wsp_id", "asset_status"), ("open_reference", "open_reference_status")):
                if out.get(key):
                    out[status_key] = _identity_status(cur, out[key])
            if dry_run:
                raise _Rollback(out)
            return out
        try:
            out = _guarded(engine, fn)
        except _Rollback as stop:
            out = stop.args[0]
        # The outcome first, then what the reference itself said: `external_id`, `action` and `source_state` are the
        # bundle's and are echoed unchanged — whatever keys an outcome carries, it cannot replace them.
        entry = {**out, "external_id": r["external_id"], "action": r["action"]}
        entry.pop("source_state", None)
        if "source_state" in r:
            entry["source_state"] = r["source_state"]
        results.append(entry)
    counts = {s: sum(x["status"] == s for x in results) for s in OUTCOMES}
    res = {"format": RESULT_FORMAT, "bundle_sha256": doc["bundle_sha256"], "source_id": src, "source_version": version,
           "producer": doc["producer"], "dry_run": dry_run, "replace": replace, "references": len(results),
           "counts": {k: v for k, v in counts.items() if v}, "changed": 0 if dry_run else sum(counts[s] for s in CHANGED) + sum("closed_reference" in x for x in results),
           "results": results,
           "note": "a native identifier is a reference to a building, never a permanent identity; unresolved and ambiguous "
                   "references were not linked"}
    res["result_sha256"] = body_sha256(res, "result_sha256")
    return res


def write_private(path: Path, doc: dict) -> None:
    """Bundles and results can say where a listing is: owner-only files, never group- or world-readable."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.chmod(path, 0o600)
