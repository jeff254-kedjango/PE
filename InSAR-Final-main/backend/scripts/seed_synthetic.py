"""
Generate plausible synthetic DEMONSTRATION datasets and emit them as a NEW candidate dataset
generation (scripts/datasets.py, docs/DATASETS.md):

    backend/data/generations/<generation-id>/
        parquet/{buildings,subsidence,env_index,coh_series}/aoi=<code>/data.parquet
        parquet/aoi_registry.parquet
        demo.duckdb, manifest.json        (built and validated by Candidate.finalize)

The active generation is NOT touched unless --publish is given, and then only after the candidate
passed every validation. An AOI whose active data carries MEASURED InSAR is never re-seeded: its
partitions are carried over unchanged, unless --replace-measured names that intent explicitly.
AOIs not being seeded are carried over from the active generation byte for byte.

The data shape (columns, dtypes) matches what the real HyP3+MintPy pipeline will
emit per AOI, so swapping in real data downstream changes no app code.

Per-AOI physics live in `phenomena.py`. New AOIs are added by registering them
in `aois.py` and (if needed) writing a new phenomenon function.

Run:
    cd backend
    python -m scripts.seed_synthetic                  # candidate only (prints its id)
    python -m scripts.seed_synthetic --publish        # candidate, validated, then activated
    python -m scripts.seed_synthetic --aoi huruma --publish
"""

from __future__ import annotations

import hashlib
import random
import zlib
from datetime import date
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from . import aois
from . import datasets
from .phenomena import generate_aoi_dataset

N_MONTHS = 24
START_DATE = date(2024, 6, 1)

ROOT = Path(__file__).resolve().parents[1]
# The partition root being written: the candidate generation's parquet/ during a run.
PARQUET_DIR: Path = ROOT / "data" / "parquet"


def monthly_dates() -> list[date]:
    return [
        date.fromordinal(START_DATE.toordinal() + int(30.44 * i))
        for i in range(N_MONTHS)
    ]


def write_partition(table: str, aoi_code: str, rows: pa.Table) -> None:
    out_dir = PARQUET_DIR / table / f"aoi={aoi_code}"
    out_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(rows, out_dir / "data.parquet", compression="zstd")


def write_synthetic_coh_series(
    aoi_code: str,
    building_ids: np.ndarray,
    subsidence_tbl: pa.Table,
) -> None:
    """ARCHITECTURE_THREE B2 — emit a coh_series partition from the synthetic
    subsidence table. One row per building, packed Float32 binary of length
    `n_months × 4`. We reuse the per-month synthetic coherence already present
    in the subsidence table, so the sparkline matches the time-series.

    Vectorised: pull the coherence column once, reshape to (n_buildings,
    n_months), build all blobs in one tobytes() call.
    """
    from scripts.postprocess import COH_SERIES_SCHEMA

    n = building_ids.size
    coh_col = np.asarray(subsidence_tbl.column("coherence").to_numpy(), dtype=np.float32)
    if coh_col.size % n != 0:
        raise RuntimeError(f"coh column not divisible by n_buildings: {coh_col.size} % {n}")
    n_epochs = coh_col.size // n
    coh_matrix = np.ascontiguousarray(coh_col.reshape(n, n_epochs), dtype=np.float32)
    raw = coh_matrix.tobytes()
    row_nbytes = n_epochs * 4
    blobs = [raw[i * row_nbytes:(i + 1) * row_nbytes] for i in range(n)]
    tbl = pa.table(
        {
            "building_id": pa.array(building_ids.tolist(), type=pa.int64()),
            "aoi_code":    pa.array([aoi_code] * n,        type=pa.string()),
            "coh_series":  pa.array(blobs,                 type=pa.binary()),
        },
        schema=COH_SERIES_SCHEMA,
    ).replace_schema_metadata({b"n_epochs": str(n_epochs).encode()})
    write_partition("coh_series", aoi_code, tbl)


def _seed_one_aoi(aoi, dates) -> str:
    """Generate ONE AOI's synthetic partitions into PARQUET_DIR. Returns the footprint source the
    rows actually carry ('synthetic', or 'open_buildings' / 'osm' when real footprints were found
    under data/footprints/) — the manifest is built from that, never from the configuration."""
    print(f"\nAOI: {aoi.code} ({aoi.phenomenon})")
    # Seed from a STABLE hash, not builtin hash(): Python randomizes string
    # hashing per process (PEP 456 / PYTHONHASHSEED), so hash(aoi.code) gave
    # a different synthetic dataset on every run — which made the
    # classification-invariant tests non-deterministic (flaky pass/fail
    # between runs on identical code). zlib.crc32 is process-stable, so a
    # given AOI now always seeds to the same value. Behaviour for a single
    # process is unchanged in shape (still a per-AOI deterministic stream);
    # this only removes the cross-run drift.
    seed = zlib.crc32(aoi.code.encode("utf-8"))
    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)

    buildings, subsidence, env_index = generate_aoi_dataset(
        aoi=aoi,
        dates=dates,
        rng=rng,
        np_rng=np_rng,
    )

    print(f"  {buildings.num_rows} buildings, {subsidence.num_rows} ts rows, {env_index.num_rows} env rows")
    write_partition("buildings", aoi.code, buildings)
    write_partition("subsidence", aoi.code, subsidence)
    write_partition("env_index", aoi.code, env_index)
    # ARCHITECTURE_THREE B2 — packed Float32 coherence sparkline per building.
    bids_arr = np.asarray(buildings.column("building_id").to_numpy(), dtype=np.int64)
    write_synthetic_coh_series(aoi.code, bids_arr, subsidence)
    sources = set(buildings.column("footprint_source").to_pylist())
    return sources.pop() if len(sources) == 1 else "mixed"


# The files whose bytes define what this generator produces (its version for provenance).
_GENERATOR_FILES = ("seed_synthetic.py", "phenomena.py", "aois.py", "postprocess.py", "schemas.py")


def generator_version() -> str:
    """Content hash of the generator's source: two generations with the same value, seed and
    parameters were produced by the same code (docs/DATASETS.md, "Simulated data")."""
    h = hashlib.sha256()
    here = Path(__file__).resolve().parent
    for name in _GENERATOR_FILES:
        h.update(name.encode() + b"\0" + (here / name).read_bytes() + b"\0")
    return f"sha256:{h.hexdigest()}"


def simulation_record(aoi, dates, footprint_source: str) -> dict:
    """What generated this AOI's synthetic data and how to generate it again. Recorded in the AOI's
    manifest entry (additive: validation ignores it); the twin publication boundary maps it to its
    simulation_run record (twin/publish_insar.py)."""
    return {
        "classification": "simulated",
        "generator": "scripts.seed_synthetic",
        "generator_version": generator_version(),
        "generator_version_basis": "SHA-256 over " + ", ".join(_GENERATOR_FILES) + " (name + bytes)",
        "random_seed": zlib.crc32(aoi.code.encode("utf-8")),
        "seed_derivation": "zlib.crc32(aoi_code, UTF-8); random.Random and numpy default_rng both seeded with it",
        "scenario": aoi.phenomenon,
        "parameters": {"n_months": N_MONTHS, "start_date": START_DATE.isoformat(),
                       "epochs": [dates[0].isoformat(), dates[-1].isoformat()],
                       "n_synthetic_buildings": aoi.n_synthetic_buildings, "side_m": aoi.side_m,
                       "center_lon": aoi.center_lon, "center_lat": aoi.center_lat,
                       "footprint_input": footprint_source},
        "crs": "EPSG:4326",
        "units": {"velocity_mm_yr": "mm/yr", "displacement_mm": "mm", "coherence": "1",
                  "height_m": "m", "centroid_lon": "degree", "centroid_lat": "degree"},
        "coverage_bbox": list(aois.bbox(aoi)),
    }


def _measured_aois(manifest) -> set[str]:
    """AOIs of the active generation whose data include any MEASURED layer."""
    out = set()
    for code, e in ((manifest or {}).get("aois") or {}).items():
        layers = e.get("layers") or {}
        if any((l or {}).get("classification") == "measured" for l in layers.values()) \
                or e.get("status") == "insar":
            out.add(code)
    return out


def seed(aoi_codes=None, *, publish: bool = False, replace_measured: bool = False,
         data_dir: Path | None = None) -> Path:
    """Seed the given AOIs (default: all) into a NEW candidate generation; returns its directory.
    Raises (nonzero CLI exit) on any failure; the active generation is then unchanged."""
    global PARQUET_DIR
    data_dir = data_dir or datasets.default_data_dir()
    active = datasets.load_active_manifest(data_dir)
    active_codes = set((active or {}).get("aois", {}))
    wanted = [a.code for a in aois.REGISTRY] if not aoi_codes else list(aoi_codes)
    for code in wanted:
        aois.by_code(code)                                  # unknown code → error
    measured = _measured_aois(active) & set(wanted)
    if measured and not replace_measured:
        for code in sorted(measured):
            print(f"\nAOI: {code} — SKIP: the active generation "
                  f"{active['generation_id']} holds MEASURED InSAR for it; synthetic data never "
                  "replaces it (carried over unchanged). --replace-measured overrides.")
    if measured and replace_measured:
        print(f"\nWARNING: --replace-measured: the candidate REPLACES measured InSAR of "
              f"{sorted(measured)} (active generation {active['generation_id']}) with SYNTHETIC "
              "demonstration data. The measured generation stays on disk (rollback restores it).")
    to_seed = [c for c in wanted if c not in measured or replace_measured]
    carry = (active_codes - set(to_seed))
    cand = datasets.Candidate.create(data_dir, base="active" if active else None, carry_aois=carry)
    PARQUET_DIR = cand.parquet_dir
    dates = monthly_dates()
    entries = {}
    try:
        for code in to_seed:
            aoi = aois.by_code(code)
            actual = _seed_one_aoi(aoi, dates)
            note = (f"replaced measured InSAR of generation {active['generation_id']} by explicit "
                    "--replace-measured" if code in measured else "")
            entries[code] = datasets.seeded_entry(aoi, actual, producer_note=note)
            entries[code]["simulation"] = simulation_record(aoi, dates, actual)
        cand.finalize(producer={"tool": "seed_synthetic", "seed": "zlib.crc32(aoi_code)",
                                "seeded": sorted(to_seed), "carried": sorted(carry)},
                      aoi_entries=entries)
    except Exception as e:
        cand.fail(f"{type(e).__name__}: {e}")
        raise
    finally:
        PARQUET_DIR = ROOT / "data" / "parquet"
    if publish:
        datasets.activate(data_dir, cand.dir, validated=True, reason="seed_synthetic")
    else:
        print(f"\nCandidate {cand.generation_id} validated, NOT activated. Activate with:\n"
              f"  python -m scripts.datasets activate {cand.generation_id}")
    return cand.dir


def reseed_aoi(aoi_code: str, *, force: bool = False, rebuild_db: bool = True) -> bool:
    """Re-seed ONE synthetic/partial AOI into a new generation (every other AOI carried over) and,
    with rebuild_db, publish it — the flag-triggered rebuild path (scripts/reseed_one.py).
    Returns False when the AOI holds measured InSAR and `force` was not given (nothing done)."""
    try:
        aois.by_code(aoi_code)
    except (KeyError, ValueError, StopIteration) as e:
        raise ValueError(f"unknown AOI code: {aoi_code!r}") from e
    if aoi_code in _measured_aois(datasets.load_active_manifest()) and not force:
        print(f"{aoi_code}: SKIP — measured InSAR in the active generation is never re-seeded")
        return False
    seed([aoi_code], publish=rebuild_db, replace_measured=force)
    return True


def main(*, force: bool = False, publish: bool = False, aoi_codes=None) -> Path:
    print("Seeding synthetic demonstration data…")
    return seed(aoi_codes, publish=publish, replace_measured=force)


if __name__ == "__main__":
    import argparse
    import sys

    _p = argparse.ArgumentParser(description="Seed synthetic demonstration data into a new dataset generation")
    _p.add_argument("--aoi", action="append", help="AOI code (repeatable; default: every AOI)")
    _p.add_argument("--publish", action="store_true",
                    help="activate the candidate after it validates (default: candidate only)")
    _p.add_argument("--replace-measured", "--force", dest="force", action="store_true",
                    help="ALSO replace AOIs whose active data are MEASURED InSAR with synthetic data. "
                         "Dangerous; logged; the measured generation remains for rollback.")
    _args = _p.parse_args()
    try:
        main(force=_args.force, publish=_args.publish, aoi_codes=_args.aoi)
    except Exception as e:  # noqa: BLE001 — any failure is a nonzero exit with the reason
        print(f"ERROR: seeding failed: {e}", file=sys.stderr)
        sys.exit(1)
