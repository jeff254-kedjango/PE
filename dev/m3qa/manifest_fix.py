"""Reviewed manifest corrections (Workstream A1–A3). The validator never edits the manifest; this command does,
under these rules:

  * before any change the current manifest is copied, byte-for-byte, to manifest-history/manifest.<sha256>.json
    (kept if already there) and its SHA-256 is recorded;
  * every file record an operation relies on is re-hashed first — a mismatch aborts without writing;
  * each operation is a JSON-pointer replacement with its old and new value, written to
    manifest-history/change-<utc>.json together with the before/after manifest SHA-256;
  * operations are idempotent (already-applied ones are reported, not repeated);
  * nothing is fabricated: values come from the files themselves, their acquisition records and the stored
    licence evidence (dev/m3qa/licences.py).

Operations:
  A1  HydroBASINS / HydroRIVERS dataset `items` ← their existing (hash-verified) file records;
      dataset-level provenance block for every dataset (provider, upstream, retrieval host, versions,
      licence reference, usage conditions, acquisition window, spatial / temporal metadata);
  A2  register the OCHA COD-AB archive (+ its acquisition metadata) as dataset `ocha_codab_ken`
      (role: boundary cross-check and processing-extent union input, ADR-0012);
  A3  Copernicus DEM file records: '10 arc-second' → '1 arc-second' (raster pixel size verified = 1/3600°),
      previous value kept in `source_version_correction`;
  A4  register the licence evidence files as dataset `licence_evidence`;
  B   register the native-lattice SoilGrids outputs as dataset `soilgrids_2_native` (only when the acquisition
      record is complete) and mark `soilgrids_2` as superseded (retained as historical input);
  C   mark the EPSG:6933 processing-extent artifact as superseded by the derived corrected product.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from . import derived, licences, spec

HISTORY = "manifest-history"
DEM_WRONG, DEM_RIGHT = "10 arc-second", "1 arc-second"


def _ptr(*keys) -> str:
    return "/" + "/".join(str(k).replace("~", "~0").replace("/", "~1") for k in keys)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Changes:
    def __init__(self, doc):
        self.doc, self.ops, self.skipped = doc, [], []

    def set(self, keys: List, value, reason: str):
        cur = self.doc
        for k in keys[:-1]:
            cur = cur.setdefault(k, {})
        old = cur.get(keys[-1], None) if isinstance(cur, dict) else None
        if old == value:
            self.skipped.append({"path": _ptr(*keys), "reason": "already applied"})
            return
        cur[keys[-1]] = copy.deepcopy(value)
        self.ops.append({"op": "replace" if old is not None else "add", "path": _ptr(*keys), "old": old, "new": value,
                         "reason": reason})


def _verify(root: Path, m: dict, rel: str) -> dict:
    r = m["files"][rel]
    p = root / rel
    if not p.is_file() or p.stat().st_size != r["bytes"] or derived.sha256_file(p) != r["sha256"]:
        raise RuntimeError(f"{rel}: file does not match its manifest record — refusing to change the manifest")
    return r


def _file_record(root: Path, rel: str, ds_id: str, url: str, version: str, validation: str, **extra) -> dict:
    p = root / rel
    return {"dataset_id": ds_id, "source_url": url, "source_version": version, "bytes": p.stat().st_size,
            "sha256": derived.sha256_file(p), "verified_utc": _now(), "validation": validation,
            "immutable_original": True, **extra}


def _provenance(root: Path, m: dict, ds_id: str, source_key: str) -> dict:
    recs = [r for r in m["files"].values() if r.get("dataset_id") == ds_id]
    t = licences.TERMS.get(source_key, {})
    hosts = sorted({re.sub(r"^(https?://[^/]+).*$", r"\1", r.get("source_url", "")) for r in recs if r.get("source_url")})
    out = {"provider": t.get("original_provider"), "licensor": t.get("licensor"), "retrieval_host": t.get("retrieval_host"),
           "dataset": t.get("dataset"), "source_versions": sorted({str(r.get("source_version")) for r in recs})[:12],
           "source_hosts": hosts, "licence": t.get("licence"), "licence_ref": f"{licences.INDEX}#{source_key}",
           "attribution": t.get("attribution"), "usage_conditions": t.get("conditions", []),
           "licence_limitations": t.get("limitations", []),
           "acquisition": {"files": len(recs), "first_verified_utc": min((r.get("verified_utc") for r in recs), default=None),
                           "last_verified_utc": max((r.get("verified_utc") for r in recs), default=None),
                           "logs": sorted(p.relative_to(root).as_posix() for p in (root / "logs").glob("*.log"))}}
    return out


SPATIAL = {
    "copernicus_dem_glo30_public": {"crs": "EPSG:4326 (horizontal), EGM2008 heights (m)", "pixel": "1 arc-second (1/3600°), point-registered",
                                    "kind": "Digital SURFACE Model (DSM)"},
    "esa_worldcover_2021_v200": {"crs": "EPSG:4326", "pixel": "1/12000° (≈10 m)", "temporal": "2021"},
    "soilgrids_2": {"crs": "Interrupted Goode Homolosine (WGS84; custom WKT, ISRIC 'EPSG:152160')", "pixel": "WCS request grid (resampled)"},
    "soilgrids_2_native": {"crs": "Interrupted Goode Homolosine (WGS84; custom WKT, ISRIC 'EPSG:152160')", "pixel": "250 m native lattice"},
    "geoboundaries_ken_adm1": {"crs": "EPSG:4326", "temporal": "boundaryYearRepresented 2020 (metadata)"},
    "ocha_codab_ken": {"crs": "EPSG:4326", "temporal": "geometry source date 2018-07-03; accuracy review 2025-01-28 (HDX)"},
    "hydrobasins_africa_v1c": {"crs": "EPSG:4326", "pixel": "derived from 15 arc-second HydroSHEDS"},
    "hydrorivers_africa_v10": {"crs": "EPSG:4326", "pixel": "derived from 15 arc-second HydroSHEDS"},
}


def apply(root: Path, *, dry_run: bool = False) -> dict:
    mp = root / "manifest.json"
    raw = mp.read_bytes()
    before = hashlib.sha256(raw).hexdigest()
    hist = root / HISTORY
    keep = hist / f"manifest.{before}.json"
    if not dry_run:
        hist.mkdir(exist_ok=True)
        if not keep.exists():
            shutil.copyfile(mp, keep)
        if derived.sha256_file(keep) != before:
            raise RuntimeError("the preserved manifest copy does not match the manifest")
    m = json.loads(raw)
    ch = Changes(m)
    D = m["datasets"]

    # A1 — hydrology items from their verified file records
    for ds_id, rel in (("hydrobasins_africa_v1c", spec.HYDROBASINS_ARCHIVE), ("hydrorivers_africa_v10", spec.HYDRORIVERS_ARCHIVE)):
        _verify(root, m, rel)
        ch.set(["datasets", ds_id, "items"], [rel], "dataset had no item relationship although its file record exists (A1)")

    # A3 — DEM resolution label (raster pixel size verified)
    from osgeo import gdal
    for rel, r in sorted(m["files"].items()):
        if r.get("dataset_id") != "copernicus_dem_glo30_public":
            continue
        _verify(root, m, rel)
        gt = gdal.Open(str(root / rel)).GetGeoTransform()
        if abs(gt[1] - spec.DEM["pixel"]) > 1e-15 or abs(-gt[5] - spec.DEM["pixel"]) > 1e-15:
            raise RuntimeError(f"{rel}: pixel size {gt[1]} is not the product's {spec.DEM['pixel']}°; label not corrected")
        old = r.get("source_version", "")
        if DEM_WRONG in old:
            ch.set(["files", rel, "source_version_correction"],
                   {"previous": old, "corrected_utc": _now(),
                    "reason": "GLO-30 is 1 arc-second (raster pixel 1/3600°; CDSE: 'GLO-30: 1.0\" (DGED)'); the '10' in the file name "
                              "is the AWS naming code, not arc-seconds",
                    "evidence": ["licences/copernicus_dem/cdse_cop_dem_collection.html", "licences/copernicus_dem/aws_copernicus_dem_readme.html"]},
                   "A3 provenance of the correction")
            ch.set(["files", rel, "source_version"], old.replace(DEM_WRONG, DEM_RIGHT), "A3 resolution label matches the raster")

    # A2 — OCHA COD-AB registration
    oc_meta = json.loads((root / spec.OCHA_METADATA).read_text())
    arch = root / spec.OCHA_ARCHIVE
    if derived.sha256_file(arch) != oc_meta["local_sha256"] or arch.stat().st_size != oc_meta["resource_size_bytes"]:
        raise RuntimeError("OCHA archive does not match its acquisition metadata — not registered")
    with zipfile.ZipFile(arch) as z:
        if z.testzip() is not None:
            raise RuntimeError("OCHA archive CRC error — not registered")
    for rel, url, ver, val in (
            (spec.OCHA_ARCHIVE, oc_meta["resource_url"],
             f"HDX cod-ab-ken; resource last modified {oc_meta['resource_last_modified']}; geometry source date "
             f"{oc_meta['original_boundary_source_date']}; accuracy review {oc_meta['boundary_accuracy_review']}",
             "zip CRC checks passed; SHA-256 equals source_metadata.json local_sha256; size equals HDX resource size"),
            (spec.OCHA_METADATA, "local acquisition record (written at download; not an upstream file)",
             "acquisition metadata of the OCHA archive", "JSON parses; describes the registered archive")):
        if rel not in m["files"]:
            ch.set(["files", rel], _file_record(root, rel, "ocha_codab_ken", url, ver, val), "A2 register the acquired OCHA input")
    ch.set(["datasets", "ocha_codab_ken", "items"], [spec.OCHA_ARCHIVE, spec.OCHA_METADATA], "A2")
    ch.set(["datasets", "ocha_codab_ken", "role"], "boundary cross-check and processing-extent union input (ADR-0012 interim policy); "
           "geoBoundaries stays the operational code baseline", "A2")

    # A4 — licence evidence
    idx = json.loads((root / licences.INDEX).read_text())
    items = [licences.INDEX]
    for rel, rec in sorted(idx["files"].items()):
        full = f"licences/{rel}"
        if derived.sha256_file(root / full) != rec["sha256"]:
            raise RuntimeError(f"{full}: does not match its evidence index")
        items.append(full)
        if full not in m["files"]:
            ch.set(["files", full], _file_record(root, full, "licence_evidence", rec["url"], f"retrieved {rec['retrieved_utc']}",
                                                 "SHA-256 equals the licence-evidence index"), "A4 licence evidence")
    if licences.INDEX not in m["files"] or m["files"][licences.INDEX]["sha256"] != derived.sha256_file(root / licences.INDEX):
        ch.set(["files", licences.INDEX], _file_record(root, licences.INDEX, "licence_evidence", "local index",
                                                       "pe-m3-licence-evidence/1", "JSON index of the stored evidence"), "A4")
    ch.set(["datasets", "licence_evidence", "items"], sorted(items), "A4")

    # B — native SoilGrids
    from . import soil_native
    rec_p = root / soil_native.RECORD
    sg = json.loads(rec_p.read_text()) if rec_p.exists() else None
    if sg and sg.get("status") == "OK":
        sitems = []
        for lay in sorted(sg["layers"].values(), key=lambda L: L["layer"]):
            ver = (f"SoilGrids 2.0 (Code_version {lay['source']['metadata'].get('Code_version')}, Outputs_version "
                   f"{lay['source']['metadata'].get('Outputs_version')}); native 250 m IGH lattice; {lay['layer']}")
            for o in lay["outputs"].values():
                p = root / o["path"]
                if derived.sha256_file(p) != o["sha256"]:
                    raise RuntimeError(f"{o['path']}: does not match its acquisition record")
                sitems.append(o["path"])
                if o["path"] not in m["files"]:
                    ch.set(["files", o["path"]], _file_record(
                        root, o["path"], "soilgrids_2_native", f"{lay['vrt_url']} (srcwin {o['src_window']})", ver,
                        "integer source-window copy, cell-for-cell identical to the source VRT window; geotransform on the "
                        "native lattice", source_vrt_sha256=lay["vrt_sha256"], source_vrt_http=lay["vrt_http"]),
                        "B register native-lattice SoilGrids output")
        prov = soil_native.RECORD
        if prov not in m["files"] or m["files"][prov]["sha256"] != derived.sha256_file(root / prov):
            ch.set(["files", prov], _file_record(root, prov, "soilgrids_2_native_provenance", "local acquisition record",
                                                 sg["format"], "acquisition record of the native-lattice outputs"), "B")
        ch.set(["datasets", "soilgrids_2_native", "items"], sorted(sitems), "B")
        ch.set(["datasets", "soilgrids_2_native_provenance", "items"], [prov], "B")
        ch.set(["datasets", "soilgrids_2_native", "acquisition_record"], prov, "B")
        ch.set(["datasets", "soilgrids_2", "status"],
               "SUPERSEDED by soilgrids_2_native — WCS subsets resampled off the native lattice; retained unchanged as historical input",
               "B keep originals distinguishable")

    # D — CHIRPS re-crop for the corrected extents (original crops retained unchanged)
    from . import chirps_recrop
    cr_p = root / chirps_recrop.RECORD
    cr = json.loads(cr_p.read_text()) if cr_p.exists() else None
    mf = m["files"]
    if cr and cr.get("status") == "OK":
        citems = []
        for cm in sorted(cr["months"].values(), key=lambda x: x["month"]):
            orig = cm["original_crop"]
            if derived.sha256_file(root / cm["path"]) != cm["sha256"]:
                raise RuntimeError(f"{cm['path']}: does not match its re-crop record")
            if mf[orig]["sha256"] != cm["original_crop_sha256"]:
                raise RuntimeError(f"{orig}: the original crop no longer matches the one the re-crop was verified against")
            _verify(root, m, orig)
            citems.append(cm["path"])
            if cm["path"] not in mf:
                c = copy.deepcopy(mf[orig]["chirps"])
                x0, y0, w, h = cm["source_window_px"]
                g = cm["geotransform"]
                c["extraction"] = {**c["extraction"], "source_window_px": cm["source_window_px"],
                                   "command": f"gdal_translate -of GTiff -ot Float32 -srcwin {x0} {y0} {w} {h} -a_nodata -9999 /vsicurl/<retrieval_url>",
                                   "output_bounds_wgs84": [g[0], g[3] + h * g[5], g[0] + w * g[1], g[3]],
                                   "processing_bounds_source": "union envelope of the three CORRECTED processing extents plus one cell",
                                   "recrop": {"previous_crop": orig, "previous_crop_sha256": cm["original_crop_sha256"],
                                              "previous_window_px": cm["previous_window_px"],
                                              "overlap_bit_identical": cm["overlap_bit_identical_to_original"], "record": chirps_recrop.RECORD}}
                c["cell_statistics"] = {"cells": cm["cells"], "cells_valid": cm["cells_valid"], "cells_nodata": cm["cells_nodata"]}
                ch.set(["files", cm["path"]], {
                    "dataset_id": chirps_recrop.NEW_DS, "source_url": cm["retrieval_url"],
                    "source_version": f"CHIRPS v3.0 monthly final {cm['month']}; re-cropped to the corrected M3 processing extents",
                    "bytes": (root / cm["path"]).stat().st_size, "sha256": cm["sha256"], "verified_utc": _now(),
                    "validation": f"GDAL: GTiff Float32 {w}x{h}, EPSG:4326, source-grid geotransform, NoData -9999; overlap with "
                                  f"{orig} bit-identical; remote size equals the mirror-published size",
                    "derived_subset": True, "immutable_original": True, "chirps": c}, "D register the CHIRPS re-crop")
        ch.set(["datasets", chirps_recrop.NEW_DS, "items"], citems, "D")
        ch.set(["datasets", chirps_recrop.NEW_DS, "recrop_record"], chirps_recrop.RECORD, "D")
        for k in ("citation", "crs", "licence", "licence_statement", "mirror_manifest", "nodata", "pixel_size_deg", "retrieval_provider",
                  "upstream_dataset", "upstream_provider"):
            if k in D[chirps_recrop.OLD_DS]:
                ch.set(["datasets", chirps_recrop.NEW_DS, k], D[chirps_recrop.OLD_DS][k], "D same release and provenance")
        cr_rel = chirps_recrop.RECORD
        if cr_rel not in mf or mf[cr_rel]["sha256"] != derived.sha256_file(root / cr_rel):
            ch.set(["files", cr_rel], _file_record(root, cr_rel, "chirps_v3_monthly_m3_extent_v2_provenance", "local re-crop record",
                                                   cr["format"], "re-crop record of the corrected CHIRPS crops"), "D")
        ch.set(["datasets", "chirps_v3_monthly_m3_extent_v2_provenance", "items"], [cr_rel], "D")
        ch.set(["datasets", chirps_recrop.OLD_DS, "status"],
               "SUPERSEDED by chirps_v3_monthly_m3_extent_v2 — cropped for the superseded extents (0.167 km² of the corrected Nakuru extent "
               "uncovered); retained unchanged as historical input", "D keep originals distinguishable")

    # E — SoilGrids provider-mask verification record
    mrel = soil_native.MASK_RECORD
    mr = json.loads((root / mrel).read_text()) if (root / mrel).exists() else None
    if mr and mr.get("status") == "OK":
        if mrel not in mf or mf[mrel]["sha256"] != derived.sha256_file(root / mrel):
            ch.set(["files", mrel], _file_record(root, mrel, "soilgrids_2_native_mask_verification", "local verification record",
                                                 mr["format"], "independent provider-mask verification of the native outputs"), "E")
        ch.set(["datasets", "soilgrids_2_native_mask_verification", "items"], [mrel], "E")

    # C — superseded extent artifact
    ch.set(["datasets", "m3_processing_extents_level12_buffer2km", "superseded_by"],
           {"product": spec.EXTENTS_PRODUCT, "area": "PE_M3_DERIVED_ROOT", "path": spec.DERIVED_EXTENTS,
            "reason": "built with Buffer(2000) in EPSG:6933 (equal-area): 1,733–2,307 m on the ground"}, "C")

    # A1 — dataset-level provenance for every registered dataset
    keys = {"chirps_v3_monthly_m3_extent": "chirps_v3_monthly_m3_extent", "chirps_v3_monthly_m3_extent_v2": "chirps_v3_monthly_m3_extent", "copernicus_dem_glo30_public": "copernicus_dem_glo30_public",
            "esa_worldcover_2021_v200": "esa_worldcover_2021_v200", "soilgrids_2": "soilgrids_2", "soilgrids_2_native": "soilgrids_2",
            "geoboundaries_ken_adm1": "geoboundaries_ken_adm1", "ocha_codab_ken": "ocha_codab_ken",
            "hydrobasins_africa_v1c": "hydrobasins_africa_v1c", "hydrorivers_africa_v10": "hydrorivers_africa_v10"}
    for ds_id, src in keys.items():
        if ds_id in D:
            prov = _provenance(root, m, ds_id, src)
            prov["spatial_temporal"] = SPATIAL.get(ds_id, {})
            cur = D[ds_id].get("provenance")
            if cur and {k: v for k, v in cur.items() if k != "acquisition"} == {k: v for k, v in prov.items() if k != "acquisition"}:
                continue
            ch.set(["datasets", ds_id, "provenance"], prov, "A1 dataset-level provenance and licence reference")
    D["m3_processing_extents_level12_buffer2km"].setdefault("provenance", None)
    if D["m3_processing_extents_level12_buffer2km"]["provenance"] is None:
        D["m3_processing_extents_level12_buffer2km"].pop("provenance")
        ch.set(["datasets", "m3_processing_extents_level12_buffer2km", "provenance"],
               {"provider": "derived in-house (acquisition stage)", "inputs": ["geoboundaries_ken_adm1", "hydrobasins_africa_v1c"],
                "licence": "inherits the licences of its inputs (HydroSHEDS custom licence)", "status": "superseded"}, "A1")

    out = {"command": "remediate-manifest", "manifest_sha256_before": before, "preserved_copy": keep.relative_to(root).as_posix(),
           "operations": ch.ops, "already_applied": len(ch.skipped), "soilgrids_native_registered": bool(sg and sg.get("status") == "OK")}
    if dry_run:
        out["dry_run"] = True
        out["summary"] = {"operations": len(ch.ops), "already_applied": len(ch.skipped)}
        return out
    if ch.ops:
        m["updated_utc"] = _now()
        tmp = mp.with_suffix(".json.part")
        tmp.write_text(json.dumps(m, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        os.replace(tmp, mp)
    out["manifest_sha256_after"] = derived.sha256_file(mp)
    out["summary"] = {"operations": len(ch.ops), "already_applied": len(ch.skipped)}
    rec = hist / f"change-{_now().replace(':', '')}.json"
    if ch.ops:
        rec.write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False, default=str) + "\n")
        out["change_record"] = rec.relative_to(root).as_posix()
    return out
