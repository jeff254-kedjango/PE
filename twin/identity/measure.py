"""Measurement — never a verdict by itself. Two things M5.1 prepares and cannot yet prove:

  match quality (05 §6.2)   auto-merge precision ≥ 0.97, match recall ≥ 0.90, on ≥ 500 labelled pairs per county.
                            These thresholds are PROPOSED (provisional quality targets: Owner decision D-2 of
                            4 December 2026 authorised automatic matching and approved none of them). `match_quality()` computes precision and recall from
                            labels stored in match_label; it reports PASS / FAIL only for an independent
                            reference with enough pairs, and NOT_VERIFIED otherwise. No labels exist today.
  identity stability        ≥ 0.99 of wsp: identifiers unchanged across two consecutive source releases (PROPOSED).
                            `run_continuity()` measures three DIFFERENT things between two imported runs and
                            keeps them apart; none of them proves another:
                              source-record key stability   the same occurrence (release, file, locator) is in both
                              candidate continuity          a candidate with exactly the same member footprints
                              canonical wsp_id stability    an admitted asset of run A that run B's candidate
                                                            resolves to — needs the persistent matching of M5.2;
                                                            reported NOT_VERIFIED here
"""
from __future__ import annotations

from typing import Optional

# 05 §6.2 — PROPOSED, not approved. They are reported next to a measurement, never applied as a gate here.
PROPOSED_TARGETS = {"auto_merge_precision": 0.97, "match_recall": 0.90, "labelled_pairs_per_county": 500,
                    "identity_stability": 0.99}
COUNTIES = ("mombasa", "nairobi", "nakuru")


def match_quality(conn, label_set_id: str, counties: tuple = COUNTIES) -> dict:
    cur = conn.connection.cursor()
    cur.execute("SELECT reference_class, twin_match_label_set_evidence_class(label_set_id) FROM match_label_set "
                "WHERE label_set_id = %s", (label_set_id,))
    row = cur.fetchone()
    if row is None:
        return {"label_set_id": label_set_id, "status": "NOT_VERIFIED", "reason": "no such label set",
                "targets": PROPOSED_TARGETS, "targets_status": "PROPOSED — not approved", "counties": []}
    cur.execute("""SELECT county_key, labelled_pairs, auto_band_pairs, auto_band_same, labelled_same,
                          labelled_pairs_not_evaluated_by_m4, auto_merge_precision, match_recall
                     FROM v_match_label_measure WHERE label_set_id = %s""", (label_set_id,))
    seen = {r[0]: r for r in cur.fetchall()}
    out, statuses = [], []
    # What the set IS evidence of is the database's reading (twin 0017): a contributed set is never an independent
    # reference, whatever class its contributor declared or its column holds.
    independent = row[1] == "real_reference"
    for c in counties:
        r = seen.get(c)
        n = int(r[1]) if r else 0
        rec = {"county_key": c, "labelled_pairs": n, "auto_band_pairs": int(r[2]) if r else 0,
               "auto_band_same": int(r[3]) if r else 0, "labelled_same": int(r[4]) if r else 0,
               "labelled_pairs_not_evaluated_by_m4": int(r[5]) if r else 0,
               "auto_merge_precision": r[6] if r else None, "match_recall": r[7] if r else None}
        if not independent:
            rec["status"], rec["reason"] = "NOT_VERIFIED", f"labels are {row[0]} ({row[1]}), not an independent reference"
        elif n < PROPOSED_TARGETS["labelled_pairs_per_county"]:
            rec["status"], rec["reason"] = "NOT_VERIFIED", f"{n} labelled pairs (< {PROPOSED_TARGETS['labelled_pairs_per_county']})"
        elif rec["auto_merge_precision"] is None or rec["match_recall"] is None:
            rec["status"], rec["reason"] = "NOT_VERIFIED", "no pair in the automatic band, or no pair labelled 'same'"
        else:
            ok = (rec["auto_merge_precision"] >= PROPOSED_TARGETS["auto_merge_precision"]
                  and rec["match_recall"] >= PROPOSED_TARGETS["match_recall"])
            rec["status"], rec["reason"] = ("PASS" if ok else "FAIL"), "measured against the PROPOSED thresholds"
        statuses.append(rec["status"])
        out.append(rec)
    overall = "FAIL" if "FAIL" in statuses else ("PASS" if statuses and all(s == "PASS" for s in statuses) else "NOT_VERIFIED")
    return {"label_set_id": label_set_id, "reference_class": row[0], "evidence_class": row[1], "status": overall,
            "targets": PROPOSED_TARGETS,
            "targets_status": "PROPOSED — not approved (provisional quality targets); a PASS here enables nothing by itself "
                              "(a measured match_validation is written by a reviewed migration with the owner's approval "
                              "reference; the evaluation itself is D-3, deferred)",
            "counties": out}


def _ratio(a: int, b: int) -> Optional[float]:
    return None if not b else a / b


def run_continuity(conn, run_a: str, run_b: str) -> dict:
    """What two imported runs have in common, level by level (A is the earlier run)."""
    cur = conn.connection.cursor()
    cur.execute("SELECT processing_run_id, run_no FROM m4_run WHERE processing_run_id = ANY (%s)", ([run_a, run_b],))
    nos = dict(cur.fetchall())
    if run_a not in nos or run_b not in nos:
        raise LookupError("both runs must be imported")
    p = {"a": nos[run_a], "b": nos[run_b]}
    cur.execute("""SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM m4_source_occurrence y
                                WHERE y.run_no = %(b)s AND y.source_record_key = x.source_record_key))
                     FROM m4_source_occurrence x WHERE x.run_no = %(a)s""", p)
    occ_a, occ_both = cur.fetchone()
    cur.execute("""SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM m4_source_footprint y
                                WHERE y.run_no = %(b)s AND y.footprint_id = x.footprint_id AND y.geometry_sha256 = x.geometry_sha256))
                     FROM m4_source_footprint x WHERE x.run_no = %(a)s AND x.status = 'included'""", p)
    fp_a, fp_both = cur.fetchone()
    # candidate_id = run suffix + hash of the sorted member footprint ids: equal hash part ⇔ equal member set
    cur.execute("""SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM m4_candidate y
                                WHERE y.run_no = %(b)s AND split_part(y.candidate_id, ':', 3) = split_part(x.candidate_id, ':', 3)))
                     FROM m4_candidate x WHERE x.run_no = %(a)s""", p)
    cand_a, cand_both = cur.fetchone()
    cur.execute("""
        SELECT count(*),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM m4_candidate y WHERE y.run_no = %(b)s
                                               AND split_part(y.candidate_id, ':', 3) = split_part(a.candidate_id, ':', 3))),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM identity_admission b WHERE b.run_no = %(b)s
                                               AND split_part(b.candidate_id, ':', 3) = split_part(a.candidate_id, ':', 3)))
          FROM identity_admission a WHERE a.run_no = %(a)s""", p)
    adm_a, adm_same_members, adm_twice = cur.fetchone()
    return {
        "run_a": run_a, "run_b": run_b,
        "source_record_key_stability": {
            "occurrences_in_a": int(occ_a), "also_in_b": int(occ_both), "fraction": _ratio(occ_both, occ_a),
            "meaning": "same release, file content and locator in both runs; it changes whenever a file changes"},
        "footprint_content_continuity": {
            "included_footprints_in_a": int(fp_a), "same_id_and_geometry_in_b": int(fp_both), "fraction": _ratio(fp_both, fp_a),
            "meaning": "the source record's content-derived id and its normalised geometry are unchanged"},
        "candidate_continuity": {
            "candidates_in_a": int(cand_a), "same_member_set_in_b": int(cand_both), "fraction": _ratio(cand_both, cand_a),
            "meaning": "a candidate of B groups exactly the same footprints; the candidate ids still differ (run-scoped)"},
        "canonical_wsp_id_stability": {
            "admitted_assets_from_a": int(adm_a), "whose_member_set_reappears_in_b": int(adm_same_members),
            "admitted_again_from_b": int(adm_twice), "status": "NOT_VERIFIED",
            "target": PROPOSED_TARGETS["identity_stability"],
            "meaning": "a candidate of B is never given A's identifier by itself: resolving B's candidates to existing "
                       "assets is the persistent matching of M5.2, and two consecutive source releases do not exist yet"},
    }


def identity_stability(conn, run_a: str, run_b: str) -> dict:
    """Identity stability between two imported runs (M5.2): of the active building identities that were created
    from run A, how many does run B resolve to — by record identity or by a reviewer's 'same' — how many did run B
    give ANOTHER identity (a stability failure: the same content-derived footprint under two identities), and how
    many are still unresolved in B (held for review, or no longer in the source).

    It is a MEASUREMENT of what the registry recorded. It becomes a verdict on the PROPOSED 0.99 target (05 §6.2)
    only for two runs of real data over consecutive source releases whose matching policy is approved; in every
    other case — a fixture, a sample, the same release twice, an unapproved policy — the status is NOT_VERIFIED."""
    cur = conn.connection.cursor()
    cur.execute("SELECT processing_run_id, run_no, evidence_class FROM m4_run WHERE processing_run_id = ANY (%s)", ([run_a, run_b],))
    runs = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    if run_a not in runs or run_b not in runs:
        raise LookupError("both runs must be imported")
    p = {"a": runs[run_a][0], "b": runs[run_b][0]}
    cur.execute("""
        WITH mine AS (
            SELECT a.asset_uid FROM identity_admission a JOIN asset s ON s.asset_uid = a.asset_uid
             WHERE a.run_no = %(a)s AND s.kind = 'building' AND s.status = 'active'),
        same AS (
            SELECT DISTINCT m.asset_uid FROM mine m JOIN v_candidate_resolution v ON v.asset_uid = m.asset_uid AND v.run_no = %(b)s),
        other AS (       -- a footprint of the asset (same content-derived id) sits in a B candidate with another identity
            SELECT DISTINCT m.asset_uid FROM mine m
              JOIN identity_admission_member am ON am.asset_uid = m.asset_uid
              JOIN m4_candidate_member bm ON bm.run_no = %(b)s AND bm.footprint_id = am.footprint_id
              JOIN v_candidate_resolution v ON v.run_no = bm.run_no AND v.candidate_id = bm.candidate_id
             WHERE v.asset_uid IS NOT NULL AND v.asset_uid <> m.asset_uid)
        SELECT (SELECT count(*) FROM mine), (SELECT count(*) FROM same), (SELECT count(*) FROM other)""", p)
    total, same, other = (int(x) for x in cur.fetchone())
    cur.execute("""SELECT count(DISTINCT (sr.source_id, sr.source_release)) FILTER (WHERE o.run_no = %(a)s),
                          count(DISTINCT (sr.source_id, sr.source_release)) FILTER (WHERE o.run_no = %(b)s),
                          count(DISTINCT (sr.source_id, sr.source_release))
                     FROM m4_source_occurrence o JOIN source_record r ON r.source_record_key = o.source_record_key
                     JOIN source_file f ON f.file_no = r.file_no JOIN source_release sr ON sr.release_no = f.release_no
                    WHERE o.run_no IN (%(a)s, %(b)s)""", p)
    rel_a, rel_b, rel_all = cur.fetchone()
    classes = (runs[run_a][1], runs[run_b][1])
    # 2026-12-04: only a MEASURED validation counts. The rows migration 0015 wrote for Owner decision D-2 are an
    # authorisation of automatic matching (basis = owner_authorisation), not a measurement — D-3 is deferred.
    cur.execute("SELECT count(*) FROM match_validation WHERE scope = 'production' AND basis = 'measured_validation'")
    validated = cur.fetchone()[0] > 0
    reasons = []
    if run_a == run_b:
        reasons.append("the same run twice: two consecutive source releases are needed")
    elif rel_all == rel_a == rel_b:
        reasons.append("both runs read the same source release labels: two consecutive source releases are needed")
    if classes != ("real_data", "real_data"):
        reasons.append(f"evidence classes {classes[0]} / {classes[1]}: only real data over consecutive source releases can verify the target")
    if not validated:
        reasons.append("no measured matching validation exists (match_validation): automatic matching is authorised (D-2, "
                       "4 December 2026) but its thresholds are provisional and its real-world accuracy is not measured (D-3 deferred)")
    frac = same / total if total else None
    status = "NOT_VERIFIED" if reasons or frac is None else ("PASS" if frac >= PROPOSED_TARGETS["identity_stability"] and not other else "FAIL")
    return {"run_a": run_a, "run_b": run_b, "evidence_class": classes[0], "evidence_class_b": classes[1],
            "assets_of_run_a": total, "resolved_to_the_same_identity_in_run_b": same, "given_another_identity_in_run_b": other,
            "unresolved_in_run_b": total - same, "fraction_resolved_to_the_same_identity": frac,
            "target": PROPOSED_TARGETS["identity_stability"], "target_status": "PROPOSED (05 §6.2) — not approved",
            "status": status, "reason": "; ".join(reasons) or "measured against the PROPOSED target",
            "meaning": "unresolved includes identities whose new-release records wait in the review queue: a low "
                       "fraction before review is finished is the queue, not instability; `given_another_identity` is "
                       "the failure this measure exists to find"}
