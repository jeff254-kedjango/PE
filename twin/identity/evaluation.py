"""Preparation of D-3 — the independent real-world evaluation of matching quality (DEFERRED by the Owner to the
post-engineering evaluation phase; not started here). This module is the PLUMBING that evaluation will use, verified
on synthetic labels only:

    label sets      declare their purpose — `calibration` or `independent_evaluation` — when they are created, and the
                    database refuses a labelled pair in sets of both purposes (no leakage; migration 0015);
    measure         precision, recall, false positives and false negatives of ONE configuration on ONE label set:
                    overall, by county, by source pair, by geography stratum and by footprint-size quartile;
    evaluate        stores a measurement on an INDEPENDENT set (match_evaluation), bound to the version of the labels
                    (count + fingerprint), the matcher (method_id) and the configuration (SHA-256, version) — before a
                    calibration (`pre_calibration`) or after one (`post_calibration`), so the two can be compared;
    calibrate       tries the configurations it is GIVEN on a CALIBRATION set, selects one by a stated objective and
                    registers it as a CANDIDATE (match_config, match_calibration). Reproducible: the same labels, the
                    same configurations and the same objective select the same configuration;
    promote         the only way a configuration starts to operate: a row of match_config_promotion, written with
                    the migration credential and an approval reference. A candidate needs an evaluation of exactly
                    that configuration on independent labels — for production, on an independent REAL reference;
    rollback        the configuration that operated before the current one operates again.

Nothing here invents a threshold, and nothing here is an accuracy result. A measurement on labels that are not an
independent real-world reference is stored and returned as `synthetic_fixture` (or `review_queue_not_independent`)
and says so in its status; the database refuses to store it as anything else and refuses to promote a production
configuration on it. No numeric promotion criterion is approved: the PROPOSAL is in
docs/insar-city-digital-twin/12-m5-2-identity-operations.md §14.6 and is not applied by this code.
"""
from __future__ import annotations

import json
import math
from typing import Optional, Sequence

from . import matching as M

PURPOSES = ("calibration", "independent_evaluation")
# What the labels of a reference class are evidence of. The DATABASE decides for a stored label set
# (twin_match_label_set_evidence_class, twin 0017): a set the contribution path registered is
# `contributor_declared_unverified` whatever its column says — this table is the reading of the column alone.
EVIDENCE_CLASS = {"independent_reference": "real_reference", "review_queue": "review_queue_not_independent",
                  "artificial_test_fixture": "synthetic_fixture", "contributor_declared": "contributor_declared_unverified"}
# The classes create_label_set() may write with a RUNTIME credential. `contributor_declared` is written by the
# contribution path only. `independent_reference` is not among them (twin 0020): a label set becomes an independent
# real-world reference only through a reviewed migration — no runtime credential, the worker included, can declare one,
# and no independent-verification process exists yet (D-3 is deferred).
CREATABLE_REFERENCE_CLASSES = ("review_queue", "artificial_test_fixture")
EVIDENCE_STATUS = {
    "real_reference": "measured on an independent real-world reference",
    "contributor_declared_unverified": "NOT ACCURACY EVIDENCE — the labels were contributed and their independence is the "
                                       "contributor's own declaration; nobody verified or approved it (D-3 is deferred)",
    "runtime_declared_unverified": "NOT ACCURACY EVIDENCE — a runtime credential recorded these labels as an independent "
                                   "reference before twin 0020; nobody verified or approved that (D-3 is deferred)",
    "review_queue_not_independent": "NOT ACCURACY EVIDENCE — the labels come from the review queue, which the matcher selected",
    "synthetic_fixture": "SYNTHETIC — software validation only; NOT real-world accuracy evidence"}
# How a calibration chooses among the configurations it was given. Both are stated in the calibration record.
OBJECTIVES = ("max_f1_automatic_band", "max_recall_at_min_precision")


class EvaluationRefused(RuntimeError):
    """The database refused the record (wrong purpose, another label version, a promotion without its evidence)."""


def _refusal(exc) -> Optional[str]:
    msg = (exc.diag.message_primary if getattr(exc, "diag", None) else None) or str(exc)
    return msg if msg.startswith("twin") else None


def _run(engine, fn):
    import psycopg2
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        try:
            out = fn(cur)
            raw.commit()
            return out
        except psycopg2.Error as exc:
            raw.rollback()
            msg = _refusal(exc)
            if msg:
                raise EvaluationRefused(msg) from None
            raise
        except BaseException:
            raw.rollback()
            raise
    finally:
        raw.close()


# ---- label sets --------------------------------------------------------------------------------------------------
def create_label_set(engine, label_set_id: str, processing_run_id: str, *, reference_class: str, purpose: str,
                     description: str, sampling_design: Optional[dict] = None) -> dict:
    """A label set with its declared purpose. The purpose cannot be changed afterwards (the table is append-only)."""
    if purpose not in PURPOSES:
        raise ValueError(f"purpose is one of {', '.join(PURPOSES)}")
    if reference_class == "independent_reference":
        raise EvaluationRefused("twin evaluation: a runtime credential cannot record an independent reference — a label set "
                                "becomes one only through a reviewed migration (D-3 is deferred; twin 0020)")
    if reference_class not in CREATABLE_REFERENCE_CLASSES:
        raise ValueError(f"reference_class is one of {', '.join(CREATABLE_REFERENCE_CLASSES)}")

    def fn(cur):
        cur.execute("""INSERT INTO match_label_set (label_set_id, run_no, reference_class, description, sampling_design, purpose)
                       SELECT %s, r.run_no, %s, %s, %s, %s FROM m4_run r WHERE r.processing_run_id = %s RETURNING run_no""",
                    (label_set_id, reference_class, description, json.dumps(sampling_design or {}), purpose, processing_run_id))
        if cur.fetchone() is None:
            raise LookupError(f"no imported M4 run {processing_run_id}")
        return {"label_set_id": label_set_id, "purpose": purpose, "reference_class": reference_class,
                "evidence_class": EVIDENCE_CLASS[reference_class]}
    return _run(engine, fn)


def add_labels(engine, label_set_id: str, labels: Sequence[dict]) -> dict:
    """Append labels: [{a_footprint_id, b_footprint_id, label, labelled_by, evidence_ref}, …]. The pair is stored in
    canonical order; the county and — when M4 evaluated the pair — its pair id are read from the evidence, never
    supplied. A pair that is already in a set of the other purpose is refused by the database (no leakage)."""
    def fn(cur):
        n = 0
        for lab in labels:
            a, b = sorted((lab["a_footprint_id"], lab["b_footprint_id"]))
            cur.execute("""
                INSERT INTO match_label (label_set_id, run_no, a_footprint_id, b_footprint_id, pair_id, county_key, label,
                                         labelled_by, evidence_ref)
                SELECT s.label_set_id, s.run_no, %(a)s, %(b)s,
                       (SELECT p.pair_id FROM m4_match_pair p WHERE p.run_no = s.run_no
                           AND least(p.a_footprint_id, p.b_footprint_id) = %(a)s AND greatest(p.a_footprint_id, p.b_footprint_id) = %(b)s
                         LIMIT 1),
                       f.county_key, %(label)s, %(by)s, %(ref)s
                  FROM match_label_set s JOIN m4_source_footprint f ON f.run_no = s.run_no AND f.footprint_id = %(a)s
                 WHERE s.label_set_id = %(set)s""",
                        {"a": a, "b": b, "label": lab["label"], "by": lab["labelled_by"], "ref": lab["evidence_ref"],
                         "set": label_set_id})
            if cur.rowcount != 1:
                raise LookupError(f"label set {label_set_id} or footprint {a} is not in the evidence")
            n += 1
        return {"label_set_id": label_set_id, "labels_added": n, **_version(cur, label_set_id)}
    return _run(engine, fn)


def _version(cur, label_set_id: str) -> dict:
    cur.execute("SELECT label_count, fingerprint FROM twin_match_label_set_version(%s)", (label_set_id,))
    n, fp = cur.fetchone()
    return {"label_count": int(n), "label_fingerprint": fp}


def label_set(conn, label_set_id: str) -> dict:
    """A label set: its purpose, what its labels are evidence of, and its current version."""
    cur = conn.connection.cursor()
    return _label_set(cur, label_set_id)


def _label_set(cur, label_set_id: str) -> dict:
    cur.execute("""SELECT s.label_set_id, twin_match_label_set_purpose(s.label_set_id), s.reference_class, r.processing_run_id,
                          s.description, s.sampling_design, twin_match_label_set_evidence_class(s.label_set_id)
                     FROM match_label_set s JOIN m4_run r ON r.run_no = s.run_no WHERE s.label_set_id = %s""", (label_set_id,))
    row = cur.fetchone()
    if row is None:
        raise LookupError(f"no label set {label_set_id}")
    out = dict(zip(("label_set_id", "purpose", "reference_class", "processing_run_id", "description", "sampling_design",
                    "evidence_class"), row))
    # evidence_class is the DATABASE's reading of what the set is evidence of — never derived here from a column a
    # contributor's declaration could have reached
    out["evidence_status"] = EVIDENCE_STATUS[out["evidence_class"]]
    return {**out, **_version(cur, label_set_id)}


# ---- configurations ----------------------------------------------------------------------------------------------
def register_config(engine, config: Optional[dict], *, title: str, notes: str = "") -> dict:
    """Record a configuration as a CANDIDATE (or return the record it already has). Registering changes nothing."""
    return _run(engine, lambda cur: _register_config(cur, config, title, notes))


def _register_config(cur, config: Optional[dict], title: str, notes: str = "") -> dict:
    cfg = M.canonical_config(config)
    sha = M.config_sha256(cfg)
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended('twin.identity.match_config', 0))")
    get = "SELECT config_version, origin, title FROM match_config WHERE method_id = %s AND config_sha256 = %s"
    cur.execute(get, (M.METHOD_ID, sha))
    row = cur.fetchone()
    if row is None:                    # looked up first: a refused INSERT would still use up a configuration version
        cur.execute("""INSERT INTO match_config (method_id, config_sha256, config, origin, title, notes)
                       VALUES (%s, %s, %s, 'candidate', %s, %s)""", (M.METHOD_ID, sha, json.dumps(cfg, sort_keys=True), title, notes))
        cur.execute(get, (M.METHOD_ID, sha))
        row = cur.fetchone()
    version, origin, stored_title = row
    return {"method_id": M.METHOD_ID, "config_sha256": sha, "config_version": int(version), "origin": origin,
            "title": stored_title, "config": cfg}


def _config(cur, config_sha256: str) -> dict:
    cur.execute("SELECT config, config_version, origin FROM match_config WHERE method_id = %s AND config_sha256 = %s",
                (M.METHOD_ID, config_sha256))
    row = cur.fetchone()
    if row is None:
        raise LookupError(f"no registered configuration {config_sha256} of {M.METHOD_ID}")
    return {"config": M.canonical_config(row[0]), "config_version": int(row[1]), "origin": row[2], "config_sha256": config_sha256}


def config_status(conn, scope: Optional[str] = None) -> list[dict]:
    """Every registered configuration with its promotion status per scope: operating | previously_operating | candidate."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT method_id, config_sha256, config_version, origin, title, scope, promotion_status
                     FROM v_match_config_status WHERE %(s)s::text IS NULL OR scope = %(s)s
                    ORDER BY scope, config_version""", {"s": scope})
    cols = ("method_id", "config_sha256", "config_version", "origin", "title", "scope", "promotion_status")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def promotions(conn, scope: Optional[str] = None) -> list[dict]:
    """The promotion record, oldest first: what operated when, on whose approval, and what it replaced."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT p.promotion_seq, p.scope, p.action, p.method_id, p.config_sha256, c.config_version, p.previous_config_sha256,
                          p.evaluation_uid::text, p.approval_ref, p.approved_at, p.reason, p.recorded_at, p.recorded_by
                     FROM match_config_promotion p JOIN match_config c USING (method_id, config_sha256)
                    WHERE %(s)s::text IS NULL OR p.scope = %(s)s ORDER BY p.promotion_seq""", {"s": scope})
    cols = ("promotion_seq", "scope", "action", "method_id", "config_sha256", "config_version", "previous_config_sha256",
            "evaluation_uid", "approval_ref", "approved_at", "reason", "recorded_at", "recorded_by")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def promote(migration_engine, *, scope: str, config_sha256: str, approval_ref: str, approved_at: str, reason: str,
            evaluation_uid: Optional[str] = None) -> dict:
    """Put a configuration into operation for a scope. `migration_engine` is the MIGRATION credential (the runtime
    roles cannot write promotions): a promotion is an approved change, like an admission policy. The database
    refuses a candidate without an evaluation of that configuration on independent labels, and — for production —
    any evaluation that is not on an independent real-world reference."""
    def fn(cur):
        cur.execute("""INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, evaluation_uid, approval_ref,
                                                           approved_at, reason)
                       VALUES (%s, 'promote', %s, %s, %s, %s, %s, %s)
                       RETURNING promotion_seq, previous_config_sha256""",
                    (scope, M.METHOD_ID, config_sha256, evaluation_uid, approval_ref, approved_at, reason))
        seq, prev = cur.fetchone()
        return {"promotion_seq": int(seq), "scope": scope, "action": "promote", "config_sha256": config_sha256,
                "previous_config_sha256": prev}
    return _run(migration_engine, fn)


def rollback(migration_engine, *, scope: str, approval_ref: str, approved_at: str, reason: str) -> dict:
    """Return to the configuration that operated before the current one. Nothing is deleted: the rollback is one
    more row of the promotion record."""
    def fn(cur):
        cur.execute("SELECT config_sha256, previous_config_sha256 FROM v_match_config_operating WHERE scope = %s AND method_id = %s",
                    (scope, M.METHOD_ID))
        row = cur.fetchone()
        if row is None or row[1] is None:
            raise EvaluationRefused("twin evaluation: there is no earlier operating configuration to return to")
        cur.execute("""INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason)
                       VALUES (%s, 'rollback', %s, %s, %s, %s, %s) RETURNING promotion_seq""",
                    (scope, M.METHOD_ID, row[1], approval_ref, approved_at, reason))
        return {"promotion_seq": int(cur.fetchone()[0]), "scope": scope, "action": "rollback", "config_sha256": row[1],
                "rolled_back_from": row[0]}
    return _run(migration_engine, fn)


# ---- measurement -------------------------------------------------------------------------------------------------
def wilson(k: int, n: int) -> Optional[list]:
    """95 % Wilson interval of k / n (None when n = 0)."""
    if n == 0:
        return None
    z, p = 1.959964, k / n
    d = 1 + z * z / n
    c, h = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def _cell(tp: int, fp: int, fn: int, tn: int, review: int) -> dict:
    """The automatic band as the prediction 'same'. A false positive is a pair the automatic band would match that
    is NOT one unchanged building (different, split, merge, not a building); a false negative is a pair labelled
    'same' outside the automatic band — `of_which_in_review_band` of them would still reach a reviewer."""
    return {"labelled_pairs": tp + fp + fn + tn, "true_positive": tp, "false_positive": fp, "false_negative": fn,
            "true_negative": tn, "false_negative_of_which_in_review_band": review,
            "precision": (tp / (tp + fp)) if tp + fp else None, "precision_ci95": wilson(tp, tp + fp),
            "recall": (tp / (tp + fn)) if tp + fn else None, "recall_ci95": wilson(tp, tp + fn)}


_MEASURE_SQL = """
WITH lab AS (
    SELECT l.label, l.county_key, fa.source_key AS a_src, fb.source_key AS b_src,
           least(fa.area_utm37s_m2, fb.area_utm37s_m2) AS small_area,
           coalesce((SELECT c.stratum_provisional FROM m4_candidate_member m
                       JOIN m4_candidate c ON c.run_no = m.run_no AND c.candidate_id = m.candidate_id
                      WHERE m.run_no = l.run_no AND m.footprint_id = l.a_footprint_id), 'UNKNOWN') AS stratum,
           twin_match_evaluate(fa.geom, fb.geom, %(cfg)s::jsonb, fa.source_height_m, fb.source_height_m,
                               fa.source_confidence, fb.source_confidence) ->> 'band' AS band
      FROM match_label l
      JOIN m4_source_footprint fa ON fa.run_no = l.run_no AND fa.footprint_id = l.a_footprint_id
      JOIN m4_source_footprint fb ON fb.run_no = l.run_no AND fb.footprint_id = l.b_footprint_id
     WHERE l.label_set_id = %(set)s),
q AS (
    SELECT lab.*, least(a_src, b_src) || '+' || greatest(a_src, b_src) AS source_pair,
           'size_quartile_' || ntile(4) OVER (ORDER BY small_area, a_src, b_src) AS size_class
      FROM lab)
SELECT dim, key, count(*) FILTER (WHERE label = 'same' AND band = 'auto_match_band'),
       count(*) FILTER (WHERE label <> 'same' AND band = 'auto_match_band'),
       count(*) FILTER (WHERE label = 'same' AND band <> 'auto_match_band'),
       count(*) FILTER (WHERE label <> 'same' AND band <> 'auto_match_band'),
       count(*) FILTER (WHERE label = 'same' AND band = 'review_band'),
       min(small_area), max(small_area)
  FROM q CROSS JOIN LATERAL (VALUES ('overall', 'all'), ('by_county', county_key), ('by_source_pair', source_pair),
                                    ('by_geography_stratum', stratum), ('by_size_quartile', size_class)) d(dim, key)
 GROUP BY dim, key ORDER BY dim, key"""


def _measure(cur, label_set_id: str, cfg: dict) -> dict:
    cur.execute(_MEASURE_SQL, {"cfg": json.dumps(cfg), "set": label_set_id})
    out: dict = {"overall": None, "by_county": {}, "by_source_pair": {}, "by_geography_stratum": {}, "by_size_quartile": {}}
    for dim, key, tp, fp, fn, tn, review, lo, hi in cur.fetchall():
        cell = _cell(int(tp), int(fp), int(fn), int(tn), int(review))
        if dim == "overall":
            out["overall"] = cell
        else:
            if dim == "by_size_quartile":
                cell["smaller_footprint_area_m2"] = [lo, hi]
            out[dim][key] = cell
    out["definitions"] = {
        "prediction": "automatic band of twin_match_evaluate() for the pair of source footprints (pair level)",
        "positive_label": "same", "negative_labels": ["different", "split", "merge", "not_a_building"],
        "by_geography_stratum": "M4's provisional stratum of the first footprint's candidate (m4_candidate.stratum_provisional)",
        "by_size_quartile": "quartiles, within THIS label set, of the area of the smaller footprint (EPSG:32737)"}
    return out


def measure(conn, label_set_id: str, *, config: Optional[dict] = None) -> dict:
    """Precision, recall, false positives and false negatives of one configuration on one label set — read-only,
    nothing is stored. `config` None: the default configuration of the matcher."""
    cur = conn.connection.cursor()
    cfg = M.canonical_config(config)
    s = _label_set(cur, label_set_id)
    return {"label_set": s, "method_id": M.METHOD_ID, "config_sha256": M.config_sha256(cfg), "metrics": _measure(cur, label_set_id, cfg),
            "status": EVIDENCE_STATUS[s["evidence_class"]]}


def evaluate(engine, label_set_id: str, *, actor: str, config_sha256: Optional[str] = None,
             calibration_uid: Optional[str] = None) -> dict:
    """Measure a REGISTERED configuration on an INDEPENDENT label set and store the result (match_evaluation).
    `config_sha256` None: the default configuration (registered by migration 0015). With `calibration_uid` the
    record is the post-calibration evaluation of the configuration that calibration produced."""
    def fn(cur):
        sha = config_sha256 or M.config_sha256(M.canonical_config())
        cfg = _config(cur, sha)
        s = _label_set(cur, label_set_id)
        metrics = _measure(cur, label_set_id, cfg["config"])
        metrics["shared_footprints_with_calibration_sets"] = _shared_footprints(cur, label_set_id)
        cur.execute("""INSERT INTO match_evaluation (label_set_id, label_count, label_fingerprint, method_id, config_sha256, phase,
                                                     calibration_uid, metrics, evidence_class, actor)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING evaluation_uid::text, created_at""",
                    (label_set_id, s["label_count"], s["label_fingerprint"], M.METHOD_ID, sha,
                     "post_calibration" if calibration_uid else "pre_calibration", calibration_uid, json.dumps(metrics),
                     s["evidence_class"], actor))
        uid, at = cur.fetchone()
        return {"evaluation_uid": uid, "created_at": at, "label_set": s, "method_id": M.METHOD_ID, "config_sha256": sha,
                "config_version": cfg["config_version"], "phase": "post_calibration" if calibration_uid else "pre_calibration",
                "calibration_uid": calibration_uid, "metrics": metrics, "evidence_class": s["evidence_class"],
                "status": EVIDENCE_STATUS[s["evidence_class"]]}
    return _run(engine, fn)


def _shared_footprints(cur, label_set_id: str) -> int:
    """Footprints of this set that also occur in a label set of the OTHER purpose. Pairs cannot be shared (the
    database refuses it); a shared footprint in two different pairs is allowed and reported, because a strict
    reference design may want none."""
    cur.execute("""
        WITH mine AS (SELECT a_footprint_id AS f FROM match_label WHERE label_set_id = %(s)s
                      UNION SELECT b_footprint_id FROM match_label WHERE label_set_id = %(s)s)
        SELECT count(*) FROM mine m WHERE EXISTS (
            SELECT 1 FROM match_label l JOIN match_label_set o ON o.label_set_id = l.label_set_id
             WHERE o.label_set_id <> %(s)s
               AND twin_match_label_set_purpose(o.label_set_id) <> twin_match_label_set_purpose(%(s)s)
               AND m.f IN (l.a_footprint_id, l.b_footprint_id))""", {"s": label_set_id})
    return int(cur.fetchone()[0])


def calibrate(engine, label_set_id: str, *, candidates: Sequence[dict], actor: str, objective: str = "max_f1_automatic_band",
              min_precision: Optional[float] = None, title: str = "calibration candidate") -> dict:
    """Try the given configurations on a CALIBRATION label set and select one. The search space is the caller's —
    this function supplies no threshold of its own — and so is `min_precision` for the objective that needs one.

        max_f1_automatic_band          the highest F1 of the automatic band (PROPOSED default, not an approved criterion)
        max_recall_at_min_precision    the highest recall among the configurations whose precision ≥ min_precision

    Ties are broken by the configuration's SHA-256, so the selection is a function of (labels, candidates, objective).
    The selected configuration is registered as a CANDIDATE and the calibration is stored with every measurement.
    It is NOT promoted: promotion is a separate, approved act (promote())."""
    if objective not in OBJECTIVES:
        raise ValueError(f"objective is one of {', '.join(OBJECTIVES)}")
    if (objective == "max_recall_at_min_precision") != (min_precision is not None):
        raise ValueError("min_precision is given for max_recall_at_min_precision, and only for it")
    if not candidates:
        raise ValueError("a calibration is given the configurations to try")

    def fn(cur):
        base = M.config_sha256(M.canonical_config())
        s = _label_set(cur, label_set_id)
        tried = []
        for i, c in enumerate(candidates):
            cfg = M.canonical_config(c)
            m = _measure(cur, label_set_id, cfg)["overall"]
            p, r = m["precision"], m["recall"]
            f1 = (2 * p * r / (p + r)) if p and r else 0.0
            tried.append({"config": cfg, "config_sha256": M.config_sha256(cfg), "overall": m, "f1": f1})
        if objective == "max_f1_automatic_band":
            ranked = sorted(tried, key=lambda t: (-t["f1"], t["config_sha256"]))
        else:
            ok = [t for t in tried if t["overall"]["precision"] is not None and t["overall"]["precision"] >= min_precision]
            if not ok:
                raise EvaluationRefused("twin evaluation: no configuration reaches the stated minimum precision on these labels")
            ranked = sorted(ok, key=lambda t: (-(t["overall"]["recall"] or 0.0), t["config_sha256"]))
        best = ranked[0]
        reg = _register_config(cur, best["config"], title, f"selected by {objective} on {label_set_id} "
                                                           f"({s['label_count']} labels, {s['label_fingerprint'][:12]})")
        procedure = {"objective": objective, "min_precision": min_precision, "tie_break": "config_sha256 ascending",
                     "configurations_tried": [t["config_sha256"] for t in tried],
                     "objective_status": "PROPOSED — no numeric promotion criterion is approved"}
        metrics = {"selected": best["config_sha256"],
                   "tried": {t["config_sha256"]: {"config": t["config"], "overall": t["overall"], "f1": t["f1"]} for t in tried}}
        cur.execute("""INSERT INTO match_calibration (label_set_id, label_count, label_fingerprint, method_id, base_config_sha256,
                                                      result_config_sha256, procedure, metrics, evidence_class, actor)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING calibration_uid::text""",
                    (label_set_id, s["label_count"], s["label_fingerprint"], M.METHOD_ID, base, best["config_sha256"],
                     json.dumps(procedure), json.dumps(metrics), s["evidence_class"], actor))
        return {"calibration_uid": cur.fetchone()[0], "label_set": s, "method_id": M.METHOD_ID, "base_config_sha256": base,
                "result": reg, "procedure": procedure, "metrics": metrics, "evidence_class": s["evidence_class"],
                "status": EVIDENCE_STATUS[s["evidence_class"]],
                "promotion_status": "candidate — produced, NOT promoted; it decides nothing until an approved promotion"}
    return _run(engine, fn)


def evaluations(conn, label_set_id: Optional[str] = None) -> list[dict]:
    """The stored evaluations — across matcher versions (method_id), configuration versions and phases — so that a
    configuration can be compared with another, and before with after a calibration, on the same label version."""
    cur = conn.connection.cursor()
    cur.execute("""SELECT e.evaluation_uid::text, e.label_set_id, e.label_count, e.label_fingerprint, e.method_id, e.config_sha256,
                          c.config_version, e.phase, e.calibration_uid::text, e.evidence_class, e.metrics -> 'overall', e.created_at
                     FROM match_evaluation e JOIN match_config c USING (method_id, config_sha256)
                    WHERE %(s)s::text IS NULL OR e.label_set_id = %(s)s ORDER BY e.created_at, e.evaluation_uid""",
                {"s": label_set_id})
    cols = ("evaluation_uid", "label_set_id", "label_count", "label_fingerprint", "method_id", "config_sha256", "config_version",
            "phase", "calibration_uid", "evidence_class", "overall", "created_at")
    out = [dict(zip(cols, r)) for r in cur.fetchall()]
    for e in out:
        e["status"] = EVIDENCE_STATUS[e["evidence_class"]]
    return out
