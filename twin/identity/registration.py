"""M5.2 — making the identity registry operational: every candidate of an imported M4 run is either

    created      admitted as a NEW permanent asset under an approved policy (twin/identity/admission.py — the M5.1
                 admission, unchanged: one transaction, one wsp: identifier, idempotent, safe under concurrency), or
    reconciled   linked to the permanent asset it already IS — every one of its member source records already has
                 an open cross-reference on ONE active asset (the same records seen again in another run). Nothing
                 is minted and no cross-reference is added: the link is an identity_resolution row, or
    held         left a candidate, with the reason — and nothing else happens to it here.

Issuance is not adjudication. Registering a candidate never merges it with an existing asset and never decides
that it matches one. It also never issues a SECOND identity where the evidence says the building may already have
one: the ISSUANCE GUARD holds a candidate whose geometry matches an active asset in the review or automatic band
(twin_match_evaluate, the provisional rule baseline) until a reviewer has decided that pair — 'different' releases
the candidate for registration, 'same' attaches its records to the asset. A candidate that merely touches or
marginally overlaps a neighbour (distinct band) is not held.

Eligibility is NOT decided here: it is the policy's (identity_policy — statuses, number of sources, review flag,
sources, detection confidence, all from the M4 output contract) and the database enforces it on every admission.
This module only avoids asking for an admission the policy visibly excludes, and reports why.

    held_for_review          the issuance guard (above): a proposal will be / is in the review queue
    held_partial_reference   some, not all, member records are referenced; or they are referenced by several assets;
                             or the referenced asset is no longer active (its lineage leads on — a reviewer decides)
    not_eligible             outside the policy (the reason names the rule)
    refused                  the database refused the admission (the message is kept)

Replaying is safe and cheap: a registered candidate is skipped; nothing is created twice.
"""
from __future__ import annotations

import json
from typing import Optional, Sequence

import psycopg2

from . import admission as A
from . import matching as M

REGISTRATION_ACTOR_KIND = "system"


def idempotency_key(processing_run_id: str, candidate_id: str, policy_id: str, policy_version: int) -> str:
    """Deterministic: the same registration of the same candidate under the same policy is the same request."""
    return f"register:{processing_run_id}:{candidate_id}:{policy_id}/{int(policy_version)}"


def _policy(cur, policy_id: str, policy_version: int) -> dict:
    cur.execute("SELECT to_jsonb(p) FROM identity_policy p WHERE policy_id = %s AND policy_version = %s", (policy_id, policy_version))
    row = cur.fetchone()
    if row is None:
        raise A.NotFound(f"no admission policy {policy_id}/{policy_version}")
    return row[0]


def _outside_policy(c: dict, pol: dict) -> Optional[str]:
    """Why the policy visibly excludes the candidate (None: ask the database). Mirrors, never replaces, the
    decision trigger of 0007."""
    if REGISTRATION_ACTOR_KIND not in pol["actor_kinds"]:
        return "policy_does_not_allow_system_decisions"
    if c["candidate_status"] not in pol["candidate_statuses"]:
        return f"m4_status:{c['candidate_status']}"
    if c["n_sources"] > pol["max_sources"]:
        return "more_sources_than_policy_admits"
    if c["review_required"] and not pol["allow_review_required"]:
        return "flagged_for_review_by_m4"
    if pol["min_detection_confidence"] is not None and (c["detection_confidence"] is None
                                                       or c["detection_confidence"] < pol["min_detection_confidence"]):
        return "detection_confidence_below_policy"
    if pol["source_ids"] is not None and not set(c["member_source_ids"]) <= set(pol["source_ids"]):
        return "source_outside_policy"
    return None


def reconcile_in_transaction(cur, run_no: int, candidate_id: str, asset_uid: str, *, actor: str, basis: dict) -> None:
    """Record that the candidate IS the asset because all its member records are already referenced there.
    The database verifies exactly that at COMMIT (twin_identity_resolution_complete)."""
    cur.execute("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, basis, actor, actor_kind)
                   VALUES (%s, %s, %s, 'source_record_identity', %s, %s, 'system')""",
                (run_no, candidate_id, asset_uid, json.dumps(basis), actor))
    cur.execute("""INSERT INTO identity_resolution_member (asset_uid, run_no, candidate_id, footprint_id, source_id,
                                                           source_record_key, reference_state)
                   SELECT %s, m.run_no, m.candidate_id, m.footprint_id, f.source_id, f.source_record_key, 'already_referenced'
                     FROM m4_candidate_member m JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                    WHERE m.run_no = %s AND m.candidate_id = %s""", (asset_uid, run_no, candidate_id))


_OPEN_CANDIDATES = """
    SELECT c.candidate_id, c.county_key, c.candidate_status, c.n_sources, c.review_required, c.detection_confidence,
           ARRAY(SELECT DISTINCT f.source_id FROM m4_candidate_member m
                   JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                  WHERE m.run_no = c.run_no AND m.candidate_id = c.candidate_id ORDER BY 1) AS member_source_ids,
           array_to_string(ARRAY(SELECT unnest(c.member_sources) ORDER BY 1), '+') AS sources
      FROM m4_candidate c
     WHERE c.run_no = %(run)s AND c.candidate_id > %(after)s
       AND (%(counties)s::text[] IS NULL OR c.county_key = ANY (%(counties)s::text[]))
       AND twin_candidate_state(c.run_no, c.candidate_id) = 'candidate'
       AND NOT EXISTS (SELECT 1 FROM identity_resolution r WHERE r.run_no = c.run_no AND r.candidate_id = c.candidate_id)
     ORDER BY c.candidate_id LIMIT %(page)s"""

# The member records of a candidate and the asset each one is referenced by now (NULL: none).
_REFERENCES = """
    SELECT f.source_record_key, x.asset_uid::text, s.wsp_id, s.status
      FROM m4_candidate_member m
      JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
      LEFT JOIN asset_xref x ON x.external_id = f.source_record_key AND x.source_id = f.source_id AND x.valid_to IS NULL
      LEFT JOIN asset s ON s.asset_uid = x.asset_uid
     WHERE m.run_no = %s AND m.candidate_id = %s"""

# The issuance guard: active building assets the candidate's geometry matches in the review or automatic band,
# unless a reviewer already decided 'different' for exactly this evidence.
_GUARD = """
    SELECT s.wsp_id, e.f ->> 'band', e.f ->> 'rule'
      FROM m4_candidate c
      JOIN asset_geometry_version v ON v.superseded_at IS NULL AND ST_Intersects(v.geom, c.geom)
      JOIN asset s ON s.asset_uid = v.asset_uid AND s.kind = 'building' AND s.status = 'active'
      CROSS JOIN LATERAL (SELECT twin_match_evaluate(c.geom, v.geom, %(cfg)s::jsonb) AS f) e
     WHERE c.run_no = %(run)s AND c.candidate_id = %(cand)s
       AND (e.f ->> 'band') IN ('auto_match_band', 'review_band', 'not_comparable')
       AND NOT EXISTS (SELECT 1 FROM identity_adjudication d
                        WHERE d.status = 'applied' AND d.outcome = 'different'
                          AND d.evidence_fingerprint = twin_evidence_fingerprint(
                                  'candidate_asset', twin_candidate_records_key(c.run_no, c.candidate_id), c.geometry_sha256,
                                  v.asset_uid, v.version, encode(sha256(ST_AsEWKB(v.geom)), 'hex')))
     ORDER BY s.wsp_id LIMIT 5"""


def register_run(engine, processing_run_id: str, *, policy_id: str, policy_version: int, actor: str,
                 counties: Optional[Sequence[str]] = None, limit: Optional[int] = None, config: Optional[dict] = None,
                 page: int = 500, detail_limit: int = 200, reason: Optional[str] = None) -> dict:
    """Register the open candidates of a run. Returns counts per outcome (total, by county, by source combination),
    the reasons, and up to `detail_limit` individual results. One registration runs at a time (a session advisory
    lock): the issuance guard of one candidate must see the assets created for the candidates before it."""
    cfg = M.canonical_config(config)
    cfg_json = json.dumps(cfg)
    why = reason or f"registration of run {processing_run_id} under policy {policy_id}/{int(policy_version)}"
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    by_county: dict[str, dict[str, int]] = {}
    by_sources: dict[str, dict[str, int]] = {}
    details: list[dict] = []
    seen = 0

    def note(c: dict, outcome: str, **extra) -> None:
        counts[outcome] = counts.get(outcome, 0) + 1
        by_county.setdefault(c["county_key"], {}).setdefault(outcome, 0)
        by_county[c["county_key"]][outcome] += 1
        by_sources.setdefault(c["sources"], {}).setdefault(outcome, 0)
        by_sources[c["sources"]][outcome] += 1
        if extra.get("reason"):
            key = f"{outcome}:{extra['reason']}"
            reasons[key] = reasons.get(key, 0) + 1
        if len(details) < detail_limit:
            details.append({"candidate_id": c["candidate_id"], "outcome": outcome, **extra})

    lock = engine.raw_connection()
    try:
        lcur = lock.cursor()
        lcur.execute("SELECT pg_try_advisory_lock(hashtextextended('twin.identity.registration', 0))")
        if not lcur.fetchone()[0]:
            raise RuntimeError("another registration is in progress")
        lock.commit()
        try:
            raw = engine.raw_connection()
            try:
                cur = raw.cursor()
                run_no = A._run_no(cur, processing_run_id)
                pol = _policy(cur, policy_id, policy_version)
                raw.rollback()
                after = ""
                while limit is None or seen < limit:
                    cur.execute(_OPEN_CANDIDATES, {"run": run_no, "after": after, "counties": list(counties) if counties else None,
                                                   "page": page if limit is None else min(page, limit - seen)})
                    cols = [d[0] for d in cur.description]
                    batch = [dict(zip(cols, r)) for r in cur.fetchall()]
                    raw.rollback()
                    if not batch:
                        break
                    for c in batch:
                        after = c["candidate_id"]
                        seen += 1
                        cur.execute(_REFERENCES, (run_no, c["candidate_id"]))
                        refs = cur.fetchall()
                        referenced = [r for r in refs if r[1] is not None]
                        if referenced:
                            assets = {r[1] for r in referenced}
                            if len(referenced) == len(refs) and len(assets) == 1 and referenced[0][3] == "active":
                                try:
                                    reconcile_in_transaction(cur, run_no, c["candidate_id"], referenced[0][1], actor=actor,
                                                             basis={"rule": "every member source record already has an open "
                                                                            "cross-reference on this asset",
                                                                    "source_record_keys": sorted(r[0] for r in refs)})
                                    raw.commit()
                                    note(c, "reconciled", wsp_id=referenced[0][2])
                                except psycopg2.Error as exc:
                                    raw.rollback()
                                    msg = A._refusal(exc)
                                    if msg is None:
                                        raise
                                    note(c, "refused", reason=msg)
                            else:
                                raw.rollback()
                                note(c, "held_partial_reference", reason="member_records_referenced_elsewhere",
                                     referenced_by=sorted({r[2] for r in referenced}))
                            continue
                        outside = _outside_policy(c, pol)
                        if outside:
                            raw.rollback()
                            note(c, "not_eligible", reason=outside)
                            continue
                        cur.execute(_GUARD, {"cfg": cfg_json, "run": run_no, "cand": c["candidate_id"]})
                        blocking = cur.fetchall()
                        raw.rollback()
                        if blocking:
                            note(c, "held_for_review", reason="geometry_matches_an_existing_asset",
                                 assets=[{"wsp_id": b[0], "band": b[1], "rule": b[2]} for b in blocking])
                            continue
                        try:
                            res = A.admit(engine, processing_run_id=processing_run_id, candidate_id=c["candidate_id"],
                                          policy_id=policy_id, policy_version=policy_version,
                                          idempotency_key=idempotency_key(processing_run_id, c["candidate_id"], policy_id,
                                                                          policy_version),
                                          actor=actor, actor_kind=REGISTRATION_ACTOR_KIND, basis="policy_rule", reason=why)
                            note(c, "created" if res.created else "already_registered", wsp_id=res.wsp_id)
                        except A.AdmissionRefused as exc:
                            note(c, "refused", reason=str(exc))
            finally:
                raw.close()
        finally:
            lcur.execute("SELECT pg_advisory_unlock(hashtextextended('twin.identity.registration', 0))")
            lock.commit()
    finally:
        lock.close()
    return {"processing_run_id": processing_run_id, "policy": f"{policy_id}/{int(policy_version)}", "candidates_examined": seen,
            "outcomes": dict(sorted(counts.items())), "reasons": dict(sorted(reasons.items())),
            "by_county": {k: dict(sorted(v.items())) for k, v in sorted(by_county.items())},
            "by_source_combination": {k: dict(sorted(v.items())) for k, v in sorted(by_sources.items())},
            "identities_created": counts.get("created", 0), "details": details, "details_truncated": seen > len(details),
            "issuance_guard": {"method": M.METHOD_ID, "config_sha256": M.config_sha256(cfg), "status": M.POLICY_STATUS}}


def resolve(conn, processing_run_id: str, candidate_id: str) -> dict:
    """The permanent identity a candidate stands for, and how that was established — or that it has none."""
    cur = conn.connection.cursor()
    cur.execute("SELECT to_jsonb(v) FROM v_candidate_resolution v WHERE v.processing_run_id = %s AND v.candidate_id = %s",
                (processing_run_id, candidate_id))
    row = cur.fetchone()
    if row is None:
        raise A.NotFound(f"candidate {candidate_id} is not in run {processing_run_id}")
    return row[0]


def resolve_source_record(conn, source_id: str, source_record_key: str) -> list[dict]:
    """The asset(s) a source record refers to, with the interval of each reference (the open one first)."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT s.wsp_id, s.status, x.source_version, x.match_method, x.review_state, x.valid_from, x.valid_to
                     FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
                    WHERE x.source_id = %s AND x.external_id = %s ORDER BY x.valid_to IS NOT NULL, x.valid_from DESC""",
                (source_id, source_record_key))
    cols = ("wsp_id", "asset_status", "source_version", "match_method", "review_state", "valid_from", "valid_to")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def registry_integrity(conn) -> dict:
    """Invariants of the registry, counted (every one must be 0): duplicate identifiers, source records with more
    than one open reference, candidates with more than one identity, identifiers missing from the ledger — and the
    hierarchy rules (no overlap in valid time, one building per dwelling, no current unit of an ended asset)."""
    cur = conn.connection.cursor()
    out = {}
    for name, sql in (
            ("duplicate_wsp_ids", "SELECT count(*) FROM (SELECT wsp_id FROM asset GROUP BY 1 HAVING count(*) > 1) x"),
            ("source_records_with_several_open_references",
             "SELECT count(*) FROM (SELECT source_id, external_id FROM asset_xref WHERE valid_to IS NULL AND external_id LIKE 'srk1:%%' "
             "GROUP BY 1, 2 HAVING count(*) > 1) x"),
            ("candidates_admitted_and_resolved",
             "SELECT count(*) FROM identity_admission a JOIN identity_resolution r ON r.run_no = a.run_no AND r.candidate_id = a.candidate_id"),
            ("assets_missing_from_the_ledger",
             "SELECT count(*) FROM asset s WHERE NOT EXISTS (SELECT 1 FROM wsp_identity_ledger l WHERE l.wsp_id = s.wsp_id)"),
            ("assets_with_several_current_geometries",
             "SELECT count(*) FROM (SELECT asset_uid FROM asset_geometry_version WHERE superseded_at IS NULL GROUP BY 1 "
             "HAVING count(*) > 1) x"),
            ("open_references_on_duplicate_corrected_assets",
             "SELECT count(*) FROM asset_xref x JOIN asset_lineage l ON l.event_type = 'duplicate_correction' "
             "AND x.asset_uid = ANY (l.from_assets) WHERE x.valid_to IS NULL"),
            # WS1.b (rules of migration 0010, counted over ALL rows — including any written before it was applied)
            ("hierarchy_relations_overlapping_in_valid_time",
             "SELECT count(*) FROM asset_hierarchy a JOIN asset_hierarchy b ON a.child_uid = b.child_uid AND a.relation = b.relation "
             "AND a.relation_uid < b.relation_uid AND a.superseded_at IS NULL AND b.superseded_at IS NULL "
             "AND daterange(a.valid_from, a.valid_to, '[)') && daterange(b.valid_from, b.valid_to, '[)')"),
            ("dwellings_in_two_buildings",
             "SELECT count(*) FROM asset_hierarchy d JOIN asset_hierarchy pd ON pd.child_uid = d.child_uid "
             "AND pd.relation = 'part_has_dwelling' AND pd.valid_to IS NULL AND pd.superseded_at IS NULL "
             "WHERE d.relation = 'building_has_dwelling' AND d.valid_to IS NULL AND d.superseded_at IS NULL AND NOT EXISTS ("
             "SELECT 1 FROM asset_hierarchy bp WHERE bp.child_uid = pd.parent_uid AND bp.relation = 'building_has_part' "
             "AND bp.parent_uid = d.parent_uid AND bp.valid_to IS NULL AND bp.superseded_at IS NULL)"),
            ("current_units_of_ended_assets",
             "SELECT count(*) FROM asset_hierarchy h JOIN asset p ON p.asset_uid = h.parent_uid JOIN asset c ON c.asset_uid = h.child_uid "
             "WHERE h.relation <> 'parcel_contains_building' AND h.valid_to IS NULL AND h.superseded_at IS NULL "
             "AND (p.status <> 'active' OR c.status <> 'active')")):
        cur.execute(sql)
        out[name] = int(cur.fetchone()[0])
    cur.execute("SELECT count(*), count(*) FILTER (WHERE status = 'active') FROM asset WHERE kind = 'building'")
    total, active = cur.fetchone()
    return {"violations": out, "status": "PASS" if not any(out.values()) else "FAIL",
            "building_assets": int(total), "active_building_assets": int(active)}
