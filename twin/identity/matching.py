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
are the thresholds M5.2 has used since migration 0009; they were not changed by D-2 and no real-world precision or
recall is claimed for them (D-3 — the independent evaluation — is deferred).

Owner decision D-2 (APPROVED, 4 December 2026) authorises automatic matching. Two operating modes exist:

    review_every_proposed_match     every proposed match waits for a reviewer (the mode of M5.2 until D-2);
    automatic_unambiguous_match     a candidate that is an UNAMBIGUOUS match of ONE active building — automatic band,
                                    one to one, no geometry conflict, no earlier decision to the contrary — is
                                    attached to that building's identity without a reviewer (apply_automatic_matches:
                                    identity_resolution 'automatic_match', reversible). Everything else — the review
                                    band, conflicts, one-to-many, every pair of two EXISTING identities — is reviewed.

Which mode OPERATES is not a parameter of a call: it is the configuration PROMOTED for the scope of the evidence
(match_config_promotion, migration 0015 — production: the automatic mode, approval reference D-2; a test database:
whatever its fixture promoted, nothing by default), and the database refuses an automatic match that does not rest
on that configuration and on a recorded authorisation (match_validation). A configuration that was merely produced
— by a calibration, by hand — decides nothing until it is promoted (twin/identity/evaluation.py).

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

import psycopg2

METHOD_ID = "m5.2-identity-matcher/1"
# Thresholds of the rule baseline: the M4 defaults (twin/inventory/config.py Params), PROVISIONAL. The height
# tolerances are PROPOSED here (no source carries heights yet; the rule only ever forces a review).
DEFAULT_CONFIG = {
    "match_iou": 0.5, "match_centroid_m": 3.0, "containment_overlap": 0.5, "partial_iou": 0.2, "conflict_hausdorff_m": 5.0,
    "band_auto": 0.85, "band_review": 0.5, "height_tolerance_m": 3.0, "height_tolerance_fraction": 0.2,
    "metric_crs": "EPSG:32737", "operating_mode": "review_every_proposed_match",
}
REVIEW_MODE = "review_every_proposed_match"
AUTOMATIC_MODE = "automatic_unambiguous_match"
OPERATING_MODES = (REVIEW_MODE, AUTOMATIC_MODE)
# The configuration D-2 put into operation for production evidence (migration 0015): the same thresholds, the
# automatic mode.
D2_CONFIG = {**DEFAULT_CONFIG, "operating_mode": AUTOMATIC_MODE}
BANDS = ("auto_match_band", "review_band", "distinct_band", "not_comparable")
CLASSES = ("likely_same", "different", "ambiguous_conflicting")
POLICY_STATUS = ("D-2 APPROVED (4 December 2026): automatic matching is authorised across eligible source evidence. The "
                 "bands and rules are still the PROVISIONAL, uncalibrated rule baseline (04 §3.3): the score is a rank, "
                 "not a probability, and real-world matching accuracy is NOT VERIFIED (D-3 is deferred)")


def canonical_config(config: Optional[dict] = None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    for k, v in (config or {}).items():
        if k not in DEFAULT_CONFIG:
            raise ValueError(f"unknown matching parameter {k!r}")
        cfg[k] = v
    if cfg["operating_mode"] not in OPERATING_MODES:
        raise ValueError(f"unknown operating mode {cfg['operating_mode']!r}: the modes are {', '.join(OPERATING_MODES)}")
    if cfg["metric_crs"] != "EPSG:32737":
        raise ValueError("matching measures in EPSG:32737 (ADR-0002)")
    return cfg


def config_sha256(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def scope_of(evidence_class: Optional[str]) -> Optional[str]:
    """The scope a run's evidence belongs to — the one its admission policies have (0007). A sample of real data
    belongs to neither: nothing is admitted or matched automatically from it."""
    return {"artificial_test_fixture": "test_fixture", "real_data": "production"}.get(evidence_class)


def has_owner_decision_schema(cur) -> bool:
    """Whether this database carries migration 0015. The services of this release also run on a database that has
    not been upgraded to it yet (the M5.2 upgrade tests make their data that way): there nothing was promoted and
    nothing can have been reversed, so they behave exactly as M5.2 did."""
    cur.execute("SELECT to_regclass('identity_resolution_reversal') IS NOT NULL AND to_regclass('v_match_config_operating') IS NOT NULL")
    return bool(cur.fetchone()[0])


# "The candidate is not resolved to an asset NOW" (alias c): with 0015 a reversed resolution no longer counts.
UNRESOLVED_SQL = {True: "NOT twin_candidate_resolved(c.run_no, c.candidate_id)",
                  False: "NOT EXISTS (SELECT 1 FROM identity_resolution r WHERE r.run_no = c.run_no AND r.candidate_id = c.candidate_id)"}


def operating_config(cur, scope: Optional[str]) -> Optional[dict]:
    """The configuration promoted for `scope` (None: none was promoted), with what put it there."""
    if scope is None or not has_owner_decision_schema(cur):
        return None
    cur.execute("""SELECT config, config_sha256, config_version, action, approval_ref, approved_at, promotion_seq
                     FROM v_match_config_operating WHERE scope = %s AND method_id = %s""", (scope, METHOD_ID))
    row = cur.fetchone()
    if row is None:
        return None
    cfg = canonical_config(row[0])
    if config_sha256(cfg) != row[1]:                 # the stored hash is the hash of what the matcher would compute
        raise RuntimeError(f"the operating configuration of {scope} does not hash to its recorded SHA-256")
    return {"config": cfg, "config_sha256": row[1], "config_version": row[2], "action": row[3], "approval_ref": row[4],
            "approved_at": row[5], "promotion_seq": row[6], "scope": scope, "operating_mode": cfg["operating_mode"]}


def operating_state(cur, scope: str = "production") -> dict:
    """What operates for a scope, in words a client can show."""
    op = operating_config(cur, scope)
    mode = op["operating_mode"] if op else REVIEW_MODE
    return {"scope": scope, "mode": mode, "config_sha256": op["config_sha256"] if op else config_sha256(canonical_config()),
            "config_version": op["config_version"] if op else None, "approval_ref": op["approval_ref"] if op else None,
            "meaning": ("an unambiguous match of a candidate with one active building is applied automatically; every other "
                        "proposed match waits for a reviewer" if mode == AUTOMATIC_MODE else
                        "every proposed match waits for a reviewer"),
            "policy_status": POLICY_STATUS}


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
       AND __UNRESOLVED__),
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
           -- flagged: every proposed match; a pair that cannot be compared; a non-match that contradicts an earlier 'same'.
           -- (In the automatic mode an unambiguous match is settled by apply_automatic_matches and leaves the queue
           -- through v_match_proposal_state; the flag is what the proposal IS, not who decides it.)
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
"""    # nosec B608  # constant fragments only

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
"""    # nosec B608  # constant fragments only


def run_matching(engine, processing_run_id: Optional[str] = None, *, config: Optional[dict] = None,
                 counties: Optional[Sequence[str]] = None, asset_pairs: bool = True, statement_timeout_s: int = 900,
                 scope: Optional[str] = None) -> dict:
    """Evaluate the open candidates of a run against the active building assets, and the active assets against
    each other, and store what is new as proposals. One transaction; deterministic for unchanged inputs and
    configuration; a repeated run stores nothing. Returns the run's summary (also stored in match_run).

    `config` None: the OPERATING configuration of the evidence's scope (the run's; `scope` for a run of assets only),
    or the default configuration when none was promoted. An explicit `config` is evaluated and stored under its own
    hash — a candidate configuration can be inspected this way; it never yields an automatic outcome."""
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
                                                         AND i.import_kind = 'evidence_load' AND i.completed_at IS NOT NULL),
                                      r.evidence_class
                                 FROM m4_run r WHERE r.processing_run_id = %s""", (processing_run_id,))
                row = cur.fetchone()
                if row is None:
                    raise LookupError(f"no imported M4 run {processing_run_id}")
                if not row[1]:
                    raise RuntimeError(f"the evidence import of {processing_run_id} is not complete: nothing of it is matched")
                run_no = row[0]
                scope = scope_of(row[2])
            operating = operating_config(cur, scope)
            cfg = canonical_config(config) if config is not None else (operating["config"] if operating else canonical_config())
            sha = config_sha256(cfg)
            is_operating = bool(operating) and operating["config_sha256"] == sha
            evidence_scope, scope = scope, {"processing_run_id": processing_run_id, "counties": list(counties) if counties else None,
                                            "asset_pairs": bool(asset_pairs)}
            cur.execute("""INSERT INTO match_run (method_id, config, config_sha256, run_no, scope)
                           VALUES (%s, %s, %s, %s, %s) RETURNING match_run_uid::text""",
                        (METHOD_ID, json.dumps(cfg), sha, run_no, json.dumps(scope)))
            match_run = cur.fetchone()[0]
            params = {"run": run_no, "counties": list(counties) if counties else None, "cfg": json.dumps(cfg),
                      "match_run": match_run, "method": METHOD_ID, "cfg_sha": sha}
            summary = {"match_run_uid": match_run, "method_id": METHOD_ID, "config_sha256": sha, "policy_status": POLICY_STATUS,
                       "score_kind": "rule_baseline_uncalibrated", "scope": scope, "evidence_scope": evidence_scope,
                       "operating_mode": cfg["operating_mode"],
                       "configuration": {"is_the_operating_configuration": is_operating,
                                         "config_version": operating["config_version"] if is_operating else None,
                                         "approval_ref": operating["approval_ref"] if is_operating else None,
                                         "automatic_outcomes": is_operating and cfg["operating_mode"] == AUTOMATIC_MODE}}
            with_0015 = has_owner_decision_schema(cur)
            if run_no is not None:
                # constant fragments only: __UNRESOLVED__ is one of the two literals of UNRESOLVED_SQL
                cur.execute(_CANDIDATE_ASSET_SQL.replace("__UNRESOLVED__", UNRESOLVED_SQL[with_0015]), params)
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
            if with_0015:
                cur.execute("""SELECT c.proposal_kind, c.classification, count(*) FROM v_match_proposal_classification c
                                WHERE c.match_run_uid = %s GROUP BY 1, 2 ORDER BY 1, 2""", (match_run,))
                summary["stored_by_kind_and_classification"] = [
                    dict(zip(("proposal_kind", "classification", "proposals"), r)) for r in cur.fetchall()]
            cur.execute("UPDATE match_run SET completed_at = clock_timestamp(), summary = %s WHERE match_run_uid = %s",
                        (json.dumps(summary), match_run))
            raw.commit()
            return summary
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


# The review-queue rate of a run (review_queue_rate). __STANDING__ is replaced by one of two constant fragments.
_QUEUE_RATE_SQL = """
        WITH c AS (
            SELECT c.run_no, c.candidate_id, c.county_key, array_to_string(ARRAY(SELECT unnest(c.member_sources) ORDER BY 1), '+') AS sources,
                   EXISTS (SELECT 1 FROM match_proposal p WHERE p.run_no = c.run_no AND p.candidate_id = c.candidate_id
                                                         AND p.review_required)
                       AND NOT EXISTS (SELECT 1 FROM identity_resolution ir
                                        WHERE ir.run_no = c.run_no AND ir.candidate_id = c.candidate_id
                                          AND ir.resolution_kind = 'automatic_match'
                                          AND __STANDING__) AS needs_review,
                   EXISTS (SELECT 1 FROM identity_resolution ir
                            WHERE ir.run_no = c.run_no AND ir.candidate_id = c.candidate_id
                              AND ir.resolution_kind = 'automatic_match'
                              AND __STANDING__) AS auto_matched,
                   EXISTS (SELECT 1 FROM match_proposal p WHERE p.run_no = c.run_no AND p.candidate_id = c.candidate_id
                                                         AND p.band = 'review_band') AS in_review_band,
                   twin_candidate_state(c.run_no, c.candidate_id) <> 'rejected' AS eligible
              FROM m4_candidate c JOIN m4_run r ON r.run_no = c.run_no WHERE r.processing_run_id = %s)
        SELECT county_key, sources, count(*) FILTER (WHERE eligible), count(*) FILTER (WHERE eligible AND needs_review),
               count(*) FILTER (WHERE eligible AND in_review_band), count(*) FILTER (WHERE eligible AND auto_matched)
          FROM c GROUP BY GROUPING SETS ((county_key, sources), (county_key), (sources), ()) ORDER BY 1 NULLS FIRST, 2 NULLS FIRST
"""


def review_queue_rate(conn, processing_run_id: str) -> dict:
    """The review-queue rate of a run, as defined for M5.2:

        unique eligible candidate groups requiring human review ÷ eligible candidate groups evaluated

    'Evaluated' = every candidate of the run the registration or the matcher had to decide about: the admitted
    and reconciled ones (no review needed) and the open ones. 'Requiring review' = a candidate with at least one
    proposal that is flagged for review, whatever its state now — a candidate that WAS reviewed still counts, so
    that adjudicating does not make the rate look better — EXCEPT a candidate the automatic mode settled (an
    'automatic_match' that was not reversed): no person had to look at it. Those are counted on their own
    (`matched_automatically`). Reported with its numerator and denominator, by county and by source combination.
    The 10 % figure of 05 §6.2 is a PROPOSED target and is not applied as a gate."""
    cur = conn.connection.cursor()
    cur.execute("SELECT evidence_class FROM m4_run WHERE processing_run_id = %s", (processing_run_id,))
    row = cur.fetchone()
    state = operating_state(cur, scope_of(row[0]) or "none") if row else operating_state(cur, "none")
    # an automatic match that still stands (on a database before 0015 there is none, and nothing to reverse)
    standing = "twin_candidate_resolved(ir.run_no, ir.candidate_id)" if has_owner_decision_schema(cur) else "true"
    cur.execute(_QUEUE_RATE_SQL.replace("__STANDING__", standing), (processing_run_id,))   # one of the two literals above; the run id is bound
    total, by_county, by_sources, by_both = None, [], [], []
    for county, sources, evaluated, review, band, auto in cur.fetchall():
        rec = {"evaluated": int(evaluated), "requiring_review": int(review), "rate": (review / evaluated) if evaluated else None,
               "in_review_band_only": int(band), "rate_if_automatic_band_were_enabled": (band / evaluated) if evaluated else None,
               "matched_automatically": int(auto)}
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
            "operating_mode": state["mode"], "total": total, "by_county": by_county,
            "by_source_combination": by_sources, "by_county_and_source_combination": by_both,
            "proposed_target": {"review_queue_rate_max": 0.10, "status": "PROPOSED (05 §6.2) — not approved, not applied as a gate"},
            "status": "NOT VERIFIED against production quality requirements: automatic matching is authorised (D-2, "
                      "4 December 2026) but its real-world accuracy has not been measured (D-3 is deferred) and no "
                      "numeric target is approved",
            "note": "the operational rate is `rate`. rate_if_automatic_band_were_enabled is what it would be if NO proposal "
                    "of the automatic band needed a reviewer — a lower bound: the automatic mode settles only the "
                    "unambiguous ones (matched_automatically)"}


# ---- D-2: ranked candidates, and the automatic outcome ----------------------------------------------------------------
def ranked(conn, processing_run_id: Optional[str] = None, *, counties: Optional[Sequence[str]] = None, limit: int = 100,
           open_only: bool = True) -> list[dict]:
    """The stored proposals as a ranked list with their uncertainty: likely_same first, then the ambiguous or
    conflicting ones, then the different ones; within a class by score (a RANK, never a probability). This is what
    is exposed wherever no operating threshold decides."""
    cur = conn.connection.cursor()
    cur.execute("""
        SELECT c.proposal_uid::text, c.proposal_kind, c.classification, c.uncertainty, c.score, c.score_kind, c.rule, c.band,
               c.relationship, r.processing_run_id, c.candidate_id, sa.wsp_id, sb.wsp_id, c.county_key, c.method_id,
               c.config_sha256, c.match_run_uid::text, c.evidence_fingerprint, v.state,
               p.features, p.a_source_records, p.b_source_records, p.b_geometry_version
          FROM v_match_proposal_classification c
          JOIN match_proposal p ON p.proposal_uid = c.proposal_uid
          JOIN v_match_proposal_state v ON v.proposal_uid = c.proposal_uid
          JOIN asset sb ON sb.asset_uid = c.b_asset_uid
          LEFT JOIN asset sa ON sa.asset_uid = c.a_asset_uid
          LEFT JOIN m4_run r ON r.run_no = c.run_no
         WHERE (%(run)s::text IS NULL OR r.processing_run_id = %(run)s)
           AND (%(counties)s::text[] IS NULL OR c.county_key = ANY (%(counties)s::text[]))
           AND (NOT %(open)s OR v.state = 'open')
         ORDER BY array_position(ARRAY['likely_same', 'ambiguous_conflicting', 'different'], c.classification),
                  c.score DESC NULLS LAST, c.proposal_seq
         LIMIT %(limit)s""", {"run": processing_run_id, "counties": list(counties) if counties else None, "open": open_only,
                              "limit": int(limit)})
    cols = ("proposal_uid", "proposal_kind", "classification", "uncertainty", "score", "score_kind", "rule", "band",
            "relationship", "processing_run_id", "candidate_id", "a_wsp_id", "b_wsp_id", "county_key", "method_id",
            "config_sha256", "match_run_uid", "evidence_fingerprint", "state", "features", "a_source_records",
            "b_source_records", "b_geometry_version")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# The proposals an automatic match may rest on: of the run, open, about a candidate and ONE asset, classified
# likely_same, the latest of their pair, computed with the given (operating) configuration — and the candidate has
# no other open proposal that is anything but 'different'.
_AUTOMATIC_SQL = """
    SELECT c.proposal_uid::text, c.candidate_id, c.b_asset_uid::text, sb.wsp_id, c.score, c.rule, c.evidence_fingerprint,
           c.match_run_uid::text
      FROM v_match_proposal_classification c
      JOIN v_match_proposal_state v ON v.proposal_uid = c.proposal_uid
      JOIN asset sb ON sb.asset_uid = c.b_asset_uid
     WHERE c.run_no = %(run)s AND c.proposal_kind = 'candidate_asset' AND c.classification = 'likely_same' AND v.state = 'open'
       AND c.method_id = %(method)s AND c.config_sha256 = %(sha)s
       AND (%(counties)s::text[] IS NULL OR c.county_key = ANY (%(counties)s::text[]))
       AND NOT EXISTS (SELECT 1 FROM identity_resolution r WHERE r.run_no = c.run_no AND r.candidate_id = c.candidate_id)
       AND NOT EXISTS (SELECT 1 FROM v_match_proposal_classification o
                         JOIN v_match_proposal_state ov ON ov.proposal_uid = o.proposal_uid
                        WHERE o.run_no = c.run_no AND o.candidate_id = c.candidate_id AND o.proposal_uid <> c.proposal_uid
                          AND ov.state = 'open' AND o.classification <> 'different')
     ORDER BY c.candidate_id, c.proposal_seq
     LIMIT %(limit)s"""


def apply_automatic_matches(engine, processing_run_id: str, *, actor: str, counties: Optional[Sequence[str]] = None,
                            limit: Optional[int] = None, reason: Optional[str] = None) -> dict:
    """The automatic outcome of D-2: every candidate of the run that the OPERATING configuration classifies as an
    unambiguous match of one active building is attached to that building's identity — its source records become
    cross-references of the asset (review_state 'auto_accepted'), an identity_resolution 'automatic_match' names the
    proposal, the configuration and the authorisation it rests on, and a 'source_reference_added' lineage event says
    who did it. One transaction per candidate. No identity is created, changed, merged or ended, and nothing is
    overwritten; a wrong match is undone by registration.reverse_resolution().

    Nothing happens — and the reason is returned — when the operating mode of the evidence is not the automatic one
    or no authorisation is on record. The rules are the database's (twin_identity_resolution_check, migration 0015):
    this function selects, the database decides; a refusal is reported per candidate and changes nothing."""
    from . import admission as A
    from . import lifecycle as L
    if not actor.strip():
        raise ValueError("an automatic match names the process that applied it")
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("SELECT run_no, evidence_class FROM m4_run WHERE processing_run_id = %s", (processing_run_id,))
        row = cur.fetchone()
        if row is None:
            raise LookupError(f"no imported M4 run {processing_run_id}")
        run_no, scope = row[0], scope_of(row[1])
        op = operating_config(cur, scope)
        out = {"processing_run_id": processing_run_id, "evidence_scope": scope, "method_id": METHOD_ID,
               "operating_mode": op["operating_mode"] if op else REVIEW_MODE, "config_sha256": op["config_sha256"] if op else None,
               "config_version": op["config_version"] if op else None, "approval_ref": op["approval_ref"] if op else None,
               "matched": [], "refused": [], "applied": 0}
        if op is None or op["operating_mode"] != AUTOMATIC_MODE:
            raw.rollback()
            return {**out, "status": "not_applied",
                    "reason": "the operating configuration of this evidence is not in the automatic mode: every proposed match "
                              "waits for a reviewer"}
        cur.execute("SELECT validation_id, approval_ref, basis FROM match_validation WHERE scope = %s AND match_ruleset_id = %s "
                    "ORDER BY approved_at DESC, validation_id LIMIT 1", (scope, METHOD_ID))
        val = cur.fetchone()
        if val is None:
            raw.rollback()
            return {**out, "status": "not_applied",
                    "reason": f"no authorisation of automatic matching with {METHOD_ID} is on record for this evidence"}
        out["authorisation"] = {"validation_id": val[0], "approval_ref": val[1], "basis": val[2]}
        cur.execute(_AUTOMATIC_SQL, {"run": run_no, "method": METHOD_ID, "sha": op["config_sha256"],
                                     "counties": list(counties) if counties else None, "limit": limit})
        todo = cur.fetchall()
        raw.rollback()
        why = reason or (f"automatic match under the operating configuration v{op['config_version']} "
                         f"({op['approval_ref']})")
        for proposal_uid, candidate_id, asset_uid, wsp_id, score, rule, fingerprint, match_run in todo:
            try:
                cur.execute("""INSERT INTO identity_resolution (run_no, candidate_id, asset_uid, resolution_kind, proposal_uid,
                                                                match_validation_id, basis, actor, actor_kind)
                               VALUES (%s, %s, %s, 'automatic_match', %s, %s, %s, %s, 'system')""",
                            (run_no, candidate_id, asset_uid, proposal_uid, val[0],
                             json.dumps({"proposal_uid": proposal_uid, "evidence_fingerprint": fingerprint, "score": score,
                                         "score_kind": "rule_baseline_uncalibrated", "rule": rule, "method_id": METHOD_ID,
                                         "config_sha256": op["config_sha256"], "config_version": op["config_version"],
                                         "match_run_uid": match_run, "authorisation": out["authorisation"]}), actor))
                cur.execute("""
                    SELECT m.footprint_id, f.source_id, f.source_record_key, sr.source_release, x.asset_uid::text
                      FROM m4_candidate_member m
                      JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                      JOIN source_record r ON r.source_record_key = f.source_record_key
                      JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
                      LEFT JOIN asset_xref x ON x.external_id = f.source_record_key AND x.source_id = f.source_id AND x.valid_to IS NULL
                     WHERE m.run_no = %s AND m.candidate_id = %s ORDER BY f.source_record_key""", (run_no, candidate_id))
                added = []
                for footprint_id, source_id, srk, release, on_asset in cur.fetchall():
                    if on_asset is not None and on_asset != asset_uid:
                        raise A.AdmissionRefused(f"twin identity: source record {srk} is already referenced by another asset")
                    state = "already_referenced" if on_asset is not None else "reference_added"
                    cur.execute("""INSERT INTO identity_resolution_member (asset_uid, run_no, candidate_id, footprint_id, source_id,
                                                                           source_record_key, reference_state)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                                (asset_uid, run_no, candidate_id, footprint_id, source_id, srk, state))
                    if state == "reference_added":
                        cur.execute("""INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method,
                                                               match_confidence, review_state)
                                       VALUES (%s, %s, %s, %s, %s, %s, 'auto_accepted')""",
                                    (asset_uid, source_id, srk, release, "automatic_match:" + proposal_uid, score))
                        added.append({"source_id": source_id, "source_record_key": srk, "source_release": release})
                event = L._lineage(cur, "source_reference_added", [asset_uid], [asset_uid],
                                   L._evidence_ref(actor, why, json.dumps({"added": added, "candidate_id": candidate_id,
                                                                           "proposal_uid": proposal_uid})), None)
                raw.commit()
                out["matched"].append({"candidate_id": candidate_id, "wsp_id": wsp_id, "proposal_uid": proposal_uid, "score": score,
                                       "rule": rule, "references_added": added, "lineage_event_uid": event})
            except psycopg2.Error as exc:
                raw.rollback()
                msg = A._refusal(exc)
                if msg is None:
                    raise
                out["refused"].append({"candidate_id": candidate_id, "wsp_id": wsp_id, "proposal_uid": proposal_uid, "reason": msg})
            except A.AdmissionRefused as exc:
                raw.rollback()
                out["refused"].append({"candidate_id": candidate_id, "wsp_id": wsp_id, "proposal_uid": proposal_uid,
                                       "reason": str(exc)})
            except BaseException:
                raw.rollback()
                raise
        out["applied"] = len(out["matched"])
        return {**out, "status": "applied"}
    finally:
        raw.close()
