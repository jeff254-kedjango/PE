"""Life of an admitted asset. The identifier never changes and is never reused; what changes is `asset.status`
(and `valid_to`), always together with an append-only lineage event that says why.

Supported in M5.1 — each one transaction, each refused by the database when it would break a rule (0007):

    retire              active → retired        lineage 'retirement'            administrative correction
    reinstate           retired → active        lineage 'reinstatement'         administrative correction
    demolish            active → demolished     lineage 'demolished'            physical change
    correct_duplicate   active → retired        lineage 'duplicate_correction'  administrative correction; the
                                                duplicate's open cross-references are closed and re-recorded on
                                                the surviving asset. NEVER recorded as a merge
    merge_into          active → merged         lineage 'merge'                 physical change: structures that
                                                really became one; the surviving asset keeps its identifier

A split, and a merge or replacement that needs a NEW successor identity, are not offered here: a new identity is
created only by an admission, and admitting a successor is part of the adjudication work of M5.2. The lineage
vocabulary and the database rules already cover them.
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
             effective_date: Optional[dt.date]) -> str:
    cur.execute("""INSERT INTO asset_lineage (event_type, from_assets, to_assets, effective_date, evidence_ref)
                   VALUES (%s, %s::uuid[], %s::uuid[], %s, %s) RETURNING event_uid::text""",
                (event_type, list(from_uids), list(to_uids), effective_date, evidence))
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


def _set_status(cur, asset_uid: str, status: str, valid_to: Optional[dt.date]) -> None:
    cur.execute("UPDATE asset SET status = %s, valid_to = %s WHERE asset_uid = %s", (status, valid_to, asset_uid))


def retire(engine, wsp_id: str, *, actor: str, reason: str, evidence_ref: Optional[str] = None,
           effective_date: Optional[dt.date] = None) -> str:
    """Withdraw an identity from use (it was admitted in error, it is not a building, …). The identifier stays
    on record for good. Returns the lineage event id."""
    ev = _evidence_ref(actor, reason, evidence_ref)

    def fn(cur):
        a = _assets(cur, [wsp_id])[wsp_id]
        _must_be_active(wsp_id, a)
        event = _lineage(cur, "retirement", [a["asset_uid"]], [], ev, effective_date)
        _set_status(cur, a["asset_uid"], "retired", effective_date or dt.date.today())
        return event
    return _run(engine, fn)


def reinstate(engine, wsp_id: str, *, actor: str, reason: str, evidence_ref: Optional[str] = None) -> str:
    """Undo a retirement that was itself a mistake: the SAME identifier is active again."""
    ev = _evidence_ref(actor, reason, evidence_ref)

    def fn(cur):
        a = _assets(cur, [wsp_id])[wsp_id]
        if a["status"] != "retired":
            raise LifecycleRefused(f"{wsp_id} is {a['status']}; only a retired asset can be reinstated")
        event = _lineage(cur, "reinstatement", [a["asset_uid"]], [], ev, None)
        _set_status(cur, a["asset_uid"], "active", None)
        return event
    return _run(engine, fn)


def demolish(engine, wsp_id: str, *, actor: str, reason: str, effective_date: dt.date, evidence_ref: Optional[str] = None) -> str:
    """The structure no longer exists. Its identifier is never reused; its history stays."""
    ev = _evidence_ref(actor, reason, evidence_ref)

    def fn(cur):
        a = _assets(cur, [wsp_id])[wsp_id]
        _must_be_active(wsp_id, a)
        event = _lineage(cur, "demolished", [a["asset_uid"]], [], ev, effective_date)
        _set_status(cur, a["asset_uid"], "demolished", effective_date)
        return event
    return _run(engine, fn)


def correct_duplicate(engine, *, duplicate_wsp_id: str, surviving_wsp_id: str, actor: str, reason: str,
                      evidence_ref: Optional[str] = None) -> str:
    """Two identities were issued for ONE structure by mistake. This is a correction of the registry, not an
    event in the world: the duplicate is retired (not 'merged'), the event is a 'duplicate_correction'
    (administrative_correction), and the duplicate's source references are carried to the surviving asset."""
    ev = _evidence_ref(actor, reason, evidence_ref)
    if duplicate_wsp_id == surviving_wsp_id:
        raise ValueError("the duplicate and the surviving asset are the same")

    def fn(cur):
        found = _assets(cur, [duplicate_wsp_id, surviving_wsp_id])
        dup, keep = found[duplicate_wsp_id], found[surviving_wsp_id]
        _must_be_active(duplicate_wsp_id, dup)
        if keep["status"] != "active":
            raise LifecycleRefused(f"{surviving_wsp_id} is {keep['status']}; the surviving asset must be active")
        event = _lineage(cur, "duplicate_correction", [dup["asset_uid"]], [keep["asset_uid"]], ev, None)
        cur.execute("""
            WITH closed AS (
                UPDATE asset_xref SET valid_to = clock_timestamp() WHERE asset_uid = %s AND valid_to IS NULL
                RETURNING source_id, external_id, source_version, match_confidence)
            INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence,
                                    review_state, valid_from)
            SELECT %s, source_id, external_id, source_version, %s, match_confidence, 'reviewed', clock_timestamp() FROM closed""",
                    (dup["asset_uid"], keep["asset_uid"], "duplicate_correction:" + event))
        _set_status(cur, dup["asset_uid"], "retired", dt.date.today())
        return event
    return _run(engine, fn)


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
        event = _lineage(cur, "merge", [found[w]["asset_uid"] for w in merged_wsp_ids], [found[surviving_wsp_id]["asset_uid"]],
                         ev, effective_date)
        for w in merged_wsp_ids:
            _set_status(cur, found[w]["asset_uid"], "merged", effective_date)
        return event
    return _run(engine, fn)


def history(conn, wsp_id: str) -> list[dict]:
    """Every lineage event that names the asset, oldest first."""
    cur = conn.connection.cursor()
    cur.execute("""
        SELECT l.event_uid::text, l.event_type, l.change_class, l.effective_date, l.evidence_ref, l.recorded_at,
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.from_assets) ORDER BY 1),
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (l.to_assets) ORDER BY 1)
          FROM asset_lineage l JOIN asset a ON a.asset_uid = ANY (l.from_assets || l.to_assets)
         WHERE a.wsp_id = %s ORDER BY l.recorded_at, l.event_uid""", (wsp_id,))
    cols = ("event_uid", "event_type", "change_class", "effective_date", "evidence_ref", "recorded_at", "from", "to")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


__all__ = ["AdmissionRefused", "LifecycleRefused", "NotFound", "correct_duplicate", "demolish", "history", "merge_into",
           "reinstate", "retire"]
