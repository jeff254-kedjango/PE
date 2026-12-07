"""Readiness audit — per AOI, which stage of the real-data pipeline is ACTUALLY backed by artifacts?

Read-only. Every stage is decided from the files themselves, for the tracks the AOI's CONFIGURED
processing mode needs (scripts/aois.py: `processing_mode`, `tracks`, `gacos_required`):

  1 not-downloaded            no raw HyP3 pair for any required track
  2 downloaded-incomplete     a required track has no pairs, a pair lacks a product file, the
                              acquisition network is disconnected, or required GACOS grids are missing
  3 ready-for-mintpy          every required track: usable pairs (unwrapped phase, coherence, DEM,
                              incidence, water mask — non-empty GeoTIFFs), one connected network
  4 mintpy-outputs-available  a canonical MintPy run dir per required track, with velocity.h5,
                              timeseries.h5, the coherence product and the geometry file present and
                              valid HDF5 (contents too when h5py is installed — else reported)
  5 ready-for-join            + the AOI's footprint input: readable, non-empty, valid geometries,
                              source ids present for the configured source
  6 joined-not-published      a finalized, validated candidate generation from join_insar holds it
  7 published-verified        the ACTIVE generation (fully re-validated) holds measured InSAR for it
                              in the configured mode
  8 published-with-limitations  as 7, but processed ≠ configured mode or documented limitations
  9 failed-validation         an artifact that exists is unusable (corrupt product, placeholder
                              MintPy output, wrong orbit, invalid footprints, invalid generation)

A raw stack can be downloaded somewhere else (OpenSARLab) and absent here: a PUBLISHED generation
carries its own hashed lineage, so publication is judged first and does not need the raw files.
Scientific thresholds (minimum acquisitions, coherence, σ) are NOT established for this project:
the audit reports measured values (pairs, dates, network components) and does not gate on them.

Run from backend/:
    python -m scripts.check_coverage                                   # report every AOI
    python -m scripts.check_coverage --aoi huruma --aoi mombasa --require ready-for-mintpy
    python -m scripts.check_coverage --json
Exit status: 1 when a selected AOI is below the --require stage or failed validation; else 0.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from scripts import aois as aoi_registry
from scripts.aois import AOI

BACKEND_DIR = Path(__file__).resolve().parents[1]

STAGES = ("not-downloaded", "downloaded-incomplete", "ready-for-mintpy", "mintpy-outputs-available",
          "ready-for-join", "joined-not-published", "published-verified", "published-with-limitations")
FAILED = "failed-validation"
# Reaching a stage = reaching every stage before it; "published-with-limitations" is publication too.
_RANK = {s: i for i, s in enumerate(STAGES)}
_RANK["published-with-limitations"] = _RANK["published-verified"]

# Job dirs look like "h-A57-240606240618": <letter>-<A|D><path>-<ref6><sec6>.
_JOB_RE = re.compile(r"^[a-z]-([AD])(\d+)-(\d{6})(\d{6})$")
# County tiles (slice-aware ordering, scripts/hyp3_pipeline.py): <letter>-<A|D><path>-<ref6><baseline days>-<frame>.
_SLICE_JOB_RE = re.compile(r"^[a-z]-([AD])(\d+)-(\d{6})(\d{2})-(\d{1,4})$")
_FLIGHT = {"A": "ASCENDING", "D": "DESCENDING"}
PAIR_PRODUCTS = ("_unw_phase.tif", "_corr.tif", "_dem.tif", "_inc_map.tif", "_water_mask.tif")
_TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
_HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
_STANDARD_LIMITATION = "an absence of concerning observations is not evidence that a building is safe"


@dataclass
class Paths:
    work: Path = BACKEND_DIR / "data" / "hyp3_work"
    mintpy: Path = BACKEND_DIR / "data" / "mintpy"
    gacos: Path = BACKEND_DIR / "data" / "raw" / "env" / "gacos"
    footprints: Path = BACKEND_DIR / "data" / "footprints"
    data: Optional[Path] = None           # dataset generations; None = scripts.datasets default


@dataclass
class Report:
    aoi: str
    mode: str
    tracks: list
    stage: str = "not-downloaded"
    problems: list = field(default_factory=list)
    measured: dict = field(default_factory=dict)
    not_verified: list = field(default_factory=list)
    decomposition_ready: bool = False

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _is_tiff(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return p.stat().st_size > 8 and f.read(4) in _TIFF_MAGIC
    except OSError:
        return False


def _is_hdf5(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return p.stat().st_size > 8 and f.read(8) == _HDF5_MAGIC
    except OSError:
        return False


def _components(pairs: list[tuple[str, str]]) -> int:
    """Connected components of the interferogram network (dates = nodes, pairs = edges)."""
    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b in pairs:
        parent[find(a)] = find(b)
    return len({find(x) for x in list(parent)})


def _track_pairs(aoi: AOI, flight: str, path: int, paths: Paths) -> list[tuple[Path, str, str]]:
    out = []
    d = paths.work / aoi.code
    if not d.is_dir():
        return out
    for entry in sorted(d.iterdir()):
        m = _JOB_RE.match(entry.name)
        if m and entry.is_dir() and _FLIGHT[m.group(1)] == flight and int(m.group(2)) == path:
            out.append((entry, "20" + m.group(3), "20" + m.group(4)))
            continue
        m = _SLICE_JOB_RE.match(entry.name)
        if m and entry.is_dir() and _FLIGHT[m.group(1)] == flight and int(m.group(2)) == path:
            try:
                ref = datetime.strptime(m.group(3), "%y%m%d").date()
            except ValueError:
                continue
            out.append((entry, ref.strftime("%Y%m%d"), (ref + timedelta(days=int(m.group(4)))).strftime("%Y%m%d")))
    return out


def _acquisition_problems(aoi: AOI, flight: str, path: int, paths: Paths) -> list[str]:
    """Planned epoch pairs of a county tile that lack a slice (acquisition manifest of the track)."""
    from scripts import hyp3_pipeline as HP
    manifest = HP.acquisition_path(paths.work / aoi.code, f"{flight}/{path}")
    if not manifest.exists():
        return []
    try:
        doc = HP.load_acquisition(manifest)
    except HP.AcquisitionRefused as e:
        return [str(e)]
    missing = HP.acquisition_missing(paths.work / aoi.code, doc)
    return [f"{len(missing)} planned epoch pair(s) lack a slice, e.g. {missing[0]['pair']}: {missing[0]['missing']}"] \
        if missing else []


def _audit_raw(aoi: AOI, r: Report, paths: Paths) -> tuple[bool, set[str]]:
    """Every required track: pairs present, every product present and a valid GeoTIFF, one
    connected network. Returns (ok, acquisition dates)."""
    ok, all_dates, any_pairs = True, set(), False
    for flight, path in aoi.tracks:
        pairs = _track_pairs(aoi, flight, path, paths)
        key = f"{flight}/{path}"
        if not pairs:
            r.problems.append(f"{key}: no raw HyP3 pairs")
            ok = False
            r.measured[key] = {"pairs": 0}
            continue
        any_pairs = True
        bad, missing = [], []
        for d, _, _ in pairs:
            for suffix in PAIR_PRODUCTS:
                hits = list(d.glob(f"*{suffix}"))
                if not hits:
                    missing.append(f"{d.name}/*{suffix}")
                elif not all(_is_tiff(h) for h in hits):
                    bad.append(f"{d.name}/*{suffix}")
        dates = {a for _, a, _ in pairs} | {b for _, _, b in pairs}
        comps = _components([(a, b) for _, a, b in pairs])
        all_dates |= dates
        r.measured[key] = {"pairs": len(pairs), "acquisitions": len(dates),
                           "first": min(dates), "last": max(dates), "network_components": comps}
        if bad:
            r.problems.append(f"{key}: {len(bad)} unreadable / non-GeoTIFF product(s), e.g. {bad[0]}")
            r.stage = FAILED
            ok = False
        if missing:
            r.problems.append(f"{key}: {len(missing)} missing product file(s), e.g. {missing[0]}")
            ok = False
        if comps > 1:
            r.problems.append(f"{key}: interferogram network has {comps} disconnected components")
            ok = False
        for problem in _acquisition_problems(aoi, flight, path, paths):
            r.problems.append(f"{key}: {problem}")
            ok = False
    if aoi.tropo_method == "gacos" and all_dates:
        have = {p.name.split(".", 1)[0] for p in (paths.gacos / aoi.code).glob("*.ztd.tif")
                if _is_tiff(p)} if (paths.gacos / aoi.code).is_dir() else set()
        missing_g = sorted(all_dates - have)
        r.measured["gacos"] = {"required": aoi.gacos_required, "dates": len(all_dates),
                               "covered": len(all_dates) - len(missing_g)}
        if missing_g and aoi.gacos_required:
            r.problems.append(f"GACOS required: {len(missing_g)} acquisition date(s) without a grid")
            ok = False
    if r.stage != FAILED:
        r.stage = "not-downloaded" if not any_pairs else ("ready-for-mintpy" if ok else "downloaded-incomplete")
    return ok and r.stage != FAILED, all_dates


def _mintpy_files(run_dir: Path) -> dict[str, Path]:
    geo = run_dir / "geo"
    if (geo / "geo_velocity.h5").exists():
        coh = geo / "geo_avgSpatialCoh.h5"
        return {"timeseries": geo / "geo_timeseries.h5", "velocity": geo / "geo_velocity.h5",
                "coherence": coh if coh.exists() else geo / "geo_temporalCoherence.h5",
                "geometry": geo / "geo_geometryRadar.h5"}
    return {"timeseries": run_dir / "timeseries.h5", "velocity": run_dir / "velocity.h5",
            "coherence": run_dir / "avgSpatialCoh.h5", "geometry": run_dir / "inputs" / "geometryGeo.h5"}


def _deep_hdf5(files: dict[str, Path], flight: str) -> list[str]:
    """Dataset-level checks when h5py is installed: required datasets present and non-empty, the
    orbit direction matches the track, and no dry-run placeholder (tiny grid without GACOS)."""
    import h5py
    errs = []
    with h5py.File(files["velocity"], "r") as f:
        if "velocity" not in f or f["velocity"].size == 0:
            errs.append("velocity.h5 has no velocity dataset")
        else:
            h, w = f["velocity"].shape[-2:]
            tropo = str(f.attrs.get("mintpy.troposphericDelay.method", "")).lower()
            if h <= 30 and w <= 30 and tropo != "gacos":
                errs.append(f"velocity.h5 is a dry-run placeholder ({h}×{w} px, tropo={tropo or 'unset'})")
        orbit = str(f.attrs.get("ORBIT_DIRECTION", "")).upper()
        if orbit and not flight.startswith(orbit[:3]):
            errs.append(f"velocity.h5 ORBIT_DIRECTION {orbit} ≠ track {flight}")
    with h5py.File(files["timeseries"], "r") as f:
        if "timeseries" not in f or "date" not in f or len(f["date"]) == 0:
            errs.append("timeseries.h5 lacks timeseries/date datasets")
    return errs


def _audit_mintpy(aoi: AOI, r: Report, paths: Paths) -> bool:
    try:
        import h5py  # noqa: F401
        deep = True
    except ImportError:
        deep = False
        r.not_verified.append("MintPy HDF5 contents (datasets, orbit, placeholder): h5py not installed — "
                              "only the HDF5 signature of each product was verified")
    ok = True
    for flight, path in aoi.tracks:
        run_dir = paths.mintpy / f"{aoi.code}_{flight}_{path}"
        key = f"{flight}/{path}"
        if not run_dir.is_dir():
            r.problems.append(f"{key}: MintPy run directory {run_dir.name} missing")
            ok = False
            continue
        files = _mintpy_files(run_dir)
        missing = [n for n, p in files.items() if not p.exists()]
        if missing:
            r.problems.append(f"{key}: MintPy product(s) missing: {missing}")
            ok = False
            continue
        corrupt = [n for n, p in files.items() if not _is_hdf5(p)]
        if corrupt:
            r.problems.append(f"{key}: MintPy product(s) not valid HDF5: {corrupt}")
            r.stage = FAILED
            return False
        if deep:
            errs = _deep_hdf5(files, flight)
            if errs:
                r.problems += [f"{key}: {e}" for e in errs]
                r.stage = FAILED
                return False
    return ok


def _audit_footprints(aoi: AOI, r: Report, paths: Paths) -> bool:
    f = paths.footprints / f"{aoi.code}.parquet"
    if not f.exists():
        r.problems.append(f"footprint input {f.name} missing ({aoi.footprint_source})")
        return False
    try:
        import duckdb
        con = duckdb.connect()
        con.execute("LOAD spatial;")
        id_col = {"open_buildings": "open_buildings_id", "osm": "osm_id"}[aoi.footprint_source]
        n, bad, no_id = con.execute(f"""
            SELECT count(*),
                   count(*) FILTER (WHERE geom_wkb IS NULL OR ST_IsEmpty(ST_GeomFromWKB(geom_wkb))
                                    OR NOT ST_IsValid(ST_GeomFromWKB(geom_wkb))),
                   count(*) FILTER (WHERE {id_col} IS NULL)
              FROM read_parquet(?)""", [str(f)]).fetchone()  # nosec B608  # id_col is one of the two literals in the dict above (KeyError otherwise); the path is bound
        con.close()
    except Exception as e:  # noqa: BLE001 — unreadable / wrong schema
        r.problems.append(f"footprint input unreadable or missing columns ({type(e).__name__}: {str(e)[:120]})")
        r.stage = FAILED
        return False
    r.measured["footprints"] = {"rows": int(n), "invalid_geometries": int(bad), f"null_{id_col}": int(no_id)}
    if n == 0 or bad or no_id:
        r.problems.append(f"footprint input invalid: {n} rows, {bad} invalid geometries, {no_id} without {id_col}")
        r.stage = FAILED
        return False
    return True


def _audit_publication(aoi: AOI, r: Report, paths: Paths) -> Optional[str]:
    """'published-verified' / 'published-with-limitations' / 'joined-not-published' / FAILED / None."""
    from scripts import datasets
    data_dir = paths.data or datasets.default_data_dir()
    try:
        ptr = datasets.read_pointer(data_dir)
    except datasets.DatasetError as e:
        r.problems.append(f"active pointer unusable: {e}")
        return FAILED
    if ptr is not None:
        try:
            m = datasets.validate_generation(datasets.generation_dir(data_dir, ptr["generation_id"]))
        except datasets.DatasetError as e:
            r.problems.append(f"active generation {ptr['generation_id']} invalid: {e}")
            return FAILED
        e = m["aois"].get(aoi.code)
        r.measured["active_generation"] = {"id": ptr["generation_id"], "status": e and e["status"]}
        if e and e["status"] == "insar":
            processed = e["processing_mode"]["processed"]
            r.measured["processed_mode"] = processed
            extra = [x for x in e.get("limitations", []) if x != _STANDARD_LIMITATION]
            if processed != aoi.processing_mode or extra:
                r.problems += [f"published with limitation: {x}" for x in extra] or \
                    [f"published as {processed}, configured {aoi.processing_mode}"]
                return "published-with-limitations"
            return "published-verified"
    for g in reversed(datasets.list_generations(data_dir)):
        if g["state"] != "finalized" or g["active"]:
            continue
        gd = datasets.generation_dir(data_dir, g["generation_id"])
        try:
            m = datasets.load_manifest(gd)
        except datasets.DatasetError:
            continue
        e = m.get("aois", {}).get(aoi.code)
        if e and e.get("producer") == "join_insar" and e.get("status") == "insar":
            try:
                datasets.validate_generation(gd)
            except datasets.DatasetError:
                continue
            r.measured["candidate_generation"] = g["generation_id"]
            return "joined-not-published"
    return None


def audit_aoi(aoi: AOI, paths: Optional[Paths] = None) -> Report:
    paths = paths or Paths()
    r = Report(aoi=aoi.code, mode=aoi.processing_mode, tracks=[f"{f}/{p}" for f, p in aoi.tracks])
    pub = _audit_publication(aoi, r, paths)
    if pub in ("published-verified", "published-with-limitations", FAILED):
        r.stage = pub
        return r
    raw_ok, _ = _audit_raw(aoi, r, paths)
    if raw_ok and aoi.processing_mode == "decomposition":
        r.decomposition_ready = {f for f, _ in aoi.tracks} >= {"ASCENDING", "DESCENDING"}
    if not raw_ok:
        return r
    if not _audit_mintpy(aoi, r, paths):
        return r
    r.stage = "mintpy-outputs-available"
    if not _audit_footprints(aoi, r, paths):
        return r
    r.stage = "ready-for-join"
    if pub == "joined-not-published":
        r.stage = pub
    return r


def meets(stage: str, required: str) -> bool:
    return stage != FAILED and _RANK[stage] >= _RANK[required]


def main(argv=None, paths: Optional[Paths] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--aoi", action="append", help="AOI code (repeatable; default: every AOI)")
    ap.add_argument("--require", choices=STAGES, help="readiness gate every selected AOI must reach")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    selected = [aoi_registry.by_code(c) for c in a.aoi] if a.aoi else list(aoi_registry.REGISTRY)
    reports = [audit_aoi(x, paths) for x in selected]
    failing = [r.aoi for r in reports if r.stage == FAILED or (a.require and not meets(r.stage, a.require))]
    if a.json:
        print(json.dumps({"require": a.require, "failing": failing, "aois": [r.as_dict() for r in reports]},
                         indent=1))
    else:
        for r in reports:
            print(f"{r.aoi}  [{r.mode}: {', '.join(r.tracks)}]  →  {r.stage}"
                  + ("  (decomposition-ready)" if r.decomposition_ready else ""))
            for k, v in r.measured.items():
                print(f"    {k}: {v}")
            for p in r.problems:
                print(f"    ✗ {p}")
            for n in r.not_verified:
                print(f"    NOT VERIFIED: {n}")
        print("=" * 60)
        print(f"{'FAIL' if failing else 'OK'}: " + (f"{failing} below --require {a.require}"
              if a.require and failing else f"{failing} failed validation" if failing
              else (f"every selected AOI reached {a.require}" if a.require else "report only")))
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
