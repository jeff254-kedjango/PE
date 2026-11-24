"""M3 environmental and geographic foundation — validation and acceptance.

    PYTHONPATH=dev python3 -m m3qa validate --out OUT_DIR [--data-root DIR] [--work-root DIR] [--skip-hashes]

Read-only against the data root (default $PE_M3_DATA_ROOT, else ~/.local/share/pe-m3-inputs) and the
work root (default $PE_M3_WORK_ROOT, else ~/.local/share/pe-m3-work). Writes into OUT_DIR only:

    acceptance.json        every check: requirement, threshold, authority, measured, status, evidence
    acceptance.md          the same, human-readable, with the M3 decision
    ingest-bundle.json     input of `python -m PE.twin.ingest_m3` (boundaries, extents, catchments, layers, coverage)
    stac/                  static STAC 1.0 catalogue of the raster files
    candidate_m3_processing_extents_level12_geodesic2km.geojson   proposed correction (not accepted)
    performance.json       runtimes, throughput, peak memory, disk

Exit status: 0 all mandatory gates pass; 1 at least one gate FAILS / is NOT VERIFIED / BLOCKED; 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from osgeo import gdal, osr

from . import boundaries, bundle, extents, geo, hydrology, inventory, rasters, render, spec
from .report import Report


def default_root(env: str, sub: str) -> Path:
    return Path(os.environ.get(env) or (Path.home() / ".local" / "share" / sub))


def _rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def run(data_root: Path, work_root: Path, out: Path, *, verify_hashes: bool = True, phases=None) -> int:
    out.mkdir(parents=True, exist_ok=True)
    report = Report()
    perf = {"phases": {}, "datasets": {}}
    t_all = time.monotonic()
    phases = set(phases or ("inventory", "boundaries", "rasters", "hydrology", "extents", "outputs"))

    def phase(name, fn, *a, **k):
        t = time.monotonic()
        try:
            return fn(*a, **k)
        except Exception as exc:   # noqa: BLE001 — a phase that cannot run is BLOCKED, never PASS
            report.error(name, exc)
            report.add(id=f"phase.{name}", requirement=f"{name} phase runs", threshold="runs", authority="PRODUCT",
                       measured=f"{type(exc).__name__}: {exc}", status="BLOCKED", dataset="all", scope=name,
                       method="phase execution")
            return None
        finally:
            perf["phases"][name] = {"seconds": time.monotonic() - t, "peak_rss_mb": _rss_mb()}

    inv = phase("inventory", inventory.run, data_root, report, verify_hashes=verify_hashes) if "inventory" in phases else None
    if inv:
        perf["datasets"]["inventory_hashing"] = {"files": inv["files"], "bytes": inv["hashed_bytes"],
                                                 "mb_per_s": inv["hashed_bytes"] / 1e6 / max(1e-9, perf["phases"]["inventory"]["seconds"])}
    b = phase("boundaries", boundaries.run, data_root, report)
    ext_feats = phase("extents_load", geo.extents, data_root)
    ebc = {f["county"]: f["geom"] for f in ext_feats[0]} if ext_feats else None
    rast = {}
    if b and ebc and "rasters" in phases:
        rp = perf["datasets"]
        rast["dem_glo30"] = phase("rasters_dem", rasters.dem, data_root, report, b["targets"], ebc, rp)
        rast["worldcover_2021"] = phase("rasters_worldcover", rasters.worldcover, data_root, report, b["targets"], ebc, rp)
        rast["soilgrids_2"] = phase("rasters_soilgrids", rasters.soilgrids, data_root, report, b["targets"], ebc, rp)
        rast["chirps_v3_monthly"] = phase("rasters_chirps", rasters.chirps, data_root, report, b["targets"], ebc, rp)
        report.sections["rasters"] = rast
    h = hr = ex = None
    if b and ebc and "hydrology" in phases:
        h = phase("hydrobasins", hydrology.hydrobasins, data_root, report, b["targets"], ebc, work_root, perf["datasets"])
        if h:
            hr = phase("hydrorivers", hydrology.hydrorivers, data_root, report, ebc, h["basins"], h["selection"], perf["datasets"])
            report.sections["hydrology"] = {"levels": h["levels"], "ocha_sensitivity": h["ocha_sensitivity"],
                                            "selection_counts": {c: len(s["closure"]) for c, s in h["selection"].items()},
                                            "rivers": hr}
    if b and h and "extents" in phases:
        ex = phase("extents", extents.run, data_root, report, b["targets"], h["basins"], h["selection"], out)
        if ex:
            report.sections["extents_buffer"] = {c: report.sections["extents"][c]["candidate_buffer_m"] for c in spec.COUNTIES}
            phase("candidate_coverage", _candidate_coverage, data_root, report, ex["candidate"])
    _slope_gap(report)
    meta = {"tool": "dev/m3qa", "format": "pe-m3-acceptance/1", "data_root": "$PE_M3_DATA_ROOT",
            "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "gdal": gdal.__version__, "proj": ".".join(map(str, (osr.GetPROJVersionMajor(), osr.GetPROJVersionMinor(),
                                                                  osr.GetPROJVersionMicro()))),
            "python": platform.python_version(), "hashes_verified": verify_hashes,
            "pixel_inclusion_rule": "pixel centre inside the zone polygon (GDAL ALL_TOUCHED=FALSE), in the raster CRS",
            "area_method": "EPSG:6933 equal-area; distances in a local azimuthal-equidistant CRS"}
    gates = render.gates(report)
    meta["m3_decision"] = render.decision(gates)
    meta["gates"] = gates
    if "outputs" in phases and inv and b and h and ex and rast:
        def outputs():
            metas = _raster_metas(data_root, inv["manifest"])
            report.sections["stac_items"] = bundle.stac(data_root, out / "stac", inv["manifest"], report, metas)
            cov = {}
            for layer, res in rast.items():
                if not res:
                    continue
                z = {}
                for c in spec.COUNTIES:
                    if layer == "soilgrids_2":
                        z[c] = {k: {"coverage_pct": v["coverage_pct"], "nodata_pct": v["nodata_pct"]}
                                for k, v in res["counties"][c]["depths"]["0-5cm"]["zones"].items()}
                    elif layer == "chirps_v3_monthly":
                        z[c] = {k: {"coverage_pct": res["coverage_pct"][c][k], "nodata_pct": res["worst_month_nodata_pct"][c][k]}
                                for k in rasters.ZONES}
                    else:
                        z[c] = {k: {"coverage_pct": v["coverage_pct"], "nodata_pct": v["nodata_pct"]} for k, v in res["counties"][c].items()}
                cov[layer] = {"zones": z}
            doc = bundle.build(data_root, report, inv["manifest"], b, h, ex, cov, b["crosswalk"])
            doc["acceptance"] = {"decision": meta["m3_decision"], "gates": gates}
            (out / "ingest-bundle.json").write_text(json.dumps(doc, sort_keys=True, ensure_ascii=False) + "\n")
        phase("outputs", outputs)
    perf["total_seconds"] = time.monotonic() - t_all
    perf["peak_rss_mb"] = _rss_mb()
    perf["output_bytes"] = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    perf["temporary_extraction_bytes"] = 0          # archives are read via /vsizip/, nothing is extracted
    perf["gdal_warnings_suppressed"] = geo.WARNINGS["count"]
    perf["environment"] = {"cpu": _cpu(), "logical_cpus": os.cpu_count(), "mem_total_gib": _mem_gib(),
                           "gdal": gdal.__version__, "proj": meta["proj"], "python": platform.python_version(),
                           "kernel": platform.release()}
    (out / "performance.json").write_text(json.dumps(perf, indent=2, sort_keys=True) + "\n")
    report.write(out / "acceptance.json", meta)
    (out / "acceptance.md").write_text(render.markdown(report, meta, perf))
    print(f"M3 decision: {meta['m3_decision']}")
    for g, s in gates.items():
        print(f"  {s:<22} {g}")
    print(f"checks: {json.dumps(report.to_dict(meta)['summary'])}; {perf['total_seconds']:.0f} s; peak RSS {perf['peak_rss_mb']:.0f} MiB")
    return 0 if meta["m3_decision"] == "ACCEPTED" else 1


def _raster_metas(root: Path, manifest: dict) -> dict:
    out = {}
    for rel, rec in manifest["files"].items():
        if rec.get("dataset_id") in ("copernicus_dem_glo30_public", "esa_worldcover_2021_v200", "soilgrids_2",
                                     "chirps_v3_monthly_m3_extent"):
            m = rasters.raster_meta(root / rel)
            env = rasters.footprint_wgs84(root / rel).GetEnvelope()
            m["bbox_wgs84"] = [env[0], env[2], env[1], env[3]]
            m.pop("metadata", None)
            out[rel] = m
    return out


def _candidate_coverage(root: Path, report: Report, candidates: dict) -> None:
    """Would the corrected (geodesic 2 km) extents still be covered by the acquired rasters?"""
    sets = {
        "copernicus_dem_glo30_public": sorted((root / spec.DATASETS["copernicus_dem_glo30_public"]["dir"]).glob("*.tif")),
        "esa_worldcover_2021_v200": sorted((root / spec.DATASETS["esa_worldcover_2021_v200"]["dir"]).glob("*.tif")),
        "chirps_v3_monthly_m3_extent": sorted((root / spec.DATASETS["chirps_v3_monthly_m3_extent"]["dir"]).glob("*.tif"))[:1],
    }
    meas = {}
    for ds, files in sets.items():
        fps = [rasters.footprint_wgs84(f) for f in files]
        meas[ds] = {c: rasters.coverage_pct(g, fps) for c, g in candidates.items()}
    for c, g in candidates.items():
        f = sorted((root / spec.DATASETS["soilgrids_2"]["dir"] / spec.COUNTY_SLUG[c]).glob("*.tif"))[0]
        meas.setdefault("soilgrids_2", {})[c] = rasters.coverage_pct(g, [rasters.footprint_wgs84(f)])
    report.add(id="extents.candidate_raster_coverage", requirement="coverage of the CANDIDATE (geodesic 2 km) extents by the acquired rasters",
               threshold="reported (100 % means no re-acquisition needed)", authority="INFORMATIONAL (correction impact)",
               measured=meas, status="INFORMATIONAL", dataset="all rasters", scope="3 candidate extents",
               method="file footprints ∩ candidate extent, EPSG:6933")


def _slope_gap(report: Report) -> None:
    report.add(id="outputs.slope_derivatives", requirement="slope derivatives (07 M3 key output)", threshold="delivered",
               authority="APPROVED (07 M3 row: key outputs include slope derivatives)", measured="not produced",
               status="NOT_VERIFIED", dataset="copernicus_dem_glo30_public", scope="3 processing extents",
               method="none",
               note="Not produced in this QA/integration pass: derived rasters need the ADR-0005 storage decision (object storage / "
                    "COG location, OPEN) and must be computed from the DSM with the DSM caveat. Path: gdaldem slope on the "
                    "accepted DEM tiles per processing extent, in a metric CRS, published as COG + STAC item.")


def _cpu() -> str:
    try:
        return next(l.split(":", 1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines() if l.startswith("model name"))
    except (OSError, StopIteration):
        return platform.processor() or "unknown"


def _mem_gib() -> float:
    try:
        kb = next(int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemTotal"))
        return round(kb / 2**20, 2)
    except (OSError, StopIteration):
        return 0.0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m m3qa", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("validate",))
    ap.add_argument("--data-root", type=Path, default=None)
    ap.add_argument("--work-root", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--skip-hashes", action="store_true", help="skip SHA-256 recomputation (reported as NOT VERIFIED)")
    a = ap.parse_args(argv)
    root = (a.data_root or default_root("PE_M3_DATA_ROOT", "pe-m3-inputs")).expanduser().resolve()
    work = (a.work_root or default_root("PE_M3_WORK_ROOT", "pe-m3-work")).expanduser().resolve()
    out = a.out.expanduser().resolve()
    if not (root / "manifest.json").is_file():
        print(f"error: {root} has no manifest.json", file=sys.stderr)
        return 2
    if out == root or root in out.parents:
        print("error: --out must not be inside the data root (the data root is read-only source material)", file=sys.stderr)
        return 2
    return run(root, work, out, verify_hashes=not a.skip_hashes)


if __name__ == "__main__":
    sys.exit(main())
