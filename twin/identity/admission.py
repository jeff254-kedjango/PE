"""Controlled admission of an M4 candidate into the canonical asset registry, and the other decisions about a
candidate (reject, hold as unresolved, reopen).

    admit()   one transaction: decision → wsp: identifier → asset → admission record with its member source
              records → first geometry version → one asset_xref per member source record

The RULES are in the database (twin/migrations/0007): the decision trigger refuses a candidate that is rejected or
unresolved, an incomplete import, a policy that is not in force or does not cover the candidate, an automatic
cross-source group without approved validation evidence, and a group whose pair evidence is not unanimous. This
module only orchestrates and reports the database's refusal — it holds no rule of its own to drift from them.

Idempotency: one `idempotency_key` names one admission request. Repeating the request returns the identity that
was created; using the key for a different request is an error; and a candidate has at most one identity whatever
key is used (`UNIQUE (run_no, candidate_id)`). Concurrent attempts queue on a per-candidate advisory lock, so
exactly one creates the asset and the others read it.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from typing import Optional

import psycopg2
import psycopg2.errors as pgerr

ASSET_KIND = "building"
GEOMETRY_BASIS = "m4_representative_member_geometry"
XREF_MATCH_METHOD = "m4_candidate_member"      # asset_xref.match_method of the references an admission writes
_RETRYABLE = (pgerr.SerializationFailure, pgerr.DeadlockDetected)


class AdmissionRefused(RuntimeError):
    """The database refused the decision (policy, candidate state, evidence). Nothing was created."""


class IdempotencyConflict(RuntimeError):
    """The idempotency key already names a different admission request."""


class NotFound(LookupError):
    pass


@dataclass(frozen=True)
class AdmissionResult:
    wsp_id: str
    asset_uid: str
    processing_run_id: str
    candidate_id: str
    decision_uid: str
    idempotency_key: str
    created: bool                 # True only for the call that created the identity
    outcome: str                  # created | idempotent_replay | candidate_already_admitted

    def as_dict(self) -> dict:
        return asdict(self)


def request_sha256(processing_run_id: str, candidate_id: str, policy_id: str, policy_version: int, actor_kind: str) -> str:
    """What makes two admission requests the same request."""
    doc = {"processing_run_id": processing_run_id, "candidate_id": candidate_id, "policy_id": policy_id,
           "policy_version": int(policy_version), "actor_kind": actor_kind, "asset_kind": ASSET_KIND}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _lock(cur, run_no: int, candidate_id: str) -> None:
    # The same key the decision trigger takes: taken first here so that the lookups below are already serialized.
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"twin.identity.candidate:{run_no}:{candidate_id}",))


def _run_no(cur, processing_run_id: str) -> int:
    cur.execute("SELECT run_no FROM m4_run WHERE processing_run_id = %s", (processing_run_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFound(f"no imported M4 run {processing_run_id}")
    return row[0]


def _refusal(exc: psycopg2.Error) -> Optional[str]:
    """The message of a refusal raised by the identity triggers (they all start 'twin identity:')."""
    msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
    return msg if msg.startswith("twin identity:") else None


def _existing(cur, where: str, params: tuple) -> Optional[tuple]:
    cur.execute(f"""SELECT s.wsp_id, a.asset_uid::text, a.decision_uid::text, a.idempotency_key, a.request_sha256, a.candidate_id,
                           r.processing_run_id
                      FROM identity_admission a JOIN asset s ON s.asset_uid = a.asset_uid JOIN m4_run r ON r.run_no = a.run_no
                     WHERE {where}""", params)   # nosec B608  # `where` is one of the two literal predicates passed by admit_in_transaction() (idempotency key / run and candidate); values are bound
    return cur.fetchone()


def _evidence(cur, run_no: int, candidate_id: str, policy_id: str, policy_version: int) -> tuple[dict, list]:
    """What the decision rests on, as it is now: the candidate, its members with their source records, every
    pair M4 evaluated among the members and the links to other candidates, the run and the policy."""
    cur.execute("""
        SELECT to_jsonb(c) - 'geom' - 'run_no', r.processing_run_id, r.evidence_class, r.match_ruleset_id,
               i.import_uid::text, i.manifest_sha256, i.generation_uid::text
          FROM m4_candidate c JOIN m4_run r ON r.run_no = c.run_no
          LEFT JOIN m4_import i ON i.run_no = c.run_no AND i.import_kind = 'evidence_load'
         WHERE c.run_no = %s AND c.candidate_id = %s""", (run_no, candidate_id))
    row = cur.fetchone()
    if row is None:
        raise NotFound(f"candidate {candidate_id} is not in the run")
    cand, rid, cls, ruleset, import_uid, msha, gen = row
    cur.execute("""
        SELECT m.footprint_id, f.source_id, f.source_key, f.source_record_key, f.source_native_id, m.is_representative,
               sr.source_release, f.geometry_sha256
          FROM m4_candidate_member m
          JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
          JOIN source_record r ON r.source_record_key = f.source_record_key
          JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
         WHERE m.run_no = %s AND m.candidate_id = %s ORDER BY m.footprint_id""", (run_no, candidate_id))
    members = [dict(zip(("footprint_id", "source_id", "source_key", "source_record_key", "source_native_id",
                         "is_representative", "source_release", "geometry_sha256"), r)) for r in cur.fetchall()]
    cur.execute("""
        SELECT p.pair_id, p.a_footprint_id, p.b_footprint_id, p.relation, p.rule, p.match_band, p.match_confidence, p.iou,
               p.centroid_distance_m, p.hausdorff_m, p.geometry_conflict, p.likely_duplicate,
               (SELECT x.candidate_id FROM m4_candidate_member x WHERE x.run_no = p.run_no AND x.footprint_id = p.a_footprint_id),
               (SELECT x.candidate_id FROM m4_candidate_member x WHERE x.run_no = p.run_no AND x.footprint_id = p.b_footprint_id)
          FROM m4_match_pair p
         WHERE p.run_no = %(r)s AND (p.a_footprint_id = ANY (%(f)s) OR p.b_footprint_id = ANY (%(f)s))
         ORDER BY p.pair_id""", {"r": run_no, "f": [m["footprint_id"] for m in members]})
    cols = ("pair_id", "a_footprint_id", "b_footprint_id", "relation", "rule", "match_band", "match_confidence", "iou",
            "centroid_distance_m", "hausdorff_m", "geometry_conflict", "likely_duplicate", "a_candidate_id", "b_candidate_id")
    pairs = [dict(zip(cols, r)) for r in cur.fetchall()]
    inside = [p for p in pairs if p["a_candidate_id"] == candidate_id and p["b_candidate_id"] == candidate_id]
    outside = [p for p in pairs if p not in inside]
    cur.execute("SELECT to_jsonb(p) FROM identity_policy p WHERE policy_id = %s AND policy_version = %s", (policy_id, policy_version))
    pol = cur.fetchone()
    evidence = {
        "run": {"processing_run_id": rid, "evidence_class": cls, "match_ruleset_id": ruleset, "import_uid": import_uid,
                "manifest_sha256": msha},
        "candidate": cand, "members": members,
        "pairs_among_members": inside,
        "links_to_other_candidates": {"count": len(outside),
                                      "by_band": {b: sum(1 for p in outside if p["match_band"] == b)
                                                  for b in sorted({p["match_band"] for p in outside})},
                                      "pairs": outside[:200], "pairs_truncated": len(outside) > 200},
        "policy": pol[0] if pol else None,
        "note": "M4 match confidences are rule-baseline values, PROVISIONAL and uncalibrated: recorded as evidence, "
                "not used as admission authority",
    }
    return evidence, [members, gen, cand, cls]


def admit(engine, *, processing_run_id: str, candidate_id: str, policy_id: str, policy_version: int, idempotency_key: str,
          actor: str, actor_kind: str = "system", basis: str = "policy_rule", reason: str, attempts: int = 4) -> AdmissionResult:
    """Admit one candidate as a canonical building asset. Returns the identity — the existing one when the request
    (or the candidate) was admitted before. Raises AdmissionRefused, IdempotencyConflict or NotFound."""
    if not 8 <= len(idempotency_key) <= 200:
        raise ValueError("idempotency_key must be 8..200 characters")
    req = request_sha256(processing_run_id, candidate_id, policy_id, policy_version, actor_kind)
    last: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            return _admit_once(engine, processing_run_id, candidate_id, policy_id, int(policy_version), idempotency_key, actor,
                               actor_kind, basis, reason, req)
        except _RETRYABLE as exc:                       # transient: the transaction was rolled back as a whole
            last = exc
        except pgerr.UniqueViolation as exc:
            # Two requests used ONE key for two candidates at the same moment (they hold different locks): the
            # loser lands here with nothing written; the next attempt reads the winner and reports the conflict.
            if "idempotency_key" not in str(exc):
                raise
            last = exc
        time.sleep(0.02 * (attempt + 1))
    raise RuntimeError(f"admission of {candidate_id} did not complete after {attempts} attempts") from last


def admit_in_transaction(cur, *, processing_run_id: str, candidate_id: str, policy_id: str, policy_version: int,
                         idempotency_key: str, actor: str, actor_kind: str, basis: str, reason: str) -> AdmissionResult:
    """The admission itself, inside the CALLER'S transaction (nothing is committed or rolled back here): used by
    admit() and by an adjudication that creates a successor identity together with its lineage (M5.2). Raises
    AdmissionRefused / IdempotencyConflict / NotFound for what this module checks; a refusal of the database
    arrives as psycopg2.Error (see _refusal)."""
    req = request_sha256(processing_run_id, candidate_id, policy_id, policy_version, actor_kind)
    rid, key = processing_run_id, idempotency_key
    run_no = _run_no(cur, rid)
    _lock(cur, run_no, candidate_id)
    by_key = _existing(cur, "a.idempotency_key = %s", (key,))
    if by_key is not None:
        if by_key[4] != req:
            raise IdempotencyConflict(f"idempotency key {key!r} already names another admission request "
                                      f"(candidate {by_key[5]} of run {by_key[6]})")
        return AdmissionResult(by_key[0], by_key[1], rid, candidate_id, by_key[2], by_key[3], False, "idempotent_replay")
    by_cand = _existing(cur, "a.run_no = %s AND a.candidate_id = %s", (run_no, candidate_id))
    if by_cand is not None:
        return AdmissionResult(by_cand[0], by_cand[1], rid, candidate_id, by_cand[2], by_cand[3], False,
                               "candidate_already_admitted")
    evidence, (members, gen, cand, cls) = _evidence(cur, run_no, candidate_id, policy_id, policy_version)
    cur.execute("""
        INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, policy_id, policy_version, actor,
                                       actor_kind, evidence)
        VALUES (%s, %s, 'admit', %s, %s, %s, %s, %s, %s, %s) RETURNING decision_uid::text""",
                (run_no, candidate_id, basis, reason, policy_id, policy_version, actor, actor_kind, json.dumps(evidence)))
    decision_uid = cur.fetchone()[0]
    # A source record backs one admission only: a candidate of another run with an already admitted record
    # neither inherits that identity nor gets a second one (the unique index is the authority).
    cur.execute("""SELECT s.wsp_id, m.source_record_key FROM identity_admission_member m JOIN asset s USING (asset_uid)
                    WHERE m.source_record_key = ANY (%s) ORDER BY 1 LIMIT 5""", ([m["source_record_key"] for m in members],))
    taken = cur.fetchall()
    if taken:
        raise AdmissionRefused("twin identity: source record(s) of this candidate are already admitted as "
                               + ", ".join(sorted({t[0] for t in taken}))
                               + " — a candidate of another run does not inherit or duplicate that identity")
    cur.execute("SELECT provenance_uid::text FROM provenance WHERE generation_uid = %s AND layer = %s",
                (gen, "source_footprints:" + cand["representative_source_key"]))
    prov = cur.fetchone()
    if prov is None:
        raise AdmissionRefused("twin identity: the representative member's source layer has no provenance record")
    origin = "simulated" if cls == "artificial_test_fixture" else "external_reference"
    cur.execute("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id(%s), %s, %s::data_origin) "
                "RETURNING asset_uid::text, wsp_id", (ASSET_KIND, ASSET_KIND, origin))
    asset_uid, wsp_id = cur.fetchone()
    cur.execute("""
        INSERT INTO identity_admission (asset_uid, decision_uid, run_no, candidate_id, idempotency_key, request_sha256,
                                        geometry_basis, geometry_sha256, representative_footprint_id, geometry_provenance_uid)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (asset_uid, decision_uid, run_no, candidate_id, key, req, GEOMETRY_BASIS, cand["geometry_sha256"],
                 cand["representative_footprint_id"], prov[0]))
    cur.execute("""
        INSERT INTO identity_admission_member (asset_uid, run_no, candidate_id, footprint_id, source_id, source_record_key,
                                               is_representative)
        SELECT %s, m.run_no, m.candidate_id, m.footprint_id, f.source_id, f.source_record_key, m.is_representative
          FROM m4_candidate_member m JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
         WHERE m.run_no = %s AND m.candidate_id = %s""", (asset_uid, run_no, candidate_id))
    cur.execute("""
        INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
        SELECT %s, 1, c.geom, %s FROM m4_candidate c WHERE c.run_no = %s AND c.candidate_id = %s""",
                (asset_uid, prov[0], run_no, candidate_id))
    cur.execute("""
        INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence, review_state)
        SELECT m.asset_uid, m.source_id, m.source_record_key, sr.source_release, %s,
               CASE WHEN c.member_count > 1 THEN c.match_confidence END, %s
          FROM identity_admission_member m
          JOIN m4_candidate c ON c.run_no = m.run_no AND c.candidate_id = m.candidate_id
          JOIN source_record r ON r.source_record_key = m.source_record_key
          JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
         WHERE m.asset_uid = %s""",
                (XREF_MATCH_METHOD, "auto_accepted" if actor_kind == "system" else "reviewed", asset_uid))
    return AdmissionResult(wsp_id, asset_uid, rid, candidate_id, decision_uid, key, True, "created")


def _admit_once(engine, rid, candidate_id, policy_id, policy_version, key, actor, actor_kind, basis, reason, req) -> AdmissionResult:
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            res = admit_in_transaction(cur, processing_run_id=rid, candidate_id=candidate_id, policy_id=policy_id,
                                       policy_version=policy_version, idempotency_key=key, actor=actor, actor_kind=actor_kind,
                                       basis=basis, reason=reason)
            if res.created:
                raw.commit()
            else:
                raw.rollback()
            return res
        except psycopg2.Error as exc:
            raw.rollback()
            refusal = _refusal(exc)
            if refusal:
                raise AdmissionRefused(refusal) from None
            if isinstance(exc, pgerr.UniqueViolation) and "ux_identity_admission_member_record" in str(exc):
                # the same race as the check above, lost to a concurrent admission in another run
                raise AdmissionRefused("twin identity: a source record of this candidate was admitted concurrently through "
                                       "another candidate — it backs one admission only") from None
            raise
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


def decide_in_transaction(cur, *, processing_run_id: str, candidate_id: str, decision: str, basis: str, reason: str,
                          actor: str, actor_kind: str = "system", evidence: Optional[dict] = None) -> str:
    """decide(), inside the caller's transaction."""
    if decision not in ("reject", "hold_unresolved", "reopen"):
        raise ValueError("decide() records reject | hold_unresolved | reopen; use admit() to admit")
    run_no = _run_no(cur, processing_run_id)
    _lock(cur, run_no, candidate_id)
    cur.execute("SELECT to_jsonb(c) - 'geom' - 'run_no' FROM m4_candidate c WHERE run_no = %s AND candidate_id = %s",
                (run_no, candidate_id))
    row = cur.fetchone()
    if row is None:
        raise NotFound(f"candidate {candidate_id} is not in run {processing_run_id}")
    doc = {"candidate": row[0], **(evidence or {})}
    cur.execute("""INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, actor, actor_kind, evidence)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING decision_uid::text""",
                (run_no, candidate_id, decision, basis, reason, actor, actor_kind, json.dumps(doc)))
    return cur.fetchone()[0]


def decide(engine, *, processing_run_id: str, candidate_id: str, decision: str, basis: str, reason: str, actor: str,
           actor_kind: str = "system", evidence: Optional[dict] = None) -> str:
    """Record a decision other than admission: 'reject', 'hold_unresolved' or 'reopen'. Returns its id.
    The candidate stays addressable at candidate level whatever is decided."""
    if decision not in ("reject", "hold_unresolved", "reopen"):
        raise ValueError("decide() records reject | hold_unresolved | reopen; use admit() to admit")
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            uid = decide_in_transaction(cur, processing_run_id=processing_run_id, candidate_id=candidate_id, decision=decision,
                                        basis=basis, reason=reason, actor=actor, actor_kind=actor_kind, evidence=evidence)
            raw.commit()
            return uid
        except psycopg2.Error as exc:
            raw.rollback()
            refusal = _refusal(exc)
            if refusal:
                raise AdmissionRefused(refusal) from None
            raise
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


# ---- reading (any role with SELECT: twin_worker and the read-only twin_api) -------------------------------------
def candidate(conn, processing_run_id: str, candidate_id: str) -> dict:
    """A candidate with its identity state. Addressable whether or not it was ever admitted."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT to_jsonb(v) FROM v_candidate_identity v WHERE v.run_no = (SELECT run_no FROM m4_run WHERE processing_run_id = %s)
                      AND v.candidate_id = %s""", (processing_run_id, candidate_id))
    row = cur.fetchone()
    if row is None:
        raise NotFound(f"candidate {candidate_id} is not in run {processing_run_id}")
    return row[0]


def candidate_members(conn, processing_run_id: str, candidate_id: str) -> list[dict]:
    cur = conn.connection.cursor()
    cur.execute("""
        SELECT m.footprint_id, m.source_key, m.is_representative, f.source_id, f.source_record_key, f.source_native_id, f.status
          FROM m4_candidate_member m JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
         WHERE m.run_no = (SELECT run_no FROM m4_run WHERE processing_run_id = %s) AND m.candidate_id = %s
         ORDER BY m.footprint_id""", (processing_run_id, candidate_id))
    cols = ("footprint_id", "source_key", "is_representative", "source_id", "source_record_key", "source_native_id", "status")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def admission(conn, *, wsp_id: Optional[str] = None, processing_run_id: Optional[str] = None,
              candidate_id: Optional[str] = None) -> Optional[dict]:
    """The admission record of an asset (by wsp_id) or of a candidate — None when there is none."""
    cur = conn.connection.cursor()
    if wsp_id is not None:
        cur.execute("SELECT to_jsonb(v) FROM v_identity_admission v WHERE v.wsp_id = %s", (wsp_id,))
    else:
        cur.execute("SELECT to_jsonb(v) FROM v_identity_admission v WHERE v.processing_run_id = %s AND v.candidate_id = %s",
                    (processing_run_id, candidate_id))
    row = cur.fetchone()
    return None if row is None else row[0]


def decisions(conn, processing_run_id: str, candidate_id: str) -> list[dict]:
    """Every decision ever recorded for a candidate, oldest first."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT to_jsonb(d) - 'evidence' FROM identity_decision d
                    WHERE d.run_no = (SELECT run_no FROM m4_run WHERE processing_run_id = %s) AND d.candidate_id = %s
                    ORDER BY d.decision_seq""", (processing_run_id, candidate_id))
    return [r[0] for r in cur.fetchall()]


def xrefs(conn, *, wsp_id: Optional[str] = None, source_id: Optional[str] = None, external_id: Optional[str] = None) -> list[dict]:
    """Source cross-references of an asset, or the asset(s) a source record key refers to."""
    cur = conn.connection.cursor()
    where, params = ("s.wsp_id = %s", (wsp_id,)) if wsp_id is not None else ("x.source_id = %s AND x.external_id = %s",
                                                                              (source_id, external_id))
    cur.execute(f"""SELECT s.wsp_id, x.source_id, x.external_id, x.source_version, x.match_method, x.match_confidence, x.review_state,
                           x.valid_from, x.valid_to, r.source_native_id
                      FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
                      LEFT JOIN source_record r ON r.source_record_key = x.external_id
                     WHERE {where} ORDER BY x.source_id, x.external_id, x.valid_from""", params)   # nosec B608  # `where` is one of the two literal predicates chosen at the top of this function; wsp_id / source_id / external_id are bound
    cols = ("wsp_id", "source_id", "external_id", "source_version", "match_method", "match_confidence", "review_state",
            "valid_from", "valid_to", "source_native_id")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def outcomes(conn, processing_run_id: Optional[str] = None) -> list[dict]:
    """Candidates per run and identity state. Candidates without any decision are counted from the candidate
    table, so the totals are the whole inventory."""
    cur = conn.connection.cursor()
    cur.execute("""
        WITH last AS (SELECT DISTINCT ON (run_no, candidate_id) run_no, candidate_id, decision FROM identity_decision
                       ORDER BY run_no, candidate_id, decision_seq DESC),
             decided AS (SELECT run_no, CASE decision WHEN 'admit' THEN 'admitted' WHEN 'reject' THEN 'rejected'
                                                     WHEN 'hold_unresolved' THEN 'unresolved' ELSE 'candidate' END AS state,
                                count(*) AS n FROM last GROUP BY 1, 2),
             total AS (SELECT run_no, count(*) AS n FROM m4_candidate GROUP BY 1)
        SELECT r.processing_run_id, r.evidence_class, t.n,
               coalesce((SELECT sum(n) FROM decided d WHERE d.run_no = r.run_no AND d.state = 'admitted'), 0),
               coalesce((SELECT sum(n) FROM decided d WHERE d.run_no = r.run_no AND d.state = 'rejected'), 0),
               coalesce((SELECT sum(n) FROM decided d WHERE d.run_no = r.run_no AND d.state = 'unresolved'), 0)
          FROM m4_run r JOIN total t ON t.run_no = r.run_no
         WHERE %(rid)s::text IS NULL OR r.processing_run_id = %(rid)s ORDER BY r.run_no""", {"rid": processing_run_id})
    out = []
    for rid, cls, total, adm, rej, unres in cur.fetchall():
        out.append({"processing_run_id": rid, "evidence_class": cls, "candidates": int(total), "admitted": int(adm),
                    "rejected": int(rej), "unresolved": int(unres), "candidate_level_only": int(total - adm - rej - unres)})
    return out
