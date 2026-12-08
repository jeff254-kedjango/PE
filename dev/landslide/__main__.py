"""python3 -m landslide <command> …   (from dev/, system Python + GDAL — as dev/m3qa, dev/rainfall and dev/flood)

  baseline            what is ACTUALLY on disk for M9 (datasets, licences, checksums, slope registration, inventory search):
                      python3 -m landslide baseline [--data-root DIR] [--derived-root DIR] [--rainfall-root DIR …] [--search-root DIR …]
                                                    [--own DIR …] [--inspected PATH=FINDING …]
  run                 the screening run on the accepted M3 derived products (Nakuru first):
                      python3 -m landslide run [--out DIR] [--derived-root DIR] [--data-root DIR] [--county NAME …]
  verify              every file of a run directory against its manifest, and the bundle against the contract:
                      python3 -m landslide verify RUN_DIR
  auc                 ROC AUC of an index raster against a label raster on the SAME grid, or a sample file in the SAME CRS:
                      python3 -m landslide auc --index I.tif (--labels L.tif | --samples S.json) --evidence synthetic_fixture
                      [--inventory-source SRC.json --run-bundle landslide-bundle.json --fitted-on SHA256 … --protocol ID]
  validation-status   the record of the validation gate while no inventory exists (NOT VERIFIED — DATA-BLOCKED):
                      python3 -m landslide validation-status [--run-dir RUN_DIR] [--search-root DIR …] [--own DIR …]
                                                             [--inspected PATH=FINDING …]

Nothing is downloaded. Exit status: 0 done, 1 refused / verification findings, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HOME_SHARE = Path.home() / ".local" / "share"


def _derived_root(a) -> Path:
    return a.derived_root or Path(os.environ.get("PE_M3_DERIVED_ROOT") or (HOME_SHARE / "pe-m3-derived"))


def _data_root(a) -> Path:
    return a.data_root or Path(os.environ.get("PE_M3_DATA_ROOT") or (HOME_SHARE / "pe-m3-inputs"))


def _county_boundaries(data_root: Path, names):
    """The operational county boundaries (geoBoundaries ADM1, the M3 baseline) — used only to COUNT cells."""
    from m3qa import geo, spec as m3spec
    from . import pipeline
    b = geo.boundaries(data_root)["geoboundaries"]
    by_iso = {f["code"]: f["geom"] for f in b["features"]}
    out = {c: by_iso[m3spec.GEOBOUNDARIES_ISO[c]] for c in names if m3spec.GEOBOUNDARIES_ISO.get(c) in by_iso}
    arch = data_root / m3spec.GEOBOUNDARIES_ARCHIVE
    return out, {"path": f"m3-inputs:{m3spec.GEOBOUNDARIES_ARCHIVE}", "sha256": pipeline.sha256_file(arch),
                 "bytes": arch.stat().st_size, "role": "county_boundary_for_cell_counts_only",
                 "source_id": "m3.geoboundaries_ken_adm1", "catalogue_ref": "DS-ADM-001"}


def _inspected(items) -> dict:
    out = {}
    for item in items or []:
        path, sep, finding = item.partition("=")
        if not sep or not finding.strip():
            raise SystemExit("--inspected is PATH=FINDING: say what the inspected path was found to be")
        out[path] = finding.strip()
    return out


def _own_roots() -> list:
    from . import pipeline
    return [Path(__file__).resolve().parent, pipeline.default_root()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m landslide", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("baseline")
    b.add_argument("--data-root", type=Path)
    b.add_argument("--derived-root", type=Path)
    b.add_argument("--rainfall-root", type=Path, action="append")
    b.add_argument("--search-root", type=Path, action="append")
    b.add_argument("--own", type=Path, action="append", help="this work item's own artefacts (excluded from the inventory search)")
    b.add_argument("--inspected", action="append", metavar="PATH=FINDING",
                   help="a name match that was looked at and is not an inventory, with what it is (kept in the record)")
    r = sub.add_parser("run")
    r.add_argument("--out", type=Path, help="output root (default $PE_M9_LANDSLIDE_ROOT or ~/.local/share/pe-m9-landslide)")
    r.add_argument("--derived-root", type=Path, help="M3 derived area (default $PE_M3_DERIVED_ROOT or ~/.local/share/pe-m3-derived)")
    r.add_argument("--data-root", type=Path, help="M3 acquired inputs: county boundaries, to COUNT cells in / outside the county only")
    r.add_argument("--county", action="append")
    v = sub.add_parser("verify")
    v.add_argument("run_dir", type=Path)
    c = sub.add_parser("auc")
    c.add_argument("--index", type=Path, required=True)
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--labels", type=Path, help="label raster on the index grid: 1 landslide, 0 non-landslide, NoData unlabelled")
    g.add_argument("--samples", type=Path, help="JSON {crs, samples: [{x, y, label, event_date?}]} in the index raster's CRS")
    c.add_argument("--evidence", choices=("synthetic_fixture", "independent_real"), required=True)
    c.add_argument("--inventory-source", type=Path, help="JSON record of the inventory (validation.INVENTORY_FIELDS)")
    c.add_argument("--run-bundle", type=Path, help="landslide-bundle.json of the run being scored (independence check)")
    c.add_argument("--fitted-on", action="append", help="SHA-256 of a dataset the scored quantity was trained / calibrated on")
    c.add_argument("--protocol", help="NAMES a validation protocol; formal only if registered in validation.APPROVED_PROTOCOLS (empty)")
    s = sub.add_parser("validation-status")
    s.add_argument("--run-dir", type=Path)
    s.add_argument("--search-root", type=Path, action="append")
    s.add_argument("--own", type=Path, action="append")
    s.add_argument("--inspected", action="append", metavar="PATH=FINDING")
    a = ap.parse_args(argv)
    from . import baseline, pipeline, validation
    try:
        if a.command == "baseline":
            rain = a.rainfall_root or [Path(os.environ.get("PE_RAINFALL_DATA_ROOT") or (HOME_SHARE / "pe-rainfall"))]
            search = a.search_root or [Path.home()]
            out = baseline.baseline(_data_root(a), _derived_root(a), rain, search, _own_roots() + list(a.own or []),
                                    _inspected(a.inspected))
            print(json.dumps(out, indent=1, ensure_ascii=False))
            return 0
        if a.command == "run":
            droot = _derived_root(a)
            bounds, binput, protected = None, None, [Path(os.environ.get("PE_M8_FLOOD_ROOT") or (HOME_SHARE / "pe-m8-flood")),
                                                      Path(os.environ.get("PE_M3_DATA_ROOT") or (HOME_SHARE / "pe-m3-inputs"))]
            if a.data_root:
                names = a.county or sorted(pipeline.load_m3(droot)["counties"])
                bounds, binput = _county_boundaries(a.data_root, names)
                protected.append(a.data_root)
            out = pipeline.run(droot, a.out or pipeline.default_root(), counties=a.county, county_boundaries=bounds,
                               county_boundary_input=binput, protected_roots=protected,
                               log=lambda m: print(m, file=sys.stderr, flush=True))
            print(json.dumps(out, indent=1, ensure_ascii=False))
            return 0
        if a.command == "verify":
            out = pipeline.verify(a.run_dir)
            print(json.dumps(out, indent=1, ensure_ascii=False))
            return 0 if out["ok"] else 1
        if a.command == "validation-status":
            bundle = json.loads((a.run_dir / "landslide-bundle.json").read_text(encoding="utf-8")) if a.run_dir else None
            searched = baseline.inventory_search(a.search_root, _own_roots() + list(a.own or []),
                                                 inspected=_inspected(a.inspected)) if a.search_root else None
            if searched and searched["matches"]:
                print("REFUSED: the search found names that suggest a landslide inventory — inspect them and record what "
                      "they are before the gate is recorded as data-blocked:\n" + json.dumps(searched["matches"], indent=1),
                      file=sys.stderr)
                return 1
            print(json.dumps(validation.data_blocked_record(bundle, searched), indent=1, ensure_ascii=False))
            return 0
        score = validation.score_rasters(a.index, a.labels) if a.labels else validation.score_samples(a.index, a.samples)
        rec = validation.record(score, evidence_class=a.evidence,
                                inventory_source=json.loads(a.inventory_source.read_text()) if a.inventory_source else None,
                                run_bundle=json.loads(a.run_bundle.read_text()) if a.run_bundle else None,
                                fitted_on=a.fitted_on if a.fitted_on is not None else ([] if a.evidence == "independent_real" else None),
                                protocol_id=a.protocol)
        print(json.dumps(rec, indent=1, ensure_ascii=False))
        return 0
    except (pipeline.Refused, validation.GridMismatch, validation.EvidenceRefused) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
