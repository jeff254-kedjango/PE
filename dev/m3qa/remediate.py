"""Remediation commands (M3 outstanding remediation). Each one writes ONLY to its own target area and records
what it did:

  build-extents       corrected processing extents + repaired catchments → DERIVED area (derived-manifest.json)
  fetch-licences      provider licence / documentation evidence → DATA ROOT licences/ (new files only)
  remediate-manifest  reviewed manifest corrections, original preserved, exact change record
  acquire-soilgrids   SoilGrids 2.0 native-lattice windows → DATA ROOT soil/soilgrids_2_native/ (originals untouched)
  build-slope         metric DEM + slope (DSM-derived) COGs and STAC items → DERIVED area
"""
from __future__ import annotations

import json
import time
from pathlib import Path


def _write_evidence(path, doc):
    if path is None:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")


def dispatch(command: str, root: Path, work: Path, droot: Path, evidence) -> int:
    t0 = time.monotonic()
    if command == "build-extents":
        from . import boundaries, extents, geo
        targets = boundaries.targets_only(root)
        res = extents.build_corrected(root, droot, targets)
        doc = {"command": command, "seconds": time.monotonic() - t0, "selection": {c: {k: len(v) for k, v in s.items()}
                                                                                    for c, s in res["selection"].items()},
               "repairs": res["repairs"], "rounding_repairs": res["rounding_repairs"], "per_county": res["meta"], "path": str(res["path"])}
    elif command == "fetch-licences":
        from . import licences
        doc = licences.fetch(root)
    elif command == "remediate-manifest":
        from . import manifest_fix
        doc = manifest_fix.apply(root)
    elif command == "acquire-soilgrids":
        from . import soil_native
        doc = soil_native.acquire(root, droot)
    elif command == "recrop-chirps":
        from . import chirps_recrop
        doc = chirps_recrop.recrop(root, droot)
    elif command == "verify-soilgrids":
        from . import soil_native
        doc = soil_native.verify_masks(root)
    elif command == "build-slope":
        from . import slope
        doc = slope.build(root, droot)
    else:
        raise SystemExit(f"unknown command {command}")
    doc["seconds"] = time.monotonic() - t0
    _write_evidence(evidence, doc)
    print(json.dumps({k: v for k, v in doc.items() if k in ("command", "seconds", "selection", "summary", "outputs", "status")},
                     indent=1, default=str))
    return 0 if doc.get("status", "OK") == "OK" else 1
