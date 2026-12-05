"""M5.2 WS1.b — evaluation of the identity matcher on the SYNTHETIC labelled pairs of dev/m5/synthetic_pairs.py.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/m5/synthetic_matching_eval.py --out .ci-work/m5-2/ws1b-closure/evidence/synthetic-matching

WHAT IS MEASURED
  The database function the matcher uses for every pair — twin_match_evaluate() (migration 0009), called with the
  matcher's own canonical configuration (twin/identity/matching.py) — is applied to each synthetic pair, as the
  READ-ONLY role twin_api, on a disposable cluster made here and removed afterwards. Its band is compared with the
  pair's ground truth, which the generator fixed by construction without the matcher.

  Reported: confusion matrices (truth × band), precision and recall with 95 % Wilson intervals — of the PROPOSAL
  (automatic or review band: what a reviewer is shown) and of the AUTOMATIC band (what is matched without a
  reviewer where the automatic mode operates — Owner decision D-2, 4 December 2026 — when the pair is also one-to-one
  and free of conflict) — review-queue rates, behaviour by profile, scenario
  and condition, threshold sensitivity, determinism, behaviour across simulated releases, and throughput and metric
  stability at several dataset sizes.

WHAT IT IS NOT
  Synthetic validation of software behaviour under stated, ASSUMED conditions. Not real-world matching accuracy: the
  score is an uncalibrated rule baseline (never a probability), the error models are assumptions, and operational
  matching quality stays NOT VERIFIED until an approved, independently labelled real-world reference sample exists
  (owner decision D-3, deferred; D-2 — approved 4 December 2026 — authorised automatic matching without such a
  sample). Nothing here promotes a configuration: threshold sweeps only EVALUATE (twin/identity/evaluation.py).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as CM  # noqa: E402
import synthetic_pairs as G  # noqa: E402

from psycopg2.extras import execute_values  # noqa: E402

from PE.twin import migrate as MG  # noqa: E402
from PE.twin.identity import matching as M  # noqa: E402

BANDS = ("auto_match_band", "review_band", "distinct_band", "not_comparable")
TRUTHS = ("same", "partial", "different", "not_comparable")
SETTINGS = {**CM.BENCH_SETTINGS, "shared_buffers": "256MB", "fsync": "off"}      # nothing here measures durability
CONDITIONS = ("shared_wall", "near_neighbour", "far", "replacement", "inside_larger", "one_to_many", "many_to_one", "merge_event",
              "split_event", "changed_footprint", "difficult_geometry", "multipart", "invalid_ring", "large", "regularised",
              "simplified", "hole_dropped", "within_source", "temporal_update", "mixed_crs", "crs:4326", "crs:3857", "crs:32736",
              "height_missing", "confidence_missing")
SWEEPS = {  # one parameter at a time around the default; evaluation only
    "match_iou": (0.3, 0.4, 0.5, 0.6, 0.7),
    "match_centroid_m": (1.0, 2.0, 3.0, 5.0, 8.0),
    "containment_overlap": (0.3, 0.5, 0.7, 0.9),
    "band_auto": (0.6, 0.85, 0.95),
    "band_review": (0.25, 0.5, 0.6),
}


def wilson(k: int, n: int) -> dict:
    if n == 0:
        return {"value": None, "k": 0, "n": 0, "ci95": None}
    z, p = 1.959964, k / n
    d = 1 + z * z / n
    c, h = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return {"value": round(p, 4), "k": k, "n": n, "ci95": [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]}


def evaluate(engine, pairs: list[dict], config: dict) -> tuple[list[dict], float]:
    """twin_match_evaluate() for every pair, in input order. Returns (results, seconds in the database calls)."""
    cfg = json.dumps(M.canonical_config(config))              # the matcher's own canonical configuration (review-only mode)
    rows = [(p["pair_id"], p["a_ewkt"], p["b_ewkt"], p["a_height_m"], p["b_height_m"], p["a_confidence"], p["b_confidence"]) for p in pairs]
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SELECT set_config('pe.synthetic_eval_cfg', %s, true)", (cfg,))     # the configuration, bound once
        t0 = time.perf_counter()
        got = execute_values(cur, """
            SELECT v.pair_id, twin_match_evaluate(ST_GeomFromEWKT(v.a), ST_GeomFromEWKT(v.b), current_setting('pe.synthetic_eval_cfg')::jsonb,
                                                  v.ha::double precision, v.hb::double precision, v.ca::double precision, v.cb::double precision)
              FROM (VALUES %s) AS v(pair_id, a, b, ha, hb, ca, cb)""", rows, page_size=500, fetch=True)
        seconds = time.perf_counter() - t0
        raw.rollback()
    finally:
        raw.close()
    by_id = dict(got)
    keep = ("comparable", "not_comparable_reason", "rule", "score", "band", "iou", "overlap_of_smaller", "centroid_distance_m", "hausdorff_m",
            "area_ratio", "height_agreement", "geometry_conflict", "a_geometry_ops", "b_geometry_ops")
    return [{"pair_id": p["pair_id"], **{k: by_id[p["pair_id"]].get(k) for k in keep}} for p in pairs], seconds


def metrics(pairs: list[dict], results: list[dict]) -> dict:
    conf = {t: {b: 0 for b in BANDS} for t in TRUTHS}
    for p, r in zip(pairs, results):
        conf[p["truth"]][r["band"]] += 1
    n = len(pairs)
    s, d, pa = conf["same"], conf["different"], conf["partial"]
    proposed = lambda row: row["auto_match_band"] + row["review_band"]   # noqa: E731
    out = {
        "pairs": n, "confusion_truth_by_band": conf,
        # what a reviewer is shown (automatic or review band), judged on the pairs with a yes/no truth
        "proposal": {"precision": wilson(proposed(s), proposed(s) + proposed(d)), "recall": wilson(proposed(s), sum(s.values())),
                     "false_positives_different_proposed": proposed(d), "false_negatives_same_not_proposed": sum(s.values()) - proposed(s),
                     "specificity": wilson(d["distinct_band"], sum(d.values()))},
        # what WOULD be matched without a reviewer if automatic matching were enabled (it is not)
        "automatic_band": {"precision": wilson(s["auto_match_band"], s["auto_match_band"] + d["auto_match_band"] + pa["auto_match_band"]),
                           "recall": wilson(s["auto_match_band"], sum(s.values())),
                           "would_be_false_matches": {"different": d["auto_match_band"], "partial": pa["auto_match_band"]}},
        "partial": {"surfaced_for_review": wilson(proposed(pa), sum(pa.values())), "left_as_distinct": pa["distinct_band"],
                    "in_automatic_band": pa["auto_match_band"]},
        "not_comparable": {"recognised": wilson(conf["not_comparable"]["not_comparable"], sum(conf["not_comparable"].values())),
                           "usable_pairs_reported_not_comparable": sum(conf[t]["not_comparable"] for t in ("same", "partial", "different"))},
        "review_queue": {
            "rate_current_mode_every_proposal_reviewed": round(sum(proposed(conf[t]) for t in TRUTHS) / n, 4) if n else None,
            "rate_if_automatic_band_were_enabled": round(sum(conf[t]["review_band"] for t in TRUTHS) / n, 4) if n else None,
            "ambiguous_or_unusable_rate": round(sum(conf[t]["not_comparable"] for t in TRUTHS) / n, 4) if n else None},
    }
    return out


def brief(m: dict) -> dict:
    return {"pairs": m["pairs"], "proposal_precision": m["proposal"]["precision"]["value"], "proposal_recall": m["proposal"]["recall"]["value"],
            "automatic_precision": m["automatic_band"]["precision"]["value"], "automatic_recall": m["automatic_band"]["recall"]["value"],
            "would_be_false_matches": sum(m["automatic_band"]["would_be_false_matches"].values()),
            "partial_surfaced": m["partial"]["surfaced_for_review"]["value"],
            "review_queue_rate": m["review_queue"]["rate_current_mode_every_proposal_reviewed"]}


def subset(pairs, results, pred):
    idx = [i for i, p in enumerate(pairs) if pred(p)]
    return [pairs[i] for i in idx], [results[i] for i in idx]


def results_sha(results: list[dict]) -> str:
    return hashlib.sha256(json.dumps(results, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def crs_check(engine) -> dict:
    """The generator's own projection formulas against the database's PROJ, on control points of every profile: the
    distance, in EPSG:32737, between a point and its image transformed out by the generator and back by PostGIS."""
    worst = {}
    with engine.connect() as c:
        for profile, p in G.PROFILES.items():
            e0, n0 = G.utm_forward(*p["origin"], G.METRIC_SRID)
            for srid in G.OTHER_CRS:
                err = 0.0
                for dx in (0, 4000, 16000):
                    for dy in (0, 4000, 16000):
                        x, y = G.to_srid(e0 + dx, n0 + dy, srid)
                        d = c.exec_driver_sql("SELECT ST_Distance(ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), %s), 32737), "
                                              "ST_SetSRID(ST_MakePoint(%s, %s), 32737))", (x, y, srid, e0 + dx, n0 + dy)).scalar()
                        err = max(err, float(d))
                worst[f"{profile}/EPSG:{srid}"] = round(err * 1000, 3)
        c.rollback()
    return {"what": "largest distance (millimetres, in EPSG:32737) between a control point and its image written in another CRS by "
                    "the generator's formulas and transformed back by PostGIS / PROJ; 9 control points per profile and CRS",
            "max_mm": worst, "note": "EPSG:4326 coordinates are written with 9 decimals (≈ 0.1 mm), projected ones with 3 (1 mm)"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=Path.home() / ".cache" / "pe-m5-2-synthetic", help="a SHORT path for the disposable cluster")
    ap.add_argument("--pairs-per-profile", type=int, default=600)
    ap.add_argument("--seed", type=int, default=G.DEFAULT_SEED)
    ap.add_argument("--sizes", default="200,600,2000,8000", help="pairs per profile of the scaling runs (comma-separated; '' to skip)")
    ap.add_argument("--other-seeds", default="5202,5203", help="further seeds evaluated for seed-to-seed variation ('' to skip)")
    a = ap.parse_args(argv)
    CM.require_own_checkout()
    out = CM.guard_out(a.out)
    work = CM.guard_out(a.work)
    doc: dict = {"what": "M5.2 WS1.b — the identity matcher on SYNTHETIC labelled pairs",
                 "label": "SYNTHETIC VALIDATION — not real-world matching accuracy; operational matching quality is NOT VERIFIED",
                 "score_kind": "rule_baseline_uncalibrated (a rule level, never a probability)",
                 "operating_mode": M.DEFAULT_CONFIG["operating_mode"], "method_id": M.METHOD_ID,
                 "matcher_config": M.canonical_config(), "matcher_config_sha256": M.config_sha256(M.canonical_config())}
    # ---- the dataset: written, and generated a second time to show it is reproducible ---------------------------------
    man = G.write(out / "dataset", a.pairs_per_profile, a.seed)
    again = G.serialise(G.generate(a.pairs_per_profile, a.seed))
    pairs = [json.loads(line) for line in (out / "dataset" / "pairs.jsonl").read_text().splitlines()]
    G.check_labels(pairs)
    doc["dataset"] = {"manifest": "dataset/manifest.json", "generator": man["generator"], "version": man["version"], "seed": man["seed"],
                      "pairs": man["pairs"], "sha256_pairs_jsonl": man["sha256_pairs_jsonl"],
                      "regenerated_sha256": hashlib.sha256(again).hexdigest(),
                      "reproducible": hashlib.sha256(again).hexdigest() == man["sha256_pairs_jsonl"],
                      "by_profile": {k: v["by_truth"] for k, v in man["by_profile"].items()}, "by_truth": man["by_truth"],
                      "by_scenario": man["by_scenario"], "by_condition": man["by_condition"]}
    cluster = CM.BenchCluster(work, SETTINGS).start()
    try:
        doc["environment"] = CM.environment(cluster)
        db = CM.new_database(cluster, "twin_synthetic")
        doc["environment"]["postgis"] = CM.postgis_versions(db)
        doc["environment"]["schema_version"] = MG.latest_version()
        ro = db.engine(db.model.readonly[0])                  # the read-only role: evaluation writes nothing
        doc["evaluated_as_role"] = db.model.readonly[0]
        doc["crs_check"] = crs_check(ro)
        # ---- default configuration ------------------------------------------------------------------------------------
        results, seconds = evaluate(ro, pairs, {})
        with open(out / "results.jsonl", "w") as f:
            for p, r in zip(pairs, results):
                f.write(json.dumps({"truth": p["truth"], "profile": p["profile"], "scenario": p["scenario"], **r}, sort_keys=True) + "\n")
        doc["overall"] = metrics(pairs, results)
        doc["by_profile"] = {k: metrics(*subset(pairs, results, lambda p, k=k: p["profile"] == k)) for k in G.PROFILES}
        doc["by_scenario"] = {}
        for sc in G.SCENARIOS:
            ps, rs = subset(pairs, results, lambda p, sc=sc: p["scenario"] == sc)
            bands = {b: sum(1 for r in rs if r["band"] == b) for b in BANDS}
            rules: dict = {}
            for r in rs:
                rules[r["rule"]] = rules.get(r["rule"], 0) + 1
            doc["by_scenario"][sc] = {"truth": G.TRUTH[sc], "pairs": len(ps), "bands": bands, "rules": dict(sorted(rules.items())),
                                      "by_profile": {k: {b: sum(1 for p, r in zip(ps, rs) if p["profile"] == k and r["band"] == b) for b in BANDS}
                                                     for k in G.PROFILES}}
        doc["by_condition"] = {}
        for tag in CONDITIONS:
            ps, rs = subset(pairs, results, lambda p, tag=tag: tag in p["conditions"])
            if ps:
                doc["by_condition"][tag] = {"pairs": len(ps), "confusion_truth_by_band": metrics(ps, rs)["confusion_truth_by_band"]}
        doc["by_source_pair"] = {}
        for key in sorted({"+".join(sorted((p["a_source"], p["b_source"]))) for p in pairs}):
            ps, rs = subset(pairs, results, lambda p, key=key: "+".join(sorted((p["a_source"], p["b_source"]))) == key)
            doc["by_source_pair"][key] = brief(metrics(ps, rs))
        doc["by_rule_and_truth"] = {}
        for p, r in zip(pairs, results):
            d = doc["by_rule_and_truth"].setdefault(r["rule"], {"score": r["score"], **{t: 0 for t in TRUTHS}})
            d[p["truth"]] += 1
        doc["by_rule_and_truth"] = dict(sorted(doc["by_rule_and_truth"].items()))
        doc["height_evidence"] = {k: {t: sum(1 for p, r in zip(pairs, results) if r["height_agreement"] == k and p["truth"] == t) for t in TRUTHS}
                                  for k in ("agree", "disagree", "not_available")}
        doc["geometry_handling"] = {}
        for p, r in zip(pairs, results):
            for op in sorted(set((r["a_geometry_ops"] or []) + (r["b_geometry_ops"] or []))) or ["none"]:
                key = "transformed" if op.startswith("transformed_from") else op
                doc["geometry_handling"][key] = doc["geometry_handling"].get(key, 0) + 1
        reasons: dict = {}
        for p, r in zip(pairs, results):
            if not r["comparable"]:
                reasons[r["not_comparable_reason"]] = reasons.get(r["not_comparable_reason"], 0) + 1
        doc["not_comparable_reasons"] = dict(sorted(reasons.items()))
        # ---- behaviour across simulated releases ----------------------------------------------------------------------
        rel = {}
        for sc in ("same_new_release", "same_changed_footprint", "different_replacement", "partial_merge_event", "partial_split_event"):
            ps, rs = subset(pairs, results, lambda p, sc=sc: p["scenario"] == sc)
            rel[sc] = {"pairs": len(ps), "truth": G.TRUTH[sc], "bands": {b: sum(1 for r in rs if r["band"] == b) for b in BANDS}}
        same_rel = rel["same_new_release"]
        doc["across_releases"] = {
            "what": "pairs whose two sides come from different simulated releases (r1 → r2)", "by_scenario": rel,
            "same_building_re_released_still_proposed": wilson(same_rel["bands"]["auto_match_band"] + same_rel["bands"]["review_band"], same_rel["pairs"]),
            "note": "a re-released record that is not proposed against its building would be registered as a NEW identity by a "
                    "policy that admits unmatched candidates: it bounds identity stability from above on this fixture"}
        # ---- determinism ----------------------------------------------------------------------------------------------
        sha = results_sha(results)
        second, _ = evaluate(ro, pairs, {})
        shuffled = list(reversed(pairs))
        third, _ = evaluate(ro, shuffled, {})
        db2 = CM.new_database(cluster, "twin_synthetic_2")
        ro2 = db2.engine(db2.model.readonly[0])
        fourth, _ = evaluate(ro2, pairs, {})
        ro2.dispose()
        doc["determinism"] = {"results_sha256": sha, "repeated_evaluation_identical": results_sha(second) == sha,
                              "independent_of_input_order": results_sha(list(reversed(third))) == sha,
                              "second_database_identical": results_sha(fourth) == sha}
        # ---- threshold sensitivity (EVALUATION ONLY: nothing is activated; automatic matching stays unavailable) ------
        sweeps = {}
        for name, values in SWEEPS.items():
            sweeps[name] = []
            for v in values:
                rs, _ = evaluate(ro, pairs, {name: v})
                sweeps[name].append({"value": v, "default": v == M.DEFAULT_CONFIG[name], **brief(metrics(pairs, rs))})
        doc["threshold_sensitivity"] = {"what": "one parameter changed at a time; every other parameter at its default; EVALUATION ONLY",
                                        "defaults": {k: M.DEFAULT_CONFIG[k] for k in SWEEPS}, "sweeps": sweeps}
        try:
            M.canonical_config({"operating_mode": "automatic"})
            doc["threshold_sensitivity"]["automatic_mode_available"] = True
        except ValueError as exc:
            doc["threshold_sensitivity"]["automatic_mode_available"] = False
            doc["threshold_sensitivity"]["automatic_mode_refusal"] = str(exc)
        # ---- seed-to-seed variation and dataset size ------------------------------------------------------------------
        doc["other_seeds"] = []
        for seed in [int(x) for x in a.other_seeds.split(",") if x.strip()]:
            ps = G.generate(a.pairs_per_profile, seed)
            G.check_labels(ps)
            rs, _ = evaluate(ro, ps, {})
            doc["other_seeds"].append({"seed": seed, "sha256_pairs_jsonl": hashlib.sha256(G.serialise(ps)).hexdigest(), **brief(metrics(ps, rs))})
        doc["scaling"] = []
        for size in [int(x) for x in a.sizes.split(",") if x.strip()]:
            t0 = time.perf_counter()
            ps = G.generate(size, a.seed)
            t_gen = time.perf_counter() - t0
            G.check_labels(ps)
            evaluate(ro, ps[:300], {})                        # warm-up
            runs = [evaluate(ro, ps, {}) for _ in range(3)]
            secs = sorted(s for _, s in runs)
            doc["scaling"].append({"pairs_per_profile": size, "pairs": len(ps), "generation_seconds": round(t_gen, 2),
                                   "evaluation_seconds_median_of_3": round(secs[1], 3), "evaluation_seconds_min_max": [round(secs[0], 3), round(secs[2], 3)],
                                   "pairs_per_second": round(len(ps) / secs[1], 1), "microseconds_per_pair": round(secs[1] / len(ps) * 1e6, 1),
                                   **brief(metrics(ps, runs[0][0]))})
        doc["timing_default_dataset"] = {"pairs": len(pairs), "seconds": round(seconds, 3), "pairs_per_second": round(len(pairs) / seconds, 1),
                                         "note": "one session, one statement per 500 pairs, geometry parsed from EWKT text on the way in"}
        ro.dispose()
    finally:
        cluster.stop()
    doc["status"] = {"synthetic_matching_validation": "MEASURED — see overall / by_profile",
                     "operational_matching_quality_on_real_data": "NOT VERIFIED — no approved, independently labelled real-world reference sample"}
    CM.write_json(out / "synthetic-matching.json", doc)
    print(json.dumps({"dataset": doc["dataset"]["sha256_pairs_jsonl"], "reproducible": doc["dataset"]["reproducible"],
                      "overall": brief(doc["overall"]), "by_profile": {k: brief(v) for k, v in doc["by_profile"].items()},
                      "confusion": doc["overall"]["confusion_truth_by_band"], "determinism": doc["determinism"],
                      "scaling": [{k: s[k] for k in ("pairs", "pairs_per_second")} for s in doc["scaling"]]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
