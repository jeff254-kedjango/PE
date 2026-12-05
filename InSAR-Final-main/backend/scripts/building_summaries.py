"""Building-level InSAR summaries keyed by the permanent building identity `wsp_id` (M7 §4.5).

    cd InSAR-Final-main/backend
    python -m scripts.building_summaries export --out SUMMARIES.json [--aoi huruma]     # the ACTIVE generation

One summary per building of a dataset generation. Each carries

  wsp_id        the canonical permanent identity — taken ONLY from the identity map the twin's
                registry produced for THIS generation (scripts/building_references.py: export →
                `python -m PE.twin.identity link-references` → apply; twin `asset_xref`, source
                `insar.building_id`). It is never copied or derived from `building_id`. A building the
                twin did not link has `wsp_id: null` and `identity.state: "unresolved"` — it is
                reported and counted, never dropped and never given an invented identity.
  native        the InSAR `building_id` (a row index of one AOI in one generation — a reference, not
                an identity), its external id `insar:<aoi>:building:<id>`, the footprint source and
                the source footprint id (`open_buildings_id` / `osm_id`), and the SHA-256 of the
                footprint geometry (WKB) as stored. Nothing here overwrites a source id.
  measurement   the real measurement state. `measured`: a coherent pixel, with velocity,
                `velocity_sigma_mm_yr`, coherence, trend R², `closure_rms_rad`. `unobserved`: no valid
                measured pixel — coverage state `unavailable` (ADR-0009), every value null, and a
                tier that reads NO_DATA: an unobserved building is never stable and never safe.
                `simulated`: generated demonstration data — coverage state `not_acquired`; it is not an
                observation and is never labelled measured.
  horizontal    east-west drift only where the AOI's drift layer is `measured` (a validated
                ascending + descending decomposition) AND this building's pixel was decomposed.
                A single-look result has no horizontal drift: `unavailable`, values null.

The document also names, once per AOI, the processing generation, the stacks / acquisition range /
flight directions, the processing configuration and the hashed raster and footprint inputs
(lineage), so every summary is traceable to its generation's manifest.

Exit status: 0 written, 1 refused / failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from scripts import building_references as refs
from scripts import datasets
from scripts import quality

FORMAT = "pe-insar-building-summaries/1"
MAX_PAGE = 20_000
IDENTITY_MECHANISM = ("twin native-reference registry (asset_xref, source insar.building_id) through "
                      "scripts.building_references export → PE.twin.identity link-references → apply")
_CLASS = ("INDETERMINATE", "CONFIRMED_THREAT", "ENV_NOISE", "STABLE_ANCHOR", "MIXED_SIGNAL", "INSUFFICIENT_EVIDENCE")
_DANGER = ("STABLE", "LOW", "ELEVATED", "HIGH", "CRITICAL")
# ADR-0009 coverage states used for a building's deformation (docs/insar-city-digital-twin/02 §4.4).
STATE_UNOBSERVED = "unavailable"             # no valid measured pixel
STATE_SIMULATED = "not_acquired"             # generated data: no satellite observation was acquired
STATE_MEASURED = "processed_awaiting_qc"     # measured, not externally validated (05 §6.6: NOT VALIDATED)
STATE_STALE = "outdated"                     # measured, newest acquisition older than the freshness limit

_SQL = """
SELECT b.building_id, b.footprint_source, b.osm_id, b.open_buildings_id, sha256(b.geom_wkb) AS geom_sha256,
       b.velocity_sigma_mm_yr, b.velocity_ew_sigma_mm_yr, b.trend_r2, b.closure_rms_rad, b.classification,
       b.danger_level, b.decomposition_mode, b.insar_pixel_share,
       s.observation_date, s.velocity_mm_yr, s.coherence, s.velocity_horizontal_ew_mm_yr
  FROM read_parquet(?) b
  LEFT JOIN (SELECT building_id, max(observation_date) AS observation_date,
                    arg_max(velocity_mm_yr, observation_date) AS velocity_mm_yr,
                    arg_max(coherence, observation_date) AS coherence,
                    arg_max(velocity_horizontal_ew_mm_yr, observation_date) AS velocity_horizontal_ew_mm_yr
               FROM read_parquet(?) GROUP BY building_id) s USING (building_id)
 ORDER BY b.building_id
 LIMIT ? OFFSET ?"""


class Refused(RuntimeError):
    """The request is not accepted (nothing was written)."""


def _num(x) -> Optional[float]:
    return float(x) if x is not None and isinstance(x, (int, float)) and math.isfinite(x) else None


def aoi_context(code: str, entry: dict, *, now: Optional[date] = None) -> dict:
    """What every summary of one AOI shares: origin, stacks, acquisition, configuration, lineage."""
    layers = entry.get("layers") or {}
    vel, fp = layers.get("velocity") or {}, layers.get("footprints") or {}
    q = quality.aoi_quality(entry, now=now)
    return {
        "aoi_code": code, "status": entry.get("status"), "producer": entry.get("producer"),
        "deformation_origin": q["deformation_origin"],
        "processing_mode": entry.get("processing_mode"),
        "flight_directions": entry.get("flight_directions") or [],
        "acquisition_range": entry.get("acquisition_range"),
        "stacks": [s for s in str(vel.get("source_id") or "").split(",") if s] if q["deformation_origin"] == "satellite_derived" else [],
        "processing_config_id": vel.get("config_id") if q["deformation_origin"] == "satellite_derived" else None,
        "raster_lineage": [{"path": i.get("path"), "sha256": i.get("sha256"), "bytes": i.get("bytes")}
                           for i in (vel.get("inputs") or [])],
        "footprints": {"classification": fp.get("classification"), "source": fp.get("source"),
                       "source_code": fp.get("source_code"), "source_id": fp.get("source_id") or None,
                       "version_inputs": [{"path": i.get("path"), "sha256": i.get("sha256")}
                                          for i in (fp.get("inputs") or [])]},
        "quality": q,
        "limitations": entry.get("limitations") or [],
    }


_RECORDS: dict = {}


def records_per_wsp_id(links: dict) -> dict:
    """{wsp_id: number of InSAR records of this generation linked to it}. Several records CAN link to one
    building identity (overlapping AOIs or county tiles, a building that two footprints of the source cover):
    they stay distinct summaries — each with its own measurement, stack and acquisition lineage — and are never
    merged or averaged here. Which aggregate (if any) a consumer may show for one identity is an Owner rule that
    is not set (docs/DATASETS.md "Building identity")."""
    key = (id(links), len(links))
    got = _RECORDS.get(key)
    if got is None:
        from collections import Counter
        got = dict(Counter(links.values()))
        _RECORDS.clear()
        _RECORDS[key] = got
    return got


def _summary(row: tuple, ctx: dict, links: dict, sigma_max: float, r2_min: float) -> dict:
    (bid, fp_source, osm_id, ob_id, geom_sha, sigma, ew_sigma, r2, closure, cls, danger, mode, share,
     obs_date, vel, coh, v_ew) = row
    code = ctx["aoi_code"]
    origin = ctx["deformation_origin"]
    has_pixel = _num(sigma) is not None                      # σ is NULL exactly for buildings without a pixel
    wsp_id = links.get((code, int(bid)))
    if not has_pixel or origin == "unavailable":
        state, coverage = "unobserved", STATE_UNOBSERVED
    elif origin == "simulated":
        state, coverage = "simulated", STATE_SIMULATED
    else:
        state = "measured"
        coverage = STATE_STALE if ctx["quality"]["freshness"]["state"] == "stale" else STATE_MEASURED
    observed = state != "unobserved"
    tier = _DANGER[danger] if danger is not None and 0 <= danger < len(_DANGER) else None
    if not observed and tier in (None, "STABLE"):
        # missing deformation never reads as stable: NULL (joins since 2026-12-05) or a legacy 0 → NO_DATA;
        # an unobserved building keeps only a tier its UNSAFE / AUTH_UNSAFE structural flag gave it
        tier = "NO_DATA"
    drift_ok = (state == "measured" and ctx["quality"]["horizontal_drift"]["reportable"]
                and mode == "decomposed_2look" and _num(v_ew) is not None)
    defensible = (bool(_num(sigma) is not None and sigma <= sigma_max and _num(r2) is not None and r2 >= r2_min)
                  if observed else None)
    return {
        "wsp_id": wsp_id,
        "identity": {"state": "resolved" if wsp_id else "unresolved",
                     "source_id": refs.SOURCE_ID, "external_id": refs.external_id(code, int(bid)),
                     # the twin's lifecycle (retired / withdrawn) is not visible to this service: the link is as
                     # current as the identity map it came from (scripts/building_references.py)
                     "lifecycle_checked": False,
                     # how many InSAR records of this generation carry this wsp_id (> 1: kept apart, not merged)
                     "records_for_wsp_id": records_per_wsp_id(links).get(wsp_id) if wsp_id else None},
        "native": {"building_id": int(bid), "aoi_code": code, "footprint_source": fp_source,
                   "source_footprint_id": {"open_buildings_id": ob_id, "osm_id": osm_id},
                   "footprint_geometry_sha256": geom_sha},
        "measurement": {
            "state": state, "coverage_state": coverage, "deformation_origin": origin if observed else "unavailable",
            "measured_pixels": 1 if state == "measured" else 0,
            "buildings_sharing_pixel": int(share) if share is not None and observed else None,
            "observed_until": obs_date.isoformat() if observed and obs_date is not None else None,
            "velocity_mm_yr": _num(vel) if observed else None,
            "velocity_sigma_mm_yr": _num(sigma) if observed else None,
            "coherence": _num(coh) if observed else None,
            "trend_r2": _num(r2) if observed else None,
            "closure_rms_rad": _num(closure) if observed else None,
            "defensible": defensible,
            "classification": _CLASS[cls] if cls is not None and 0 <= cls < len(_CLASS) else None,
            "danger_tier": tier,
        },
        "horizontal_drift": {
            "state": "measured" if drift_ok else "unavailable",
            "velocity_ew_mm_yr": _num(v_ew) if drift_ok else None,
            "velocity_ew_sigma_mm_yr": _num(ew_sigma) if drift_ok else None,
            "reason": None if drift_ok else
            ("simulated east-west values are not a validated decomposition" if state == "simulated" else
             "no measured pixel" if state == "unobserved" else
             "no validated ascending + descending decomposition for this building (single-look: not observable)"),
        },
    }


def summaries(gen_dir: Path, manifest: dict, links: dict, code: str, *, con=None, limit: int = MAX_PAGE,
              offset: int = 0, now: Optional[date] = None) -> tuple[dict, list[dict]]:
    """(AOI context, summaries of one page) for one AOI of a finalized generation, read from the
    generation's own Parquet partitions. `links` is {(aoi_code, building_id): wsp_id} of THIS
    generation (building_references.load_identity_map)."""
    import duckdb
    import numpy as np
    from scripts.postprocess import defensibility_thresholds
    entry = (manifest.get("aois") or {}).get(code)
    if entry is None:
        raise Refused(f"generation {manifest.get('generation_id')} has no AOI {code!r}")
    if not (0 < limit <= MAX_PAGE) or offset < 0:
        raise Refused(f"limit must be 1..{MAX_PAGE} and offset >= 0")
    b = str(Path(gen_dir) / "parquet" / "buildings" / f"aoi={code}" / "data.parquet")
    s = str(Path(gen_dir) / "parquet" / "subsidence" / f"aoi={code}" / "data.parquet")
    own = con is None
    cur = duckdb.connect() if own else con
    try:
        sig = cur.execute("SELECT velocity_sigma_mm_yr FROM read_parquet(?)", [b]).fetchnumpy()["velocity_sigma_mm_yr"]
        sig = np.ma.filled(np.ma.asarray(sig, dtype=np.float64), np.nan) if sig.size else np.zeros(0)
        r2_min, sigma_max = defensibility_thresholds(sig)
        rows = cur.execute(_SQL, [b, s, limit, offset]).fetchall()
    finally:
        if own:
            cur.close()
    ctx = aoi_context(code, entry, now=now)
    return ctx, [_summary(r, ctx, links, sigma_max, r2_min) for r in rows]


def counts(rows: list[dict]) -> dict:
    out = {"buildings": len(rows), "identity_resolved": 0, "identity_unresolved": 0,
           "measured": 0, "simulated": 0, "unobserved": 0, "horizontal_drift_measured": 0}
    for r in rows:
        out["identity_resolved" if r["wsp_id"] else "identity_unresolved"] += 1
        out[r["measurement"]["state"]] += 1
        out["horizontal_drift_measured"] += r["horizontal_drift"]["state"] == "measured"
    return out


def export(data_dir: Optional[Path] = None, *, aois: Optional[list[str]] = None, now: Optional[date] = None) -> dict:
    """The summaries document of the ACTIVE generation (every AOI, or the given ones)."""
    data_dir = Path(data_dir) if data_dir is not None else datasets.default_data_dir()
    ptr = datasets.read_pointer(data_dir)
    if ptr is None:
        raise Refused(f"no active dataset generation in {data_dir}: summaries belong to a generation")
    gen_dir = datasets.generation_dir(data_dir, ptr["generation_id"])
    manifest = datasets.load_active_manifest(data_dir)
    links, why = refs.load_identity_map(data_dir, ptr["generation_id"])
    codes = sorted(manifest["aois"]) if not aois else list(dict.fromkeys(aois))
    contexts, rows = {}, []
    for code in codes:
        offset = 0
        while True:
            ctx, page = summaries(gen_dir, manifest, links, code, limit=MAX_PAGE, offset=offset, now=now)
            contexts[code] = ctx
            rows += page
            if len(page) < MAX_PAGE:
                break
            offset += MAX_PAGE
    origins = {c["deformation_origin"] for c in contexts.values()}
    doc = {
        "format": FORMAT,
        "generation": {"generation_id": ptr["generation_id"], "manifest_sha256": ptr["manifest_sha256"],
                       "published_at": ptr.get("published_at"),
                       "previous_generation_id": ptr.get("previous_generation_id"),
                       "producer": manifest.get("producer")},
        "data_origin": ("simulated" if origins == {"simulated"} else "satellite_derived"
                        if origins == {"satellite_derived"} else "mixed" if "satellite_derived" in origins else
                        "simulated" if "simulated" in origins else "unavailable"),
        "evaluated_on": (now or datetime.now(timezone.utc).date()).isoformat(),
        "identity": {"mechanism": IDENTITY_MECHANISM, "map": "applied" if not why else why,
                     "note": "wsp_id is null and identity.state is 'unresolved' for every building the twin did "
                             "not link in this generation; building_id is never used as, or turned into, an identity"},
        "aois": contexts, "counts": counts(rows), "summaries": rows,
        "limitations": ([quality.SYNTHETIC_NOTICE] if "simulated" in origins else []) + [
            "an unobserved building has no valid measured pixel: it is not stable and not safe",
            "an absence of concerning observations is not evidence that a building is safe",
            "external validation: " + quality.NOT_VALIDATED],
    }
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.building_summaries", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="write the building summaries of the active generation")
    e.add_argument("--aoi", action="append")
    e.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    try:
        doc = export(a.data_dir, aois=a.aoi)
    except (Refused, datasets.DatasetError) as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1
    refs.write_private(a.out, doc)
    print(json.dumps({"out": str(a.out), "generation_id": doc["generation"]["generation_id"],
                      "data_origin": doc["data_origin"], "identity_map": doc["identity"]["map"],
                      **doc["counts"]}, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
