"""M5.2 — authoritative identity adjudication: a reviewer's decision about a match proposal, and what it changes.

Two steps, two credentials, on purpose:

    submit()   files an adjudication_request — what an AUTHENTICATED, AUTHORISED reviewer decided, about which
               proposal, on which evidence, why, and how the reviewer was authenticated. It is the only thing the
               API's write credential (twin_reviewer) can do: INSERT into adjudication_request. It changes no identity.
    apply()    twin_worker turns ONE request into ONE identity_adjudication: 'applied' with everything it changed,
               or 'refused' with the reason and nothing changed. One transaction; every identity rule of the
               database (0007–0009) applies.

The five outcomes (04 §3.3) and what each one means for the registry:

    same            the candidate's source records describe the asset's building: they are registered as
                    cross-references of the asset (identity_resolution 'adjudicated_same'); no identity is created
                    or ended. Two assets cannot be 'same' — that is a duplicate (merge / duplicate_correction).
    different       the two are distinct buildings. Nothing changes; the decision stands for THIS evidence, so the
                    pair is not proposed again and the candidate is released for registration.
    split           the asset is really several structures: it ends ('split'); each named candidate is admitted as
                    a NEW identity; lineage 'split' names the parent and the children.
    merge           duplicate_correction — two identities were issued for ONE unchanged building: the one created
                    first (then the lexically smaller wsp_id) is kept — the reviewer does not choose — the other is
                    retired and its references are carried over; lineage 'duplicate_correction' (an administrative
                    correction, never a 'merge').
                    physical_merge — separate structures became ONE new structure: the old identities end
                    ('merged'), the named candidate is admitted as the NEW identity; lineage 'merge'.
    not_a_building  the candidate (or the named asset) is not a building: the candidate is rejected, or the asset
                    is retired. The source records and every reference stay on record.

Version-bound: a request names the evidence fingerprint of the proposal the reviewer looked at (the database
refuses a request that names other evidence), and ONE decision can be applied per state of the evidence
(ux_identity_adjudication_applied): a second, conflicting submission is recorded as refused. When the evidence
changes later, the decision stays as it is and the matcher proposes the changed evidence anew, naming this decision.

A new identity is created only by an admission under an approved policy that allows reviewer decisions; without one,
split and physical_merge are refused — and say so. (Until 2026-12-04 none was installed. Migration 0015 installs
`owner.d-1.reviewer/1` for production evidence: Owner decision D-2 sends ambiguous and conflicting cases here.)

That policy says under WHAT a successor identity is admitted. It does not say WHO may end the identities a split or a
physical merge ends, or whether a second person must confirm: Owner decisions OD-6 and OD-16 are open. Both outcomes
are therefore refused — recorded as refused, nothing changed — unless an authority for the scope of the evidence is
on record (twin 0017: identity_operation_authority; none is installed for production). `same`, `different`,
`not_a_building` and `merge / duplicate_correction` are decided as before.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import time
from typing import Optional, Sequence

import psycopg2

from . import admission as A
from . import keys as K
from . import lifecycle as L

logger = logging.getLogger("twin.identity.adjudication")
MAX_SUCCESSORS = 50          # children of a split / assets of a physical merge in one decision

OUTCOMES = ("same", "different", "split", "merge", "not_a_building")
MERGE_KINDS = ("duplicate_correction", "physical_merge")
# The Weespas roles whose holders decide review queues (06 §3: platform staff — existing staff / admin roles).
REVIEWER_ROLES = ("staff", "admin")


class AdjudicationRefused(RuntimeError):
    """The request could not be filed (unknown proposal, stale evidence, malformed)."""


class Refusal(Exception):
    """Raised inside apply(): the decision is not allowed; it is recorded as refused and nothing changes."""


def request_sha256(proposal_uid: str, evidence_fingerprint: str, outcome: str, merge_kind: Optional[str], reason: str,
                   payload: dict, reviewer_subject: str) -> str:
    doc = {"proposal_uid": proposal_uid, "evidence_fingerprint": evidence_fingerprint, "outcome": outcome,
           "merge_kind": merge_kind, "reason": reason, "payload": payload, "reviewer_subject": reviewer_subject}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate(outcome: str, merge_kind: Optional[str], reason: str, payload: Optional[dict]) -> dict:
    """Shape of a decision, before anything is written. Returns the normalised payload."""
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome is one of {', '.join(OUTCOMES)}")
    if (outcome == "merge") != (merge_kind is not None):
        raise ValueError("merge_kind is given for a merge, and only for a merge")
    if merge_kind is not None and merge_kind not in MERGE_KINDS:
        raise ValueError(f"merge_kind is one of {', '.join(MERGE_KINDS)}")
    if not isinstance(reason, str) or len(reason.strip()) < 3:
        raise ValueError("a decision needs a reason")
    if "\x00" in reason:
        raise ValueError("the reason contains a character that cannot be stored")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload is an object")
    payload = dict(payload or {})
    allowed = {"same": set(), "different": set(), "not_a_building": {"applies_to"},
               "split": {"children", "effective_date"},
               "merge": {"merged_wsp_ids", "successor", "effective_date"} if merge_kind == "physical_merge" else set()}[outcome]
    extra = set(payload) - allowed
    if extra:
        raise ValueError(f"unexpected field(s) for this outcome: {', '.join(sorted(extra))}")
    if outcome == "split":
        kids = payload.get("children")
        if not isinstance(kids, list) or not 2 <= len(kids) <= MAX_SUCCESSORS or not all(_is_candidate_ref(k) for k in kids):
            raise ValueError(f"a split names 2 to {MAX_SUCCESSORS} children: [{{processing_run_id, candidate_id}}, …]")
        if len({(k["processing_run_id"], k["candidate_id"]) for k in kids}) != len(kids):
            raise ValueError("a child is named once")
    if merge_kind == "physical_merge":
        ids = payload.get("merged_wsp_ids")
        if (not isinstance(ids, list) or not all(isinstance(i, str) and K.WSP_ID_RE.fullmatch(i) for i in ids)
                or not 2 <= len(set(ids)) <= MAX_SUCCESSORS or len(set(ids)) != len(ids)):
            raise ValueError(f"a physical merge names 2 to {MAX_SUCCESSORS} merged_wsp_ids (permanent identifiers, each once)")
        succ = payload.get("successor")
        if succ is not None and not _is_candidate_ref(succ):
            raise ValueError("successor is {processing_run_id, candidate_id}")
        if not payload.get("effective_date"):
            raise ValueError("a physical merge needs the effective_date of the change")
    if payload.get("effective_date") is not None:
        try:
            if not isinstance(payload["effective_date"], str):
                raise TypeError
            dt.date.fromisoformat(payload["effective_date"])
        except (TypeError, ValueError):
            raise ValueError("effective_date is an ISO date (YYYY-MM-DD)") from None
    if "applies_to" in payload and not (isinstance(payload["applies_to"], str) and (
            payload["applies_to"] == "candidate" or K.WSP_ID_RE.fullmatch(payload["applies_to"]))):
        raise ValueError("applies_to is 'candidate' or the wsp_id of one of the proposal's assets")
    return payload


def _is_candidate_ref(k) -> bool:
    """{processing_run_id, candidate_id}, both well-formed identifiers — a request is data from outside: a value of
    another type would reach SQL as an integer, a list or an object."""
    return (isinstance(k, dict) and set(k) == {"processing_run_id", "candidate_id"}
            and isinstance(k["processing_run_id"], str) and bool(K.PROCESSING_RUN_ID_RE.fullmatch(k["processing_run_id"]))
            and isinstance(k["candidate_id"], str) and bool(K.CANDIDATE_ID_RE.fullmatch(k["candidate_id"])))


# ---- submit (twin_reviewer: INSERT on adjudication_request only) ---------------------------------------------------
# Test harness only (twin/tests/conftest.py): ``callable(subject, role) -> assertion`` for a caller that files a
# request directly, without an API request carrying the session authority's assertion — signed with a key registered
# in a DISPOSABLE test database only. Production registers nothing: no assertion, and the database refuses the row.
TEST_ASSERTION_SOURCE = None


class AdjudicationNotAuthorised(RuntimeError):
    """The database refused the caller (twin 0021): no verified session, another account or role than the verified
    one, or an account that is not a designated identity reviewer."""


def submit(engine, *, proposal_uid: str, evidence_fingerprint: str, outcome: str, reason: str, reviewer_subject: str,
           reviewer_role: str, authorization_evidence: dict, idempotency_key: str, merge_kind: Optional[str] = None,
           payload: Optional[dict] = None, db_assertion: Optional[str] = None) -> dict:
    """File a reviewer's decision. Idempotent on `idempotency_key`: the same request again returns the request on
    file (`replay: True`); the key with another request raises IdempotencyConflict. Raises AdjudicationRefused
    when the database refuses it (no such proposal; the evidence named is not the proposal's)."""
    if not 8 <= len(idempotency_key or "") <= 200:
        raise ValueError("idempotency_key must be 8..200 characters")
    if not reviewer_subject or not reviewer_role:
        raise ValueError("a decision needs the authenticated reviewer and role")
    payload = validate(outcome, merge_kind, reason, payload)
    sha = request_sha256(proposal_uid, evidence_fingerprint, outcome, merge_kind, reason, payload, reviewer_subject)
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            if db_assertion is None and TEST_ASSERTION_SOURCE is not None:
                db_assertion = TEST_ASSERTION_SOURCE(reviewer_subject, reviewer_role)
            if db_assertion:
                # twin 0021: the database takes the reviewer from this verified assertion, not from the row's values
                from PE.ops.db import assertions
                assertions.establish_cursor(cur, db_assertion, assertions.AUD_TWIN)
            cur.execute("""
                INSERT INTO adjudication_request (idempotency_key, request_sha256, proposal_uid, evidence_fingerprint, outcome,
                                                  merge_kind, reason, payload, reviewer_subject, reviewer_role, authorization_evidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING RETURNING request_uid::text, submitted_at""",
                        (idempotency_key, sha, proposal_uid, evidence_fingerprint, outcome, merge_kind, reason,
                         json.dumps(payload), reviewer_subject, reviewer_role, json.dumps(authorization_evidence)))
            row = cur.fetchone()
            if row is not None:
                raw.commit()
                return {"request_uid": row[0], "submitted_at": row[1], "replay": False}
            cur.execute("SELECT request_uid::text, submitted_at, request_sha256 FROM adjudication_request WHERE idempotency_key = %s",
                        (idempotency_key,))
            uid, at, have = cur.fetchone()
            raw.rollback()
            if have != sha:
                raise A.IdempotencyConflict(f"idempotency key {idempotency_key!r} already names another decision")
            return {"request_uid": uid, "submitted_at": at, "replay": True}
        except psycopg2.Error as exc:
            raw.rollback()
            msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
            if exc.pgcode in ("42501", "28000"):
                raise AdjudicationNotAuthorised(msg) from None
            if msg.startswith("twin adjudication:") or isinstance(exc, (psycopg2.errors.ForeignKeyViolation,
                                                                        psycopg2.errors.InvalidTextRepresentation)):
                raise AdjudicationRefused(msg) from None
            raise
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


# ---- apply (twin_worker) -------------------------------------------------------------------------------------------
def _asset_state(cur, uids: Sequence[str]) -> list[dict]:
    cur.execute("""
        SELECT s.wsp_id, s.status, s.valid_to, s.created_at, g.version, g.geometry_sha256,
               ARRAY(SELECT x.source_id || ' ' || x.external_id FROM asset_xref x
                      WHERE x.asset_uid = s.asset_uid AND x.valid_to IS NULL ORDER BY 1)
          FROM asset s LEFT JOIN v_asset_current_geometry g ON g.asset_uid = s.asset_uid
         WHERE s.asset_uid = ANY (%s::uuid[]) ORDER BY s.wsp_id""", (list(uids),))
    cols = ("wsp_id", "status", "valid_to", "created_at", "geometry_version", "geometry_sha256", "open_source_references")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _candidate_state(cur, pairs: Sequence[tuple]) -> list[dict]:
    out = []
    for run_no, cand in pairs:
        cur.execute("""SELECT v.processing_run_id, v.candidate_id, v.candidate_state, v.wsp_id, v.resolved_by
                         FROM v_candidate_resolution v WHERE v.run_no = %s AND v.candidate_id = %s""", (run_no, cand))
        row = cur.fetchone()
        if row:
            out.append(dict(zip(("processing_run_id", "candidate_id", "candidate_state", "wsp_id", "resolved_by"), row)))
    return out


def _reviewer_policy(cur, run_no: int) -> tuple[str, int]:
    """The admission policy a reviewer's successor identity is created under: in force, allowing reviewer
    decisions, of the scope of the run's evidence. Deterministic (policy id, then the latest version)."""
    cur.execute("""
        SELECT p.policy_id, p.policy_version FROM identity_policy p JOIN m4_run r ON r.run_no = %s
         WHERE 'reviewer' = ANY (p.actor_kinds) AND p.effective_from <= now() AND (p.withdrawn_at IS NULL OR p.withdrawn_at > now())
           AND p.scope = CASE r.evidence_class WHEN 'artificial_test_fixture' THEN 'test_fixture'
                                               WHEN 'real_data' THEN 'production' ELSE 'none' END
         ORDER BY p.policy_id, p.policy_version DESC LIMIT 1""", (run_no,))
    row = cur.fetchone()
    if row is None:
        raise Refusal("twin identity: no admission policy that allows reviewer decisions is in force for this evidence — "
                      "a new identity cannot be created (an owner decision: identity_policy)")
    return row[0], row[1]


def _admit_successor(cur, rid: str, candidate_id: str, req: dict, why: str) -> A.AdmissionResult:
    cur.execute("SELECT run_no FROM m4_run WHERE processing_run_id = %s", (rid,))
    row = cur.fetchone()
    if row is None:
        raise Refusal(f"twin identity: no imported M4 run {rid}")
    pol = _reviewer_policy(cur, row[0])
    res = A.admit_in_transaction(cur, processing_run_id=rid, candidate_id=candidate_id, policy_id=pol[0], policy_version=pol[1],
                                 idempotency_key=f"adjudication:{req['request_uid']}:{candidate_id}",
                                 actor=f"reviewer:{req['reviewer_subject']}", actor_kind="reviewer", basis="adjudication",
                                 reason=why)
    if not res.created:
        raise Refusal(f"twin identity: candidate {candidate_id} already has the identity {res.wsp_id}; it cannot be a new successor")
    return res


def gated_operation(outcome: str, merge_kind: Optional[str]) -> Optional[str]:
    """The destructive operation a decision would perform ('split' | 'physical_merge'), or None."""
    if outcome == "split":
        return "split"
    if outcome == "merge" and merge_kind == "physical_merge":
        return "physical_merge"
    return None


def _ended_by(cur, req: dict, p: dict) -> list[str]:
    """The identities a split or a physical merge of this request would end (asset uids)."""
    uids = {u for u in (p["a_asset_uid"], p["b_asset_uid"]) if u}
    if req["outcome"] == "split":
        return [p["b_asset_uid"]]
    ids = req["payload"].get("merged_wsp_ids") if isinstance(req["payload"], dict) else None
    if isinstance(ids, list) and all(isinstance(i, str) for i in ids):
        cur.execute("SELECT asset_uid::text FROM asset WHERE wsp_id = ANY (%s)", (ids,))
        uids |= {r[0] for r in cur.fetchall()}
    return sorted(uids)


def _wsp(cur, uid: str) -> str:
    cur.execute("SELECT wsp_id FROM asset WHERE asset_uid = %s", (uid,))
    return cur.fetchone()[0]


def _do_same(cur, req: dict, p: dict) -> dict:
    if p["proposal_kind"] != "candidate_asset":
        raise Refusal("twin adjudication: two permanent identities cannot be 'same' — one unchanged building with two "
                      "identities is a duplicate: decide merge / duplicate_correction")
    actor = f"reviewer:{req['reviewer_subject']}"
    cur.execute("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, adjudication_request_uid,
                                                    basis, actor, actor_kind)
                   VALUES (%s, %s, %s, 'adjudicated_same', %s, %s, %s, 'reviewer')""",
                (p["run_no"], p["candidate_id"], p["b_asset_uid"], req["request_uid"],
                 json.dumps({"proposal_uid": p["proposal_uid"], "evidence_fingerprint": p["evidence_fingerprint"],
                             "score": p["score"], "rule": p["rule"]}), actor))
    cur.execute("""
        SELECT m.footprint_id, f.source_id, f.source_record_key, sr.source_release, x.asset_uid::text, s.wsp_id
          FROM m4_candidate_member m
          JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
          JOIN source_record r ON r.source_record_key = f.source_record_key
          JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
          LEFT JOIN asset_xref x ON x.external_id = f.source_record_key AND x.source_id = f.source_id AND x.valid_to IS NULL
          LEFT JOIN asset s ON s.asset_uid = x.asset_uid
         WHERE m.run_no = %s AND m.candidate_id = %s ORDER BY f.source_record_key""", (p["run_no"], p["candidate_id"]))
    added = []
    for footprint_id, source_id, srk, release, on_asset, on_wsp in cur.fetchall():
        if on_asset is not None and on_asset != p["b_asset_uid"]:
            raise Refusal(f"twin identity: source record {srk} is already referenced by {on_wsp}; it refers to one asset at a time")
        state = "already_referenced" if on_asset is not None else "reference_added"
        cur.execute("""INSERT INTO identity_resolution_member (asset_uid, run_no, candidate_id, footprint_id, source_id,
                                                               source_record_key, reference_state)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (p["b_asset_uid"], p["run_no"], p["candidate_id"], footprint_id, source_id, srk, state))
        if state == "reference_added":
            cur.execute("""INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence,
                                                   review_state)
                           VALUES (%s, %s, %s, %s, %s, %s, 'reviewed')""",
                        (p["b_asset_uid"], source_id, srk, release, "adjudicated_same:" + req["request_uid"], p["score"]))
            added.append({"source_id": source_id, "source_record_key": srk, "source_release": release})
    event = L._lineage(cur, "source_reference_added", [p["b_asset_uid"]], [p["b_asset_uid"]],
                       L._evidence_ref(actor, req["reason"], json.dumps({"added": added, "candidate_id": p["candidate_id"]})),
                       None, actor_subject=req["reviewer_subject"], request_uid=req["request_uid"])
    return {"lineage": [event], "assets": [p["b_asset_uid"]], "references_added": added,
            "resolved_candidate": p["candidate_id"]}


def _do_not_a_building(cur, req: dict, p: dict) -> dict:
    actor = f"reviewer:{req['reviewer_subject']}"
    target = req["payload"].get("applies_to") or ("candidate" if p["proposal_kind"] == "candidate_asset" else None)
    if target == "candidate":
        if p["proposal_kind"] != "candidate_asset":
            raise Refusal("twin adjudication: this proposal has no candidate; name the asset (applies_to: wsp_id)")
        A.decide_in_transaction(cur, processing_run_id=p["processing_run_id"], candidate_id=p["candidate_id"], decision="reject",
                                basis="not_a_building", reason=req["reason"], actor=actor, actor_kind="reviewer",
                                evidence={"adjudication_request_uid": req["request_uid"], "proposal_uid": p["proposal_uid"]})
        return {"lineage": [], "assets": [], "rejected_candidate": p["candidate_id"]}
    assets = {_wsp(cur, u): u for u in (p["a_asset_uid"], p["b_asset_uid"]) if u}
    if target not in assets:
        raise Refusal("twin adjudication: applies_to names 'candidate' or one of the proposal's assets")
    event = L.retire_tx(cur, target, actor=actor, reason=req["reason"], evidence_ref="not_a_building",
                        subject=req["reviewer_subject"], request_uid=req["request_uid"])
    return {"lineage": [event], "assets": [assets[target]], "retired": target}


def _do_merge(cur, req: dict, p: dict) -> dict:
    actor = f"reviewer:{req['reviewer_subject']}"
    if req["merge_kind"] == "duplicate_correction":
        if p["proposal_kind"] != "asset_asset":
            raise Refusal("twin adjudication: a duplicate correction is about two permanent identities; a candidate that "
                          "is the asset's building is 'same'")
        a, b = _wsp(cur, p["a_asset_uid"]), _wsp(cur, p["b_asset_uid"])
        keep = L.canonical_survivor(cur, [a, b])          # earliest created_at, then lexical wsp_id — not the reviewer's choice
        dup = b if keep == a else a
        event = L.correct_duplicate_tx(cur, duplicate_wsp_id=dup, surviving_wsp_id=keep, actor=actor, reason=req["reason"],
                                       subject=req["reviewer_subject"], request_uid=req["request_uid"])
        return {"lineage": [event], "assets": [p["a_asset_uid"], p["b_asset_uid"]], "surviving": keep, "retired_duplicate": dup,
                "survivor_rule": "earliest created_at, then lexical wsp_id"}
    merged = sorted(set(req["payload"]["merged_wsp_ids"]))
    mine = {_wsp(cur, u) for u in (p["a_asset_uid"], p["b_asset_uid"]) if u}
    if not mine <= set(merged):
        raise Refusal("twin adjudication: the merged assets include the proposal's own asset(s)")
    succ = req["payload"].get("successor")
    if succ is None:
        if p["proposal_kind"] != "candidate_asset":
            raise Refusal("twin adjudication: name the successor candidate — the source record of the new structure")
        succ = {"processing_run_id": p["processing_run_id"], "candidate_id": p["candidate_id"]}
    when = dt.date.fromisoformat(req["payload"]["effective_date"])
    # Every merged asset is a structure the successor replaces: its current footprint overlaps the successor's. A
    # reviewer of ONE proposal cannot end an unrelated building somewhere else by naming it here.
    cur.execute("""
        SELECT s.wsp_id FROM asset s LEFT JOIN v_asset_current_geometry g ON g.asset_uid = s.asset_uid
         WHERE s.wsp_id = ANY (%s) AND NOT EXISTS (
               SELECT 1 FROM m4_candidate c JOIN m4_run r ON r.run_no = c.run_no
                WHERE r.processing_run_id = %s AND c.candidate_id = %s AND g.geom IS NOT NULL
                  AND ST_Area(ST_Intersection(c.geom, g.geom)) > 0)
         ORDER BY 1""", (merged, succ["processing_run_id"], succ["candidate_id"]))
    outside = [r[0] for r in cur.fetchall()]
    if outside:
        raise Refusal(f"twin adjudication: {', '.join(outside)} does not overlap the successor structure; a physical merge "
                      "names the structures that became the successor")
    res = _admit_successor(cur, succ["processing_run_id"], succ["candidate_id"], req, req["reason"])
    event = L.merge_new_tx(cur, merged_wsp_ids=merged, successor_wsp_id=res.wsp_id, actor=actor, reason=req["reason"],
                           effective_date=when, subject=req["reviewer_subject"], request_uid=req["request_uid"])
    cur.execute("SELECT asset_uid::text FROM asset WHERE wsp_id = ANY (%s)", (merged,))
    return {"lineage": [event], "assets": [r[0] for r in cur.fetchall()] + [res.asset_uid], "successor": res.wsp_id,
            "merged": merged}


def _do_split(cur, req: dict, p: dict) -> dict:
    actor = f"reviewer:{req['reviewer_subject']}"
    if p["proposal_kind"] != "candidate_asset":
        raise Refusal("twin adjudication: a split is decided on a proposal between the asset and one of the structures it covers")
    parent = _wsp(cur, p["b_asset_uid"])
    kids = req["payload"]["children"]
    when = dt.date.fromisoformat(req["payload"]["effective_date"]) if req["payload"].get("effective_date") else None
    # every child is a structure INSIDE the parent's footprint: its candidate overlaps the parent's current geometry
    for k in kids:
        cur.execute("""SELECT EXISTS (SELECT 1 FROM m4_candidate c JOIN m4_run r ON r.run_no = c.run_no
                                        JOIN v_asset_current_geometry g ON g.asset_uid = %s
                                       WHERE r.processing_run_id = %s AND c.candidate_id = %s
                                         AND ST_Area(ST_Intersection(c.geom, g.geom)) > 0)""",
                    (p["b_asset_uid"], k["processing_run_id"], k["candidate_id"]))
        if not cur.fetchone()[0]:
            raise Refusal(f"twin adjudication: candidate {k['candidate_id']} does not overlap the asset that is split")
    children = [_admit_successor(cur, k["processing_run_id"], k["candidate_id"], req, req["reason"]) for k in kids]
    event = L.split_tx(cur, parent_wsp_id=parent, child_wsp_ids=[c.wsp_id for c in children], actor=actor, reason=req["reason"],
                       effective_date=when, subject=req["reviewer_subject"], request_uid=req["request_uid"])
    return {"lineage": [event], "assets": [p["b_asset_uid"]] + [c.asset_uid for c in children], "parent": parent,
            "children": [c.wsp_id for c in children]}


_EFFECTS = {"same": _do_same, "different": lambda cur, req, p: {"lineage": [], "assets": []},
            "not_a_building": _do_not_a_building, "merge": _do_merge, "split": _do_split}


def _load(cur, request_uid: str) -> tuple[dict, dict]:
    cur.execute("""SELECT request_uid::text, proposal_uid::text, evidence_fingerprint, outcome, merge_kind, reason, payload,
                          reviewer_subject, reviewer_role, authorization_evidence, submitted_at
                     FROM adjudication_request WHERE request_uid = %s""", (request_uid,))
    row = cur.fetchone()
    if row is None:
        raise A.NotFound(f"no adjudication request {request_uid}")
    req = dict(zip(("request_uid", "proposal_uid", "evidence_fingerprint", "outcome", "merge_kind", "reason", "payload",
                    "reviewer_subject", "reviewer_role", "authorization_evidence", "submitted_at"), row))
    cur.execute("""
        SELECT p.proposal_uid::text, p.proposal_kind, p.run_no, r.processing_run_id, p.candidate_id, p.a_asset_uid::text,
               p.b_asset_uid::text, p.evidence_fingerprint, p.a_geometry_version, p.a_geometry_sha256, p.b_geometry_version,
               p.b_geometry_sha256, p.a_source_records, p.b_source_records, p.features, p.m4_pairs, p.relationship, p.rule, p.score,
               p.band, p.proposed_relation, p.method_id, p.config_sha256, mr.config, p.prior_adjudication_uid::text,
               p.supersedes_proposal_uid::text
          FROM match_proposal p JOIN match_run mr ON mr.match_run_uid = p.match_run_uid
          LEFT JOIN m4_run r ON r.run_no = p.run_no WHERE p.proposal_uid = %s""", (req["proposal_uid"],))
    cols = ("proposal_uid", "proposal_kind", "run_no", "processing_run_id", "candidate_id", "a_asset_uid", "b_asset_uid",
            "evidence_fingerprint", "a_geometry_version", "a_geometry_sha256", "b_geometry_version", "b_geometry_sha256",
            "a_source_records", "b_source_records", "features", "m4_pairs", "relationship", "rule", "score", "band",
            "proposed_relation", "method_id", "config_sha256", "config", "prior_adjudication_uid", "supersedes_proposal_uid")
    return req, dict(zip(cols, cur.fetchone()))


def _existing(cur, request_uid: str) -> Optional[dict]:
    cur.execute("""SELECT adjudication_uid::text, status, refusal, outcome, merge_kind, after_state, decided_at
                     FROM identity_adjudication WHERE request_uid = %s""", (request_uid,))
    row = cur.fetchone()
    if row is None:
        return None
    return dict(zip(("adjudication_uid", "status", "refusal", "outcome", "merge_kind", "after_state", "decided_at"), row))


def _default(o):
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    raise TypeError(type(o).__name__)


def apply(engine, request_uid: str, *, reviewer_roles: Sequence[str] = REVIEWER_ROLES, attempts: int = 4) -> dict:
    """Decide one request: returns {adjudication_uid, status ('applied' | 'refused'), refusal, outcome, after_state}.
    Applying a request twice returns the decision on record."""
    last: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            return _apply_once(engine, request_uid, tuple(reviewer_roles))
        except (psycopg2.errors.SerializationFailure, psycopg2.errors.DeadlockDetected) as exc:
            last = exc
            time.sleep(0.02 * (attempt + 1))
    raise RuntimeError(f"adjudication request {request_uid} was not decided after {attempts} attempts") from last


def _apply_once(engine, request_uid: str, reviewer_roles: tuple) -> dict:
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            req, p = _load(cur, request_uid)
            # one decision at a time per state of the evidence: a concurrent, conflicting request waits here
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("twin.identity.adjudication:" + p["evidence_fingerprint"],))
            done = _existing(cur, request_uid)
            if done is not None:
                raw.rollback()
                return {**done, "replay": True}
            asset_uids = [u for u in (p["a_asset_uid"], p["b_asset_uid"]) if u]
            cand = [(p["run_no"], p["candidate_id"])] if p["candidate_id"] else []
            # The proposal's assets are locked for the whole decision (in a fixed order): another decision, a
            # retirement or a geometry refinement of the same asset waits, and this one then sees the result.
            cur.execute("SELECT asset_uid FROM asset WHERE asset_uid = ANY (%s::uuid[]) ORDER BY asset_uid FOR UPDATE", (asset_uids,))
            before = {"assets": _asset_state(cur, asset_uids), "candidates": _candidate_state(cur, cand)}
            evidence = {"proposal": {k: p[k] for k in p if k != "config"}, "matching_config": p["config"],
                        "bound_to": {"evidence_fingerprint": p["evidence_fingerprint"],
                                     "a_source_records": p["a_source_records"], "b_source_records": p["b_source_records"],
                                     "a_geometry": {"version": p["a_geometry_version"], "sha256": p["a_geometry_sha256"]},
                                     "b_geometry": {"version": p["b_geometry_version"], "sha256": p["b_geometry_sha256"]}},
                        "authorization": req["authorization_evidence"], "submitted_at": req["submitted_at"]}
            refusal, result = None, {"lineage": [], "assets": []}
            cur.execute("SELECT state, adjudicated_outcome FROM v_match_proposal_state WHERE proposal_uid = %s", (p["proposal_uid"],))
            state, decided = cur.fetchone()
            stale = _stale_evidence(cur, p)
            invalid = None
            try:                              # the request is data: it is validated again where it takes effect
                if not isinstance(req["payload"], dict):
                    raise ValueError("payload is an object")
                validate(req["outcome"], req["merge_kind"], req["reason"], req["payload"])
            except ValueError as exc:
                invalid = str(exc)
            gated = gated_operation(req["outcome"], req["merge_kind"]) if invalid is None else None
            if state == "superseded" and stale is None and _same_evidence_is_latest(cur, p):
                state = "open"                # re-proposed under another matcher configuration: the evidence is the same
            if req["reviewer_role"] not in reviewer_roles:
                refusal = f"twin adjudication: role {req['reviewer_role']!r} does not decide identity reviews"
            elif invalid is not None:
                refusal = f"twin adjudication: the request is not a valid decision ({invalid})"
            elif state == "open" and stale is not None:
                refusal = stale
            elif state == "adjudicated":
                refusal = f"twin adjudication: this evidence was already adjudicated as '{decided}'; a decision is not overwritten"
            elif state != "open":
                refusal = f"twin adjudication: the proposal is {state}; there is nothing left to decide on this evidence"
            elif gated is not None and not (auth := L.operation_authority(cur, gated, _ended_by(cur, req, p)))["authorised"]:
                # OD-6 / OD-16 are open: one reviewer's request does not end identities. Recorded, nothing changed.
                refusal = L.authority_refusal(gated, auth["scope"])
                logger.warning("twin.adjudication.authority_refused request_uid=%s operation=%s scope=%s", request_uid, gated,
                               auth["scope"])
            else:
                cur.execute("SAVEPOINT adjudication")
                try:
                    result = _EFFECTS[req["outcome"]](cur, req, p)
                    _record(cur, req, p, "applied", None, evidence, before, result)
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")     # every deferred identity rule is checked HERE …
                    cur.execute("SET CONSTRAINTS ALL DEFERRED")
                    cur.execute("RELEASE SAVEPOINT adjudication")
                except (Refusal, A.AdmissionRefused, A.IdempotencyConflict, A.NotFound, L.LifecycleRefused, ValueError) as exc:
                    cur.execute("ROLLBACK TO SAVEPOINT adjudication")   # … so that a refusal undoes all of it
                    refusal = str(exc)
                except psycopg2.Error as exc:
                    msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
                    if isinstance(exc, (psycopg2.errors.SerializationFailure, psycopg2.errors.DeadlockDetected)):
                        raise
                    if isinstance(exc, (psycopg2.OperationalError, psycopg2.InterfaceError)):
                        raise                 # the connection or the server, not the request: it is tried again
                    cur.execute("ROLLBACK TO SAVEPOINT adjudication")
                    if msg.startswith("twin") or isinstance(exc, psycopg2.errors.IntegrityError):
                        refusal = msg
                    else:
                        # A request the database cannot execute (a value of the wrong type, a geometry it cannot
                        # process) is REFUSED and recorded. Left undecided it would be the oldest pending request for
                        # ever, and every later decision would wait behind it.
                        logger.error("twin.adjudication.unexpected_error request_uid=%s kind=%s", request_uid, type(exc).__name__)
                        refusal = f"twin adjudication: the request could not be applied ({type(exc).__name__}); nothing was changed"
                except (KeyError, TypeError, AttributeError, IndexError) as exc:
                    cur.execute("ROLLBACK TO SAVEPOINT adjudication")
                    logger.error("twin.adjudication.unexpected_error request_uid=%s kind=%s", request_uid, type(exc).__name__)
                    refusal = f"twin adjudication: the request could not be applied ({type(exc).__name__}); nothing was changed"
            if refusal is not None:
                result = {"lineage": [], "assets": []}
                _record(cur, req, p, "refused", refusal, evidence, before, result)
            raw.commit()
            out = _existing_committed(engine, request_uid)
            return {**out, "replay": False}
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


def _stale_evidence(cur, p: dict) -> Optional[str]:
    """None when every asset of the proposal still has the geometry version the proposal was computed from; the
    refusal otherwise. Version binding must not depend on the matcher having run since the change: a decision is
    about the evidence the reviewer saw, and that evidence names these versions. (The candidate side is sealed M4
    evidence and cannot change; the caller holds the asset row locks, which a geometry refinement also takes.)"""
    for side in ("a", "b"):
        uid = p[f"{side}_asset_uid"]
        if uid is None:
            continue
        cur.execute("SELECT s.wsp_id, g.version, g.geometry_sha256 FROM asset s LEFT JOIN v_asset_current_geometry g "
                    "ON g.asset_uid = s.asset_uid WHERE s.asset_uid = %s", (uid,))
        wsp_id, version, sha = cur.fetchone()
        if version != p[f"{side}_geometry_version"] or sha != p[f"{side}_geometry_sha256"]:
            return (f"twin adjudication: the geometry of {wsp_id} changed after this proposal was computed (version "
                    f"{p[f'{side}_geometry_version']} was reviewed, version {version} is current); the decision is about "
                    "evidence that is no longer current — review the current proposal")
    return None


def _same_evidence_is_latest(cur, p: dict) -> bool:
    cur.execute("""SELECT n.evidence_fingerprint FROM match_proposal n
                    WHERE n.pair_key = (SELECT pair_key FROM match_proposal WHERE proposal_uid = %s)
                    ORDER BY n.proposal_seq DESC LIMIT 1""", (p["proposal_uid"],))
    row = cur.fetchone()
    return row is not None and row[0] == p["evidence_fingerprint"]


def _record(cur, req: dict, p: dict, status: str, refusal: Optional[str], evidence: dict, before: dict, result: dict) -> None:
    asset_uids = sorted({u for u in (p["a_asset_uid"], p["b_asset_uid"]) if u} | set(result["assets"]))
    cands = [(p["run_no"], p["candidate_id"])] if p["candidate_id"] else []
    after = {"assets": _asset_state(cur, asset_uids), "candidates": _candidate_state(cur, cands),
             "effects": {k: v for k, v in result.items() if k not in ("lineage", "assets")},
             "changed": status == "applied" and (bool(result["lineage"]) or any(k in result for k in ("rejected_candidate",)))}
    cur.execute("""
        INSERT INTO identity_adjudication (request_uid, proposal_uid, evidence_fingerprint, outcome, merge_kind, status, refusal,
                                           reason, reviewer_subject, reviewer_role, evidence, before_state, after_state,
                                           lineage_event_uids, affected_assets)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s::uuid[])""",
                (req["request_uid"], p["proposal_uid"], p["evidence_fingerprint"], req["outcome"], req["merge_kind"], status,
                 refusal, req["reason"], req["reviewer_subject"], req["reviewer_role"], json.dumps(evidence, default=_default),
                 json.dumps(before, default=_default), json.dumps(after, default=_default), result["lineage"], asset_uids))


def _existing_committed(engine, request_uid: str) -> dict:
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        out = _existing(cur, request_uid)
        raw.rollback()
        return out
    finally:
        raw.close()


def pending(conn, limit: int = 100) -> list[str]:
    """Requests that have no decision yet, oldest first."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT q.request_uid::text FROM adjudication_request q
                    WHERE NOT EXISTS (SELECT 1 FROM identity_adjudication d WHERE d.request_uid = q.request_uid)
                    ORDER BY q.submitted_at, q.request_uid LIMIT %s""", (limit,))
    return [r[0] for r in cur.fetchall()]


def apply_pending(engine, *, limit: int = 100, reviewer_roles: Sequence[str] = REVIEWER_ROLES) -> list[dict]:
    with engine.connect() as conn:
        todo = pending(conn, limit)
    out = []
    for uid in todo:
        try:
            out.append({"request_uid": uid, **apply(engine, uid, reviewer_roles=reviewer_roles)})
        except Exception as exc:              # noqa: BLE001 — one request must not stop the ones behind it
            # Not decided (the database was unreachable, or a fault this code does not know): it stays pending and
            # is tried again on the next pass — AFTER the requests behind it, which are decided now.
            logger.error("twin.adjudication.apply_failed request_uid=%s kind=%s", uid, type(exc).__name__)
            out.append({"request_uid": uid, "status": "error", "refusal": None, "error": type(exc).__name__})
    return out


def serve(engine, *, poll_s: float = 0.25, stop=None, reviewer_roles: Sequence[str] = REVIEWER_ROLES, log=None) -> None:
    """Apply requests as they arrive, until `stop()` is true. The worker side of the reviewer write path."""
    while not (stop and stop()):
        try:
            results = apply_pending(engine, reviewer_roles=reviewer_roles)
        except Exception as exc:              # noqa: BLE001 — the database is away: wait, do not die
            logger.error("twin.adjudication.worker_pass_failed kind=%s", type(exc).__name__)
            results = []
        for res in results:
            if log:
                log(f"adjudication {res['request_uid']}: {res['status']}" + (f" ({res['refusal']})" if res.get("refusal") else "")
                    + (f" ({res['error']}; still pending)" if res.get("error") else ""))
        time.sleep(poll_s)


# ---- reading (any role with SELECT) --------------------------------------------------------------------------------
def decision(conn, *, request_uid: Optional[str] = None, adjudication_uid: Optional[str] = None) -> Optional[dict]:
    """A request with its decision (None for the decision while it is pending)."""
    cur = conn.connection.cursor()
    where, arg = ("q.request_uid = %s", request_uid) if request_uid else ("d.adjudication_uid = %s", adjudication_uid)
    cur.execute(f"""
        SELECT q.request_uid::text, q.proposal_uid::text, q.evidence_fingerprint, q.outcome, q.merge_kind, q.reason, q.payload,
               q.reviewer_subject, q.reviewer_role, q.authorization_evidence, q.submitted_at,
               d.adjudication_uid::text, d.status, d.refusal, d.decided_at, d.before_state, d.after_state, d.evidence,
               ARRAY(SELECT e::text FROM unnest(d.lineage_event_uids) e),
               ARRAY(SELECT s.wsp_id FROM asset s WHERE s.asset_uid = ANY (d.affected_assets) ORDER BY 1)
          FROM adjudication_request q LEFT JOIN identity_adjudication d ON d.request_uid = q.request_uid
         WHERE {where}""", (arg,))   # nosec B608  # one of two constants
    row = cur.fetchone()
    if row is None:
        return None
    cols = ("request_uid", "proposal_uid", "evidence_fingerprint", "outcome", "merge_kind", "reason", "payload", "reviewer_subject",
            "reviewer_role", "authorization_evidence", "submitted_at", "adjudication_uid", "status", "refusal", "decided_at",
            "before_state", "after_state", "evidence", "lineage_event_uids", "affected_wsp_ids")
    out = dict(zip(cols, row))
    out["status"] = out["status"] or "pending"
    return out


def history(conn, *, wsp_id: Optional[str] = None, proposal_uid: Optional[str] = None, limit: int = 100) -> list[dict]:
    """Every request about an asset or a proposal with its decision, oldest first — including the refused ones."""
    cur = conn.connection.cursor()
    if wsp_id is not None:
        where, arg = """(SELECT asset_uid FROM asset WHERE wsp_id = %s) IN (p.a_asset_uid, p.b_asset_uid)
                        OR (SELECT asset_uid FROM asset WHERE wsp_id = %s) = ANY (coalesce(d.affected_assets, '{}'))""", (wsp_id, wsp_id)
    else:
        where, arg = "p.pair_key = (SELECT pair_key FROM match_proposal WHERE proposal_uid = %s)", (proposal_uid,)
    cur.execute(f"""
        SELECT q.request_uid::text, q.proposal_uid::text, q.outcome, q.merge_kind, q.reason, q.reviewer_subject, q.reviewer_role,
               q.submitted_at, coalesce(d.status, 'pending'), d.refusal, d.decided_at, d.adjudication_uid::text,
               q.evidence_fingerprint, d.after_state -> 'effects'
          FROM adjudication_request q JOIN match_proposal p ON p.proposal_uid = q.proposal_uid
          LEFT JOIN identity_adjudication d ON d.request_uid = q.request_uid
         WHERE {where} ORDER BY q.submitted_at DESC, q.request_uid DESC LIMIT %s""", (*arg, limit))   # nosec B608  # constants
    cols = ("request_uid", "proposal_uid", "outcome", "merge_kind", "reason", "reviewer_subject", "reviewer_role", "submitted_at",
            "status", "refusal", "decided_at", "adjudication_uid", "evidence_fingerprint", "effects")
    return [dict(zip(cols, r)) for r in reversed(cur.fetchall())]      # the newest `limit`, oldest first
