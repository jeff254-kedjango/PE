"""python3 -m flood <command> …   (from dev/, system Python + GDAL — as dev/m3qa and dev/rainfall)

  run       the screening run on the accepted M3 derived products (and a validated rainfall bundle, if given):
            python3 -m flood run --out DIR [--derived-root DIR] [--data-root DIR]
                                 [--rainfall-bundle BUNDLE.json --rainfall-root DIR] [--rain-month YYYY-MM] [--county NAME …]
  verify    every file of a run directory against its manifest:      python3 -m flood verify RUN_DIR
  csi       score a prediction against an observed extent on the SAME grid (refused otherwise):
            python3 -m flood csi --predicted P.tif --observed O.tif --op '<=' --value 5 --evidence synthetic_fixture

Nothing is downloaded. Exit status: 0 done, 1 refused / verification findings, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _county_boundaries(data_root: Path, names):
    """The operational county boundaries (geoBoundaries ADM1, the M3 baseline) — used only to MEASURE upstream context."""
    from m3qa import geo, spec as m3spec
    from . import pipeline
    b = geo.boundaries(data_root)["geoboundaries"]
    by_iso = {f["code"]: f["geom"] for f in b["features"]}
    out = {c: by_iso[m3spec.GEOBOUNDARIES_ISO[c]] for c in names if m3spec.GEOBOUNDARIES_ISO.get(c) in by_iso}
    arch = data_root / m3spec.GEOBOUNDARIES_ARCHIVE
    return out, {"path": f"m3-inputs:{m3spec.GEOBOUNDARIES_ARCHIVE}", "sha256": pipeline.sha256_file(arch),
                 "bytes": arch.stat().st_size, "role": "county_boundary_for_upstream_context_measurement",
                 "source_id": "m3.geoboundaries_ken_adm1", "catalogue_ref": "DS-ADM-001"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m flood", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", type=Path, help="output root (default $PE_M8_FLOOD_ROOT or ~/.local/share/pe-m8-flood)")
    r.add_argument("--derived-root", type=Path, help="M3 derived area (default $PE_M3_DERIVED_ROOT or ~/.local/share/pe-m3-derived)")
    r.add_argument("--data-root", type=Path, help="M3 acquired inputs: county boundaries, to measure upstream context only")
    r.add_argument("--rainfall-bundle", type=Path)
    r.add_argument("--rainfall-root", type=Path)
    r.add_argument("--rain-month")
    r.add_argument("--county", action="append")
    v = sub.add_parser("verify")
    v.add_argument("run_dir", type=Path)
    c = sub.add_parser("csi")
    c.add_argument("--predicted", type=Path, required=True)
    c.add_argument("--observed", type=Path, required=True)
    c.add_argument("--op", choices=("<=", ">=", "=="), required=True)
    c.add_argument("--value", type=float, required=True)
    c.add_argument("--evidence", choices=("synthetic_fixture", "independent_real"), required=True)
    c.add_argument("--observed-source", type=Path, help="JSON: source_id, event, event_date, mapping_method, licence, authorisation")
    c.add_argument("--run-bundle", type=Path, help="flood-bundle.json of the run being scored (independence check)")
    c.add_argument("--rule-approval", type=Path, help="JSON: decision_id, approved_by, approved_on, rule {op, value} — the Project "
                   "Owner's recorded approval of the binary-extent rule; without it a real comparison is EXPLORATORY (NOT VERIFIED)")
    a = ap.parse_args(argv)
    from . import pipeline, validation
    try:
        if a.command == "run":
            droot = a.derived_root or Path(os.environ.get("PE_M3_DERIVED_ROOT") or (Path.home() / ".local/share/pe-m3-derived"))
            bounds, binput = (None, None)
            if a.data_root:
                names = a.county or sorted(pipeline.load_m3(droot)["counties"])
                bounds, binput = _county_boundaries(a.data_root, names)
            out = pipeline.run(droot, a.out or pipeline.default_root(), rainfall_bundle=a.rainfall_bundle,
                               rainfall_root=a.rainfall_root, rain_month=a.rain_month, counties=a.county,
                               county_boundaries=bounds, county_boundary_input=binput,
                               log=lambda m: print(m, file=sys.stderr, flush=True))
            print(json.dumps(out, indent=1))
            return 0
        if a.command == "verify":
            out = pipeline.verify(a.run_dir)
            print(json.dumps(out, indent=1))
            return 0 if out["ok"] else 1
        score = validation.score_files(a.predicted, a.observed, rule={"op": a.op, "value": a.value})
        rec = validation.record(score, evidence_class=a.evidence,
                                observed_source=json.loads(a.observed_source.read_text()) if a.observed_source else None,
                                run_bundle=json.loads(a.run_bundle.read_text()) if a.run_bundle else None,
                                rule_approval=json.loads(a.rule_approval.read_text()) if a.rule_approval else None)
        print(json.dumps(rec, indent=1))
        return 0
    except (pipeline.Refused, validation.GridMismatch, validation.EvidenceRefused) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
