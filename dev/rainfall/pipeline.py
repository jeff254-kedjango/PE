"""Acquire → process → validate → bundle, for one provider at a time, over a range of months.

Data root (PE_RAINFALL_DATA_ROOT, default ~/.local/share/pe-rainfall) — separate from the accepted M3 data root, so
the M3 validator's inventory of that root is not changed:

  manifest.json                                   every file: bytes, SHA-256, source, provider, version, dates
  source/<dataset>/<provider file>                the provider's file, unchanged (immutable once recorded)
  source/<dataset>/_metadata/<file>.cmr.json      IMERG only: NASA CMR's public granule record (published size)
  processed/<dataset>/<key>-<version>.YYYY-MM.tif the processing-window crop (grid.crop)
  reports/<dataset>/validation-<start>_<end>.json validation report (pass / fail per check, measured values)
  bundles/rainfall-bundle-<sha12>.json            input of `python -m PE.twin.ingest_rainfall`

Re-running a command resumes: a month whose file is recorded with a matching size and SHA-256 is skipped.

Reproducibility: the same provider files give the same crops (byte for byte, for one GDAL build — recorded per crop) and
the same bundle: the bundle carries no wall-clock time, so its SHA-256 names its content and bundling twice writes one
file. The manifest keeps the times (retrieved, processed, validated); they are provenance, not content.

The validation gate: `validate` records its result in the manifest (`validations`) with the SHA-256 of every crop it
checked. A crop counts as VALIDATED only while a PASS record names its current SHA-256 (validated_crops) — a consumer
checks that, not the mere presence of a file.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import json
import os
import time
import urllib.error
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
from osgeo import gdal, ogr, osr

from . import fetch, grid
from .providers import PROVIDERS, Provider, check_range, months

gdal.UseExceptions()
MANIFEST_FORMAT = "pe-rainfall-manifest/1"
BUNDLE_FORMAT = "pe-rainfall-bundle/1"
METADATA_LIMIT = 64 * 1024
TOOL = "dev/rainfall"
# 1.1.0: published checksums verified; validation recorded in the manifest; reproducible bundle
# 1.2.0: the file's declared product version is checked and recorded; a resume is conditional on the server's validator
TOOL_VERSION = "1.2.0"
# The checksum algorithms NASA CMR (UMM-G) names that the standard library computes. A granule record with another
# algorithm is kept and reported as not verified — never treated as verified.
CHECKSUM_ALGORITHMS = {"MD5": "md5", "SHA-1": "sha1", "SHA-256": "sha256", "SHA-384": "sha384", "SHA-512": "sha512"}
# PROPOSED engineering thresholds (acceptance-criteria register RAIN-*); not owner-approved.
MAX_NODATA_IN_EXTENT_PCT = {"tamsat": 2.0, "imerg": 0.0}


def default_root() -> Path:
    return Path(os.environ.get("PE_RAINFALL_DATA_ROOT") or Path.home() / ".local" / "share" / "pe-rainfall")


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def month_key(y: int, m: int) -> str:
    return f"{y}-{m:02d}"


# ---- manifest -------------------------------------------------------------------------------------------------------
def load_manifest(root: Path) -> dict:
    path = root / "manifest.json"
    if not path.exists():
        return {"format": MANIFEST_FORMAT, "created_utc": utc_now(), "files": {}, "datasets": {}}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("format") != MANIFEST_FORMAT:
        raise RuntimeError(f"{path}: manifest format {doc.get('format')!r} is not {MANIFEST_FORMAT!r}")
    return doc


def save_manifest(root: Path, doc: dict) -> None:
    doc["updated_utc"] = utc_now()
    path = root / "manifest.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def recorded_ok(root: Path, manifest: dict, rel: str) -> bool:
    rec = manifest["files"].get(rel)
    path = root / rel
    return bool(rec) and path.is_file() and path.stat().st_size == rec["bytes"] and fetch.sha256_file(path) == rec["sha256"]


def source_rel(p: Provider, y: int, m: int) -> str:
    return f"source/{p.dataset_id}/{p.file_name(y, m)}"


def processed_rel(p: Provider, y: int, m: int) -> str:
    return f"processed/{p.dataset_id}/{p.key}-v{p.version.split()[0]}.{month_key(y, m)}.tif"


# ---- published size -------------------------------------------------------------------------------------------------
def published_size_tamsat(session: fetch.Session, url: str, timeout, retries: int = 4) -> int:
    """TAMSAT's server sends no Content-Length on HEAD: a one-byte ranged GET reads the total from Content-Range.
    Transient failures are retried like a download (fetch.backoff); a refusal is not."""
    last = None
    for attempt in range(1, retries + 1):
        try:
            with session.open(url, timeout, {"Range": "bytes=0-0"}) as r:
                r.read(2)
                if r.status == 206:
                    total = (r.headers.get("Content-Range") or "").rsplit("/", 1)[-1]
                else:
                    total = r.headers.get("Content-Length") or ""
            if not total.isdigit() or int(total) <= 0:
                raise fetch.Refused(f"{fetch.redact(url)}: no published size")
            return int(total)
        except fetch.Refused:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code not in fetch.RETRY_STATUS:
                raise fetch.FetchError(f"HTTP {exc.code} for {fetch.redact(url)}") from None
            last = f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            last = exc.__class__.__name__
        if attempt < retries:
            time.sleep(fetch.backoff(attempt))
    raise fetch.FetchError(f"{fetch.redact(url)}: published size unavailable after {retries} attempts ({last})")


def parse_cmr_granule(raw: bytes, expected_name: str, collection: str) -> dict:
    """NASA CMR's public record of one IMERG granule: exactly one granule, the expected file, its exact size."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise fetch.Refused(f"CMR granule record is not JSON ({exc.__class__.__name__})") from None
    items = doc.get("items") if isinstance(doc, dict) else None
    if not isinstance(items, list) or len(items) != 1:
        raise fetch.Refused(f"CMR returned {len(items) if isinstance(items, list) else 'no'} granules for {expected_name}, expected 1")
    umm = items[0].get("umm") or {}
    if umm.get("GranuleUR") != f"{collection}:{expected_name}":
        raise fetch.Refused(f"CMR granule {umm.get('GranuleUR')!r} is not {collection}:{expected_name}")
    info = ((umm.get("DataGranule") or {}).get("ArchiveAndDistributionInformation") or [{}])[0]
    if info.get("SizeUnit") != "MB" or not isinstance(info.get("Size"), (int, float)):
        raise fetch.Refused(f"CMR granule record has no usable size ({info!r:.120})")
    exact = info["Size"] * 1048576                    # CMR publishes MiB as a binary fraction: exact bytes
    if exact <= 0 or exact != int(exact):
        raise fetch.Refused(f"CMR size {info['Size']} MB is not a whole number of bytes")
    return {"granule_ur": umm["GranuleUR"], "bytes": int(exact), "checksum": info.get("Checksum")}


def file_digest(path: Path, algorithm: str) -> str:
    h = hashlib.new(algorithm, usedforsecurity=False)      # an integrity comparison with the provider's value, not a security control
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_published_checksum(path: Path, checksum) -> dict:
    """Compare a downloaded file with the checksum its provider published (the CMR granule record's `Checksum`:
    {"Value": hex, "Algorithm": name}). Returns {published, verified, detail}: verified is True (equal), False (the
    file is NOT the published one) or None (nothing published, or an algorithm this tool does not compute)."""
    if not isinstance(checksum, dict) or not checksum.get("Value") or not checksum.get("Algorithm"):
        return {"published": "not published", "verified": None, "detail": "the provider published no checksum for this file"}
    algorithm, value = str(checksum["Algorithm"]), str(checksum["Value"]).strip().lower()
    published = f"{algorithm}:{value}"
    name = CHECKSUM_ALGORITHMS.get(algorithm.upper())
    if name is None:
        return {"published": published, "verified": None, "detail": f"algorithm {algorithm!r} is not computed here: not verified"}
    got = file_digest(path, name)
    return {"published": published, "verified": got == value,
            "detail": "equal to the published checksum" if got == value else f"computed {algorithm}:{got}"}


def session_for(p: Provider, credentials=None) -> fetch.Session:
    creds = credentials if credentials is not None else (fetch.earthdata_credentials() if p.auth == "earthdata" else None)
    return fetch.Session(fetch.Policy(p.hosts), creds, fetch.EARTHDATA_HOST if p.auth == "earthdata" else None)


# ---- acquire --------------------------------------------------------------------------------------------------------
def acquire(p: Provider, start, end, root: Path, *, timeout=30, retries=6, session=None, sleep=None) -> dict:
    check_range(p, start, end)
    root.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(root)
    session = session or session_for(p)
    done, skipped, failed = [], [], {}
    for y, m in months(start, end):
        rel = source_rel(p, y, m)
        if recorded_ok(root, manifest, rel):
            skipped.append(month_key(y, m))
            continue
        url = p.url(y, m)
        try:
            meta: dict = {}
            if p.metadata_url(y, m):
                raw = fetch.fetch_small(session, p.metadata_url(y, m), METADATA_LIMIT, timeout=timeout)
                meta = parse_cmr_granule(raw, p.file_name(y, m), p.collection)
                size = meta["bytes"]
                mrel = f"source/{p.dataset_id}/_metadata/{p.file_name(y, m)}.cmr.json"
                (root / mrel).parent.mkdir(parents=True, exist_ok=True)
                (root / mrel).write_bytes(raw)
                manifest["files"][mrel] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "role": "granule_record",
                                           "dataset_id": p.dataset_id, "source_url": p.metadata_url(y, m), "retrieved_utc": utc_now()}
            else:
                size = published_size_tamsat(session, url, timeout, retries)
            kw = {"sleep": sleep} if sleep else {}
            got = fetch.download(session, url, root / rel, expected_size=size, limit=p.download_limit, timeout=timeout,
                                 retries=retries, **kw)
        except fetch.AuthRequired as exc:
            failed[month_key(y, m)] = f"BLOCKED: {exc}"
            break                                    # every later month needs the same credentials
        except (fetch.FetchError, OSError) as exc:
            failed[month_key(y, m)] = str(exc)
            continue
        published = check_published_checksum(root / rel, meta.get("checksum"))
        if published["verified"] is False:
            # Exactly the published size, but not the published content: not the provider's file. It is not kept.
            (root / rel).unlink(missing_ok=True)
            failed[month_key(y, m)] = (f"{p.file_name(y, m)}: content differs from the published checksum "
                                       f"{published['published']} ({published['detail']}); the file was not kept")
            continue
        manifest["files"][rel] = {"bytes": got["bytes"], "sha256": got["sha256"], "role": "provider_original",
                                  "dataset_id": p.dataset_id, "provider": p.key, "product": p.product, "version": p.version,
                                  "month": month_key(y, m), "source_url": url, "published_size": size,
                                  "published_size_source": "NASA CMR granule record" if meta else "Content-Range of the provider",
                                  "published_checksum": published["published"],
                                  "published_checksum_verified": published["verified"],
                                  "published_checksum_detail": published["detail"],
                                  "retrieved_utc": utc_now(), "attempts": got["attempts"], "resumed_from": got["resumed_from"],
                                  "resume_validated": got["resume_validated"],
                                  "immutable_original": True}
        save_manifest(root, manifest)
        done.append(month_key(y, m))
    manifest["datasets"].setdefault(p.dataset_id, {}).update({"provider": p.key, "title": p.title, "version": p.version,
                                                              "licence": p.licence, "citation": p.citation, "doi": p.doi})
    save_manifest(root, manifest)
    return {"provider": p.key, "downloaded": done, "already_present": skipped, "failed": failed}


# ---- processing extent ----------------------------------------------------------------------------------------------
def m3_extent(derived_root: Optional[Path] = None):
    """The union of the three corrected M3 processing extents (verified against the derived manifest) and its bounds."""
    from m3qa import derived, extents, spec
    droot = derived_root or derived.default_root()
    v = derived.verify(droot, spec.EXTENTS_PRODUCT)
    if not v["registered"] or v["missing"] or v["mismatched"]:
        raise RuntimeError(f"corrected M3 extents not verified in {droot}: {v}")
    ext, _ = extents.load_corrected(droot)
    union = None
    for g in ext.values():
        union = g.Clone() if union is None else union.Union(g)
    e = union.GetEnvelope()
    return union, (e[0], e[2], e[1], e[3]), {"source": f"{droot}/{spec.DERIVED_EXTENTS}", "counties": sorted(ext)}


def inside_mask(tif: Path, geom) -> np.ndarray:
    """Cells of `tif` whose centre lies inside `geom` (EPSG:4326)."""
    src = gdal.Open(str(tif))
    mem = gdal.GetDriverByName("MEM").Create("", src.RasterXSize, src.RasterYSize, 1, gdal.GDT_Byte)
    mem.SetGeoTransform(src.GetGeoTransform())
    mem.SetProjection(src.GetProjection())
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    vds = ogr.GetDriverByName("Memory").CreateDataSource("m")
    lyr = vds.CreateLayer("e", srs, ogr.wkbMultiPolygon)
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetGeometry(geom)
    lyr.CreateFeature(f)
    gdal.RasterizeLayer(mem, [1], lyr, burn_values=[1])
    return mem.GetRasterBand(1).ReadAsArray().astype(bool)


# ---- process --------------------------------------------------------------------------------------------------------
def process(p: Provider, start, end, root: Path, *, extent=None) -> dict:
    manifest = load_manifest(root)
    union, bounds, ext_info = extent or m3_extent()
    done, skipped, missing, failed = [], [], [], {}
    for y, m in months(start, end):
        src, out = source_rel(p, y, m), processed_rel(p, y, m)
        if src not in manifest["files"]:
            missing.append(month_key(y, m))
            continue
        rec = manifest["files"].get(out)
        if rec and rec.get("source_sha256") == manifest["files"][src]["sha256"] and recorded_ok(root, manifest, out):
            skipped.append(month_key(y, m))
            continue
        if not recorded_ok(root, manifest, src):
            failed[month_key(y, m)] = "source file missing or changed since it was recorded"
            continue
        try:
            facts = grid.crop(p, root / src, root / out, y, m, bounds)
        except grid.GridError as exc:
            (root / out).unlink(missing_ok=True)
            failed[month_key(y, m)] = str(exc)
            continue
        inside = inside_mask(root / out, union)
        arr = grid.read_band(root / out)
        nd_in = int(((arr == grid.NODATA) & inside).sum())
        manifest["files"][out] = {
            "bytes": (root / out).stat().st_size, "sha256": fetch.sha256_file(root / out), "role": "processed_crop",
            "dataset_id": p.dataset_id, "provider": p.key, "month": month_key(y, m), "source": src,
            "source_sha256": manifest["files"][src]["sha256"], "units": p.units, "quantity": p.quantity,
            "to_monthly_total_mm_factor": p.to_monthly_total_factor(y, m), "nodata": grid.NODATA,
            "crs": "EPSG:4326", "resolution_deg": p.resolution_deg, "period": list(grid.month_period(y, m)),
            "bounds_source": ext_info, "processing_bounds": list(bounds), "cells_inside_extent": int(inside.sum()),
            "nodata_cells_inside_extent": nd_in, "tool": f"{TOOL} {TOOL_VERSION}", "gdal_version": gdal.__version__,
            "method": "native-cell window (no resampling, reprojection, interpolation or unit conversion)",
            "processed_utc": utc_now(), **{k: facts[k] for k in ("window", "geotransform", "cells", "cells_nodata", "min",
                                                                 "max", "mean", "source_file_facts")}}
        save_manifest(root, manifest)
        done.append(month_key(y, m))
    return {"provider": p.key, "processed": done, "already_processed": skipped, "not_acquired": missing, "failed": failed}


# ---- validate -------------------------------------------------------------------------------------------------------
def _check(cid, requirement, threshold, measured, ok, note=""):
    return {"id": cid, "requirement": requirement, "threshold": threshold, "measured": measured,
            "status": "PASS" if ok else "FAIL", **({"note": note} if note else {})}


def validate(p: Provider, start, end, root: Path) -> dict:
    manifest = load_manifest(root)
    want = [month_key(y, m) for y, m in months(start, end)]
    crops = {r["month"]: (rel, r) for rel, r in manifest["files"].items()
             if r.get("role") == "processed_crop" and r.get("provider") == p.key and r.get("month") in want}
    srcs = {r["month"]: (rel, r) for rel, r in manifest["files"].items()
            if r.get("role") == "provider_original" and r.get("provider") == p.key and r.get("month") in want}
    checks = []
    miss = [k for k in want if k not in crops]
    checks.append(_check(f"{p.key}.months_complete", "every requested month acquired and processed exactly once",
                         "0 missing", {"requested": len(want), "processed": len(crops), "missing": miss[:24]}, not miss))
    bad_src = [k for k, (rel, r) in srcs.items() if r["bytes"] != r["published_size"] or not recorded_ok(root, manifest, rel)]
    checks.append(_check(f"{p.key}.source_integrity", "every provider file has exactly its published size and its recorded "
                         "SHA-256", "0 mismatched", {"files": len(srcs), "mismatched": bad_src[:24]}, not bad_src and len(srcs) == len(crops)))
    bad_crop = [k for k, (rel, r) in crops.items() if not recorded_ok(root, manifest, rel)
                or r["source_sha256"] != (srcs.get(k, (None, {}))[1].get("sha256"))]
    checks.append(_check(f"{p.key}.crop_integrity", "every crop has its recorded SHA-256 and derives from the recorded source",
                         "0 mismatched", {"mismatched": bad_crop[:24]}, not bad_crop))
    grids = {(tuple(r["window"]), tuple(round(v, 9) for v in r["geotransform"])) for _, r in crops.values()}
    lattice_ok = True
    for (_, gt) in grids:
        if abs(gt[1] - p.resolution_deg) > 1e-9 or abs(gt[5] + p.resolution_deg) > 1e-9:
            lattice_ok = False
    checks.append(_check(f"{p.key}.grid", f"EPSG:4326, {p.resolution_deg}° cells, one window for every month", "1 grid",
                         {"distinct_grids": len(grids)}, len(grids) == 1 and lattice_ok and
                         all(r["crs"] == "EPSG:4326" for _, r in crops.values())))
    out_of_range, nonfinite = [], []
    for k, (rel, r) in sorted(crops.items()):
        a = grid.read_band(root / rel)
        v = a[a != grid.NODATA]
        if not np.all(np.isfinite(v)):
            nonfinite.append(k)
        elif v.size and (float(v.min()) < 0 or float(v.max()) > p.plausible_max):
            out_of_range.append(k)
    checks.append(_check(f"{p.key}.values", f"every valid value finite and in [0, {p.plausible_max}] {p.units}",
                         "0 months outside", {"non_finite": nonfinite[:24], "out_of_range": out_of_range[:24]},
                         not (nonfinite or out_of_range)))
    worst = max(((100.0 * r["nodata_cells_inside_extent"] / max(1, r["cells_inside_extent"]), k)
                 for k, (_, r) in crops.items()), default=(0.0, None))
    lim = MAX_NODATA_IN_EXTENT_PCT[p.key]
    checks.append(_check(f"{p.key}.nodata_in_extent", "NoData cells inside the corrected M3 extents (per month)",
                         f"≤ {lim} % (PROPOSED)", {"worst_pct": round(worst[0], 4), "worst_month": worst[1]}, worst[0] <= lim,
                         "TAMSAT is NoData over the ocean by design: the Mombasa extent touches the coast"
                         if p.key == "tamsat" else ""))
    units = {r["units"] for _, r in crops.values()} | {r["source_file_facts"].get("unit") for _, r in crops.values()}
    checks.append(_check(f"{p.key}.units", f"every file declares {p.units!r}; no conversion applied", p.units,
                         sorted(str(u) for u in units), bool(crops) and units == {p.units}))
    report = {"provider": p.key, "dataset_id": p.dataset_id, "range": [want[0], want[-1]], "generated_utc": utc_now(),
              "tool": f"{TOOL} {TOOL_VERSION}", "checks": checks,
              "status": "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"}
    rel = f"reports/{p.dataset_id}/validation-{want[0]}_{want[-1]}.json"
    out = root / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    # The gate a consumer reads: which crops (by SHA-256) this run checked, and with what result. A later FAIL of
    # the same range replaces a PASS; a crop that is re-made has another SHA-256 and is no longer covered.
    manifest = load_manifest(root)
    manifest.setdefault("validations", {})[f"{p.dataset_id}:{want[0]}_{want[-1]}"] = {
        "dataset_id": p.dataset_id, "provider": p.key, "range": [want[0], want[-1]], "status": report["status"],
        "failing_checks": [c["id"] for c in checks if c["status"] != "PASS"], "report": rel,
        "report_sha256": fetch.sha256_file(out), "validated_utc": report["generated_utc"], "tool": report["tool"],
        "crops": {k: r["sha256"] for k, (_, r) in sorted(crops.items())}}
    save_manifest(root, manifest)
    return report


def validated_crops(manifest: dict, provider_key: str) -> dict:
    """month -> SHA-256 of the crops of `provider_key` that a PASS validation covers. A month that any FAIL
    validation also covers with the same crop is not validated: the stricter result wins."""
    passed, failed = {}, set()
    for v in (manifest.get("validations") or {}).values():
        if v.get("provider") != provider_key:
            continue
        for month, sha in (v.get("crops") or {}).items():
            if v.get("status") == "PASS":
                passed[(month, sha)] = True
            else:
                failed.add((month, sha))
    return {month: sha for (month, sha) in passed if (month, sha) not in failed}


# ---- bundle ---------------------------------------------------------------------------------------------------------
def body_sha256(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k != "bundle_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def bundle(requests: List[Tuple[Provider, Tuple[int, int], Tuple[int, int]]], root: Path) -> Tuple[Path, dict]:
    """A twin-ingestion bundle of validated layers. A provider whose validation FAILS is recorded with its failing
    checks and no raster asset (the ingester registers its provenance only).

    The bundle is a function of its content only — no wall-clock time is part of it — so bundling the same validated
    files again gives the same SHA-256 and the same file, and the twin recognises it as already ingested."""
    layers, assets, files = {}, [], {}
    for p, start, end in requests:
        rep = validate(p, start, end, root)
        rep = {k: v for k, v in rep.items() if k != "generated_utc"}        # when it was checked is in the manifest and the report
        manifest = load_manifest(root)
        want = {month_key(y, m) for y, m in months(start, end)}
        crops = sorted(((rel, r) for rel, r in manifest["files"].items()
                        if r.get("role") == "processed_crop" and r.get("provider") == p.key and r.get("month") in want),
                       key=lambda x: x[1]["month"])
        ok = rep["status"] == "PASS"
        layers[p.layer] = {
            "provider": p.key, "source_id": p.source_id, "dataset": p.dataset_id, "title": p.title, "producer": p.producer,
            "product": p.product, "version": p.version, "estimation_method": p.estimation_method, "gauge_use": p.gauge_use,
            "evidence_class": "satellite-derived estimate", "quantity": p.quantity, "units": p.units, "nodata": grid.NODATA,
            "resolution_deg": p.resolution_deg, "resolution_m": round(p.resolution_deg * 111_320.0, 1),
            "temporal_resolution": p.temporal_resolution, "crs": "EPSG:4326", "range": rep["range"], "validation": rep,
            "gate": rep["status"], "licence": p.licence, "licence_verified": p.licence_verified, "citation": p.citation,
            "doi": p.doi, "limitations": list(p.notes) + [
                "satellite-derived estimate, not a gauge measurement; not interchangeable with the other provider",
                "internal engineering use; external distribution pending legal review"],
            "inputs": [r["source"] for _, r in crops]}
        for rel, r in crops:
            src = manifest["files"][r["source"]]
            files[r["source"]] = {"sha256": src["sha256"], "bytes": src["bytes"]}
            files[rel] = {"sha256": r["sha256"], "bytes": r["bytes"]}
            if not ok:
                continue
            gt, (w, h) = r["geotransform"], r["window"][2:]
            assets.append({"layer": p.layer, "dataset": p.dataset_id, "area": "PE_RAINFALL_DATA_ROOT", "path": rel,
                           "sha256": r["sha256"], "bytes": r["bytes"], "crs": "EPSG:4326",
                           "bbox_wgs84": [gt[0], gt[3] + h * gt[5], gt[0] + w * gt[1], gt[3]], "period": r["period"],
                           "attributes": {k: r[k] for k in ("month", "units", "quantity", "to_monthly_total_mm_factor",
                                                            "nodata", "resolution_deg", "source", "source_sha256",
                                                            "min", "max", "mean", "cells", "cells_nodata")}
                                         | {"provider": p.key, "version": p.version}})
    doc = {"format": BUNDLE_FORMAT, "tool": f"{TOOL} {TOOL_VERSION}", "layers": layers,
           "files": files, "raster_assets": assets,
           "rule": "providers are separate layers: never merged, averaged or substituted for each other"}
    doc["bundle_sha256"] = body_sha256(doc)
    out = root / "bundles" / f"rainfall-bundle-{doc['bundle_sha256'][:12]}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out, doc


def provider(key: str) -> Provider:
    try:
        return PROVIDERS[key]
    except KeyError:
        raise ValueError(f"unknown provider {key!r}; supported: {', '.join(PROVIDERS)}") from None

