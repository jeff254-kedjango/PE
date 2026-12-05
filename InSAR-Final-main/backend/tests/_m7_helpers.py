"""SYNTHETIC fixtures for the M7 tests: a small MintPy-shaped raster stack, footprints on it, and the
stubs that stand in for the tools the locked test environment does not have (h5py, pyproj, GDAL,
MintPy, network sources). With them the REAL join (scripts/join_insar.run_join / emit_parquet /
measured_entry) and the REAL generation lifecycle (scripts/datasets.py) execute end to end.

Everything here is generated test material. A generation built from it has the SHAPE of a measured
generation (the join's own manifest entry, hashed inputs, validated rows) so that contracts can be
exercised; its numbers are not observations and nothing derived from them is real-data evidence.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely

from scripts import aois
from scripts.join_insar import RasterStack

from ._dataset_helpers import fake_mintpy_run

GRID = 12                       # pixels per side
STEP = 0.0007                   # degrees (the EPSG:4326 mirror resolution of scripts/reproject_hyp3.py)
DEAD_COLS = (0, 1)              # pixel columns without a coherent signal → unmeasured buildings


def epoch_dates(n: int = 26, first: str = "2025-01-04", step_days: int = 12, gap_after: int | None = None,
                gap_days: int = 60) -> list[str]:
    """`n` ISO dates at a 12-day revisit; `gap_after=k` inserts ONE interval of `gap_days` after epoch k."""
    d, out = date.fromisoformat(first), []
    for i in range(n):
        out.append(d.isoformat())
        d += timedelta(days=gap_days if gap_after is not None and i == gap_after else step_days)
    return out


def synthetic_stack(aoi, dates: list[str], *, direction: str = "ASCENDING", seed: int = 7) -> RasterStack:
    """A (T, 12, 12) EPSG:4326 stack centred on the AOI: a west-to-east subsidence gradient, coherent
    everywhere except the DEAD_COLS columns (γ = 0.1 → below the join's 0.30 floor)."""
    rng = np.random.default_rng(seed)
    T = len(dates)
    xs = aoi.center_lon + (np.arange(GRID) - GRID / 2 + 0.5) * STEP
    ys = aoi.center_lat + (np.arange(GRID) - GRID / 2 + 0.5) * STEP
    years = np.array([(date.fromisoformat(d) - date.fromisoformat(dates[0])).days / 365.25 for d in dates])
    vel = np.tile(np.linspace(-12.0, 1.0, GRID), (GRID, 1)).astype(np.float32)          # mm/yr, vertical-equivalent
    disp = (vel[None, :, :] * years[:, None, None] + rng.normal(0, 0.3, (T, GRID, GRID))).astype(np.float32)
    coh = np.full((GRID, GRID), 0.85, dtype=np.float32)
    coh[:, list(DEAD_COLS)] = 0.1
    inc = np.full((GRID, GRID), np.radians(34.0))
    return RasterStack(displacement_mm=disp, coherence=coh, velocity_mm_yr=vel,
                       velocity_los_mm_yr=(vel * np.cos(inc)).astype(np.float32), incidence_rad=inc,
                       heading_deg=-12.0 if direction == "ASCENDING" else 192.0, orbit_direction=direction,
                       dates=list(dates), xs=xs.astype(np.float64), ys=ys.astype(np.float64), epsg=4326,
                       tropo_method="gacos")


def write_footprints(path: Path, aoi, *, source: str = "open_buildings") -> int:
    """One small square footprint at the centre of every pixel of the synthetic grid (144 buildings),
    with the source ids a real Open Buildings ingest carries. Returns the number of footprints."""
    rows = []
    half = STEP * 0.2
    for i in range(GRID):
        for j in range(GRID):
            cx = aoi.center_lon + (j - GRID / 2 + 0.5) * STEP
            cy = aoi.center_lat + (i - GRID / 2 + 0.5) * STEP
            k = i * GRID + j
            rows.append({"osm_id": None, "open_buildings_id": f"ob-{aoi.code}-{k:04d}" if source == "open_buildings" else None,
                         "geom_wkb": shapely.to_wkb(shapely.box(cx - half, cy - half, cx + half, cy + half)),
                         "centroid_lon": cx, "centroid_lat": cy, "height_m": 6.0 + (k % 4) * 3.0,
                         "n_floors": 2 + (k % 4), "built_year": None})
    schema = pa.schema([("osm_id", pa.int64()), ("open_buildings_id", pa.string()), ("geom_wkb", pa.binary()),
                        ("centroid_lon", pa.float64()), ("centroid_lat", pa.float64()), ("height_m", pa.float64()),
                        ("n_floors", pa.int32()), ("built_year", pa.int32())])
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)
    return len(rows)


class JoinInputs:
    """Stand-ins for everything `scripts.join_insar` reads from disk or the network, for chosen
    (AOI code, track) units. `install(monkeypatch, root)` points the join at `root`:

        root/mintpy/<aoi>_<DIRECTION>_<path>/   fake MintPy products (hashed by measured_entry)
        root/footprints/<aoi>.parquet           synthetic footprints
    """

    def __init__(self):
        self.stacks: dict[str, RasterStack] = {}            # run-directory name → stack
        self.closure: dict[str, np.ndarray] = {}            # run-directory name → (H, W) closure RMS

    def add(self, root: Path, code: str, track: str, dates: list[str], *, closure: float | None = None) -> None:
        aoi = aois.by_code(code)
        flight, path = track.split("/")
        name = f"{code}_{flight}_{path}"
        fake_mintpy_run(root / "mintpy", name)
        self.stacks[name] = synthetic_stack(aoi, dates, direction=flight)
        if closure is not None:
            self.closure[name] = np.full((GRID, GRID), closure, dtype=np.float32)
        fp = root / "footprints" / f"{code}.parquet"
        if not fp.exists():
            write_footprints(fp, aoi)

    def install(self, monkeypatch, root: Path) -> None:
        from scripts import join_insar as J
        monkeypatch.setattr(J, "MINTPY_DIR", root / "mintpy")
        monkeypatch.setattr(J, "FOOTPRINT_DIR", root / "footprints")

        def load(run_dir: Path) -> RasterStack:
            try:
                return self.stacks[Path(run_dir).name]
            except KeyError:
                raise FileNotFoundError(f"missing MintPy output: {run_dir}") from None
        monkeypatch.setattr(J, "load_mintpy_stack", load)

        def closure(run_dir, shape):
            got = self.closure.get(Path(run_dir).name)
            return got if got is not None else np.full(shape, np.nan, dtype=np.float32)
        monkeypatch.setattr(J, "extract_closure_rms", closure)
        monkeypatch.setattr(J, "extract_dem_err", lambda run_dir, shape: np.full(shape, np.nan, dtype=np.float32))
        monkeypatch.setattr(J, "extract_coh_per_epoch", lambda run_dir, shape: np.full(shape, np.nan, dtype=np.float32))
        # environment context: fixed values instead of SoilGrids / OSM lookups (no network, no cache)
        monkeypatch.setattr(J, "fetch_soil_class", lambda aoi, lons, lats: np.array(["red_clay"] * len(lons), dtype=object))
        monkeypatch.setattr(J, "fetch_shoreline_dist_m", lambda aoi, lons, lats: np.full(len(lons), np.nan))
        monkeypatch.setattr(J, "fetch_riparian_dist_m", lambda aoi, lons, lats: np.full(len(lons), 250.0))
        monkeypatch.setattr(J, "fetch_structural_flags", lambda code, ids: (
            np.zeros(len(ids), dtype=np.uint8), np.full(len(ids), np.nan), np.array([None] * len(ids), dtype=object),
            np.array([None] * len(ids), dtype=object)))
