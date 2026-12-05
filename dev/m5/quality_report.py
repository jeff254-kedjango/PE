"""M5.1b — identity quality and stability: what can be measured today, and what cannot.

    PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=<directory in which this checkout is importable as PE>
    $PY dev/m5/quality_report.py --out .ci-work/m5-1b/evidence

The PROPOSED targets (05 §6.2; owner-decisions D-2, D-3) are: cross-source merge precision ≥ 0.97, recall ≥ 0.90, at
least 500 labelled pairs per county from an independent reference, identity stability ≥ 0.99 across two consecutive
source releases. None is approved; no labelled pair exists; no second real source release exists. This script
therefore reports every target NOT VERIFIED with the reason — and, separately and labelled as such, exercises the
measurement code on ARTIFICIAL runs so that it is known to work when the evidence exists. Nothing artificial is
ever reported as a quality result.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.twin.identity import importer as I  # noqa: E402
from PE.twin.identity import measure  # noqa: E402
from PE.twin.inventory.config import Params  # noqa: E402
from PE.twin.tests.identity_support import build_m4_run  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    X.require_own_checkout()
    out = X.guard_out(a.out)
    work = Path(tempfile.mkdtemp(prefix="m5q"))
    cluster = X.BenchCluster(out / "pg", settings={"fsync": "off", "max_connections": "50"}).start()
    try:
        db = X.new_database(cluster, "twin_quality")
        run_a, raw, info = build_m4_run(work)
        raw2 = work / "raw2"
        shutil.copytree(raw, raw2)
        man = raw2 / "m4-acquisition-manifest.json"
        doc = json.loads(man.read_text())
        for f in doc["files"]:
            if f["source"] == "microsoft":
                f["source_url"] = f["source_url"].replace("/2026-11-12/", "/2026-12-24/")
        man.write_text(json.dumps(doc, indent=2))
        run_c, _, _ = build_m4_run(work, out="out-c", raw=raw2, info=info, params=Params(match_centroid_m=1.0))
        eng = db.worker()
        quiet = I.Options(log=lambda m: None)
        rid_a = I.import_run(eng, run_a, evidence_class="artificial_test_fixture", options=quiet)["processing_run_id"]
        rid_c = I.import_run(eng, run_c, evidence_class="artificial_test_fixture", options=quiet)["processing_run_id"]
        with eng.connect() as c:
            continuity = measure.run_continuity(c, rid_a, rid_c)
            quality = measure.match_quality(c, "no-such-label-set")
            labels = c.connection.cursor()
            labels.execute("SELECT (SELECT count(*) FROM match_label_set), (SELECT count(*) FROM match_label), "
                           "(SELECT count(*) FROM match_validation), (SELECT count(*) FROM identity_policy)")
            n_sets, n_labels, n_val, n_pol = labels.fetchone()
        eng.dispose()
        t = measure.PROPOSED_TARGETS
        why_labels = ("no labelled pair exists (match_label is empty in every database; the labelling campaign is owner decision D-3, "
                      "DEFERRED to the post-engineering evaluation phase)")
        report = {
            "what": "identity quality and stability: targets, their status, and the state of the measurement tooling",
            "targets_status": "PROPOSED — provisional quality targets, not approved (05 §6.2). D-2 (approved 4 December 2026) authorised "
                              "automatic matching without adopting them; their measurement is D-3 (deferred). Not lowered, not adopted here.",
            "targets": [
                {"target": "cross-source merge precision", "proposed": f">= {t['auto_merge_precision']}", "result": "NOT VERIFIED", "reason": why_labels},
                {"target": "cross-source merge recall", "proposed": f">= {t['match_recall']}", "result": "NOT VERIFIED", "reason": why_labels},
                {"target": "labelled pairs per county for calibration", "proposed": f">= {t['labelled_pairs_per_county']}", "result": "NOT VERIFIED",
                 "reason": "0 labelled pairs exist for Nairobi, Nakuru and Mombasa"},
                {"target": "identity (wsp_id) stability across consecutive source releases", "proposed": f">= {t['identity_stability']}",
                 "result": "NOT VERIFIED",
                 "reason": "needs two consecutive real source releases and the persistent matching of M5.2; neither exists"},
            ],
            "consequence": "2026-12-04: automatic matching and single-source admission are AUTHORISED (D-1, D-2; migration 0015 "
                           "installs the policies and the authorisation — neither can be written by a runtime role). No MEASURED "
                           "validation exists: real-world precision and recall stay NOT VERIFIED until D-3",
            "database_state_checked_here": {"match_label_set": n_sets, "match_label": n_labels, "match_validation": n_val,
                                            "identity_policy": n_pol},
            "tooling_exercised_on_ARTIFICIAL_runs_only": {
                "note": "ARTIFICIAL TEST FIXTURE — these numbers show that the measurement code runs; they say nothing about real buildings",
                "match_quality_without_labels": {k: quality[k] for k in ("status", "reason", "targets_status")},
                "run_continuity_between_a_run_and_the_same_acquisition_under_a_new_microsoft_release": continuity,
            },
            "status": "NOT VERIFIED",
        }
        X.write_json(out / "identity-quality-and-stability.json", report)
        print("identity quality and stability: NOT VERIFIED (no labels, no second release); tooling exercised on artificial runs")
        return 0
    finally:
        cluster.stop()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
