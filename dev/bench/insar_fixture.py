"""InSAR benchmark fixtures: the representative 1× fixture and SYNTHETIC 10× / 50× / 100× scale-ups.

    InSAR venv, from the repository root:
    python dev/bench/insar_fixture.py --out DIR [--scales 1,10,50,100]

  DIR/x1/parquet     the representative fixture, regenerated from code: scripts.seed_synthetic over
                     every registry AOI (deterministic seed; byte-identical, table for table, to the
                     backend's legacy data/parquet that earlier benchmarks used — checked when that
                     directory exists). 5 AOIs, 6,200 buildings, 148,800 time-series rows,
                     55,800 environmental rows, 6,200 packed coherence series.
  DIR/xK/parquet     K copies of every building of x1, per AOI. Engineering stress-test sizes,
                     NOT a statement about Weespas coverage.
  DIR/xK/fixture.json row counts, bytes, and the assumptions below.

Scaling assumptions (what is preserved, what is not):
  * Same 5 AOIs, same partitioning (one file per table per AOI), so each AOI grows K× — the AOI
    distribution (huruma 24 %, kileleshwa / kilimani / south_c 19 % each, mombasa 18 %) is kept.
    Real growth would add AOIs as well; a larger AOI is the harder case for the per-AOI bundle.
  * Per building, the relationships of x1 are kept exactly: 24 monthly time-series rows, 9
    quarterly environmental rows and one 24-epoch packed coherence series per building; every row
    of copy j refers to building id + j·1,000,000 (ids stay unique per AOI and inside int32).
  * Values: copy 0 is x1 itself. Copy j's footprint (and centroid) is translated by up to ±4.5 m;
    displacement / trend / velocity / east-west drift are multiplied by a factor in [0.99, 1.01];
    coherence (time series AND packed series) by a factor in [0.994, 1.0], which keeps it in [0, 1].
    So distributions, signs, NaN / missing-value patterns and every evidence rule of x1 hold at
    every scale, and copies are not byte-identical (Parquet compression is not flattered by exact
    repeats). Environmental values, block ids and building attributes are copied unchanged.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "InSAR-Final-main" / "backend"
TABLES = ("buildings", "subsidence", "env_index", "coh_series")
ID_STRIDE = 1_000_000
DEFORMATION = ("displacement_mm", "trend_displacement_mm", "velocity_mm_yr", "velocity_horizontal_ew_mm_yr")


def _backend_path(backend: Path = BACKEND) -> None:
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))


def build_base(out: Path, backend: Path = BACKEND) -> Path:
    """out/x1/parquet from the deterministic seeder (no network, no credentials)."""
    _backend_path(backend)
    import io
    import contextlib
    from scripts import seed_synthetic, datasets
    target = out / "x1" / "parquet"
    if target.exists():
        return target
    seed_dir = out / "seed-data"
    with contextlib.redirect_stdout(io.StringIO()):
        gen = seed_synthetic.seed(None, publish=False, data_dir=seed_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(gen / "parquet", target, copy_function=shutil.copyfile)
    datasets.unseal_copy(target)
    (target / "aoi_registry.parquet").unlink()            # written by every finalize
    for p in [seed_dir, *seed_dir.rglob("*")]:
        if p.is_dir():
            p.chmod(0o755)
    shutil.rmtree(seed_dir)
    legacy = backend / "data" / "parquet"
    _write_meta(target, 1, {"identical_to_legacy_data_parquet": _same(target, legacy) if legacy.exists() else None})
    return target


def _same(a: Path, b: Path) -> bool:
    import pyarrow.parquet as pq
    for t in TABLES:
        for part in sorted((a / t).iterdir()):
            other = b / t / part.name / "data.parquet"
            if not other.exists() or not pq.read_table(part / "data.parquet").equals(pq.read_table(other)):
                return False
    return True


def _factor(j: int, spread: float, period: int, mult: int) -> float:
    return 1.0 + spread * (((j * mult) % period) - (period - 1) / 2) / ((period - 1) / 2) if j else 1.0


def _copy(table: str, t, j: int):
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    if j == 0:
        return t
    t = t.set_column(t.schema.get_field_index("building_id"), "building_id",
                     pc.add(t.column("building_id"), pa.scalar(j * ID_STRIDE, pa.int64())))
    if table == "buildings":
        import shapely
        dx = ((j % 10) - 4.5) * 1e-5                     # ≤ ±4.5 m at the equator
        dy = (((j // 10) % 10) - 4.5) * 1e-5
        geoms = shapely.from_wkb(t.column("geom_wkb").to_numpy(zero_copy_only=False))
        moved = shapely.transform(geoms, lambda c: c + np.array([dx, dy]))
        t = t.set_column(t.schema.get_field_index("geom_wkb"), "geom_wkb",
                         pa.array(shapely.to_wkb(moved), t.schema.field("geom_wkb").type))
        for c, d in (("centroid_lon", dx), ("centroid_lat", dy)):
            t = t.set_column(t.schema.get_field_index(c), c, pc.add(t.column(c), d))
    elif table == "subsidence":
        f = _factor(j, 0.01, 11, 7)
        for c in DEFORMATION:
            i = t.schema.get_field_index(c)
            t = t.set_column(i, c, pc.cast(pc.multiply(t.column(c), f), t.schema.field(i).type))
        i = t.schema.get_field_index("coherence")
        t = t.set_column(i, "coherence", pc.cast(pc.multiply(t.column("coherence"), _coh_factor(j)),
                                                 t.schema.field(i).type))
    elif table == "coh_series":
        col = t.column("coh_series").combine_chunks()
        vals = [None if b is None else (np.frombuffer(b, "<f4") * np.float32(_coh_factor(j))).astype("<f4").tobytes()
                for b in col.to_pylist()]
        t = t.set_column(t.schema.get_field_index("coh_series"), "coh_series",
                         pa.array(vals, t.schema.field("coh_series").type))
    return t


def _coh_factor(j: int) -> float:
    return 1.0 - 0.001 * ((j * 13) % 7)


def build_scaled(base: Path, k: int, out: Path) -> Path:
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    target = out / f"x{k}" / "parquet"
    if (target.parent / "fixture.json").exists():
        return target
    t0 = time.perf_counter()
    for table in TABLES:
        for part in sorted((base / table).iterdir()):
            src = pq.read_table(part / "data.parquet")
            meta = src.schema.metadata
            if int(pc.max(src.column("building_id")).as_py()) >= ID_STRIDE:
                raise SystemExit("building ids exceed the copy stride")
            scaled = pa.concat_tables([_copy(table, src, j) for j in range(k)])
            if meta:
                scaled = scaled.replace_schema_metadata(meta)
            (target / table / part.name).mkdir(parents=True, exist_ok=True)
            pq.write_table(scaled, target / table / part.name / "data.parquet", compression="zstd")
            del scaled, src
    _write_meta(target, k, {"build_seconds": round(time.perf_counter() - t0, 1)})
    return target


def _write_meta(target: Path, k: int, extra: dict) -> None:
    import pyarrow.parquet as pq
    rows = {t: sum(pq.ParquetFile(p / "data.parquet").metadata.num_rows for p in (target / t).iterdir())
            for t in TABLES}
    size = sum(p.stat().st_size for p in target.rglob("*.parquet"))
    meta = {"scale": k, "classification": "measured fixture (seeded)" if k == 1 else "synthetic benchmark",
            "rows": rows, "parquet_bytes": size, "aois": sorted(p.name.split("=")[1] for p in (target / "buildings").iterdir()),
            **extra}
    (target.parent / "fixture.json").write_text(json.dumps(meta, indent=1) + "\n")


def build(out: Path, scales: list[int], backend: Path = BACKEND) -> dict[int, Path]:
    base = build_base(out, backend)
    return {k: (base if k == 1 else build_scaled(base, k, out)) for k in scales}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--scales", default="1,10,50,100")
    a = ap.parse_args()
    paths = build(a.out, [int(x) for x in a.scales.split(",")])
    for k, p in paths.items():
        print(k, (p.parent / "fixture.json").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
