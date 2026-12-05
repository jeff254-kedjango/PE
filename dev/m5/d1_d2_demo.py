"""M7 — a small, bounded demonstration of Owner decisions D-1 and D-2 (approved 4 December 2026) as implemented by
twin migration 0015 and twin/identity: a handful of FIXTURE footprints are admitted and matched, and what the database
then holds is printed.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/m5/d1_d2_demo.py --out EVIDENCE_DIR [--work SHORT_DIR]

WHAT IT DOES (on a disposable PostgreSQL cluster made here and removed afterwards — never a developer's or a live one)
  1. builds two M4 runs from the invented acquisition of twin/tests/owner_decisions_support.py: Google, Microsoft and
     project-held footprints (release 1), and the same buildings again in a second release;
  2. imports release 1 LABELLED real_data — only so that the PRODUCTION rows migration 0015 installed (the D-1
     policies, the D-2 authorisation, the promoted matcher configuration) are what decides; no test policy is added;
  3. D-1: registers the run under those policies — one identity per qualifying footprint, one source is enough;
  4. imports and registers release 2 — repeated ingestion issues no second identity;
  5. D-2: runs the matcher with the operating configuration, stores the proposals, applies the unambiguous matches
     automatically and leaves the ambiguous ones in the review queue;
  6. D-1 §5.1 / correction: withdraws an incorrect footprint and reverses one automatic match — nothing is erased;
  7. prints the persisted results (JSON) and writes them to --out/d1-d2-demo.json.

WHAT IT IS NOT
  The footprints are ARTIFICIAL. Nothing printed here is a measurement of matching quality on real buildings — that
  is D-3, deferred by the Owner. Identifiers and timestamps are minted by the database and differ from run to run;
  the scenario names beside them, the outcomes, the scores and the counts do not.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as CM  # noqa: E402

from PE.twin import migrate as MG  # noqa: E402
from PE.twin.identity import lifecycle as L  # noqa: E402
from PE.twin.identity import matching as M  # noqa: E402
from PE.twin.identity import registration as R  # noqa: E402
from PE.twin.tests import owner_decisions_support as S  # noqa: E402

SETTINGS = {**CM.BENCH_SETTINGS, "shared_buffers": "128MB", "fsync": "off", "max_wal_size": "1GB"}      # nothing here measures durability
SCENARIOS = (("G_ONLY", "google", None), ("M_ONLY", "microsoft", None), ("P_ONLY", "project", None),
             ("GM", "google", ("google", "microsoft")), ("GP", "google", ("google", "project")),
             ("AMB", "google", None), ("AMB", "project", None), ("WRONG", "google", None), ("P_REPL", "project", None))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=Path.home() / ".cache" / "pe-m7-d1d2-demo", help="a SHORT path for the disposable cluster")
    a = ap.parse_args(argv)
    CM.require_own_checkout()
    out, work = CM.guard_out(a.out), CM.guard_out(a.work)
    doc: dict = {"what": "Owner decisions D-1 and D-2 (approved 4 December 2026) on a handful of FIXTURE footprints",
                 "label": "ARTIFICIAL fixture data in a disposable database — a demonstration of the software, NOT evidence of "
                          "matching quality on real buildings (D-3 is deferred)"}
    base = Path(tempfile.mkdtemp(prefix="m4-", dir=work))
    runs = {"base": base, "a": S.build_run(base, "a"), "b": S.build_run(base, "b", release=2)}
    for k in ("a", "b"):
        runs["manifest_" + k] = json.loads((Path(runs[k]) / "run-manifest.json").read_text())
    cluster = CM.BenchCluster(work, SETTINGS).start()
    try:
        db = CM.new_database(cluster, "twin_d1d2_demo")
        d = S.D(db, runs, "production")
        doc["schema_version"] = MG.latest_version()
        doc["decisions_on_record"] = {
            "admission_policies": [dict(zip(("policy", "sources", "statuses", "approval_ref", "approved_on"), r)) for r in d.rows(
                "SELECT policy_id || '/' || policy_version, source_ids, candidate_statuses, approval_ref, approved_at::date::text "
                "FROM identity_policy ORDER BY 1")],
            "matching_authorisation": [dict(zip(("validation_id", "matcher", "basis", "approval_ref", "measured"), r)) for r in d.rows(
                "SELECT validation_id, match_ruleset_id, basis, approval_ref, metrics ->> 'measured' FROM match_validation ORDER BY 1")]}
        with db.worker().connect() as c:
            doc["operating_matcher_configuration"] = M.operating_state(c.connection.cursor(), "production")
        d.import_run("a")
        name_of: dict = {}

        def alias(wsp_id):
            return None if wsp_id is None else f"{wsp_id}  ({name_of.get(wsp_id, 'other fixture building')})"

        # ---- D-1 ---------------------------------------------------------------------------------------------------
        reg1 = d.register()
        det = d.details(reg1)
        admitted = []
        for name, source, sources in SCENARIOS:
            cid = d.candidate(name, source, sources=sources)
            r = det[cid]
            label = name + ("" if sources else f"/{source}")
            if r.get("wsp_id"):
                name_of.setdefault(r["wsp_id"], label)
            refs = d.rows("""SELECT x.source_id, x.source_version, x.review_state FROM asset s JOIN asset_xref x USING (asset_uid)
                              WHERE s.wsp_id = :w ORDER BY 1""", w=r.get("wsp_id"))
            admitted.append({"scenario": label, "candidate_id": cid, "outcome": r["outcome"], "policy": r.get("policy"),
                             "wsp_id": r.get("wsp_id"), "reason": r.get("reason"),
                             "source_references": [dict(zip(("source_id", "source_release", "review_state"), x)) for x in refs]})
        doc["d1_registration_release_1"] = {"outcomes": reg1["outcomes"], "reasons": reg1["reasons"],
                                            "identities_created": reg1["identities_created"], "scenarios": admitted}
        again = d.register()
        doc["d1_repeat_of_the_same_registration"] = {"outcomes": again["outcomes"], "identities_created": again["identities_created"]}
        # ---- release 2 -----------------------------------------------------------------------------------------------
        d.import_run("b")
        reg2 = d.register(d.rid2)
        doc["d1_registration_release_2"] = {"outcomes": reg2["outcomes"], "identities_created": reg2["identities_created"],
                                            "note": "the same buildings again: the one identity created is the building release 1 "
                                                    "did not contain"}
        # ---- D-2 ---------------------------------------------------------------------------------------------------
        run = d.match(d.rid2)
        doc["d2_match_run"] = {k: run[k] for k in ("method_id", "config_sha256", "operating_mode", "evidence_scope", "configuration",
                                                   "score_kind", "candidate_asset", "asset_asset", "stored_by_kind_and_classification")}
        with db.api().connect() as c:
            ranked = M.ranked(c, d.rid2, limit=12)
        doc["d2_ranked_proposals_before_any_outcome"] = [
            {"classification": r["classification"], "uncertainty": r["uncertainty"], "score": r["score"], "score_kind": r["score_kind"],
             "rule": r["rule"], "band": r["band"], "relationship": r["relationship"], "candidate_id": r["candidate_id"],
             "established_identity": alias(r["b_wsp_id"]), "iou": round(r["features"].get("iou", 0.0), 4),
             "centroid_distance_m": round(r["features"].get("centroid_distance_m", 0.0), 3),
             "source_pair": [sorted({x["source_id"] for x in r["a_source_records"]}), sorted({x["source_id"] for x in r["b_source_records"]})],
             "source_releases": [sorted({x["source_release"] for x in r["a_source_records"]}),
                                 sorted({x["source_release"] for x in r["b_source_records"]})],
             "method_id": r["method_id"], "config_sha256": r["config_sha256"][:16] + "…"} for r in ranked]
        auto = d.auto_match(d.rid2)
        doc["d2_automatic_outcome"] = {
            "status": auto["status"], "operating_mode": auto["operating_mode"], "config_version": auto["config_version"],
            "authorisation": auto["authorisation"], "applied": auto["applied"], "refused": auto["refused"],
            "matched": [{"candidate_id": m["candidate_id"], "attached_to": alias(m["wsp_id"]), "score": m["score"], "rule": m["rule"],
                         "references_added": [(x["source_id"], x["source_release"]) for x in m["references_added"]]} for m in auto["matched"]]}
        doc["d2_left_for_review"] = [dict(zip(("classification", "band", "rule", "relationship", "uncertainty", "state", "candidate_id"), r))
                                     for r in d.rows("""
            SELECT c.classification, c.band, c.rule, c.relationship, c.uncertainty, v.state, c.candidate_id
              FROM v_match_proposal_classification c JOIN v_match_proposal_state v USING (proposal_uid)
             WHERE v.state = 'open' AND c.classification <> 'different' ORDER BY c.candidate_id""")]
        with db.api().connect() as c:
            rate = M.review_queue_rate(c, d.rid2)
        doc["d2_review_queue_rate_release_2"] = {"operating_mode": rate["operating_mode"], "total": rate["total"], "status": rate["status"]}
        # ---- corrections ---------------------------------------------------------------------------------------------
        wrong, repl = d.wsp(d.candidate("WRONG", "google")), d.wsp(d.candidate("P_REPL", "project"))
        w = db.worker()
        try:
            L.withdraw_incorrect_footprint(w, wrong, actor="agent:demo", kind="not_a_building", replacement_wsp_id=repl,
                                           reason="ARTIFICIAL: the outline is not a building; the building is the one beside it")
            g2 = d.candidate("G_ONLY", "google", d.rid2)
            rev = R.reverse_resolution(w, d.rid2, g2, actor="agent:demo", reason="ARTIFICIAL: the automatic match was wrong")
        finally:
            w.dispose()
        with db.api().connect() as c:
            hist, state = L.history(c, wrong), L.identity_state(c, wrong)
        doc["d1_incorrect_footprint_withdrawn"] = {
            "wsp_id": alias(wrong), "status_now": state["status"], "leads_to": [alias(x) for x in state["current"]],
            "still_on_the_issuance_ledger": d.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w", w=wrong) == 1,
            "admission_record_kept": d.scalar("SELECT count(*) FROM v_identity_admission WHERE wsp_id = :w", w=wrong) == 1,
            "geometry_versions_kept": d.scalar("SELECT count(*) FROM asset_geometry_version v JOIN asset s USING (asset_uid) "
                                               "WHERE s.wsp_id = :w", w=wrong),
            "source_references_kept": d.scalar("SELECT count(*) FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w", w=wrong),
            "lineage": [{"event": e["event_type"], "to": [alias(x) for x in e["to"]], "evidence": json.loads(e["evidence_ref"])} for e in hist]}
        doc["d2_automatic_match_reversed"] = {
            "candidate_id": g2, "was_attached_to": alias(rev["wsp_id"]), "outcome": rev["outcome"],
            "references_closed_not_deleted": rev["references_closed"], "candidate_resolved_now": d.wsp(g2, d.rid2),
            "resolution_row_kept": d.scalar("SELECT count(*) FROM identity_resolution WHERE candidate_id = :c", c=g2) == 1,
            "reversal": [dict(zip(("actor", "actor_kind", "reason"), r)) for r in d.rows(
                "SELECT actor, actor_kind, reason FROM identity_resolution_reversal WHERE candidate_id = :c", c=g2)]}
        with db.worker().connect() as c:
            doc["registry_integrity"] = R.registry_integrity(c)
        names = ("asset", "wsp_identity_ledger", "identity_admission", "identity_resolution", "identity_resolution_reversal",
                 "match_run", "match_proposal", "asset_lineage")
        doc["totals"] = dict(zip(names, d.rows("""
            SELECT (SELECT count(*) FROM asset), (SELECT count(*) FROM wsp_identity_ledger), (SELECT count(*) FROM identity_admission),
                   (SELECT count(*) FROM identity_resolution), (SELECT count(*) FROM identity_resolution_reversal),
                   (SELECT count(*) FROM match_run), (SELECT count(*) FROM match_proposal), (SELECT count(*) FROM asset_lineage)""")[0]))
        doc["totals"]["active_building_identities"] = d.scalar("SELECT count(*) FROM asset WHERE kind = 'building' AND status = 'active'")
    finally:
        cluster.stop()
        shutil.rmtree(base, ignore_errors=True)            # the two fixture M4 runs: rebuilt identically on every run
    CM.write_json(out / "d1-d2-demo.json", doc)
    print(json.dumps(doc, indent=1, default=str, ensure_ascii=False))
    ok = doc["registry_integrity"]["status"] == "PASS" and doc["d2_automatic_outcome"]["applied"] >= 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
