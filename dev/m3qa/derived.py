"""The M3 DERIVED-PRODUCTS area: products generated from the acquired inputs (corrected processing extents,
repaired catchment derivatives, the metric DEM and its slope, their STAC catalogue). It is separate from the
acquired-inputs data root (which stays source material) and has its own checksummed registry:

    $PE_M3_DERIVED_ROOT (default ~/.local/share/pe-m3-derived)/derived-manifest.json

Every product records its path, size, SHA-256, the exact inputs it was made from (path + SHA-256), the
parameters and the software versions. Regenerating a product replaces its record; the previous record is kept
in `history` so a change is never silent."""
from __future__ import annotations

import hashlib
import json
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

FORMAT = "pe-m3-derived-manifest/1"


def default_root() -> Path:
    return Path(os.environ.get("PE_M3_DERIVED_ROOT") or (Path.home() / ".local" / "share" / "pe-m3-derived"))


def sha256_file(path: Path, chunk: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def software() -> dict:
    from osgeo import gdal, osr
    import numpy
    return {"python": platform.python_version(), "gdal": gdal.__version__, "numpy": numpy.__version__,
            "proj": ".".join(map(str, (osr.GetPROJVersionMajor(), osr.GetPROJVersionMinor(), osr.GetPROJVersionMicro()))),
            "geos": _geos()}


def _geos() -> str:
    from osgeo import ogr
    try:
        return ogr.GetGEOSVersionMajor() and f"{ogr.GetGEOSVersionMajor()}.{ogr.GetGEOSVersionMinor()}.{ogr.GetGEOSVersionMicro()}"
    except AttributeError:
        return "unknown"


def load(root: Path) -> dict:
    p = root / "derived-manifest.json"
    if not p.exists():
        return {"format": FORMAT, "products": {}, "history": []}
    return json.loads(p.read_text())


def save(root: Path, doc: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / ".derived-manifest.json.tmp"
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, root / "derived-manifest.json")


def register(root: Path, product_id: str, files: List[Path], *, inputs: Dict[str, str], parameters: dict,
             description: str, kind: str, extra: dict = None) -> dict:
    """Record (or re-record) a product. `files` are inside `root`; `inputs` maps an input label/path to its SHA-256."""
    doc = load(root)
    rec = {"product_id": product_id, "kind": kind, "description": description,
           "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "files": {f.relative_to(root).as_posix(): {"bytes": f.stat().st_size, "sha256": sha256_file(f)} for f in sorted(files)},
           "inputs": dict(sorted(inputs.items())), "parameters": parameters, "software": software(), **(extra or {})}
    old = doc["products"].get(product_id)
    if old:
        doc["history"].append({"replaced_utc": rec["created_utc"], "record": old})
    doc["products"][product_id] = rec
    save(root, doc)
    return rec


def verify(root: Path, product_id: str) -> dict:
    """Existence, size and SHA-256 of every file of a registered product."""
    doc = load(root)
    rec = doc["products"].get(product_id)
    if not rec:
        return {"registered": False, "files": 0, "missing": [], "mismatched": []}
    missing, bad = [], []
    for rel, f in rec["files"].items():
        p = root / rel
        if not p.is_file():
            missing.append(rel)
        elif p.stat().st_size != f["bytes"] or sha256_file(p) != f["sha256"]:
            bad.append(rel)
    return {"registered": True, "files": len(rec["files"]), "missing": missing, "mismatched": bad, "record": rec}
