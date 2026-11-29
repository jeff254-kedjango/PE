"""M5.2 — persistent, evidence-backed match PROPOSALS between an M4 candidate and a permanent asset, and between
two permanent assets. A proposal is never an identity decision: it says what the evidence suggests, with the
measurements behind it, and waits for an adjudication (twin/identity/adjudication.py).

What is compared, and how (04 §3.3; the same features M4 computes inside one run — twin/inventory/matching.py):

    IoU · overlap of the smaller polygon · centroid distance (m) · Hausdorff distance (m, discrete) · area ratio ·
    source confidence (recorded, not scored) · height agreement where both heights exist

All metric values are computed in EPSG:32737 by the DATABASE (twin_match_evaluate, migration 0009), so the
registration guard, the matcher and any ad-hoc query use one definition. A geometry that cannot be compared (NULL,
empty, no declared CRS, not areal) gives a pair that is recorded as `not_comparable` with the reason — never a score.

The score is the RULE BASELINE of 04 §3.3 / M4 (R1 … R5): PROVISIONAL and UNCALIBRATED. It is a rank, not a
probability, and `score_kind` says so on every row. The bands (≥ 0.85 automatic, 0.50–0.85 review, < 0.50 distinct)
are the documented provisional recommendation; no band enables anything: in the conservative operating mode every
proposed match is reviewed, and a proposed non-match is recorded but not queued.

Not one-to-one: every overlapping pair is evaluated and recorded. A candidate that substantially overlaps several
assets, or an asset overlapped by several candidates, is labelled (`relationship`) — the evidence a reviewer needs
for a split or a merge — and nothing is dropped to force a one-to-one assignment.

Version binding: `evidence_fingerprint` hashes exactly what was compared — the candidate's member source-record
keys (which hash source, release, file and record) and geometry hash; the asset's id, geometry version and
geometry hash. Running the matcher again on unchanged evidence stores nothing. Changed evidence (another release of
a record, a refined asset geometry) gives a NEW proposal that names the proposal it supersedes and the decision
that was made on the earlier evidence — which stays as it was.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional, Sequence

METHOD_ID = "m5.2-identity-matcher/1"
# Thresholds of the rule baseline: the M4 defaults (twin/inventory/config.py Params), PROVISIONAL. The height
# tolerances are PROPOSED here (no source carries heights yet; the rule only ever forces a review).
DEFAULT_CONFIG = {
    "match_iou": 0.5, "match_centroid_m": 3.0, "containment_overlap": 0.5, "partial_iou": 0.2, "conflict_hausdorff_m": 5.0,
    "band_auto": 0.85, "band_review": 0.5, "height_tolerance_m": 3.0, "height_tolerance_fraction": 0.2,
    "metric_crs": "EPSG:32737", "operating_mode": "review_every_proposed_match",
}
BANDS = ("auto_match_band", "review_band", "distinct_band", "not_comparable")
POLICY_STATUS = ("PROVISIONAL — the bands and rules are the documented recommendation (04 §3.3), not an approved policy; "
                 "the score is an uncalibrated rule baseline, not a probability")


def canonical_config(config: Optional[dict] = None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    for k, v in (config or {}).items():
        if k not in DEFAULT_CONFIG:
            raise ValueError(f"unknown matching parameter {k!r}")
        cfg[k] = v
    if cfg["operating_mode"] != "review_every_proposed_match":
        raise ValueError("automatic matching is not available: no validation evidence is approved (match_validation is empty)")
    if cfg["metric_crs"] != "EPSG:32737":
        raise ValueError("matching measures in EPSG:32737 (ADR-0002)")
    return cfg


def config_sha256(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def evaluate(conn, a_geometry: str, b_geometry: str, *, config: Optional[dict] = None, a_height_m: Optional[float] = None,
             b_height_m: Optional[float] = None, a_confidence: Optional[float] = None,
             b_confidence: Optional[float] = None) -> dict:
    """The features, rule, score and band of ONE pair of geometries given as EWKT (any declared CRS). Read-only."""
    cur = conn.connection.cursor()
    cur.execute("SELECT twin_match_evaluate(ST_GeomFromEWKT(%s), ST_GeomFromEWKT(%s), %s::jsonb, %s, %s, %s, %s)",
                (a_geometry, b_geometry, json.dumps(canonical_config(config)), a_height_m, b_height_m, a_confidence, b_confidence))
    return cur.fetchone()[0]


# The source records of a candidate, as evidence (jsonb array, ordered by record key).
_CANDIDATE_RECORDS = """
    (SELECT coalesce(jsonb_agg(jsonb_build_object(
                'source_record_key', f.source_record_key, 'source_id', f.source_id, 'source_key', f.source_key,
                'source_release', sr.source_release, 'footprint_id', f.footprint_id, 'source_native_id', f.source_native_id,
                'geometry_sha256', f.geometry_sha256, 'source_confidence', f.source_confidence, 'source_height_m', f.source_height_m,
                'is_representative', m.is_representative) ORDER BY f.source_record_key), '[]'::jsonb)
       FROM m4_candidate_member m
       JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
       JOIN source_record r ON r.source_record_key = f.source_record_key
       JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
      WHERE m.run_no = {run} AND m.candidate_id = {cand})"""
# The open source references of an asset, as evidence.
_ASSET_RECORDS = """
    (SELECT coalesce(jsonb_agg(jsonb_build_object(
                'source_record_key', x.external_id, 'source_id', x.source_id, 'source_release', x.source_version,
                'match_method', x.match_method, 'review_state', x.review_state, 'source_native_id', r.source_native_id)
                ORDER BY x.source_id, x.external_id), '[]'::jsonb)
       FROM asset_xref x LEFT JOIN source_record r ON r.source_record_key = x.external_id
      WHERE x.asset_uid = {uid} AND x.valid_to IS NULL)"""
_ASSET_HEIGHT = """(SELECT (h.value #>> '{{}}')::double precision FROM v_attribute_current h
                     WHERE h.asset_uid = {uid} AND h.attribute = 'height_m' AND jsonb_typeof(h.value) = 'number')"""
# The pairs M4 itself evaluated between the candidate's footprints and the footprints the asset was built from.
_M4_PAIRS = """
    (SELECT coalesce(jsonb_agg(jsonb_build_object(
                'pair_id', p.pair_id, 'relation', p.relation, 'rule', p.rule, 'match_band', p.match_band,
                'match_confidence', p.match_confidence, 'iou', p.iou, 'overlap_of_smaller', p.overlap_of_smaller,
                'centroid_distance_m', p.centroid_distance_m, 'hausdorff_m', p.hausdorff_m, 'area_ratio', p.area_ratio,
                'a_footprint_id', p.a_footprint_id, 'b_footprint_id', p.b_footprint_id) ORDER BY p.pair_id), '[]'::jsonb)
       FROM m4_candidate_member cm
       JOIN m4_match_pair p ON p.run_no = cm.run_no AND cm.footprint_id IN (p.a_footprint_id, p.b_footprint_id)
      WHERE cm.run_no = {run} AND cm.candidate_id = {cand}
        AND EXISTS (SELECT 1 FROM (SELECT am.run_no, am.footprint_id FROM identity_admission_member am WHERE am.asset_uid = {uid}
                                   UNION ALL
                                   SELECT rm.run_no, rm.footprint_id FROM identity_resolution_member rm WHERE rm.asset_uid = {uid}) o
                     WHERE o.run_no = p.run_no AND o.footprint_id IN (p.a_footprint_id, p.b_footprint_id)
                       AND o.footprint_id <> cm.footprint_id))"""

_SIGNIFICANT = "(e.f ->> 'band') IN ('auto_match_band', 'review_band') OR coalesce((e.f ->> 'geometry_conflict')::boolean, false)"

# Both statements are assembled from the constant fragments above ONLY (module-level SQL text, no caller input);
# every value — the run, the counties, the configuration, the method — is a bound parameter.
_CANDIDATE_ASSET_SQL = f"""
WITH subj AS (
    SELECT c.run_no, c.candidate_id, c.county_key, c.geom, c.geometry_sha256, c.height_m, c.detection_confidence,
           twin_candidate_records_key(c.run_no, c.candidate_id) AS records_key
      FROM m4_candidate c
     WHERE c.run_no = %(run)s
       AND (%(counties)s::text[] IS NULL OR c.county_key = ANY (%(counties)s::text[]))
       AND twin_candidate_state(c.run_no, c.candidate_id) IN ('candidate', 'unresolved')
       AND NOT EXISTS (SELECT 1 FROM identity_resolution r WHERE r.run_no = c.run_no AND r.candidate_id = c.candidate_id)),
pairs AS (
    SELECT s.*, v.asset_uid AS b_uid, v.version AS b_version, v.geom AS b_geom,
           encode(sha256(ST_AsEWKB(v.geom)), 'hex') AS b_sha
      FROM subj s
      JOIN asset_geometry_version v ON v.superseded_at IS NULL AND ST_Intersects(v.geom, s.geom)
      JOIN asset a ON a.asset_uid = v.asset_uid AND a.kind = 'building' AND a.status = 'active'),
e AS (
    SELECT p.*, twin_match_evaluate(p.geom, p.b_geom, %(cfg)s::jsonb, p.height_m, {_ASSET_HEIGHT.format(uid='p.b_uid')},
                                    p.detection_confidence, NULL) AS f
      FROM pairs p),
k AS (
    SELECT e.*, count(*) FILTER (WHERE {_SIGNIFICANT}) OVER (PARTITION BY e.run_no, e.candidate_id) AS n_b,
           count(*) FILTER (WHERE {_SIGNIFICANT}) OVER (PARTITION BY e.b_uid) AS n_a,
           encode(sha256(convert_to('ca|' || e.records_key || '|' || e.b_uid::text, 'UTF8')), 'hex') AS pair_key,
           twin_evidence_fingerprint('candidate_asset', e.records_key, e.geometry_sha256, e.b_uid, e.b_version, e.b_sha) AS fp
      FROM e
     WHERE (e.f ->> 'rule') <> 'R0_no_overlap'),
ins AS (
    INSERT INTO match_proposal (match_run_uid, proposal_kind, run_no, candidate_id, b_asset_uid, county_key, a_geometry_sha256,
                                b_geometry_version, b_geometry_sha256, a_source_records, b_source_records, pair_key,
                                evidence_fingerprint, features, m4_pairs, relationship, rule, score, band, proposed_relation,
                                review_required, method_id, config_sha256, supersedes_proposal_uid, prior_adjudication_uid)
    SELECT %(match_run)s, 'candidate_asset', k.run_no, k.candidate_id, k.b_uid, k.county_key, k.geometry_sha256, k.b_version,
           k.b_sha, {_CANDIDATE_RECORDS.format(run='k.run_no', cand='k.candidate_id')}, {_ASSET_RECORDS.format(uid='k.b_uid')},
           k.pair_key, k.fp, k.f,
           {_M4_PAIRS.format(run='k.run_no', cand='k.candidate_id', uid='k.b_uid')},
           CASE WHEN k.n_b > 1 AND k.n_a > 1 THEN 'many_to_many' WHEN k.n_b > 1 THEN 'one_to_many'
                WHEN k.n_a > 1 THEN 'many_to_one' ELSE 'one_to_one' END,
           k.f ->> 'rule', (k.f ->> 'score')::double precision, k.f ->> 'band',
           CASE WHEN (k.f ->> 'band') IN ('auto_match_band', 'review_band') THEN 'match'
                WHEN (k.f ->> 'band') = 'distinct_band' THEN 'non_match' ELSE 'undetermined' END,
           -- reviewed: every proposed match; a pair that cannot be compared; a non-match that contradicts an earlier 'same'
           (k.f ->> 'band') <> 'distinct_band' OR coalesce(pr.outcome = 'same', false),
           %(method)s, %(cfg_sha)s, sup.proposal_uid, pr.adjudication_uid
      FROM k
      LEFT JOIN LATERAL (SELECT q.proposal_uid FROM match_proposal q
                          WHERE q.pair_key = k.pair_key AND q.evidence_fingerprint <> k.fp
                          ORDER BY q.proposal_seq DESC LIMIT 1) sup ON true
      -- the decision made on EARLIER evidence of these two subjects: the same records against another version of
      -- the asset, or another release of a footprint (same content-derived footprint id) against the asset
      LEFT JOIN LATERAL (SELECT d.adjudication_uid, d.outcome FROM identity_adjudication d
                           JOIN match_proposal q ON q.proposal_uid = d.proposal_uid
                          WHERE d.status = 'applied' AND q.b_asset_uid = k.b_uid AND d.evidence_fingerprint <> k.fp
                            AND (q.pair_key = k.pair_key
                                 OR EXISTS (SELECT 1 FROM jsonb_array_elements(q.a_source_records) el
                                             JOIN m4_candidate_member cm ON cm.run_no = k.run_no AND cm.candidate_id = k.candidate_id
                                                                        AND cm.footprint_id = el ->> 'footprint_id'))
                          ORDER BY d.adjudication_seq DESC LIMIT 1) pr ON true
     ORDER BY k.candidate_id, k.b_uid
    ON CONFLICT (evidence_fingerprint, method_id, config_sha256) DO NOTHING
    RETURNING proposal_uid)
SELECT (SELECT count(*) FROM subj), (SELECT count(*) FROM pairs), (SELECT count(*) FROM k), (SELECT count(*) FROM ins)
"""    # nosec B608: constant fragments only

_ASSET_ASSET_SQL = f"""
WITH cur AS (
    SELECT v.asset_uid, v.version, v.geom, encode(sha256(ST_AsEWKB(v.geom)), 'hex') AS sha
      FROM asset_geometry_version v JOIN asset a ON a.asset_uid = v.asset_uid
     WHERE v.superseded_at IS NULL AND a.kind = 'building' AND a.status = 'active'),
pairs AS (
    -- The second side is read from the TABLE, not from `cur` again: a CTE that is referenced twice is materialised,
    -- and a materialised CTE has no index — every active building would be tested against every other (WS1.a).
    -- Joined to the table, the GiST index on geom finds the neighbours of each building. The pairs are the same.
    SELECT a.asset_uid AS a_uid, a.version AS a_version, a.sha AS a_sha, a.geom AS a_geom,
           vb.asset_uid AS b_uid, vb.version AS b_version, encode(sha256(ST_AsEWKB(vb.geom)), 'hex') AS b_sha, vb.geom AS b_geom
      FROM cur a
      JOIN asset_geometry_version vb ON vb.superseded_at IS NULL AND vb.geom && a.geom AND ST_Intersects(a.geom, vb.geom)
                                    AND a.asset_uid < vb.asset_uid
      JOIN asset ab ON ab.asset_uid = vb.asset_uid AND ab.kind = 'building' AND ab.status = 'active'),
e AS (
    SELECT p.*, twin_match_evaluate(p.a_geom, p.b_geom, %(cfg)s::jsonb, {_ASSET_HEIGHT.format(uid='p.a_uid')},
                                    {_ASSET_HEIGHT.format(uid='p.b_uid')}, NULL, NULL) AS f
      FROM pairs p),
k AS (
    SELECT e.*, count(*) FILTER (WHERE {_SIGNIFICANT}) OVER (PARTITION BY e.a_uid) AS n_b,
           count(*) FILTER (WHERE {_SIGNIFICANT}) OVER (PARTITION BY e.b_uid) AS n_a,
           encode(sha256(convert_to('aa|' || e.a_uid::text || '|' || e.b_uid::text, 'UTF8')), 'hex') AS pair_key,
           twin_evidence_fingerprint('asset_asset', e.a_uid::text || ':' || e.a_version::text, e.a_sha, e.b_uid, e.b_version, e.b_sha) AS fp
      FROM e
     WHERE (e.f ->> 'rule') <> 'R0_no_overlap'),
ins AS (
    INSERT INTO match_proposal (match_run_uid, proposal_kind, a_asset_uid, b_asset_uid, a_geometry_version, a_geometry_sha256,
                                b_geometry_version, b_geometry_sha256, a_source_records, b_source_records, pair_key,
                                evidence_fingerprint, features, relationship, rule, score, band, proposed_relation,
                                review_required, method_id, config_sha256, supersedes_proposal_uid, prior_adjudication_uid)
    SELECT %(match_run)s, 'asset_asset', k.a_uid, k.b_uid, k.a_version, k.a_sha, k.b_version, k.b_sha,
           {_ASSET_RECORDS.format(uid='k.a_uid')}, {_ASSET_RECORDS.format(uid='k.b_uid')}, k.pair_key, k.fp, k.f,
           CASE WHEN k.n_b > 1 AND k.n_a > 1 THEN 'many_to_many' WHEN k.n_b > 1 THEN 'one_to_many'
                WHEN k.n_a > 1 THEN 'many_to_one' ELSE 'one_to_one' END,
           k.f ->> 'rule', (k.f ->> 'score')::double precision, k.f ->> 'band',
           CASE WHEN (k.f ->> 'band') IN ('auto_match_band', 'review_band') THEN 'match'
                WHEN (k.f ->> 'band') = 'distinct_band' THEN 'non_match' ELSE 'undetermined' END,
           (k.f ->> 'band') <> 'distinct_band',
           %(method)s, %(cfg_sha)s, sup.proposal_uid, pr.adjudication_uid
      FROM k
      LEFT JOIN LATERAL (SELECT q.proposal_uid FROM match_proposal q
                          WHERE q.pair_key = k.pair_key AND q.evidence_fingerprint <> k.fp
                          ORDER BY q.proposal_seq DESC LIMIT 1) sup ON true
      LEFT JOIN LATERAL (SELECT d.adjudication_uid FROM identity_adjudication d
                           JOIN match_proposal q ON q.proposal_uid = d.proposal_uid
                          WHERE d.status = 'applied' AND q.pair_key = k.pair_key AND d.evidence_fingerprint <> k.fp
                          ORDER BY d.adjudication_seq DESC LIMIT 1) pr ON true
     ORDER BY k.a_uid, k.b_uid
    ON CONFLICT (evidence_fingerprint, method_id, config_sha256) DO NOTHING
    RETURNING proposal_uid)
SELECT (SELECT count(*) FROM cur), (SELECT count(*) FROM pairs), (SELECT count(*) FROM k), (SELECT count(*) FROM ins)
"""    # nosec B608: constant fragments only


def run_matching(engine, processing_run_id: Optional[str] = None, *, config: Optional[dict] = None,
                 counties: Optional[Sequence[str]] = None, asset_pairs: bool = True, statement_timeout_s: int = 900) -> dict:
    """Evaluate the open candidates of a run against the active building assets, and the active assets against
    each other, and store what is new as proposals. One transaction; deterministic for unchanged inputs and
    configuration; a repeated run stores nothing. Returns the run's summary (also stored in match_run)."""
    cfg = canonical_config(config)
    sha = config_sha256(cfg)
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (f"{int(statement_timeout_s)}s",))
            # one matcher at a time: two would each miss the other's proposals when linking what supersedes what
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended('twin.identity.matching', 0))")
            run_no = None
            if processing_run_id is not None:
                cur.execute("""SELECT r.run_no, EXISTS (SELECT 1 FROM m4_import i WHERE i.run_no = r.run_no
                                                         AND i.import_kind = 'evidence_load' AND i.completed_at IS NOT NULL)
                                 FROM m4_run r WHERE r.processing_run_id = %s""", (processing_run_id,))
                row = cur.fetchone()
                if row is None:
                    raise LookupError(f"no imported M4 run {processing_run_id}")
                if not row[1]:
                    raise RuntimeError(f"the evidence import of {processing_run_id} is not complete: nothing of it is matched")
                run_no = row[0]
            scope = {"processing_run_id": processing_run_id, "counties": list(counties) if counties else None,
                     "asset_pairs": bool(asset_pairs)}
            cur.execute("""INSERT INTO match_run (method_id, config, config_sha256, run_no, scope)
                           VALUES (%s, %s, %s, %s, %s) RETURNING match_run_uid::text""",
                        (METHOD_ID, json.dumps(cfg), sha, run_no, json.dumps(scope)))
            match_run = cur.fetchone()[0]
            params = {"run": run_no, "counties": list(counties) if counties else None, "cfg": json.dumps(cfg),
                      "match_run": match_run, "method": METHOD_ID, "cfg_sha": sha}
            summary = {"match_run_uid": match_run, "method_id": METHOD_ID, "config_sha256": sha, "policy_status": POLICY_STATUS,
                       "score_kind": "rule_baseline_uncalibrated", "scope": scope}
            if run_no is not None:
                cur.execute(_CANDIDATE_ASSET_SQL, params)
                subj, pairs, evaluated, stored = cur.fetchone()
                summary["candidate_asset"] = {"candidates_evaluated": int(subj), "intersecting_pairs": int(pairs),
                                              "overlapping_pairs_evaluated": int(evaluated), "proposals_stored": int(stored),
                                              "already_on_record": int(evaluated - stored)}
            if asset_pairs:
                cur.execute(_ASSET_ASSET_SQL, params)
                assets, pairs, evaluated, stored = cur.fetchone()
                summary["asset_asset"] = {"active_building_assets": int(assets), "intersecting_pairs": int(pairs),
                                          "overlapping_pairs_evaluated": int(evaluated), "proposals_stored": int(stored),
                                          "already_on_record": int(evaluated - stored)}
            cur.execute("""SELECT proposal_kind, band, relationship, review_required, count(*) FROM match_proposal
                            WHERE match_run_uid = %s GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4""", (match_run,))
            summary["stored_by_kind_band_relationship"] = [
                dict(zip(("proposal_kind", "band", "relationship", "review_required", "proposals"), r)) for r in cur.fetchall()]
            cur.execute("UPDATE match_run SET completed_at = clock_timestamp(), summary = %s WHERE match_run_uid = %s",
                        (json.dumps(summary), match_run))
            raw.commit()
            return summary
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


def review_queue_rate(conn, processing_run_id: str) -> dict:
    """The review-queue rate of a run, as defined for M5.2:

        unique eligible candidate groups requiring human review ÷ eligible candidate groups evaluated

    'Evaluated' = every candidate of the run the registration or the matcher had to decide about: the admitted
    and reconciled ones (no review needed) and the open ones. 'Requiring review' = an open candidate with at least
    one proposal that is flagged for review (in the conservative mode: every proposed match), whatever its state
    now — a candidate that WAS reviewed still counts, so that adjudicating does not make the rate look better.
    Reported with its numerator and denominator, by county and by source combination. The 10 % figure of 05 §6.2
    is a PROPOSED target and is not applied as a gate."""
    cur = conn.connection.cursor()
    cur.execute("""
        WITH c AS (
            SELECT c.run_no, c.candidate_id, c.county_key, array_to_string(ARRAY(SELECT unnest(c.member_sources) ORDER BY 1), '+') AS sources,
                   EXISTS (SELECT 1 FROM match_proposal p WHERE p.run_no = c.run_no AND p.candidate_id = c.candidate_id
                                                         AND p.review_required) AS needs_review,
                   EXISTS (SELECT 1 FROM match_proposal p WHERE p.run_no = c.run_no AND p.candidate_id = c.candidate_id
                                                         AND p.band = 'review_band') AS in_review_band,
                   twin_candidate_state(c.run_no, c.candidate_id) <> 'rejected' AS eligible
              FROM m4_candidate c JOIN m4_run r ON r.run_no = c.run_no WHERE r.processing_run_id = %s)
        SELECT county_key, sources, count(*) FILTER (WHERE eligible), count(*) FILTER (WHERE eligible AND needs_review),
               count(*) FILTER (WHERE eligible AND in_review_band)
          FROM c GROUP BY GROUPING SETS ((county_key, sources), (county_key), (sources), ()) ORDER BY 1 NULLS FIRST, 2 NULLS FIRST""",
                (processing_run_id,))
    total, by_county, by_sources, by_both = None, [], [], []
    for county, sources, evaluated, review, band in cur.fetchall():
        rec = {"evaluated": int(evaluated), "requiring_review": int(review), "rate": (review / evaluated) if evaluated else None,
               "in_review_band_only": int(band), "rate_if_automatic_band_were_enabled": (band / evaluated) if evaluated else None}
        if county is None and sources is None:
            total = rec
        elif sources is None:
            by_county.append({"county_key": county, **rec})
        elif county is None:
            by_sources.append({"source_combination": sources, **rec})
        else:
            by_both.append({"county_key": county, "source_combination": sources, **rec})
    return {"processing_run_id": processing_run_id,
            "definition": "unique eligible candidate groups requiring human review / eligible candidate groups evaluated",
            "operating_mode": DEFAULT_CONFIG["operating_mode"], "total": total, "by_county": by_county,
            "by_source_combination": by_sources, "by_county_and_source_combination": by_both,
            "proposed_target": {"review_queue_rate_max": 0.10, "status": "PROPOSED (05 §6.2) — not approved, not applied as a gate"},
            "status": "NOT VERIFIED against production quality requirements: the matching policy and its empirical "
                      "validation are not approved",
            "note": "rate_if_automatic_band_were_enabled is what the rate WOULD be if proposals in the automatic band "
                    "were not reviewed; automatic matching is disabled, so the operational rate is `rate`"}
