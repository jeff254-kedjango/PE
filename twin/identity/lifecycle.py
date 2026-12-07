"""Life of an admitted asset. The identifier never changes and is never reused; what changes is `asset.status`
(and `valid_to`), always together with an append-only lineage event that says why.

Supported in M5.1 — each one transaction, each refused by the database when it would break a rule (0007):

    retire              active → retired        lineage 'retirement'            administrative correction
    reinstate           retired → active        lineage 'reinstatement'         administrative correction
    withdraw_incorrect_footprint   active → retired   lineage 'retirement' (+ 'replaced_by' when a replacement identity is
                                                named)  — D-1 (4 December 2026): an INCORRECT footprint leaves active
                                                use; the identifier, the admission, the geometry versions, the source
                                                references and every earlier event stay on record
    demolish            active → demolished     lineage 'demolished'            physical change
    correct_duplicate   active → retired        lineage 'duplicate_correction'  administrative correction; the
                                                duplicate's open cross-references are closed and re-recorded on
                                                the surviving asset. NEVER recorded as a merge
    merge_into          active → merged         lineage 'merge'                 physical change: structures that
                                                really became one; the surviving asset keeps its identifier

M5.2 adds (each also as `<name>_tx(cur, …)` for use inside an adjudication's transaction):

    refine_geometry     identity kept            lineage 'geometry_refined'      representation change: the current
                                                geometry version is closed, a new one is recorded
    extend              identity kept            lineage 'extension'             physical change of the same building
    remove_source_reference  identity kept       lineage 'source_reference_removed'   the reference is closed, not deleted
    split_tx            active → split           lineage 'split'                 the parent ends; ≥ 2 NEW identities
    merge_new_tx        active → merged          lineage 'merge'                 the old identities end; ONE new identity
    replace_tx          active → demolished      lineage 'demolished' + 'replaced_by'   a new structure on the site

A new identity is created only by an admission (0007): split / merge-new / replace therefore take successors that
were admitted in the same transaction — twin/identity/adjudication.py does that for a reviewer's decision.

AUTHORITY (twin 0017). `split_tx`, `merge_new_tx` and `merge_into` END identities for good, and who may record one is
an open Owner decision (OD-6, OD-16): each is refused unless an authority for its scope is on record
(`identity_operation_authority`; none is installed for production). The retirement of an incorrect footprint (D-1,
approved) and a duplicate correction are not gated: see docs 12 §15 for what was examined and why.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Optional, Sequence

import psycopg2

from .admission import AdmissionRefused, NotFound


class LifecycleRefused(RuntimeError):
    """The database refused the change (a final state, a missing lineage event, an asset outside the registry)."""


def _assets(cur, wsp_ids: Sequence[str]) -> dict:
    cur.execute("""SELECT s.wsp_id, s.asset_uid::text, s.status, EXISTS (SELECT 1 FROM identity_admission a WHERE a.asset_uid = s.asset_uid)
                     FROM asset s WHERE s.wsp_id = ANY (%s) FOR UPDATE OF s""", (list(wsp_ids),))
    found = {r[0]: {"asset_uid": r[1], "status": r[2], "admitted": r[3]} for r in cur.fetchall()}
    for w in wsp_ids:
        if w not in found:
            raise NotFound(f"no asset {w}")
        if not found[w]["admitted"]:
            raise LifecycleRefused(f"{w} was not created by an admission; it is outside the identity registry")
    return found


def _must_be_active(wsp_id: str, asset: dict) -> None:
    if asset["status"] != "active":      # the database refuses it too (twin_asset_lifecycle_check); this says it first
        raise LifecycleRefused(f"twin identity: {wsp_id} is {asset['status']} — a final state; its identifier is never "
                               "reused or revived")


def _evidence_ref(actor: str, reason: str, evidence_ref: Optional[str]) -> str:
    if not actor.strip() or not reason.strip():
        raise ValueError("a lifecycle change needs an actor and a reason")
    return json.dumps({"actor": actor, "reason": reason, "evidence_ref": evidence_ref}, sort_keys=True)


def _lineage(cur, event_type: str, from_uids: Sequence[str], to_uids: Sequence[str], evidence: str,
             effective_date: Optional[dt.date], *, actor_subject: Optional[str] = None,
             request_uid: Optional[str] = None) -> str:
    cur.execute("""INSERT INTO asset_lineage (event_type, from_assets, to_assets, effective_date, evidence_ref, actor_subject,
                                              adjudication_request_uid)
                   VALUES (%s, %s::uuid[], %s::uuid[], %s, %s, %s, %s) RETURNING event_uid::text""",
                (event_type, list(from_uids), list(to_uids), effective_date, evidence, actor_subject, request_uid))
    return cur.fetchone()[0]


def _run(engine, fn):
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            out = fn(cur)
            raw.commit()            # the deferred checks (status ↔ lineage event) run here
            return out
        except psycopg2.Error as exc:
            raw.rollback()
            msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
            if msg.startswith("twin"):
                raise LifecycleRefused(msg) from None
            raise
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


# ---- authority for destructive operations (twin 0017; Owner decisions OD-6 / OD-16 — OPEN) --------------------------
# A split and a physical merge END permanent identities. Who may record one, and whether a second person must confirm,
# is not decided. Until it is, both are refused wherever an authority approved by the Owner is not on record
# (identity_operation_authority: migration-only; migration 0017 installs none). The database enforces the same rule
# on the lineage event (trg_asset_lineage_operation_authority), so this check is the early, readable refusal — not
# the only one.
GATED_OPERATIONS = ("split", "physical_merge")


def operation_authority(cur, operation: str, asset_uids: Sequence[str]) -> dict:
    """{operation, scope, authorised} for an operation that ends the given identities."""
    if operation not in GATED_OPERATIONS:
        raise ValueError(f"operation is one of {', '.join(GATED_OPERATIONS)}")
    cur.execute("SELECT s, twin_identity_operation_authorised(%s, s) FROM twin_identity_operation_scope(%s::uuid[]) s",
                (operation, list(asset_uids)))
    scope, ok = cur.fetchone()
    return {"operation": operation, "scope": scope, "authorised": bool(ok)}


def authority_refusal(operation: str, scope: str) -> str:
    return (f"twin identity: a {operation.replace('_', ' ')} of building identities is not authorised for {scope} evidence — "
            "who may record one and whether a second person must confirm are open Owner decisions (OD-6, OD-16); "
            "nothing was changed")


def require_operation_authority(cur, operation: str, asset_uids: Sequence[str]) -> None:
    got = operation_authority(cur, operation, asset_uids)
    if not got["authorised"]:
        raise LifecycleRefused(authority_refusal(operation, got["scope"]))


def _set_status(cur, asset_uid: str, status: str, valid_to: Optional[dt.date]) -> None:
    cur.execute("UPDATE asset SET status = %s, valid_to = %s WHERE asset_uid = %s", (status, valid_to, asset_uid))


# Every operation exists twice: `<name>_tx(cur, …)` does the work inside the CALLER'S transaction (an adjudication
# combines several of them with an admission and commits them together — M5.2); `<name>(engine, …)` is the same
# operation as one transaction of its own (M5.1). `subject` / `request_uid` attribute the lineage event to the
# authenticated reviewer and to the adjudication request it follows from.
def retire_tx(cur, wsp_id: str, *, actor: str, reason: str, evidence_ref: Optional[str] = None,
              effective_date: Optional[dt.date] = None, subject: Optional[str] = None, request_uid: Optional[str] = None) -> str:
    ev = _evidence_ref(actor, reason, evidence_ref)
    a = _assets(cur, [wsp_id])[wsp_id]
    _must_be_active(wsp_id, a)
    event = _lineage(cur, "retirement", [a["asset_uid"]], [], ev, effective_date, actor_subject=subject, request_uid=request_uid)
    _set_status(cur, a["asset_uid"], "retired", effective_date or dt.date.today())
    # the units registered under an identity that is withdrawn are withdrawn with it (WS1.b: they stayed 'active',
    # current parts and dwellings of a building that is not one)
    _retire_dependants(cur, a["asset_uid"], effective_date or dt.date.today(), status="retired")
    return event


def retire(engine, wsp_id: str, *, actor: str, reason: str, evidence_ref: Optional[str] = None,
           effective_date: Optional[dt.date] = None) -> str:
    """Withdraw an identity from use (it was admitted in error, it is not a building, …). The identifier stays
    on record for good. Returns the lineage event id."""
    _evidence_ref(actor, reason, evidence_ref)
    return _run(engine, lambda cur: retire_tx(cur, wsp_id, actor=actor, reason=reason, evidence_ref=evidence_ref,
                                              effective_date=effective_date))


INCORRECT_FOOTPRINT_KINDS = ("not_a_building", "wrong_location", "wrong_shape", "duplicate_record", "source_withdrawn", "other")


def withdraw_incorrect_footprint_tx(cur, wsp_id: str, *, actor: str, reason: str, kind: str = "other",
                                    replacement_wsp_id: Optional[str] = None, evidence_ref: Optional[str] = None,
                                    effective_date: Optional[dt.date] = None, subject: Optional[str] = None,
                                    request_uid: Optional[str] = None) -> dict:
    if kind not in INCORRECT_FOOTPRINT_KINDS:
        raise ValueError(f"kind is one of {', '.join(INCORRECT_FOOTPRINT_KINDS)}")
    if replacement_wsp_id == wsp_id:
        raise ValueError("the replacement is another identity")
    ref = json.dumps({"correction": "incorrect_footprint", "kind": kind, "replacement_wsp_id": replacement_wsp_id,
                      "ref": evidence_ref}, sort_keys=True)
    events = [retire_tx(cur, wsp_id, actor=actor, reason=reason, evidence_ref=ref, effective_date=effective_date,
                        subject=subject, request_uid=request_uid)]
    if replacement_wsp_id is not None:
        found = _assets(cur, [wsp_id, replacement_wsp_id])
        if found[replacement_wsp_id]["status"] != "active":
            raise LifecycleRefused(f"{replacement_wsp_id} is {found[replacement_wsp_id]['status']}; a replacement is an "
                                   "active identity")
        events.append(_lineage(cur, "replaced_by", [found[wsp_id]["asset_uid"]], [found[replacement_wsp_id]["asset_uid"]],
                               _evidence_ref(actor, reason, ref), effective_date, actor_subject=subject,
                               request_uid=request_uid))
    return {"wsp_id": wsp_id, "status": "retired", "kind": kind, "replacement_wsp_id": replacement_wsp_id,
            "lineage_event_uids": events}


def withdraw_incorrect_footprint(engine, wsp_id: str, *, actor: str, reason: str, kind: str = "other",
                                 replacement_wsp_id: Optional[str] = None, evidence_ref: Optional[str] = None,
                                 effective_date: Optional[dt.date] = None) -> dict:
    """Owner decision D-1 (4 December 2026): an INCORRECT footprint is removed from active operational use — the
    map, selection, the spatial API's default answers, native references, the matcher and every product that reads
    active identities — WITHOUT erasing anything. It is a retirement (so the existing rules apply: one lineage
    event in the same transaction, units retired with it, reversible by reinstate() when the withdrawal itself was
    the mistake) whose evidence says what was wrong; when `replacement_wsp_id` names the identity that carries the
    correct footprint, a 'replaced_by' event links the two, so a lookup of the withdrawn identifier leads to it.

    What stays: the `wsp_id` on the issuance ledger (never issued again), the asset row, its admission and decision
    with the evidence they rested on, every geometry version, every source cross-reference, every earlier event.
    For a footprint that is the right building with the wrong outline use refine_geometry(): the identity is kept
    and the earlier outline remains as a closed geometry version. Two identities of one building: correct_duplicate()."""
    _evidence_ref(actor, reason, evidence_ref)
    return _run(engine, lambda cur: withdraw_incorrect_footprint_tx(
        cur, wsp_id, actor=actor, reason=reason, kind=kind, replacement_wsp_id=replacement_wsp_id, evidence_ref=evidence_ref,
        effective_date=effective_date))


def reinstate(engine, wsp_id: str, *, actor: str, reason: str, evidence_ref: Optional[str] = None) -> str:
    """Undo a retirement that was itself a mistake: the SAME identifier is active again."""
    ev = _evidence_ref(actor, reason, evidence_ref)

    def fn(cur):
        a = _assets(cur, [wsp_id])[wsp_id]
        if a["status"] != "retired":
            raise LifecycleRefused(f"{wsp_id} is {a['status']}; only a retired asset can be reinstated")
        # A duplicate correction moved this identity's source references to the surviving asset. Reinstating it would
        # put a second live identity on the same building — with no reference, and with the pair already decided, so
        # that no further review could ever separate them.
        cur.execute("""SELECT s.wsp_id FROM asset_lineage e JOIN asset s ON s.asset_uid = e.to_assets[1]
                        WHERE e.event_type = 'duplicate_correction' AND e.from_assets = ARRAY[%s::uuid]
                        ORDER BY e.recorded_at DESC LIMIT 1""", (a["asset_uid"],))
        row = cur.fetchone()
        if row is not None:
            raise LifecycleRefused(f"{wsp_id} was retired as a duplicate of {row[0]}; a corrected duplicate is not reinstated "
                                   "(its references belong to the surviving identity)")
        event = _lineage(cur, "reinstatement", [a["asset_uid"]], [], ev, None)
        _set_status(cur, a["asset_uid"], "active", None)
        return event
    return _run(engine, fn)


def _retire_dependants(cur, building_uid: str, effective_date: dt.date, status: str = "demolished") -> int:
    """04 §3.4: a part cannot outlive its building, and a demolition retires its dwellings. Their current relations
    are closed and they become 'demolished' with the building (they are outside the building registry: no lineage
    rule applies to them, their history stays)."""
    cur.execute("""
        WITH RECURSIVE tree AS (
            SELECT h.relation_uid, h.child_uid FROM asset_hierarchy h
             WHERE h.parent_uid = %s AND h.relation IN ('building_has_part', 'building_has_dwelling')
               AND h.valid_to IS NULL AND h.superseded_at IS NULL
            UNION
            SELECT h.relation_uid, h.child_uid FROM asset_hierarchy h JOIN tree t ON h.parent_uid = t.child_uid
             WHERE h.relation = 'part_has_dwelling' AND h.valid_to IS NULL AND h.superseded_at IS NULL),
        closed AS (UPDATE asset_hierarchy h SET valid_to = %s FROM tree t WHERE h.relation_uid = t.relation_uid RETURNING 1)
        UPDATE asset a SET status = %s, valid_to = %s
         WHERE a.asset_uid IN (SELECT child_uid FROM tree) AND a.status = 'active' RETURNING 1""",
                (building_uid, effective_date, status, effective_date))
    return cur.rowcount


def demolish_tx(cur, wsp_id: str, *, actor: str, reason: str, effective_date: dt.date, evidence_ref: Optional[str] = None,
                subject: Optional[str] = None, request_uid: Optional[str] = None) -> str:
    ev = _evidence_ref(actor, reason, evidence_ref)
    a = _assets(cur, [wsp_id])[wsp_id]
    _must_be_active(wsp_id, a)
    event = _lineage(cur, "demolished", [a["asset_uid"]], [], ev, effective_date, actor_subject=subject, request_uid=request_uid)
    _set_status(cur, a["asset_uid"], "demolished", effective_date)
    _retire_dependants(cur, a["asset_uid"], effective_date)
    return event


def demolish(engine, wsp_id: str, *, actor: str, reason: str, effective_date: dt.date, evidence_ref: Optional[str] = None) -> str:
    """The structure no longer exists. Its identifier is never reused; its history stays. Its parts and dwellings
    end with it."""
    _evidence_ref(actor, reason, evidence_ref)
    return _run(engine, lambda cur: demolish_tx(cur, wsp_id, actor=actor, reason=reason, effective_date=effective_date,
                                                evidence_ref=evidence_ref))


def canonical_survivor(cur, wsp_ids: Sequence[str]) -> str:
    """Which of several identities of ONE unchanged building is kept: the earliest created_at, then the lexically
    smallest wsp_id. Deterministic — a reviewer decides THAT two identities are duplicates, never WHICH survives."""
    cur.execute("SELECT wsp_id FROM asset WHERE wsp_id = ANY (%s) ORDER BY created_at, wsp_id LIMIT 1", (list(wsp_ids),))
    row = cur.fetchone()
    if row is None:
        raise NotFound("none of the assets exists")
    return row[0]


def correct_duplicate_tx(cur, *, duplicate_wsp_id: str, surviving_wsp_id: str, actor: str, reason: str,
                         evidence_ref: Optional[str] = None, subject: Optional[str] = None,
                         request_uid: Optional[str] = None) -> str:
    ev = _evidence_ref(actor, reason, evidence_ref)
    if duplicate_wsp_id == surviving_wsp_id:
        raise ValueError("the duplicate and the surviving asset are the same")
    found = _assets(cur, [duplicate_wsp_id, surviving_wsp_id])
    dup, keep = found[duplicate_wsp_id], found[surviving_wsp_id]
    _must_be_active(duplicate_wsp_id, dup)
    if keep["status"] != "active":
        raise LifecycleRefused(f"{surviving_wsp_id} is {keep['status']}; the surviving asset must be active")
    event = _lineage(cur, "duplicate_correction", [dup["asset_uid"]], [keep["asset_uid"]], ev, None, actor_subject=subject,
                     request_uid=request_uid)
    cur.execute("""
        WITH closed AS (
            UPDATE asset_xref SET valid_to = clock_timestamp() WHERE asset_uid = %s AND valid_to IS NULL
            RETURNING source_id, external_id, source_version, match_confidence)
        INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence,
                                review_state, valid_from)
        SELECT %s, source_id, external_id, source_version, %s, match_confidence, 'reviewed', clock_timestamp() FROM closed""",
                (dup["asset_uid"], keep["asset_uid"], "duplicate_correction:" + event))
    _carry_hierarchy(cur, dup["asset_uid"], keep["asset_uid"], event)
    _set_status(cur, dup["asset_uid"], "retired", dt.date.today())
    return event


def _carry_hierarchy(cur, dup_uid: str, keep_uid: str, event: str) -> None:
    """The duplicate and the survivor are ONE building: the parts and dwellings registered under the duplicate are
    that building's. Their relations are corrected in system time (superseded — they never held of a second
    building) and recorded on the survivor; the units keep their identities. Parts first: a dwelling of a part
    follows its part. The duplicate's parcel relation is carried only when the survivor has none of its own.
    (WS1.b: these relations stayed current on a retired identity.)"""
    note = f" [carried over by duplicate correction {event}]"
    ins = """INSERT INTO asset_hierarchy (parent_uid, child_uid, relation, access_class, provenance_uid, basis, actor_subject, valid_from)
             VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"""
    close = """UPDATE asset_hierarchy SET superseded_at = clock_timestamp()
                WHERE {side} = %s AND relation = %s AND valid_to IS NULL AND superseded_at IS NULL
            RETURNING parent_uid::text, child_uid::text, relation, access_class, provenance_uid::text, basis, actor_subject, valid_from"""
    for relation in ("building_has_part", "building_has_dwelling"):
        cur.execute(close.format(side="parent_uid"), (dup_uid, relation))
        for _, child, rel, access, prov, basis, actor, valid_from in cur.fetchall():
            cur.execute(ins, (keep_uid, child, rel, access, prov, basis + note, actor, valid_from))
    cur.execute(close.format(side="child_uid"), (dup_uid, "parcel_contains_building"))
    for parcel, _, rel, access, prov, basis, actor, valid_from in cur.fetchall():
        cur.execute("""SELECT NOT EXISTS (SELECT 1 FROM asset_hierarchy k WHERE k.child_uid = %s AND k.relation = 'parcel_contains_building'
                                             AND k.superseded_at IS NULL
                                             AND daterange(k.valid_from, k.valid_to, '[)') && daterange(%s::date, NULL, '[)'))""",
                    (keep_uid, valid_from))
        if cur.fetchone()[0]:                 # the survivor has no parcel of its own in that period
            cur.execute(ins, (parcel, keep_uid, rel, access, prov, basis + note, actor, valid_from))


def correct_duplicate(engine, *, duplicate_wsp_id: str, surviving_wsp_id: str, actor: str, reason: str,
                      evidence_ref: Optional[str] = None) -> str:
    """Two identities were issued for ONE structure by mistake. This is a correction of the registry, not an
    event in the world: the duplicate is retired (not 'merged'), the event is a 'duplicate_correction'
    (administrative_correction), and the duplicate's source references are carried to the surviving asset."""
    _evidence_ref(actor, reason, evidence_ref)
    if duplicate_wsp_id == surviving_wsp_id:
        raise ValueError("the duplicate and the surviving asset are the same")
    return _run(engine, lambda cur: correct_duplicate_tx(cur, duplicate_wsp_id=duplicate_wsp_id,
                                                         surviving_wsp_id=surviving_wsp_id, actor=actor, reason=reason,
                                                         evidence_ref=evidence_ref))


def merge_into(engine, *, merged_wsp_ids: Sequence[str], surviving_wsp_id: str, actor: str, reason: str,
               effective_date: dt.date, evidence_ref: Optional[str] = None) -> str:
    """Structures that physically became one (not a registry mistake — see correct_duplicate). The absorbed
    assets become 'merged'; the surviving asset keeps its identifier."""
    ev = _evidence_ref(actor, reason, evidence_ref)
    if surviving_wsp_id in merged_wsp_ids or not merged_wsp_ids:
        raise ValueError("name at least one absorbed asset, none of them the surviving one")

    def fn(cur):
        found = _assets(cur, [*merged_wsp_ids, surviving_wsp_id])
        if found[surviving_wsp_id]["status"] != "active":
            raise LifecycleRefused(f"{surviving_wsp_id} is {found[surviving_wsp_id]['status']}; the surviving asset must be active")
        for w in merged_wsp_ids:
            _must_be_active(w, found[w])
        require_operation_authority(cur, "physical_merge", [found[w]["asset_uid"] for w in merged_wsp_ids])
        event = _lineage(cur, "merge", [found[w]["asset_uid"] for w in merged_wsp_ids], [found[surviving_wsp_id]["asset_uid"]],
                         ev, effective_date)
        for w in merged_wsp_ids:
            _set_status(cur, found[w]["asset_uid"], "merged", effective_date)
        return event
    return _run(engine, fn)


# ---- M5.2: events that end an identity in favour of NEW ones --------------------------------------------------------
# A new identity is created only by an admission (0007). These operations therefore take successors that were
# admitted in the SAME transaction (twin/identity/adjudication.py does that) and record what links them.
def merge_new_tx(cur, *, merged_wsp_ids: Sequence[str], successor_wsp_id: str, actor: str, reason: str,
                 effective_date: dt.date, evidence_ref: Optional[str] = None, subject: Optional[str] = None,
                 request_uid: Optional[str] = None) -> str:
    """Separate structures physically became ONE new structure: the old identities end ('merged'), the successor
    is a new identity (04 §3.4)."""
    ev = _evidence_ref(actor, reason, evidence_ref)
    if len(set(merged_wsp_ids)) < 2 or successor_wsp_id in merged_wsp_ids:
        raise ValueError("a physical merge names at least two old assets and a successor that is none of them")
    found = _assets(cur, [*merged_wsp_ids, successor_wsp_id])
    for w in merged_wsp_ids:
        _must_be_active(w, found[w])
    _must_be_active(successor_wsp_id, found[successor_wsp_id])
    require_operation_authority(cur, "physical_merge", [found[w]["asset_uid"] for w in merged_wsp_ids])
    event = _lineage(cur, "merge", [found[w]["asset_uid"] for w in merged_wsp_ids], [found[successor_wsp_id]["asset_uid"]], ev,
                     effective_date, actor_subject=subject, request_uid=request_uid)
    for w in merged_wsp_ids:
        _set_status(cur, found[w]["asset_uid"], "merged", effective_date)
        _retire_dependants(cur, found[w]["asset_uid"], effective_date)
    return event


def split_tx(cur, *, parent_wsp_id: str, child_wsp_ids: Sequence[str], actor: str, reason: str,
             effective_date: Optional[dt.date] = None, evidence_ref: Optional[str] = None, subject: Optional[str] = None,
             request_uid: Optional[str] = None) -> str:
    """One building identity is really several structures: the parent ends ('split'), the children are new
    identities, the lineage names both sides."""
    ev = _evidence_ref(actor, reason, evidence_ref)
    if len(set(child_wsp_ids)) < 2 or parent_wsp_id in child_wsp_ids:
        raise ValueError("a split names one parent and at least two new assets")
    found = _assets(cur, [parent_wsp_id, *child_wsp_ids])
    _must_be_active(parent_wsp_id, found[parent_wsp_id])
    for w in child_wsp_ids:
        _must_be_active(w, found[w])
    when = effective_date or dt.date.today()
    require_operation_authority(cur, "split", [found[parent_wsp_id]["asset_uid"]])
    event = _lineage(cur, "split", [found[parent_wsp_id]["asset_uid"]], [found[w]["asset_uid"] for w in child_wsp_ids], ev,
                     effective_date, actor_subject=subject, request_uid=request_uid)
    _set_status(cur, found[parent_wsp_id]["asset_uid"], "split", when)
    _retire_dependants(cur, found[parent_wsp_id]["asset_uid"], when)
    return event


def replace_tx(cur, *, old_wsp_id: str, successor_wsp_id: str, actor: str, reason: str, effective_date: dt.date,
               evidence_ref: Optional[str] = None, subject: Optional[str] = None, request_uid: Optional[str] = None) -> list[str]:
    """A structure was demolished and ANOTHER was built on its site: the old identity is 'demolished', the new
    structure has a new identity, and a 'replaced_by' event links them. Returns [demolition event, replacement event]."""
    ev = _evidence_ref(actor, reason, evidence_ref)
    if old_wsp_id == successor_wsp_id:
        raise ValueError("a replacement is another asset")
    found = _assets(cur, [old_wsp_id, successor_wsp_id])
    _must_be_active(old_wsp_id, found[old_wsp_id])
    _must_be_active(successor_wsp_id, found[successor_wsp_id])
    kw = {"actor_subject": subject, "request_uid": request_uid}
    e1 = _lineage(cur, "demolished", [found[old_wsp_id]["asset_uid"]], [], ev, effective_date, **kw)
    e2 = _lineage(cur, "replaced_by", [found[old_wsp_id]["asset_uid"]], [found[successor_wsp_id]["asset_uid"]], ev,
                  effective_date, **kw)
    _set_status(cur, found[old_wsp_id]["asset_uid"], "demolished", effective_date)
    _retire_dependants(cur, found[old_wsp_id]["asset_uid"], effective_date)
    return [e1, e2]


# ---- M5.2: events that KEEP the identity ---------------------------------------------------------------------------
def _new_geometry_version(cur, asset_uid: str, geometry: str, provenance_uid: str, valid_from: Optional[dt.datetime]) -> int:
    """Close the current version and store the next one. `geometry` is EWKT or GeoJSON; it is stored in EPSG:4326
    (another declared CRS is transformed, an undeclared one is refused), must be valid and polygonal."""
    text = geometry.strip()
    expr = "ST_GeomFromGeoJSON(%s)" if text.startswith("{") else "ST_GeomFromEWKT(%s)"
    cur.execute(f"""SELECT ST_SRID(g), ST_IsValid(g), ST_IsEmpty(g), GeometryType(g) FROM (SELECT {expr} AS g) x""", (text,))  # nosec B608  # expr is one of the two literals above; the geometry is bound
    srid, valid, empty, gtype = cur.fetchone()
    if srid == 0:
        raise LifecycleRefused("twin identity: the geometry declares no CRS; it is not guessed")
    if not valid or empty or gtype not in ("POLYGON", "MULTIPOLYGON"):
        raise LifecycleRefused(f"twin identity: a footprint is a valid, non-empty polygon (got {gtype}, valid: {valid})")
    cur.execute("SELECT 1 FROM provenance WHERE provenance_uid = %s", (provenance_uid,))
    if cur.fetchone() is None:
        raise LifecycleRefused("twin identity: PROVENANCE MISSING — a geometry version is recorded with the record it rests on")
    cur.execute("SELECT version FROM asset_geometry_version WHERE asset_uid = %s AND superseded_at IS NULL FOR UPDATE", (asset_uid,))
    row = cur.fetchone()
    if row is None:
        raise LifecycleRefused("twin identity: the asset has no current geometry version to refine")
    cur.execute("UPDATE asset_geometry_version SET superseded_at = clock_timestamp(), valid_to = coalesce(%s, clock_timestamp()) "
                "WHERE asset_uid = %s AND version = %s", (valid_from, asset_uid, row[0]))
    cur.execute(f"""INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid, valid_from)
                    SELECT %s, %s, CASE WHEN ST_SRID(g) = 4326 THEN g ELSE ST_Transform(g, 4326) END, %s, %s
                      FROM (SELECT {expr} AS g) x""", (asset_uid, row[0] + 1, provenance_uid, valid_from, text))  # nosec B608  # expr is one of the two literals above; values are bound
    return row[0] + 1


def refine_geometry_tx(cur, wsp_id: str, *, geometry: str, provenance_uid: str, actor: str, reason: str,
                       event_type: str = "geometry_refined", valid_from: Optional[dt.datetime] = None,
                       effective_date: Optional[dt.date] = None, evidence_ref: Optional[str] = None,
                       subject: Optional[str] = None, request_uid: Optional[str] = None) -> dict:
    if event_type not in ("geometry_refined", "extension"):
        raise ValueError("a new geometry version is a refinement or an extension")
    ev = _evidence_ref(actor, reason, evidence_ref)
    a = _assets(cur, [wsp_id])[wsp_id]
    _must_be_active(wsp_id, a)
    version = _new_geometry_version(cur, a["asset_uid"], geometry, provenance_uid, valid_from)
    event = _lineage(cur, event_type, [a["asset_uid"]], [a["asset_uid"]], ev, effective_date, actor_subject=subject,
                     request_uid=request_uid)
    return {"wsp_id": wsp_id, "geometry_version": version, "event_uid": event, "event_type": event_type}


def refine_geometry(engine, wsp_id: str, *, geometry: str, provenance_uid: str, actor: str, reason: str,
                    valid_from: Optional[dt.datetime] = None, evidence_ref: Optional[str] = None) -> dict:
    """A better representation of the SAME structure: the identifier is unchanged, the previous geometry version
    is closed (never overwritten) and a new one is recorded with its own provenance."""
    return _run(engine, lambda cur: refine_geometry_tx(cur, wsp_id, geometry=geometry, provenance_uid=provenance_uid,
                                                       actor=actor, reason=reason, valid_from=valid_from,
                                                       evidence_ref=evidence_ref))


def extend(engine, wsp_id: str, *, geometry: str, provenance_uid: str, actor: str, reason: str, effective_date: dt.date,
           evidence_ref: Optional[str] = None) -> dict:
    """The structure itself changed (an extension, extra floors) and is still the same building: same identifier,
    a new geometry version valid from the change, lineage 'extension' (a physical change)."""
    when = dt.datetime.combine(effective_date, dt.time(), tzinfo=dt.timezone.utc)
    return _run(engine, lambda cur: refine_geometry_tx(cur, wsp_id, geometry=geometry, provenance_uid=provenance_uid,
                                                       actor=actor, reason=reason, event_type="extension", valid_from=when,
                                                       effective_date=effective_date, evidence_ref=evidence_ref))


def remove_source_reference_tx(cur, wsp_id: str, *, source_id: str, external_id: str, actor: str, reason: str,
                               evidence_ref: Optional[str] = None, subject: Optional[str] = None,
                               request_uid: Optional[str] = None) -> str:
    ev = _evidence_ref(actor, reason, json.dumps({"source_id": source_id, "external_id": external_id, "ref": evidence_ref}))
    a = _assets(cur, [wsp_id])[wsp_id]
    cur.execute("UPDATE asset_xref SET valid_to = clock_timestamp() WHERE asset_uid = %s AND source_id = %s AND external_id = %s "
                "AND valid_to IS NULL", (a["asset_uid"], source_id, external_id))
    if cur.rowcount != 1:
        raise LifecycleRefused(f"twin identity: {wsp_id} has no open reference to {source_id} {external_id}")
    return _lineage(cur, "source_reference_removed", [a["asset_uid"]], [a["asset_uid"]], ev, None, actor_subject=subject,
                    request_uid=request_uid)


def remove_source_reference(engine, wsp_id: str, *, source_id: str, external_id: str, actor: str, reason: str,
                            evidence_ref: Optional[str] = None) -> str:
    """A source record no longer refers to this asset (the source withdrew it, or the reference was wrong). The
    reference is CLOSED — it stays on record with the interval it held — and the event says who closed it and why."""
    return _run(engine, lambda cur: remove_source_reference_tx(cur, wsp_id, source_id=source_id, external_id=external_id,
                                                               actor=actor, reason=reason, evidence_ref=evidence_ref))


def history(conn, wsp_id: str) -> list[dict]:
    """Every lineage event that names the asset, oldest first."""
    cur = conn.connection.cursor()
    cur.execute("""
        SELECT l.event_uid::text, l.event_type, l.change_class, l.effective_date, l.evidence_ref, l.recorded_at,
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.from_assets) ORDER BY 1),
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.to_assets) ORDER BY 1),
               l.actor_subject, l.adjudication_request_uid::text
          FROM asset_lineage l JOIN asset a ON a.asset_uid = ANY (l.from_assets || l.to_assets)
         WHERE a.wsp_id = %s ORDER BY l.recorded_at, l.event_seq""", (wsp_id,))
    cols = ("event_uid", "event_type", "change_class", "effective_date", "evidence_ref", "recorded_at", "from", "to",
            "actor_subject", "adjudication_request_uid")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def identity_state(conn, wsp_id: str) -> dict:
    """Status, creation time, validity and what the identity led to — also for an identity that is no longer
    active (historical lookup): `successors` follows the lineage to the assets that replaced it."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT s.asset_uid::text, s.wsp_id, s.kind, s.status, s.origin_class::text, s.created_at, s.valid_from, s.valid_to,
                          l.issued_at, l.issued_by
                     FROM asset s LEFT JOIN wsp_identity_ledger l ON l.wsp_id = s.wsp_id WHERE s.wsp_id = %s""", (wsp_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFound(f"no asset {wsp_id}")
    out = dict(zip(("asset_uid", "wsp_id", "kind", "status", "origin_class", "created_at", "valid_from", "valid_to", "issued_at",
                    "issued_by"), row))
    cur.execute("""
        WITH RECURSIVE nxt AS (
            SELECT unnest(l.to_assets) AS uid, l.event_type, 1 AS depth FROM asset_lineage l
             WHERE %(u)s::uuid = ANY (l.from_assets) AND l.event_type IN ('split', 'merge', 'replaced_by', 'duplicate_correction')
            UNION
            SELECT unnest(l.to_assets), l.event_type, n.depth + 1 FROM asset_lineage l JOIN nxt n ON n.uid = ANY (l.from_assets)
             WHERE l.event_type IN ('split', 'merge', 'replaced_by', 'duplicate_correction') AND n.depth < 20)
        SELECT s.wsp_id, s.status, n.event_type, n.depth FROM nxt n JOIN asset s ON s.asset_uid = n.uid
         WHERE s.asset_uid <> %(u)s::uuid ORDER BY n.depth, s.wsp_id""", {"u": out["asset_uid"]})
    out["successors"] = [dict(zip(("wsp_id", "status", "via", "depth"), r)) for r in cur.fetchall()]
    out["current"] = [s["wsp_id"] for s in out["successors"] if s["status"] == "active"] if out["status"] != "active" else [wsp_id]
    return out


__all__ = ["AdmissionRefused", "GATED_OPERATIONS", "LifecycleRefused", "NotFound", "authority_refusal", "canonical_survivor",
           "correct_duplicate", "demolish", "extend", "history", "identity_state", "merge_into", "operation_authority", "reinstate",
           "refine_geometry", "remove_source_reference", "require_operation_authority", "retire", "withdraw_incorrect_footprint"]
