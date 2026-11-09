"""InSAR benchmark: the CHANGED variant of a fixture, for incremental-validation scenarios.

    InSAR venv, from the repository root (after dev/bench/insar_fixture.py):
    python dev/bench/insar_change_fixture.py --fixtures DIR [--scales 1,10,50,100]

  DIR/xK-changed/parquet   every partition of DIR/xK/parquet re-derived as a plausible re-processing
                           of the same buildings, so every file's bytes differ while every
                           structural, scientific and evidence rule still holds:
      buildings   footprints and centroids translated by (+3e-6°, −2e-6°) (≈ 0.3 m)
      subsidence  displacement / trend / velocity / east-west drift × 1.003; coherence × 0.999
      env_index   groundwater / rainfall anomalies and composite risk × 1.001
      coh_series  packed per-epoch coherence × 0.999 (stays in [0, 1]; 0 = no sample stays 0)
  DIR/xK-changed/fixture.json   rows / bytes per table and AOI (scenario accounting reports the
                                actually changed artifacts, bytes and rows from these files).

Scenario B replaces ONE AOI's four partitions with these; scenario C all of them. NaN / missing
patterns, identifiers, row counts and dates are unchanged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

TABLES = ("buildings", "subsidence", "env_index", "coh_series")
DEFORMATION = ("displacement_mm", "trend_displacement_mm", "velocity_mm_yr", "velocity_horizontal_ew_mm_yr")
ENV = ("groundwater_anom", "rainfall_anom_mm", "composite_risk")


def _change(table: str, t):
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc

    def scale(t, col, f):
        i = t.schema.get_field_index(col)
        return t.set_column(i, col, pc.cast(pc.multiply(t.column(col), f), t.schema.field(i).type))
    if table == "buildings":
        import shapely
        dx, dy = 3e-6, -2e-6
        geoms = shapely.from_wkb(t.column("geom_wkb").to_numpy(zero_copy_only=False))
        moved = shapely.transform(geoms, lambda c: c + np.array([dx, dy]))
        t = t.set_column(t.schema.get_field_index("geom_wkb"), "geom_wkb",
                         pa.array(shapely.to_wkb(moved), t.schema.field("geom_wkb").type))
        for c, d in (("centroid_lon", dx), ("centroid_lat", dy)):
            t = t.set_column(t.schema.get_field_index(c), c, pc.add(t.column(c), d))
    elif table == "subsidence":
        for c in DEFORMATION:
            t = scale(t, c, 1.003)
        t = scale(t, "coherence", 0.999)
    elif table == "env_index":
        for c in ENV:
            t = scale(t, c, 1.001)
    else:
        col = t.column("coh_series").combine_chunks()
        vals = [None if b is None else (np.frombuffer(b, "<f4") * np.float32(0.999)).astype("<f4").tobytes()
                for b in col.to_pylist()]
        t = t.set_column(t.schema.get_field_index("coh_series"), "coh_series",
                         pa.array(vals, t.schema.field("coh_series").type))
    return t


def build(fixtures: Path, k: int) -> Path:
    import pyarrow.parquet as pq
    src = fixtures / f"x{k}" / "parquet"
    out = fixtures / f"x{k}-changed" / "parquet"
    if (out.parent / "fixture.json").exists():
        return out
    t0 = time.perf_counter()
    files = {}
    for table in TABLES:
        for part in sorted((src / table).iterdir()):
            t = pq.read_table(part / "data.parquet")
            meta = t.schema.metadata
            c = _change(table, t)
            if meta:
                c = c.replace_schema_metadata(meta)
            (out / table / part.name).mkdir(parents=True, exist_ok=True)
            dst = out / table / part.name / "data.parquet"
            pq.write_table(c, dst, compression="zstd")
            a, b = (part / "data.parquet").read_bytes(), dst.read_bytes()
            if hashlib.sha256(a).digest() == hashlib.sha256(b).digest():
                raise SystemExit(f"{table}/{part.name}: change produced identical bytes")
            files[f"{table}/{part.name}/data.parquet"] = {"rows": c.num_rows, "bytes": len(b),
                                                          "base_bytes": len(a)}
            del t, c
    meta = {"scale": k, "classification": "synthetic benchmark (changed variant)", "source": str(src),
            "changes": __doc__.split("\n\n")[1].strip(), "files": files,
            "build_seconds": round(time.perf_counter() - t0, 1)}
    (out.parent / "fixture.json").write_text(json.dumps(meta, indent=1) + "\n")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", type=Path, required=True)
    ap.add_argument("--scales", default="1,10,50,100")
    a = ap.parse_args()
    for k in (int(x) for x in a.scales.split(",")):
        p = build(a.fixtures, k)
        print(k, p, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
