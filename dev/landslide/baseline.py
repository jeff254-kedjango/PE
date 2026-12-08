"""The ACTUAL data baseline of a host for M9, read from the disk and the registries — not from documentation.

    python3 -m landslide baseline [--data-root DIR] [--derived-root DIR] [--rainfall-root DIR …] [--search-root DIR …]

Reports, per dataset of the M3 source manifest: files, bytes, licence, provider, version, and whether every file is
present with the SHA-256 the manifest recorded; the M3 derived products (surface model, slope, extents, catchments)
against the derived manifest and the slope's STAC items; what a rainfall root holds per provider; and every file or
directory whose name suggests a landslide inventory under the search roots. Read-only: nothing is downloaded, written
or changed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Iterable, List, Optional

from m3qa import derived

INVENTORY_NAME = re.compile(r"landslide|coolr|lhasa|ndoc|global_landslide|(^|[^a-z])glc([^a-z]|$)|mass[_ -]?movement|"
                            r"slope[_ -]?failure|debris[_ -]?flow|rockfall", re.IGNORECASE)
PRUNE = {".git", "node_modules", "__pycache__", "site-packages", ".cache", ".ci-work", ".venv", "venv", ".npm", ".cargo",
         ".rustup", "snap", ".vscode-server", ".claude"}
DERIVED_PRODUCTS = ("m3_dem_glo30_dsm_epsg32737_30m", "m3_slope_dsm_glo30_epsg32737_30m",
                    "m3_processing_extents_level12_geodesic2km_v2", "m3_selected_catchments_level12_repaired")


def _digest(pairs: Iterable) -> str:
    h = hashlib.sha256()
    for rel, sha in sorted(pairs):
        h.update(f"{sha}  {rel}\n".encode())
    return h.hexdigest()


def source_datasets(data_root: Path) -> dict:
    mpath = Path(data_root) / "manifest.json"
    if not mpath.is_file():
        return {"manifest": None, "note": f"no M3 source manifest at {mpath}"}
    doc = json.loads(mpath.read_text())
    out = {"manifest": str(mpath), "manifest_sha256": derived.sha256_file(mpath), "updated_utc": doc.get("updated_utc"), "datasets": {}}
    by_ds: dict = {}
    for rel, rec in doc.get("files", {}).items():
        by_ds.setdefault(rec.get("dataset_id"), []).append((rel, rec))
    for ds, items in sorted(by_ds.items(), key=lambda kv: str(kv[0])):
        meta = doc.get("datasets", {}).get(ds, {})
        prov = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else {}
        missing, bad = [], []
        for rel, rec in items:
            p = Path(data_root) / rel
            if not p.is_file():
                missing.append(rel)
            elif derived.sha256_file(p) != rec.get("sha256"):
                bad.append(rel)
        acq = prov.get("acquisition") if isinstance(prov.get("acquisition"), dict) else {}
        out["datasets"][str(ds)] = {
            "files": len(items), "bytes": sum(int(r.get("bytes") or 0) for _, r in items),
            "licence": prov.get("licence") or meta.get("licence"), "provider": prov.get("provider") or meta.get("upstream_provider"),
            "source_versions": (prov.get("source_versions") or [])[:2], "status": meta.get("status"),
            "acquired_utc": [acq.get("first_verified_utc"), acq.get("last_verified_utc")],
            "missing": len(missing), "sha256_mismatch": len(bad), "all_files_match_manifest": not missing and not bad,
            "set_sha256": _digest((rel, rec.get("sha256")) for rel, rec in items)}
    return out


def derived_products(derived_root: Path) -> dict:
    root = Path(derived_root)
    out = {"manifest": str(root / "derived-manifest.json"), "products": {}}
    if not (root / "derived-manifest.json").is_file():
        out["note"] = "no M3 derived manifest"
        return out
    out["manifest_sha256"] = derived.sha256_file(root / "derived-manifest.json")
    for pid in DERIVED_PRODUCTS:
        v = derived.verify(root, pid)
        rec = v.get("record") or {}
        files = {}
        for rel, f in sorted((rec.get("files") or {}).items()):
            item = root / "stac" / pid / f"{Path(rel).stem}.json"
            stac = None
            if rel.endswith(".tif"):
                stac = item.is_file() and json.loads(item.read_text())["assets"]["data"].get("file:checksum") == "1220" + f["sha256"]
            files[rel] = {"bytes": f["bytes"], "sha256": f["sha256"], "stac_item_matches": stac}
        out["products"][pid] = {"registered": v["registered"], "files": files, "missing": v["missing"], "mismatched": v["mismatched"],
                                "created_utc": rec.get("created_utc"), "software": rec.get("software"),
                                "intact": bool(v["registered"] and not v["missing"] and not v["mismatched"]),
                                "parameters": {k: rec.get("parameters", {}).get(k) for k in
                                               ("dst_crs", "resolution_m", "resampling", "nodata", "algorithm", "surface", "buffer_m")
                                               if k in rec.get("parameters", {})}}
    return out


def rainfall_root(root: Path) -> dict:
    root = Path(root)
    out = {"root": str(root), "exists": root.is_dir(), "providers": {}}
    if not root.is_dir():
        return out
    man = root / "manifest.json"
    if man.is_file():
        doc = json.loads(man.read_text())
        out["manifest_datasets"] = {k: {"licence": v.get("licence"), "version": v.get("version")} for k, v in doc.get("datasets", {}).items()}
    for kind in ("source", "processed"):
        base = root / kind
        if not base.is_dir():
            continue
        for d in sorted(p for p in base.iterdir() if p.is_dir()):
            files = sorted(p for p in d.rglob("*") if p.is_file() and "_metadata" not in p.parts and "_provenance" not in p.parts)
            out["providers"].setdefault(d.name, {})[kind] = {"data_files": len(files), "bytes": sum(p.stat().st_size for p in files),
                                                             "first": files[0].name if files else None,
                                                             "last": files[-1].name if files else None}
    out["bundles"] = sorted(p.name for p in (root / "bundles").glob("*.json")) if (root / "bundles").is_dir() else []
    return out


def inventory_search(roots: List[Path], own: Optional[List[Path]] = None, limit: int = 500,
                     inspected: Optional[dict] = None) -> dict:
    """Files and directories whose NAME suggests a landslide inventory. `own`: this work item's own artefacts (the
    package, its outputs and evidence) — counted apart, they are not data. `inspected`: {path: what it was found to be}
    for name matches an engineer has LOOKED AT and found not to be an inventory — they stay in the record, with that
    finding, and are not searched below."""
    own = [Path(p).resolve() for p in (own or [])]
    seen = {Path(p).resolve(): str(note) for p, note in (inspected or {}).items()}
    found, looked_at, mine, scanned = [], [], 0, 0
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in PRUNE and not d.startswith("pytest-of-"))
            scanned += len(filenames)
            for name in sorted(dirnames + filenames):
                if not INVENTORY_NAME.search(name):
                    continue
                p = Path(dirpath) / name
                rp = p.resolve()
                if any(rp == o or o in rp.parents for o in own):
                    mine += 1
                    continue
                hit = next((o for o in seen if rp == o or o in rp.parents), None)
                if hit is not None:
                    if rp == hit:
                        looked_at.append({"path": str(p), "kind": "dir" if p.is_dir() else "file", "finding": seen[hit]})
                    continue
                if len(found) < limit:
                    found.append({"path": str(p), "kind": "dir" if p.is_dir() else "file",
                                  "bytes": p.stat().st_size if p.is_file() else None})
    return {"roots": [str(r) for r in roots], "pattern": INVENTORY_NAME.pattern, "pruned_directory_names": sorted(PRUNE),
            "files_scanned": scanned, "matches": found, "inspected_not_an_inventory": looked_at, "own_artefacts_excluded": mine,
            "note": "a match is a NAME match and is listed for inspection; no file was opened or used"}


def baseline(data_root: Path, derived_root: Path, rainfall_roots: List[Path], search_roots: List[Path],
             own: Optional[List[Path]] = None, inspected: Optional[dict] = None) -> dict:
    return {"format": "pe-landslide-baseline/1", "source": source_datasets(data_root), "derived": derived_products(derived_root),
            "rainfall": [rainfall_root(r) for r in rainfall_roots], "landslide_inventory_search": inventory_search(search_roots, own, inspected=inspected)}
