#!/usr/bin/env python3
"""InSAR no-data fixture for the browser tests (weespas-frontend/e2e/insar-nodata.e2e.cjs).

The demo DB has no unmeasured building and no building measured at exactly 0 mm/yr, so the
browser cannot be shown either state from it. This makes a THROWAWAY copy of the demo DB
(never the original) in which three buildings of the first AOI are turned into:

  zero      measured, velocity exactly 0.0 mm/yr in every epoch (finite σ, real coherence)
  dead      unmeasured — what the pipeline writes for a building with no coherent pixel:
            NULL σ, NaN velocity / coherence, NULL composite_risk, STABLE tier
            (same edit as the `dead_building` fixture in backend/tests/test_unmeasured_buildings.py)
  flagged   unmeasured as above, but carrying a structural UNSAFE flag: tier HIGH and the
            flag's floor score — the HIGH must survive the no-data handling

and then serves the REAL InSAR app (app.main:app) on that copy. app.main reads a module
constant DB_PATH; the `serve` command points it at the copy before the app starts. Nothing
else about the app changes.

    python dev/e2e/insar_nodata_fixture.py build OUT.duckdb      → prints the ids as JSON
    python dev/e2e/insar_nodata_fixture.py serve OUT.duckdb PORT

Run with the InSAR backend's venv, from InSAR-Final-main/backend.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "InSAR-Final-main" / "backend"



def _demo() -> Path:
    """The active dataset generation's database (legacy data/demo.duckdb if none was published)."""
    sys.path.insert(0, str(BACKEND))
    from scripts import datasets
    return datasets.active_db_path() or (BACKEND / "data" / "demo.duckdb")


def build(out: Path) -> dict:
    import duckdb

    sys.path.insert(0, str(BACKEND))
    from scripts.postprocess import DANGER_HIGH, DANGER_STABLE, STRUCT_UNSAFE, STRUCT_UNSAFE_FLOOR

    shutil.copyfile(_demo(), out)          # generation files are read-only; the copy is not
    con = duckdb.connect(str(out))
    con.execute("LOAD spatial;")
    for t in ("buildings", "environmental_index", "subsidence_time_series"):
        con.execute(f"CREATE TABLE {t}_mat AS SELECT * FROM {t}")
        con.execute(f"DROP VIEW {t}")
        con.execute(f"ALTER TABLE {t}_mat RENAME TO {t}")
    aoi = con.execute("SELECT aoi_code FROM buildings ORDER BY aoi_code LIMIT 1").fetchone()[0]
    zero, dead, flagged = [r[0] for r in con.execute(
        "SELECT building_id FROM buildings WHERE aoi_code = ? ORDER BY building_id LIMIT 3", [aoi]
    ).fetchall()]

    con.execute("UPDATE subsidence_time_series SET velocity_mm_yr = 0.0, velocity_horizontal_ew_mm_yr = 0.0 "
                "WHERE building_id = ?", [zero])
    for bid in (dead, flagged):
        con.execute("UPDATE buildings SET velocity_sigma_mm_yr = NULL, velocity_ew_sigma_mm_yr = NULL "
                    "WHERE building_id = ?", [bid])
        con.execute("UPDATE subsidence_time_series SET velocity_mm_yr = 'NaN'::DOUBLE, "
                    "velocity_horizontal_ew_mm_yr = 'NaN'::DOUBLE, coherence = 'NaN'::DOUBLE "
                    "WHERE building_id = ?", [bid])
    con.execute("UPDATE buildings SET danger_level = ? WHERE building_id = ?", [DANGER_STABLE, dead])
    con.execute("UPDATE environmental_index SET composite_risk = NULL WHERE building_id = ?", [dead])
    con.execute("UPDATE buildings SET danger_level = ?, structural_flag_state = ? WHERE building_id = ?",
                [DANGER_HIGH, STRUCT_UNSAFE, flagged])
    con.execute("UPDATE environmental_index SET composite_risk = ? WHERE building_id = ?",
                [STRUCT_UNSAFE_FLOOR, flagged])
    con.close()
    return {"aoi": aoi, "zero": int(zero), "dead": int(dead), "flagged": int(flagged)}


def serve(db: Path, port: int) -> None:
    sys.path.insert(0, str(BACKEND))
    import uvicorn
    from app import main as app_main

    app_main.DB_PATH = db
    uvicorn.run(app_main.app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    cmd, path = sys.argv[1], Path(sys.argv[2])
    if cmd == "build":
        print(json.dumps(build(path)))
    elif cmd == "serve":
        serve(path, int(sys.argv[3]))
    else:
        raise SystemExit(f"unknown command {cmd!r}")
