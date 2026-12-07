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


def run(data_root: Path, work_root: Path, out: Path, *, verify_hashes: bool = True, phases=None,
        derived_root: Path = None, approvals=None) -> int:
    from . import approvals as A, derived, slope
    out.mkdir(parents=True, exist_ok=True)
    derived_root = derived_root or derived.default_root()
    approvals = approvals or A.Approvals.load()
    report = Report()
    perf = {"phases": {}, "datasets": {}}
    t_all = time.monotonic()
    phases = set(phases or ("inventory", "boundaries", "rasters", "hydrology", "extents", "slope", "outputs"))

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

    # Phase chains are independent once the boundaries are loaded. The hydrology chain (HydroBASINS → HydroRIVERS →
    # associations → extents: Python-level feature loops that hold the GIL) runs in a FORKED child process; inventory,
    # rasters and slope run in threads of this process (hashlib / GDAL / numpy release the GIL). Each chain works on its
    # own clones of the shared geometries; PROJ objects are per thread (geo.py). The report is identical to a sequential
    # run: checks are keyed and sorted by id, sections by name, geometries come back as exact WKB.
    import concurrent.futures as cf
    b = phase("boundaries", boundaries.run, data_root, report)
    corrected = phase("extents_load", lambda: extents.load_corrected(derived_root))
    ebc = corrected[0] if corrected else None
    orig = phase("extents_original_load", geo.extents, data_root)
    original = {f["county"]: f["geom"] for f in orig[0]} if orig else {}

    def clone_targets():
        return {src: {c: g.Clone() for c, g in d.items()} for src, d in b["targets"].items()}

    def clone_ext(e):
        return {c: g.Clone() for c, g in e.items()}

    def chain_rasters():
        tg, ex_ = clone_targets(), clone_ext(ebc)
        rp, out = perf["datasets"], {}
        out["dem_glo30"] = phase("rasters_dem", rasters.dem, data_root, report, tg, ex_, rp)
        out["worldcover_2021"] = phase("rasters_worldcover", rasters.worldcover, data_root, report, tg, ex_, rp)
        out["soilgrids_2"] = phase("rasters_soilgrids_native", rasters.soilgrids_native, data_root, report, tg, ex_, rp, approvals)
        phase("rasters_soilgrids_wcs_historical", rasters.soilgrids_historical, data_root, report, tg, ex_, rp)
        out["chirps_v3_monthly"] = phase("rasters_chirps", rasters.chirps, data_root, report, tg, ex_, rp)
        report.sections["rasters"] = out
        return out

    def chain_hydro(rep=None, pf=None):
        rep = rep if rep is not None else report
        pf = pf if pf is not None else perf

        def ph(name, fn, *a_, **k_):
            t = time.monotonic()
            try:
                return fn(*a_, **k_)
            except Exception as exc:   # noqa: BLE001 — BLOCKED, never PASS
                rep.error(name, exc)
                rep.add(id=f"phase.{name}", requirement=f"{name} phase runs", threshold="runs", authority="PRODUCT",
                        measured=f"{type(exc).__name__}: {exc}", status="BLOCKED", dataset="all", scope=name, method="phase execution")
                return None
            finally:
                pf["phases"][name] = {"seconds": time.monotonic() - t, "peak_rss_mb": _rss_mb()}
        tg, ex_ = clone_targets(), clone_ext(ebc)
        h_ = ph("hydrobasins", hydrology.hydrobasins, data_root, rep, tg, ex_, work_root, pf["datasets"])
        hr_ = ex__ = None
        if h_:
            hr_ = ph("hydrorivers", hydrology.hydrorivers, data_root, rep, ex_, h_["basins"], h_["selection"], pf["datasets"], approvals)
            ph("catchment_associations", hydrology.associations, rep, tg, ex_, h_["basins"], h_["selection"], derived_root)
            rep.sections["hydrology"] = {"levels": h_["levels"], "ocha_sensitivity": h_["ocha_sensitivity"],
                                         "selection_counts": {c: {"geoboundaries_only": len(s["closure"]), "union_policy": len(s["union_closure"])}
                                                              for c, s in h_["selection"].items()},
                                         "rivers": {k: v for k, v in (hr_ or {}).items() if k != "reaches"}}
            if "extents" in phases:
                sel = {c: {"closure": s["union_closure"]} for c, s in h_["selection"].items()}
                ex__ = ph("extents", extents.validate_corrected, data_root, derived_root, rep, tg, h_["basins"], sel,
                          clone_ext(original), approvals)
        return h_, hr_, ex__

    def hydro_in_child():
        """The hydrology chain (the critical path: Python-level feature loops that hold the GIL) in a FORKED process.
        Geometries come back as WKB (exact), checks / sections / timings as plain data, and are merged unchanged."""
        from .report import Report as _R
        rep, pf = _R(), {"phases": {}, "datasets": {}}
        h_, hr_, ex__ = chain_hydro(rep, pf)
        wkb = lambda g: bytes(g.ExportToWkb())

        def pack(d):
            return None if d is None else {k: ({**v, "geom": wkb(v["geom"])} if isinstance(v, dict) and "geom" in v else v)
                                           for k, v in d.items()}
        out = {"checks": rep.checks, "sections": rep.sections, "errors": rep.errors, "perf": pf,
               "rss_mib": _rss_mb(), "h": None, "hr": None, "ex": None}
        if h_:
            out["h"] = {**h_, "basins": pack(h_["basins"])}
        if hr_:
            out["hr"] = {**hr_, "reaches": pack(hr_["reaches"])}
        if ex__:
            out["ex"] = {"extents": {c: wkb(g) for c, g in ex__["extents"].items()}, "props": ex__["props"]}
        return out

    def unpack_hydro(r):
        from osgeo import ogr as _ogr
        g = lambda b: _ogr.CreateGeometryFromWkb(b)

        def unpack(d):
            return None if d is None else {k: ({**v, "geom": g(v["geom"])} if isinstance(v, dict) and "geom" in v else v) for k, v in d.items()}
        for c in r["checks"]:
            report.add(**{k: getattr(c, k) for k in c.__dataclass_fields__})
        report.sections.update(r["sections"])
        report.errors.extend(r["errors"])
        perf["phases"].update(r["perf"]["phases"])
        perf["datasets"].update(r["perf"]["datasets"])
        perf["hydrology_process_peak_rss_mb"] = r["rss_mib"]
        h_ = {**r["h"], "basins": unpack(r["h"]["basins"])} if r["h"] else None
        hr_ = {**r["hr"], "reaches": unpack(r["hr"]["reaches"])} if r["hr"] else None
        ex__ = {"extents": {c: g(b) for c, b in r["ex"]["extents"].items()}, "props": r["ex"]["props"]} if r["ex"] else None
        return h_, hr_, ex__

    def chain_slope():
        man = json.loads((data_root / "manifest.json").read_text())
        return phase("slope", slope.checks, data_root, derived_root, report, clone_ext(ebc), man)

    hydro_proc = rx = None
    if b and ebc and "hydrology" in phases:     # fork first: no thread of this process is running yet
        import multiprocessing as mp
        ctx = mp.get_context("fork")
        rx, tx = ctx.Pipe(duplex=False)

        def _target():
            try:
                tx.send(("ok", hydro_in_child()))
            except BaseException as exc:   # noqa: BLE001 — reported as BLOCKED by the parent
                tx.send(("err", f"{type(exc).__name__}: {exc}"))
            finally:
                tx.close()
        hydro_proc = ctx.Process(target=_target, name="m3qa-hydrology")
        hydro_proc.start()
        tx.close()
    pool = cf.ThreadPoolExecutor(max_workers=3, thread_name_prefix="m3qa")
    f_inv = pool.submit(phase, "inventory", inventory.run, data_root, report, verify_hashes=verify_hashes) if "inventory" in phases else None
    f_r = pool.submit(chain_rasters) if b and ebc and "rasters" in phases else None
    f_s = pool.submit(chain_slope) if ebc and "slope" in phases else None
    inv = f_inv.result() if f_inv else None
    if inv:
        perf["datasets"]["inventory_hashing"] = {"files": inv["files"], "bytes": inv["hashed_bytes"],
                                                 "mb_per_s": inv["hashed_bytes"] / 1e6 / max(1e-9, perf["phases"]["inventory"]["seconds"])}
    rast = (f_r.result() if f_r else None) or {}
    sl = f_s.result() if f_s else None
    h = hr = ex = None
    if hydro_proc is not None:
        t_h = time.monotonic()
        try:
            st, payload = rx.recv()
            if st != "ok":
                raise RuntimeError(payload)
            h, hr, ex = unpack_hydro(payload)
        except Exception as exc:   # noqa: BLE001 — the whole chain is BLOCKED, never PASS
            report.error("hydrology_process", exc)
            report.add(id="phase.hydrology_process", requirement="hydrology chain runs", threshold="runs", authority="PRODUCT",
                       measured=f"{type(exc).__name__}: {exc}", status="BLOCKED", dataset="all", scope="hydrology", method="phase execution")
        perf["hydrology_wait_after_main_s"] = time.monotonic() - t_h
        hydro_proc.join()
        perf["hydrology_process_exitcode"] = hydro_proc.exitcode
    pool.shutdown()
    if sl is not None and not inv:
        sl = None
    report.apply_approvals(approvals)
    meta = {"tool": "dev/m3qa", "format": "pe-m3-acceptance/2", "data_root": "$PE_M3_DATA_ROOT", "derived_root": "$PE_M3_DERIVED_ROOT",
            "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "gdal": gdal.__version__, "proj": ".".join(map(str, (osr.GetPROJVersionMajor(), osr.GetPROJVersionMinor(),
                                                                  osr.GetPROJVersionMicro()))),
            "python": platform.python_version(), "hashes_verified": verify_hashes,
            "owner_decisions": {"file": approvals.path, "approved_ids": sorted(approvals.by_id)},
            "pixel_inclusion_rule": "pixel centre inside the zone polygon (GDAL ALL_TOUCHED=FALSE), in the raster CRS",
            "area_method": "EPSG:6933 equal-area; distances: exact geodesic (AEQD centred on each measured point)",
            "processing_extents": "corrected (derived area, ADR-0012 union policy, 2 km ground buffer); the EPSG:6933 artifact is superseded"}
    gates = render.gates(report)
    acct = render.accounting(report)
    meta["m3_decision"] = render.decision(gates, uncovered_not_passing=acct["not_passing_uncovered"])
    meta["check_accounting"] = acct
    meta["external_distribution"] = render.EXTERNAL_DISTRIBUTION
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
                        if c not in res["counties"]:
                            continue
                        worst = {zz: max(v["nodata_pct_county"][zz] if zz != "processing_extent" else v["nodata_pct_extent"]
                                         for v in res["counties"][c]["layers"].values()) for zz in rasters.ZONES}
                        z[c] = {k: {"coverage_pct": res["counties"][c]["coverage_pct"][k], "nodata_pct": worst[k]} for k in rasters.ZONES}
                    elif layer == "chirps_v3_monthly":
                        z[c] = {k: {"coverage_pct": res["coverage_pct"][c][k], "nodata_pct": res["worst_month_nodata_pct"][c][k]}
                                for k in rasters.ZONES}
                    else:
                        z[c] = {k: {"coverage_pct": v["coverage_pct"], "nodata_pct": v["nodata_pct"]} for k, v in res["counties"][c].items()}
                cov[layer] = {"zones": z}
            if sl:
                cov["slope_dsm_glo30"] = {"zones": {c: {"processing_extent": {"coverage_pct": 100.0 * (r["extent_pixels"] - r["extent_nodata_pixels"])
                                                                              / max(1, r["extent_pixels"]),
                                                                              "nodata_pct": 100.0 * r["extent_nodata_pixels"] / max(1, r["extent_pixels"])}}
                                                    for c, r in sl["per_county"].items()}}
            doc = bundle.build(data_root, derived_root, report, inv["manifest"], b, h, ex, cov, b["crosswalk"], gates, approvals, sl,
                               rivers=hr, metas=metas)
            doc["acceptance"] = {"decision": meta["m3_decision"], "gates": gates}
            (out / "ingest-bundle.json").write_text(json.dumps(doc, sort_keys=True, ensure_ascii=False) + "\n")
        phase("outputs", outputs)
    perf["total_seconds"] = time.monotonic() - t_all
    perf["peak_rss_mb"] = _rss_mb()
    perf["peak_rss_mb_children"] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024.0
    perf["peak_rss_mb_sum_upper_bound"] = perf["peak_rss_mb"] + perf["peak_rss_mb_children"]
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
        print(f"  {s['status']:<22} {g}")
    print(f"checks: {json.dumps(report.to_dict(meta)['summary'])}; {perf['total_seconds']:.0f} s; peak RSS {perf['peak_rss_mb']:.0f} MiB")
    print(render.accounting_line(acct))
    return 0 if meta["m3_decision"] in ("ACCEPTED", "ACCEPTED_WITH_LIMITATIONS") else 1


def _raster_metas(root: Path, manifest: dict) -> dict:
    out = {}
    for rel, rec in manifest["files"].items():
        if rec.get("dataset_id") in ("copernicus_dem_glo30_public", "esa_worldcover_2021_v200", "soilgrids_2_native",
                                     spec.CHIRPS_DATASET):
            m = rasters.raster_meta(root / rel)
            env = rasters.footprint_wgs84(root / rel).GetEnvelope()
            m["bbox_wgs84"] = [env[0], env[2], env[1], env[3]]
            m.pop("metadata", None)
            out[rel] = m
    return out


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
    ap.add_argument("command", choices=("validate", "build-extents", "fetch-licences", "remediate-manifest",
                                        "acquire-soilgrids", "build-slope", "recrop-chirps", "verify-soilgrids"))
    ap.add_argument("--data-root", type=Path, default=None)
    ap.add_argument("--work-root", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None, help="validate: output directory (outside the data root)")
    ap.add_argument("--derived-root", type=Path, default=None,
                    help="derived-products area (default $PE_M3_DERIVED_ROOT or ~/.local/share/pe-m3-derived)")
    ap.add_argument("--evidence", type=Path, default=None, help="remediation commands: where to write their evidence JSON")
    ap.add_argument("--skip-hashes", action="store_true", help="skip SHA-256 recomputation (reported as NOT VERIFIED)")
    a = ap.parse_args(argv)
    root = (a.data_root or default_root("PE_M3_DATA_ROOT", "pe-m3-inputs")).expanduser().resolve()
    work = (a.work_root or default_root("PE_M3_WORK_ROOT", "pe-m3-work")).expanduser().resolve()
    if not (root / "manifest.json").is_file():
        print(f"error: {root} has no manifest.json", file=sys.stderr)
        return 2
    from . import derived
    droot = (a.derived_root or derived.default_root()).expanduser().resolve()
    if droot == root or root in droot.parents:
        print("error: the derived area must not be inside the data root", file=sys.stderr)
        return 2
    if a.command != "validate":
        from . import remediate
        return remediate.dispatch(a.command, root, work, droot, a.evidence)
    if a.out is None:
        print("error: validate needs --out", file=sys.stderr)
        return 2
    out = a.out.expanduser().resolve()
    if out == root or root in out.parents:
        print("error: --out must not be inside the data root (the data root is read-only source material)", file=sys.stderr)
        return 2
    return run(root, work, out, verify_hashes=not a.skip_hashes, derived_root=droot)


if __name__ == "__main__":
    sys.exit(main())
