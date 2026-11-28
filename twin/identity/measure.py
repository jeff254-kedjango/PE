"""Measurement — never a verdict by itself. Two things M5.1 prepares and cannot yet prove:

  match quality (05 §6.2)   auto-merge precision ≥ 0.97, match recall ≥ 0.90, on ≥ 500 labelled pairs per county.
                            These thresholds are PROPOSED. `match_quality()` computes precision and recall from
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
    cur.execute("SELECT reference_class FROM match_label_set WHERE label_set_id = %s", (label_set_id,))
    row = cur.fetchone()
    if row is None:
        return {"label_set_id": label_set_id, "status": "NOT_VERIFIED", "reason": "no such label set",
                "targets": PROPOSED_TARGETS, "targets_status": "PROPOSED — not approved", "counties": []}
    cur.execute("""SELECT county_key, labelled_pairs, auto_band_pairs, auto_band_same, labelled_same,
                          labelled_pairs_not_evaluated_by_m4, auto_merge_precision, match_recall
                     FROM v_match_label_measure WHERE label_set_id = %s""", (label_set_id,))
    seen = {r[0]: r for r in cur.fetchall()}
    out, statuses = [], []
    independent = row[0] == "independent_reference"
    for c in counties:
        r = seen.get(c)
        n = int(r[1]) if r else 0
        rec = {"county_key": c, "labelled_pairs": n, "auto_band_pairs": int(r[2]) if r else 0,
               "auto_band_same": int(r[3]) if r else 0, "labelled_same": int(r[4]) if r else 0,
               "labelled_pairs_not_evaluated_by_m4": int(r[5]) if r else 0,
               "auto_merge_precision": r[6] if r else None, "match_recall": r[7] if r else None}
        if not independent:
            rec["status"], rec["reason"] = "NOT_VERIFIED", f"labels are {row[0]}, not an independent reference"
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
    return {"label_set_id": label_set_id, "reference_class": row[0], "status": overall, "targets": PROPOSED_TARGETS,
            "targets_status": "PROPOSED — not approved; a PASS here enables nothing by itself (match_validation is "
                              "written by a reviewed migration with the owner's approval reference)",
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
