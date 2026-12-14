"""
FastAPI service for the infra-proptech MVP.

Serves ONE dataset generation (scripts/datasets.py, docs/DATASETS.md): at startup it resolves the
active pointer once, validates that generation (manifest, checksums, database ↔ manifest identity,
row-level provenance evidence), opens ITS DuckDB and precomputes every bundle from it. The process
keeps serving that generation until restarted; GET /health/dataset says when a newer one became
active (restart_required). No live network calls.

Run:
    cd backend
    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import select
import signal
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import shapely
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from scripts.postprocess import _block_grid_meta, aggregate_blocks, defensibility_thresholds
from scripts import building_references, building_summaries, datasets, quality
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from starlette.background import BackgroundTask

from app import config
from app.admission import AdmissionLimit
from app.ratelimit import rate_limit
from app.usage_meter import meter_bundle_fetch, usage_metering_enabled

# An explicit UNVERSIONED database (test fixtures, local experiments). Leave None to serve the
# active dataset generation; refused in production.
DB_PATH: Path | None = None


class _DB:
    con: duckdb.DuckDBPyConnection | None = None
    aoi_codes: set[str] = set()
    bundles: dict[str, bytes] = {}        # AOI bundle, precomputed at startup, served as-is
    bundle_etags: dict[str, str] = {}     # content-hash ETag per AOI; computed once
    # The ONE generation every bundle, ETag and provenance answer of this process comes from.
    dataset: dict = {}                    # mode, generation_id, manifest_sha256, data_dir, …
    provenance: dict[str, dict] = {}      # aoi → {status, layers, processing_mode, quality}
    # aoi → the AOI's entry of the pinned manifest (quality, freshness, lineage of the building summaries)
    entries: dict[str, dict] = {}
    # (aoi_code, building_id) → wsp_id: the permanent building identities the twin LINKED for the
    # loaded generation (scripts/building_references.py). Empty when there is no map for it.
    identity: dict[tuple[str, int], str] = {}
    identity_note: str | None = None      # why there are no links (no map, another generation's, …)

    def cursor(self) -> duckdb.DuckDBPyConnection:
        if self.con is None:
            raise RuntimeError("DB not initialized")
        return self.con.cursor()


db = _DB()


# ---------- bundle builder (runs once at startup; serving is O(1) bytes) ----

def _finite_or_none(x):
    """A DB number for a JSON response: NaN / ±inf (unmeasured) → None (null)."""
    return None if x is None or not math.isfinite(x) else x


# danger_level served for a building WITHOUT a tier: no measured pixel and no structural flag that gives one.
# The Parquet holds NULL (scripts/join_insar.py since 2026-12-05); a generation joined earlier holds 0 (STABLE)
# for those rows, which is served as no tier too. Never 0..4: an unobserved building is never "Stable".
DANGER_NO_DATA = 255
_FLAG_TIERS = (2, 3)                     # STRUCT_UNSAFE, STRUCT_AUTH_UNSAFE: the flags that set a tier


def _identity_index(bids: np.ndarray, aoi_code: str, links: dict | None) -> tuple[np.ndarray, list[str]]:
    """(per building: index into the AOI's wsp_id table or -1, the table). Several InSAR records linked to ONE
    wsp_id share its index — they stay distinct rows (each with its own measurement and lineage); nothing is
    merged here (docs/DATASETS.md "Building identity")."""
    index = np.full(len(bids), -1, dtype=np.int32)
    table: list[str] = []
    if not links:
        return index, table
    pos: dict[str, int] = {}
    mine = sorted((b, w) for (c, b), w in links.items() if c == aoi_code)
    if mine:
        rows = np.searchsorted(bids, np.array([b for b, _ in mine], dtype=bids.dtype))
        for (b, w), r in zip(mine, rows.tolist()):
            if r < len(bids) and int(bids[r]) == b:
                if w not in pos:
                    pos[w] = len(table)
                    table.append(w)
                index[r] = pos[w]
    return index, table


def _build_bundle(con: duckdb.DuckDBPyConnection, aoi_code: str, provenance: dict | None = None,
                  identity: dict | None = None, identity_note: str | None = None) -> bytes:
    """Build one binary payload per AOI:

        [u32 header_len][header_json_utf8][packed binary arrays]

    Header JSON contains AOI metadata + offsets/lengths/dtype for each array
    in the binary section. Frontend reads the response as ArrayBuffer once and
    slices typed-array views into it with zero copies.
    """
    # --- AOI metadata
    meta_row = con.execute(
        """
        SELECT aoi_code, name, center_lon, center_lat, side_m, phenomenon,
               footprint_source, narrative,
               bbox_minlon, bbox_minlat, bbox_maxlon, bbox_maxlat,
               reference_lon, reference_lat, reference_note
        FROM aoi_registry WHERE aoi_code = ?
        """,
        [aoi_code],
    ).fetchone()
    if meta_row is None:
        raise RuntimeError(f"AOI {aoi_code!r} not in registry")

    # --- Static buildings: id + footprint polygon (lon/lat ring) + static attrs. Column-wise
    # (Arrow → numpy), never a Python loop per building: the footprint ring comes from the WKB with
    # shapely (identical coordinates to the GeoJSON it replaced — tests/test_bundle_equivalence.py).
    # Each NULL default below is the one the per-row builder applied (tests/_bundle_reference.py).
    t = con.execute(
        """
        SELECT building_id, ST_AsWKB(geom) AS wkb,
               height_m, insar_height_m, insar_height_sigma_m, fused_height_m,
               height_imputed, insar_pixel_share,
               n_floors, soil_class,
               riparian_dist_m, shoreline_dist_m, reclaimed_land,
               classification, velocity_accel_mm_yr2,
               trend_slope_mm_yr, seasonal_amplitude_mm, trend_r2, failure_mode,
               danger_level,
               velocity_sigma_mm_yr, velocity_ew_sigma_mm_yr,
               cohort_composite_pct, cohort_shear_pct, cohort_size,
               block_id, cohort_block_pct,
               closure_rms_rad, dem_err_m, dem_err_flag,
               structural_flag_state
        FROM buildings WHERE aoi_code = ?
        ORDER BY building_id
        """,
        [aoi_code],
    )
    t = datasets.arrow_table(t)
    n_buildings = t.num_rows

    def col(name, default, dtype):
        c = t.column(name)
        if c.null_count:
            c = pc.fill_null(c, default)
        return np.asarray(c.to_numpy(zero_copy_only=False)).astype(dtype, copy=False)

    def flag(name):                      # `1 if x else 0` — NULL and False are 0
        return col(name, False, np.bool_).astype(np.uint8)

    bids_i64 = col("building_id", 0, np.int64)
    heights_f64 = col("height_m", 0.0, np.float64)
    # NaN (not 0.0) when there is no InSAR height — the real path never computes one (the
    # inversion is unbuilt), so a finite 0.0 would be a lie the frontend can't distinguish from a
    # real measurement. NaN lets the UI gate the InSAR height line/disagreement check off cleanly.
    insar_h_np = col("insar_height_m", np.nan, np.float32)
    insar_sigma_np = col("insar_height_sigma_m", np.nan, np.float32)
    # Fused is the source-of-truth for 3D rendering; fall back to the floor estimate so the map
    # never sees a zero-height building.
    fused = t.column("fused_height_m")
    fused_f64 = np.where(fused.is_null().to_numpy(zero_copy_only=False), heights_f64,
                         col("fused_height_m", 0.0, np.float64))
    heights_np = heights_f64.astype(np.float32)
    fused_h_np = fused_f64.astype(np.float32)
    height_imputed_np = flag("height_imputed")
    insar_pixel_share_np = col("insar_pixel_share", 1, np.int64).astype(np.uint16)
    n_floors_np = col("n_floors", 0, np.int64).astype(np.int16)
    soil_classes: list[str] = [s or "" for s in t.column("soil_class").to_pylist()]
    riparian_np = col("riparian_dist_m", -1.0, np.float32)
    shoreline_np = col("shoreline_dist_m", -1.0, np.float32)
    reclaimed_np = flag("reclaimed_land")
    classifications = col("classification", 0, np.int64)
    classification_np = classifications.astype(np.uint8)
    velocity_accel_np = col("velocity_accel_mm_yr2", 0.0, np.float32)
    trend_slope_np = col("trend_slope_mm_yr", 0.0, np.float32)
    seasonal_amp_np = col("seasonal_amplitude_mm", 0.0, np.float32)
    trend_r2_np = col("trend_r2", 0.0, np.float32)
    failure_mode_np = col("failure_mode", 0, np.int64).astype(np.uint8)
    danger_level_np = col("danger_level", 0, np.int64).astype(np.uint8)
    # NULL σ = the building was NOT measured (no coherent pixel / 1-look drift). Serve NaN, never
    # 0.0: σ=0 reads as "perfectly measured" (a green confidence pill next to a "Ground stable"
    # badge on a building we have no data for), and zeros would also drag this AOI's σ p75
    # (sigma_max) below the pipeline's own gate. The frontend treats non-finite σ as "not measured".
    velocity_sigma_np = col("velocity_sigma_mm_yr", np.nan, np.float32)
    velocity_ew_sigma_np = col("velocity_ew_sigma_mm_yr", np.nan, np.float32)
    cohort_comp_pct_np = col("cohort_composite_pct", 50, np.int64).astype(np.uint8)
    cohort_shear_pct_np = col("cohort_shear_pct", 50, np.int64).astype(np.uint8)
    cohort_size_np = col("cohort_size", 1, np.int64).astype(np.uint16)
    # ARCHITECTURE_THREE C1/C4 — block membership + block-relative cohort pct
    block_ids_np = col("block_id", 0, np.int64).astype(np.uint16)
    cohort_block_pct_np = col("cohort_block_pct", 50, np.int64).astype(np.uint8)
    # NaN sentinel (-1.0) — frontend treats negative as "not available"; closure_rms_rad is
    # physically in [0, π], so -1 is unambiguous.
    closure_rms_np = col("closure_rms_rad", -1.0, np.float32)
    dem_err_np = col("dem_err_m", 0.0, np.float32)
    dem_err_flag_np = flag("dem_err_flag")
    # External structural flag: 0=NONE 1=CLEARED 2=UNSAFE 3=AUTH_UNSAFE. Served so the sidebar can
    # show a "ground-verified" provenance badge (a human assessed this building) — distinct from
    # the motion-threat `classification`. 0/NULL = unflagged.
    structural_flag_state_np = col("structural_flag_state", 0, np.int64).astype(np.uint8)

    # Footprint rings: outer ring, flat [lon,lat,lon,lat,...], closing duplicate vertex dropped
    # (deck.gl expects open rings); ring_offsets[i+1]-ring_offsets[i] = vertex count * 2.
    geoms = shapely.from_wkb(t.column("wkb").to_numpy(zero_copy_only=False))
    if n_buildings and not (shapely.get_type_id(geoms) == shapely.GeometryType.POLYGON).all():
        raise RuntimeError(f"AOI {aoi_code!r}: a footprint is not a Polygon")
    coords, ring_idx = shapely.get_coordinates(shapely.get_exterior_ring(geoms), return_index=True)
    n_vertices = np.bincount(ring_idx, minlength=n_buildings)
    starts = np.concatenate(([0], np.cumsum(n_vertices)[:-1])).astype(np.int64)
    ends = starts + n_vertices - 1
    nonempty = n_vertices > 0
    closed = np.zeros(n_buildings, dtype=bool)
    closed[nonempty] = (coords[starts[nonempty]] == coords[ends[nonempty]]).all(axis=1)
    keep = np.ones(len(coords), dtype=bool)
    keep[ends[closed]] = False
    ring_coords_np = coords[keep].astype(np.float32).reshape(-1)
    ring_offsets_np = np.concatenate(([0], np.cumsum((n_vertices - closed) * 2))).astype(np.int32)

    # --- Time series: dense [n_buildings, n_months] matrices
    months_rows = con.execute(
        """
        SELECT DISTINCT observation_date FROM subsidence_time_series
        WHERE aoi_code = ? ORDER BY observation_date
        """,
        [aoi_code],
    ).fetchall()
    dates_iso = [str(r[0]) for r in months_rows]
    n_months = len(dates_iso)

    # Pull whole matrix in one shot using DuckDB's native arrow output
    arr = con.execute(
        """
        SELECT s.building_id, s.observation_date,
               s.displacement_mm, s.trend_displacement_mm, s.velocity_mm_yr,
               s.velocity_horizontal_ew_mm_yr, s.coherence
        FROM subsidence_time_series s
        WHERE s.aoi_code = ?
        ORDER BY s.building_id, s.observation_date
        """,
        [aoi_code],
    ).fetchnumpy()

    # Build a dense ordering identical to bids list. Because we ORDERed BY
    # building_id and bids is sorted by building_id too, reshape is direct — but
    # a silent drift (a building missing a month, an extra date, a re-ordered
    # bids list) would misalign every velocity row against the wrong footprint on
    # a life-safety screen. Guard the reshape with per-row id alignment, not just
    # a total-count check. All checks are vectorized O(n_buildings · n_months).
    assert len(arr["building_id"]) == n_buildings * n_months, (
        f"row-count mismatch: expected {n_buildings * n_months} "
        f"({n_buildings} buildings × {n_months} months), got {len(arr['building_id'])} "
        f"— a building is missing months or has a duplicate observation_date."
    )
    bid_matrix = np.asarray(arr["building_id"], dtype=np.int64).reshape(n_buildings, n_months)
    bids_expected = bids_i64
    # Each row must be a single building repeated across all months…
    assert (bid_matrix == bid_matrix[:, :1]).all(), (
        "time-series reshape misaligned: a row spans >1 building_id — the "
        "(building_id, observation_date) grid is ragged, not dense."
    )
    # …and row i must be building bids[i], so velocity[i] ↔ footprint[i] hold.
    assert (bid_matrix[:, 0] == bids_expected).all(), (
        "time-series order ≠ buildings order: ORDER BY building_id diverged "
        "between the buildings and subsidence queries — velocity rows would map "
        "to the wrong footprints."
    )
    displacement      = np.asarray(arr["displacement_mm"],              dtype=np.float32).reshape(n_buildings, n_months)
    trend_displacement = np.asarray(arr["trend_displacement_mm"],       dtype=np.float32).reshape(n_buildings, n_months)
    velocity          = np.asarray(arr["velocity_mm_yr"],               dtype=np.float32).reshape(n_buildings, n_months)
    velocity_ew       = np.asarray(arr["velocity_horizontal_ew_mm_yr"], dtype=np.float32).reshape(n_buildings, n_months)
    coherence         = np.asarray(arr["coherence"],                    dtype=np.float32).reshape(n_buildings, n_months)

    # --- Composite risk: one value per building (most recent quarter)
    risk_rows = con.execute(
        """
        WITH e AS (
            SELECT building_id, composite_risk,
                   ROW_NUMBER() OVER (PARTITION BY building_id ORDER BY period_start DESC) AS rn
            FROM environmental_index WHERE aoi_code = ?
        )
        SELECT building_id, composite_risk FROM e WHERE rn = 1 ORDER BY building_id
        """,
        [aoi_code],
    ).fetchall()
    # No score (NULL / NaN — an unmeasured building, see postprocess.composite_risk) or no row
    # at all stays NaN: a missing score is "no data", never the lowest risk. (Vectorized lookup of
    # the per-building map the per-row builder used; the last row of a building id wins.)
    composite_risk = np.full(n_buildings, np.nan, dtype=np.float32)
    if risk_rows:
        r_ids = np.asarray([r[0] for r in risk_rows], dtype=np.int64)
        r_val = np.asarray([np.nan if r[1] is None else r[1] for r in risk_rows], dtype=np.float64)
        order = np.argsort(r_ids, kind="stable")
        r_ids, r_val = r_ids[order], r_val[order]
        last = np.r_[r_ids[1:] != r_ids[:-1], True]           # dict semantics: the last one wins
        r_ids, r_val = r_ids[last], r_val[last]
        pos = np.clip(np.searchsorted(r_ids, bids_i64), 0, len(r_ids) - 1)
        hit = r_ids[pos] == bids_i64
        composite_risk[hit] = r_val[pos[hit]].astype(np.float32)

    # --- ARCHITECTURE_THREE C1 — fixed-grid block aggregation -----------------
    # Blocks are a pure function of building centroids; per-building block_id was
    # assigned at join/seed time (scripts.postprocess.assign_blocks) from the AOI
    # bbox. Reconstruct the SAME grid here from the bbox so n_blocks matches, then
    # roll buildings up per block. Aggregation is O(n_buildings), recomputed once
    # at startup alongside the rest of the bundle.
    aoi_bbox = (meta_row[8], meta_row[9], meta_row[10], meta_row[11])
    grid_meta = _block_grid_meta(aoi_bbox)
    n_blocks = grid_meta["nx"] * grid_meta["ny"]
    # End-of-series velocity per building (most-negative drives "worst").
    vel_end = velocity[:, -1] if n_months > 0 else np.zeros(n_buildings, dtype=np.float32)
    block_agg = aggregate_blocks(
        block_ids_np.astype(np.int64), n_blocks,
        vel_end.astype(np.float32), composite_risk,
        classification_np,
    )

    # --- ARCHITECTURE_THREE B2 — coherence sparkline: one packed Float32 stream
    # per AOI of shape (n_buildings × n_epochs). Read all blobs in one shot,
    # concatenate to a single contiguous bytes object, view as Float32Array on
    # the frontend with shape (n_buildings, n_epochs).
    # Coh_series parquet may not exist on older pipeline runs — treat absence
    # as "feature unavailable" rather than failing startup.
    try:
        coh_t = con.execute(
            """
            SELECT building_id, coh_series FROM coh_series
            WHERE aoi_code = ? ORDER BY building_id
            """,
            [aoi_code],
        )
        coh_t = datasets.arrow_table(coh_t)
    except duckdb.Error:
        coh_t = None

    if coh_t is not None and coh_t.num_rows:
        coh_ids = np.asarray(coh_t.column("building_id").to_numpy(zero_copy_only=False), dtype=np.int64)
        blobs = coh_t.column("coh_series").combine_chunks()
        lengths = pc.binary_length(blobs).to_numpy(zero_copy_only=False)
        # Every blob in a partition has the same length (T × 4); validation rejects anything else
        # (scripts/datasets.py). Infer T from the first blob.
        n_coh_epochs = int(lengths[0]) // 4 if blobs[0].is_valid else 0
        if (len(coh_ids) == n_buildings and blobs.null_count == 0 and (coh_ids == bids_i64).all()
                and (lengths == n_coh_epochs * 4).all() and not pa.types.is_large_binary(blobs.type)):
            # One blob per building, in building order: the packed matrix IS the Arrow data buffer.
            off = np.frombuffer(blobs.buffers()[1], dtype=np.int32)[blobs.offset:blobs.offset + len(blobs) + 1]
            coh_series_np = np.frombuffer(blobs.buffers()[2], dtype=np.float32,
                                          count=(int(off[-1]) - int(off[0])) // 4, offset=int(off[0])).copy()
        else:
            coh_by_bid = {int(b): bytes(v) for b, v in zip(coh_ids.tolist(), blobs.to_pylist()) if v is not None}
            n_coh_epochs = len(next(iter(coh_by_bid.values()))) // 4 if coh_by_bid else 0
            # Buildings without a coh_series row get a zero blob — keeps the frontend matrix dense,
            # sentinel 0 means "no sample".
            zero_blob = bytes(n_coh_epochs * 4)
            coh_series_flat = b"".join(coh_by_bid.get(b, zero_blob) for b in bids_i64.tolist())
            coh_series_np = np.frombuffer(coh_series_flat, dtype=np.float32).copy()
    else:
        n_coh_epochs = 0
        coh_series_np = np.zeros(0, dtype=np.float32)

    # --- Pack binary section
    bids_np = bids_i64.astype(np.int32)
    # Explicit per-building no-data state: 1 = InSAR measured this building, 0 = no coherent pixel.
    # The pipeline writes σ for every measured building and NULL σ only for unmeasured ones
    # (join_insar.py `dead` rows), so this is the canonical flag the frontend badge, heat-map and
    # CSV all key on.
    insar_measured_np = np.isfinite(velocity_sigma_np).astype(np.uint8)
    # No tier where none was measured or flagged (DANGER_NO_DATA above): NULL, or a legacy 0 on an
    # unmeasured building without an UNSAFE / AUTH_UNSAFE flag.
    danger_null = t.column("danger_level").is_null().to_numpy(zero_copy_only=False)
    danger_level_np = np.where(
        danger_null | ((insar_measured_np == 0) & (danger_level_np == 0)
                       & ~np.isin(structural_flag_state_np, _FLAG_TIERS)),
        DANGER_NO_DATA, danger_level_np).astype(np.uint8)
    # Canonical building identity (wsp_id) per building, from the twin's identity map of THIS generation.
    wsp_index_np, wsp_table = _identity_index(bids_i64, aoi_code, identity)
    # Defensibility gate thresholds for THIS AOI, recomputed from the same σ array the pipeline
    # used (one source of truth: defensibility_thresholds). The frontend ConfidencePill tints each
    # building's σ against sigma_max so the colour bands track each AOI's own distribution.
    r2_min_aoi, sigma_max_aoi = defensibility_thresholds(velocity_sigma_np)

    sections = [
        ("building_id",                 bids_np),
        ("height_m",                    heights_np),
        ("insar_height_m",              insar_h_np),
        ("insar_height_sigma_m",        insar_sigma_np),
        ("fused_height_m",              fused_h_np),
        ("height_imputed",              height_imputed_np),
        ("insar_pixel_share",           insar_pixel_share_np),
        ("n_floors",                    n_floors_np),
        ("riparian_dist_m",             riparian_np),
        ("shoreline_dist_m",            shoreline_np),
        ("reclaimed_land",              reclaimed_np),
        ("classification",              classification_np),
        ("velocity_accel_mm_yr2",       velocity_accel_np),
        ("trend_slope_mm_yr",           trend_slope_np),
        ("seasonal_amplitude_mm",       seasonal_amp_np),
        ("trend_r2",                    trend_r2_np),
        ("failure_mode",                failure_mode_np),
        ("danger_level",                danger_level_np),
        ("velocity_sigma_mm_yr",        velocity_sigma_np),
        ("insar_measured",              insar_measured_np),
        ("wsp_index",                   wsp_index_np),
        ("velocity_ew_sigma_mm_yr",     velocity_ew_sigma_np),
        ("cohort_composite_pct",        cohort_comp_pct_np),
        ("cohort_shear_pct",            cohort_shear_pct_np),
        ("cohort_size",                 cohort_size_np),
        # ARCHITECTURE_THREE C1/C4 — per-building block membership + block cohort
        ("block_id",                    block_ids_np),
        ("cohort_block_pct",            cohort_block_pct_np),
        # ARCHITECTURE_THREE C1 — per-block aggregates (len = n_blocks)
        ("block_count",                 block_agg["count"]),
        ("block_worst_velocity",        block_agg["worst_velocity"]),
        ("block_mean_risk",             block_agg["mean_risk"]),
        ("block_max_risk",              block_agg["max_risk"]),
        ("block_confirmed",             block_agg["confirmed"]),
        # ARCHITECTURE_THREE B1/B3
        ("closure_rms_rad",             closure_rms_np),
        ("dem_err_m",                   dem_err_np),
        ("dem_err_flag",                dem_err_flag_np),
        # External structural-flag state (ground-verified provenance badge).
        ("structural_flag_state",       structural_flag_state_np),
        ("ring_coords",                 ring_coords_np),
        ("ring_offsets",                ring_offsets_np),
        ("displacement_mm",             displacement.reshape(-1)),
        ("trend_displacement_mm",       trend_displacement.reshape(-1)),
        ("velocity_mm_yr",              velocity.reshape(-1)),
        ("velocity_horizontal_ew",      velocity_ew.reshape(-1)),
        ("coherence",                   coherence.reshape(-1)),
        # ARCHITECTURE_THREE B2 — packed (n_buildings × n_coh_epochs) Float32
        ("coh_series",                  coh_series_np),
        ("composite_risk",              composite_risk),
    ]

    body = bytearray()
    arrays_meta: list[dict] = []
    # Each section is padded to an 8-byte boundary so the browser can build
    # Int32Array / Float32Array / (future) Float64Array views directly. Without
    # this, a u1 or i2 array shifts every following section by 1/2 bytes and
    # `new Int32Array(buf, offset, n)` throws "start offset should be a multiple of 4".
    ALIGN = 8
    for name, ndarr in sections:
        pad = (-len(body)) % ALIGN
        if pad:
            body.extend(b"\x00" * pad)
        offset = len(body)
        contig = np.ascontiguousarray(ndarr)
        body.extend(contig.tobytes())
        arrays_meta.append({
            "name":   name,
            "dtype":  contig.dtype.str.lstrip("<>=|"),   # e.g. 'f4', 'i4', 'i2', 'u1'
            "byteOrder": "<",                            # numpy default on x86; FE will use DataView little-endian
            "shape":  list(contig.shape),
            "offset": offset,
            "length": contig.nbytes,
        })

    header = {
        "aoi": {
            "code": meta_row[0], "name": meta_row[1],
            "center_lon": meta_row[2], "center_lat": meta_row[3],
            "side_m": meta_row[4], "phenomenon": meta_row[5],
            "footprint_source": meta_row[6], "narrative": meta_row[7],
            "bbox": [meta_row[8], meta_row[9], meta_row[10], meta_row[11]],
            # ARCHITECTURE_THREE B4 — InSAR reference point. Frontend renders
            # this as the ⚓ pin on the map; tooltip = reference_note.
            "reference": {
                "lon":  meta_row[12],
                "lat":  meta_row[13],
                "note": meta_row[14],
            },
        },
        "n_buildings":   n_buildings,
        "n_months":      n_months,
        # Per-AOI defensibility gate: σ ≤ sigma_max is the trustworthy band the
        # ConfidencePill tints green; r2_min is the linear-fit floor (here for
        # parity / future use). inf σ_max (empty AOI) serialises as null.
        "sigma_max":     None if not np.isfinite(sigma_max_aoi) else float(sigma_max_aoi),
        "r2_min":        float(r2_min_aoi),
        "n_coh_epochs":  n_coh_epochs,  # B2 — coh_series array reshapes to (n_buildings, n_coh_epochs)
        "dates":         dates_iso,
        "soil_classes":  soil_classes,   # variable-length strings stay in JSON header
        # ARCHITECTURE_THREE C1/C3 — fixed-grid block descriptor. The block
        # aggregate arrays (block_count, block_worst_velocity, …) are dense over
        # [0, n_blocks); the frontend reconstructs each block's polygon from this
        # grid: block id b → ix=b%nx, iy=b//nx → cell [minlon+ix*dlon, minlat+iy*dlat].
        "block_grid": {
            "nx":           grid_meta["nx"],
            "ny":           grid_meta["ny"],
            "n_blocks":     n_blocks,
            "minlon":       grid_meta["minlon"],
            "minlat":       grid_meta["minlat"],
            "cell_lon_deg": grid_meta["cell_lon_deg"],
            "cell_lat_deg": grid_meta["cell_lat_deg"],
        },
        # ARCHITECTURE_THREE — 'synthetic' (plausible seed) or 'insar' (real
        # MintPy join). Drives the sidebar disclaimer copy. See scripts/provenance.py.
        # Derived from the loaded generation's validated manifest (scripts/provenance.py);
        # 'synthetic' whenever there is none — never optimistic.
        "data_provenance": (provenance or {}).get("status", "synthetic"),
        "dataset": {
            "generation_id": (provenance or {}).get("generation_id"),
            "layers":        (provenance or {}).get("layers", {}),
            "processing_mode": (provenance or {}).get("processing_mode"),
            # M7 quality disclosure (scripts/quality.py; 05 §6.6) — facts fixed when the generation was
            # written: deformation origin, epochs per stack, flagged temporal gaps, the newest
            # acquisition and the freshness limit (the client compares it with today), external
            # validation (NOT VALIDATED), and whether east-west drift is a validated decomposition.
            # null when there is no validated generation.
            "quality":       (provenance or {}).get("quality"),
        },
        # Canonical building identity: `wsp_index[i]` indexes `identity.wsp_ids` (-1 = unresolved: no wsp_id is
        # invented). Valid for THIS generation only (scripts/building_references.py). This service does not see
        # the twin's lifecycle: a wsp_id retired or withdrawn in the twin after the map was applied stays listed
        # until the map is applied again — `lifecycle_checked` says so, and clients must not present it as current
        # without the twin's answer.
        "identity": {
            "wsp_ids": wsp_table,
            "linked": int((wsp_index_np >= 0).sum()),
            "unresolved": int((wsp_index_np < 0).sum()),
            "shared": int(sum(1 for c in np.bincount(wsp_index_np[wsp_index_np >= 0]) if c > 1))
            if len(wsp_table) else 0,
            "lifecycle_checked": False,
            "note": identity_note,
        },
        "danger_no_data": DANGER_NO_DATA,
        "arrays":        arrays_meta,
    }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    # Pad the header so the body starts at an 8-byte boundary inside the
    # response buffer. The frontend adds `4 + headerLen` to each in-header
    # `offset`, so this also has to be aligned for the per-section offsets
    # to land on aligned addresses. JSON ignores trailing whitespace.
    HEADER_ALIGN = 8
    pad = (-(4 + len(header_bytes))) % HEADER_ALIGN
    if pad:
        header_bytes = header_bytes + b" " * pad
    out = bytearray()
    out += struct.pack("<I", len(header_bytes))
    out += header_bytes
    out += body
    return bytes(out)


def _static_quality(entry: dict) -> dict:
    """The quality facts of one AOI that do not change while the generation is served (they go into
    the bundle, whose ETag must not move with the clock): everything of quality.aoi_quality except
    the age-dependent freshness state — the newest acquisition and the limit are given instead."""
    q = quality.aoi_quality(entry)
    f = q["freshness"]
    return {**q, "freshness": {"last_acquisition": f["last_acquisition"], "limit_days": f["limit_days"],
                               "limit_status": f["limit_status"],
                               "applies": f["state"] != "not_applicable"}}


_STARTUP: dict[str, float] = {}      # phase → ms of the last startup (GET /health/dataset)


def _load_dataset() -> duckdb.DuckDBPyConnection:
    """Resolve, validate and open the dataset this process will serve — exactly once."""
    _STARTUP.clear()
    t_phase = time.perf_counter()
    if DB_PATH is not None:
        if config.is_production():
            raise RuntimeError("an explicit unversioned DB_PATH is refused in production")
        if not Path(DB_PATH).exists():
            raise RuntimeError(f"DuckDB file not found at {DB_PATH}")
        return _open_unversioned(Path(DB_PATH), "explicit DB_PATH"), None
    data_dir = datasets.default_data_dir()
    try:
        ptr = datasets.read_pointer(data_dir)
    except datasets.DatasetError as e:
        raise RuntimeError(f"active dataset pointer unusable: {e}") from None
    if ptr is None:
        legacy = data_dir / "demo.duckdb"
        if legacy.exists() and not config.is_production():
            print(f"[startup] WARNING: no dataset generation is active; serving the UNVERSIONED {legacy} "
                  "with every AOI labelled synthetic. Run: python -m scripts.datasets adopt-legacy --activate")
            return _open_unversioned(legacy, "legacy data/demo.duckdb"), None
        raise RuntimeError(
            f"no active dataset generation in {data_dir} (data/active.json). Create one: "
            "cd backend && python -m scripts.seed_synthetic --publish "
            "(or python -m scripts.datasets adopt-legacy --activate)")
    gen_dir = datasets.generation_dir(data_dir, ptr["generation_id"])
    try:
        # The manifest must be the one the pointer pinned — checked on the very bytes parsed here.
        raw = (gen_dir / "manifest.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != ptr["manifest_sha256"]:
            raise datasets.DatasetError("manifest does not match the active pointer")
        manifest = json.loads(raw)
        if manifest.get("generation_id") != ptr["generation_id"] or not isinstance(manifest.get("aois"), dict):
            raise datasets.DatasetError(f"manifest names {manifest.get('generation_id')!r}")
    except (datasets.DatasetError, OSError, ValueError) as e:
        raise RuntimeError(f"active dataset generation {ptr['generation_id']} failed validation; "
                           f"refusing to serve it: {e}") from None
    # Full validation from disk in a separate process (_StartupValidation): it completes before this
    # process opens its serving connection (unless INSAR_STARTUP_OVERLAP=1); nothing is served
    # before it passed.
    _STARTUP["resolve_ms"] = (time.perf_counter() - t_phase) * 1000
    t_phase = time.perf_counter()
    validation = _StartupValidation(gen_dir, ptr["manifest_sha256"]).start()
    if os.getenv("INSAR_STARTUP_OVERLAP", "0") != "1":
        # Default: the validator finishes (and its memory is gone) before this process opens its
        # connection and builds the bundles — the startup peak is the larger of the two, not their
        # sum (dev/bench/RESULTS.md, memory amendment). INSAR_STARTUP_OVERLAP=1 overlaps them
        # (faster start, higher peak).
        try:
            validation.result()
        except datasets.DatasetError as e:
            raise RuntimeError(f"active dataset generation {ptr['generation_id']} failed validation; "
                               f"refusing to serve it: {e}") from None
        _STARTUP["validation_ms"] = (time.perf_counter() - t_phase) * 1000
    try:
        # DuckDB may spill only outside the (sealed, read-only) generation directory.
        t_phase = time.perf_counter()
        con = datasets.connect_generation_db(gen_dir / "demo.duckdb", read_only=True,
                                             threads=_serving_threads())
        _STARTUP["connect_ms"] = (time.perf_counter() - t_phase) * 1000
        t_phase = time.perf_counter()
        datasets.load_spatial(con)                   # serving needs it (ST_AsGeoJSON, ST_Intersects)
        _STARTUP["load_spatial_ms"] = (time.perf_counter() - t_phase) * 1000
    except Exception as e:
        validation.cancel()
        raise RuntimeError(f"active dataset generation {ptr['generation_id']}: database unopenable "
                           f"({type(e).__name__}); refusing to serve it") from None
    # Bundles carry each AOI's provenance from the pinned manifest; they are discarded unless the
    # validation passes (finish).
    db.provenance = {code: {"status": e["status"], "generation_id": ptr["generation_id"],
                            "layers": {n: l["classification"] for n, l in e["layers"].items()},
                            "processing_mode": e["processing_mode"]["processed"],
                            "quality": _static_quality(e)}
                     for code, e in manifest["aois"].items()}
    db.entries = dict(manifest["aois"])
    # Permanent building identities (M5.2 Workstream 2): a side-file OUTSIDE the sealed generation, valid for
    # this generation only. Absent / corrupt / another generation's → none, never a failure. Loaded BEFORE the
    # bundles are built (they carry the wsp_id of every linked building); startup still stops if validation
    # fails (finish), and then nothing is served.
    db.identity, db.identity_note = building_references.load_identity_map(data_dir, ptr["generation_id"])

    def finish() -> None:
        t_finish = time.perf_counter()
        try:
            validation.result()
        except datasets.DatasetError as e:
            raise RuntimeError(f"active dataset generation {ptr['generation_id']} failed validation; "
                               f"refusing to serve it: {e}") from None
        # The serving connection is the validated database: same generation id, views over this
        # generation's parquet/, the manifest's AOIs (its rows are the validated, checksummed files).
        ident = datasets.serving_identity_errors(con, gen_dir, manifest)
        db_gen = con.execute("SELECT generation_id FROM dataset_generation").fetchone()[0]
        if ident or db_gen != ptr["generation_id"]:
            raise RuntimeError(f"active dataset generation {ptr['generation_id']}: serving connection does not "
                               f"match the validated generation ({'; '.join(ident) or db_gen}); refusing to serve it")
        # The publication audit (docs/DATASETS.md §10) is reported, not enforced: the pointer itself
        # is atomic and the generation was just validated; an unresolved intent or an inconsistent
        # log is an operator matter (`python -m scripts.datasets recover` / `audit`).
        audit = datasets.verify_audit(data_dir)
        if not audit["consistent"] or audit["pending_intent"]:
            print(f"[startup] WARNING: publication audit: {audit}")
        db.dataset = {"mode": "generation", "generation_id": db_gen, "database_generation_id": db_gen,
                      "manifest_generation_id": manifest["generation_id"],
                      "manifest_sha256": ptr["manifest_sha256"], "manifest_valid": True,
                      "published_at": ptr.get("published_at"), "publication_txn": ptr.get("txn"),
                      "data_dir": str(data_dir), "startup_validation": validation.report,
                      "audit_at_startup": {"consistent": audit["consistent"], "problems": audit["problems"][:5],
                                           "pending_intent": audit["pending_intent"]}}
        print(f"[startup] building identities: {len(db.identity)} linked"
              + (f" ({db.identity_note})" if db.identity_note else ""))
        _STARTUP["finish_ms"] = (time.perf_counter() - t_finish) * 1000
        print(f"[startup] serving dataset generation {db_gen} "
              "(" + ", ".join(f"{c}={p['status']}" for c, p in sorted(db.provenance.items())) + ")")
    return con, finish


def _serving_threads() -> int | None:
    """DuckDB threads of the serving connection (INSAR_DUCKDB_THREADS, default 2; 0 = DuckDB's
    default, one per hardware thread). Requests already run concurrently in the threadpool: more
    DuckDB threads per query bought no throughput under load and kept more memory per worker
    (dev/bench/RESULTS.md, memory amendment)."""
    v = int(os.getenv("INSAR_DUCKDB_THREADS", "2"))
    return max(1, v) if v else None


def _return_freed_memory() -> None:
    """Give freed heap back to the OS: Arrow's pool, and glibc's arenas (malloc_trim). Building
    the bundles otherwise leaves ~100 MiB per AOI resident at 10× (measured)."""
    try:
        pa.default_memory_pool().release_unused()
    except Exception:  # noqa: BLE001  # nosec B110  # releasing memory is best effort; failing to must not fail the caller
        pass
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):      # not glibc: nothing to trim
        pass


def _receipt_summary(rep: dict) -> dict | None:
    """The startup validation's reuse accounting, bounded (counts, labels, timings — no paths)."""
    r = rep.get("receipts")
    if not r:
        return None
    src = r.get("source") or {}
    return {"mode": r.get("mode"), "source_relation": src.get("relation"), "source_trusted": src.get("trusted"),
            "source_rejected_reason": src.get("reason"), "checks": r.get("checks"), "rejections": r.get("rejections"),
            "artifacts": r.get("artifacts"), "bytes": r.get("bytes"), "timings_ms": r.get("timings_ms"),
            "policy_fingerprint": r.get("policy_fingerprint")}


class _StartupValidation:
    """datasets.validate_generation of the generation about to be served, in a forked child: the
    checks' memory dies with the child (the serving process keeps none of it), and the work overlaps
    the parent's own startup. Forked before this process opens any DuckDB connection.

    INSAR_STARTUP_VALIDATION=inprocess (or no os.fork) validates in this process instead, on a
    short-lived DuckDB instance. Either way a failure, a crashed validator or a timeout
    (INSAR_STARTUP_VALIDATION_TIMEOUT_S) refuses to serve."""

    def __init__(self, gen_dir: Path, manifest_sha256: str | None = None):
        self.gen_dir = gen_dir
        # The active pointer's pin of this generation's manifest: makes the generation's own
        # validation receipts usable (docs/DATASETS.md §13) — every artifact is still hashed, every
        # generation-wide check still runs; a manifest that does not match it fails validation.
        self.manifest_sha256 = manifest_sha256
        self.threads = max(1, int(os.getenv("INSAR_STARTUP_VALIDATION_THREADS", "2")))
        self.mode = os.getenv("INSAR_STARTUP_VALIDATION", "fork")
        if self.mode != "inprocess" and not hasattr(os, "fork"):
            self.mode = "inprocess"
        self.timeout = float(os.getenv("INSAR_STARTUP_VALIDATION_TIMEOUT_S", "1800"))
        self.pid, self.fd, self.error, self.report = None, None, None, {"mode": self.mode}

    def _validate(self) -> dict:
        engine = duckdb.connect(":memory:", config={"threads": self.threads, "autoload_known_extensions": False,
                                                     "temp_directory": datasets.duckdb_temp_dir()})
        rep: dict = {}
        try:
            datasets.validate_generation(self.gen_dir, engine=engine, threads=self.threads, report=rep,
                                         trusted_manifest_sha256=self.manifest_sha256)
            return {"ok": True, "receipts": _receipt_summary(rep)}
        except datasets.DatasetError as e:
            return {"ok": False, "error": str(e), "receipts": _receipt_summary(rep)}
        except Exception as e:  # noqa: BLE001 — any validator failure refuses to serve
            return {"ok": False, "error": f"validator failed: {type(e).__name__}: {e}"}
        finally:
            engine.close()

    def start(self) -> "_StartupValidation":
        self.t0 = time.perf_counter()
        if self.mode == "inprocess":
            out = self._validate()
            pa.default_memory_pool().release_unused()
            self.error = None if out["ok"] else out["error"]
            self.report["receipts"] = out.get("receipts")
            self.report["ms"] = round((time.perf_counter() - self.t0) * 1000, 1)
            return self
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:                                   # the validator: never returns
            code = 1
            try:
                os.close(r)
                data = json.dumps(self._validate())[:65536].encode()
                while data:
                    data = data[os.write(w, data):]
                code = 0
            finally:
                os._exit(code)
        os.close(w)
        self.pid, self.fd = pid, r
        return self

    def result(self) -> None:
        if self.pid is not None:
            chunks, deadline = [], time.monotonic() + self.timeout
            try:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                        self.cancel()
                        raise datasets.DatasetError(f"validation did not finish within {self.timeout:.0f} s")
                    chunk = os.read(self.fd, 65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
            finally:
                if self.fd is not None:
                    os.close(self.fd)
                    self.fd = None
            _, status, usage = os.wait4(self.pid, 0)
            self.pid = None
            self.report.update(ms=round((time.perf_counter() - self.t0) * 1000, 1),
                               validator_peak_rss_mib=round(usage.ru_maxrss / 1024, 1))
            try:
                out = json.loads(b"".join(chunks))
            except ValueError:
                out = {"ok": False, "error": f"validator exited abnormally (status {status})"}
            self.error = None if out.get("ok") else out.get("error", "validation failed")
            self.report["receipts"] = out.get("receipts")
        if self.error:
            raise datasets.DatasetError(self.error)

    def cancel(self) -> None:
        if self.pid is not None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except OSError:
                pass
            self.pid = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _open_unversioned(path: Path, why: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(path), read_only=True)
    con.execute("LOAD spatial;")
    db.dataset = {"mode": "unversioned", "generation_id": None, "database_generation_id": None,
                  "manifest_generation_id": None, "manifest_valid": False, "source": why}
    db.provenance = {}            # every AOI → 'synthetic' in its bundle: no manifest, no claim
    db.entries = {}
    db.identity = {}              # building_id is generation-scoped: no generation, no identities
    db.identity_note = "no dataset generation: building identities are generation-scoped"
    return con


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Fail-closed boot guard: in production the data API MUST be authenticated. The auth
    # dependency is intentionally inert when no public key is configured (so it can deploy
    # ahead of key provisioning) — but that same inertness would silently serve the entire
    # risk dataset to the world if the key env were ever forgotten in prod. Refuse to start
    # instead. Dev is unaffected (auth stays optional there).
    from app import session_authority
    if config.is_production() and config.auth_enabled() and (
            not session_authority.required() or not session_authority.configured()):
        raise RuntimeError(
            "INSAR_ENV=production requires the Weespas session authority (INSAR_WEESPAS_URL and "
            "INSAR_WEESPAS_INTROSPECTION_SECRET set, INSAR_SESSION_AUTHORITY not 'disabled') — "
            "tokens of revoked Weespas sessions would stay valid here. Refusing to start."
        )
    if config.auth_enabled() and not session_authority.required():
        print("[startup] WARNING: session authority DISABLED — telemetry tokens are not "
              "revocable here (isolated tests / dev only; refused in production)")
    if os.getenv("INSAR_AUTH_EPOCH_REDIS_URL") or os.getenv("INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL"):
        print("[startup] WARNING: INSAR_AUTH_EPOCH_REDIS_URL / INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL "
              "are retired and IGNORED (the Weespas session authority decides). Remove them.")
    if config.is_production() and not config.auth_enabled():
        raise RuntimeError(
            "INSAR_ENV=production but no telemetry public key is configured "
            "(set INSAR_JWT_PUBLIC_KEY or INSAR_JWT_PUBLIC_KEY_PATH). Refusing to start "
            "with the data API unauthenticated."
        )
    t_ready = time.perf_counter()
    con, finish = _load_dataset()
    try:
        db.aoi_codes = {row[0] for row in con.execute("SELECT aoi_code FROM aoi_registry").fetchall()}
        # Precompute every AOI bundle at startup so /aoi/{code}/bundle is a memcpy — from the SAME
        # connection, hence the same generation, as the provenance above. The ETag hashes the payload,
        # whose header carries the generation id: a new generation can never revalidate as an old one.
        # Every AOI on its own cursor; nothing is served before validation passed (finish).
        # INSAR_BUNDLE_THREADS > 1 builds them concurrently (DuckDB releases the GIL).
        def build(code: str) -> bytes:
            cur = con.cursor()
            try:
                return _build_bundle(cur, code, db.provenance.get(code), db.identity, db.identity_note)
            finally:
                cur.close()
                _return_freed_memory()
        codes = sorted(db.aoi_codes)
        workers = max(1, min(len(codes), int(os.getenv("INSAR_BUNDLE_THREADS", "1"))))
        t_phase = time.perf_counter()
        try:
            if workers == 1:        # in this thread: its allocator arena is reused
                payloads = [build(code) for code in codes]
            else:                   # sooner, at the cost of one allocator arena (peak RSS) per thread
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    payloads = list(pool.map(build, codes))
        except Exception:
            if finish:
                finish()            # a failed validation explains a failed build better
            raise
        _STARTUP["bundles_ms"] = (time.perf_counter() - t_phase) * 1000
        if finish:
            finish()                # ← the generation passed validation, or startup stops here
    except BaseException:
        con.close()
        db.con, db.aoi_codes, db.dataset, db.provenance, db.identity = None, set(), {}, {}, {}
        db.entries = {}
        raise
    db.con = con
    for code, payload in zip(codes, payloads):
        db.bundles[code] = payload
        db.bundle_etags[code] = '"' + hashlib.blake2b(payload, digest_size=16).hexdigest() + '"'
        print(f"[startup] bundle '{code}': {len(payload) / 1024:.1f} KiB  etag={db.bundle_etags[code]}  "
              f"provenance={db.provenance.get(code, {}).get('status', 'synthetic')}")
    db.dataset["cache_generation_id"] = db.dataset.get("generation_id")
    _STARTUP["lifespan_to_ready_ms"] = (time.perf_counter() - t_ready) * 1000
    db.dataset["startup_ms"] = {k: round(v, 1) for k, v in _STARTUP.items()}
    try:
        yield
    finally:
        con.close()
        db.con = None
        db.aoi_codes = set()
        db.bundles.clear()
        db.bundle_etags.clear()
        db.dataset = {}
        db.provenance = {}
        db.entries = {}
        db.identity = {}


# The interactive docs and the OpenAPI schema (the full route and request map, /internal/* included) are a
# development aid: a production instance serves neither (as the twin API: twin/api/app.py).
_API_DOCS = not config.is_production()
app = FastAPI(title="infra-proptech MVP", version="0.2.0", lifespan=lifespan,
              docs_url="/docs" if _API_DOCS else None, redoc_url="/redoc" if _API_DOCS else None,
              openapi_url="/openapi.json" if _API_DOCS else None)
# Admission control (app/admission.py): at most INSAR_ADMISSION_MAX_INFLIGHT requests in the app per
# worker; one that cannot start within INSAR_ADMISSION_MAX_WAIT_MS is a 503 + Retry-After at once,
# not a queue past every client's timeout (dev/bench/RESULTS.md). Added before CORS so it sits
# inside it: a refused request still carries CORS headers. 0 = off.
app.add_middleware(AdmissionLimit, max_inflight=int(os.getenv("INSAR_ADMISSION_MAX_INFLIGHT", "12")),
                   max_wait_s=int(os.getenv("INSAR_ADMISSION_MAX_WAIT_MS", "250")) / 1000.0)
# Origin-locked CORS. In prod set INSAR_ALLOWED_ORIGINS to the real InSAR frontend origin(s)
# (see app/config.py). The data fetch is a cross-origin GET carrying an Authorization header,
# which is a non-simple request — the browser preflights OPTIONS, and Starlette answers it for
# any allow-listed origin. No cookies are used (the token is a Bearer header), so
# allow_credentials stays False and Authorization is listed explicitly.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.allowed_origins(),
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "If-None-Match"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Add HSTS in production. Only meaningful behind TLS (the header tells browsers to
    pin HTTPS for max-age), so it's prod-gated — in dev over http it would be ignored
    anyway, and asserting it there would just be noise. Cheap: one header per response."""
    response = await call_next(request)
    if config.is_production():
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


# The data routes below are plain `def`, not `async def`: their DuckDB queries are synchronous,
# so FastAPI runs them in its threadpool. As coroutines they ran ON the event loop and one query
# (tens of ms for a viewport of buildings) stalled every other request of the worker — including
# ones only waiting for the session authority. Each request queries through its own
# `db.cursor()` (DuckDB's per-thread handle), and DuckDB releases the GIL while executing.


def _require_aoi(aoi: str) -> None:
    if aoi not in db.aoi_codes:
        raise HTTPException(404, f"unknown aoi '{aoi}'. known: {sorted(db.aoi_codes)}")


# ---------- response models ----------

class AOIReference(BaseModel):
    lon: float
    lat: float
    note: str


class AOI(BaseModel):
    aoi_code: str
    name: str
    center_lon: float
    center_lat: float
    side_m: float
    phenomenon: str
    footprint_source: str
    narrative: str
    bbox: list[float] = Field(..., description="[minlon, minlat, maxlon, maxlat]")
    # ARCHITECTURE_THREE B4 — InSAR reference point exposed for the ⚓ pin
    reference: AOIReference


class Building(BaseModel):
    building_id: int
    aoi_code: str
    geometry: dict
    height_m: float | None
    soil_class: str | None
    riparian_dist_m: float | None
    shoreline_dist_m: float | None
    reclaimed_land: bool | None
    latest_velocity_mm_yr: float | None
    latest_displacement_mm: float | None
    latest_coherence: float | None
    latest_composite_risk: float | None
    # Permanent building identity issued by the twin (M5.2 Workstream 2) — additive. None unless the
    # twin LINKED this building of the loaded generation; building_id stays a generation-scoped index.
    wsp_id: str | None = None


class BuildingAtDate(BaseModel):
    building_id: int
    aoi_code: str
    geometry: dict
    height_m: float | None
    soil_class: str | None
    displacement_mm: float | None
    velocity_mm_yr: float | None
    coherence: float | None
    wsp_id: str | None = None      # see Building.wsp_id


class TimeSeriesPoint(BaseModel):
    date: str
    displacement_mm: float
    velocity_mm_yr: float | None
    coherence: float | None


class BuildingTimeSeries(BaseModel):
    building_id: int
    aoi_code: str
    soil_class: str | None
    riparian_dist_m: float | None
    shoreline_dist_m: float | None
    series: list[TimeSeriesPoint]
    wsp_id: str | None = None      # see Building.wsp_id


# ---------- endpoints ----------

@app.get("/health")
async def health() -> dict:
    # `authorization` lets an operator confirm every instance runs the M3 enforcement path
    # (a pre-M3 instance does not report it) — SECURITY.md §11.12 rollout.
    from app import session_authority
    return {"ok": True, "aois": sorted(db.aoi_codes),
            "authorization": ("session_authority" if session_authority.required() else "disabled")
            if config.auth_enabled() else "off (no public key)",
            "dataset": _dataset_state()}


def _dataset_state() -> dict:
    """What THIS process serves vs what is active on disk now. Reads the pointer (one small
    file) on each call; never re-validates or reloads anything."""
    loaded = db.dataset.get("generation_id")
    active, pointer_error = None, None
    if db.dataset.get("mode") == "generation":
        try:
            ptr = datasets.read_pointer(Path(db.dataset["data_dir"]))
            active = ptr["generation_id"] if ptr else None
        except datasets.DatasetError as e:
            pointer_error = str(e)
    pending = None
    if db.dataset.get("mode") == "generation":
        pending = (Path(db.dataset["data_dir"]) / datasets.INTENT).exists()
    stale = db.dataset.get("mode") == "generation" and active != loaded
    ready = (db.con is not None and db.dataset.get("mode") == "generation"
             and db.dataset.get("manifest_valid") is True
             and db.dataset.get("database_generation_id") == loaded
             and db.dataset.get("manifest_generation_id") == loaded
             and db.dataset.get("cache_generation_id") == loaded)
    aoi_q = {c: quality.aoi_quality(e) for c, e in sorted(db.entries.items())}
    return {
        "mode": db.dataset.get("mode"),
        "loaded_generation_id": loaded,           # what every bundle of this process comes from
        "database_generation_id": db.dataset.get("database_generation_id"),
        "manifest_generation_id": db.dataset.get("manifest_generation_id"),
        "cache_generation_id": db.dataset.get("cache_generation_id"),
        "manifest_valid": db.dataset.get("manifest_valid", False),
        "active_generation_id": active,           # what data/active.json names right now
        "serving_active_generation": bool(loaded) and not stale and pointer_error is None,
        "restart_required": stale,
        "data_ready": ready,
        "pointer_error": pointer_error,
        "publication_pending": pending,           # an interrupted publication awaits `recover`
        "audit_at_startup": db.dataset.get("audit_at_startup"),
        # How the served generation was verified at startup: checks reused through receipts vs
        # scanned, rejection reasons, bytes hashed (docs/DATASETS.md §13), and the startup phases.
        "startup_validation": db.dataset.get("startup_validation"),
        "startup_ms": db.dataset.get("startup_ms"),
        "provenance": {c: p["status"] for c, p in sorted(db.provenance.items())},
        # M7 quality status per AOI, evaluated NOW (scripts/quality.py): epochs per stack against the
        # 24-epoch gate, temporal gaps flagged against the provisional 36-day limit, freshness against
        # the provisional 90-day limit, external validation, and whether drift is reportable.
        "quality": aoi_q,
        "stale_aois": sorted(c for c, q in aoi_q.items() if q["freshness"]["state"] == "stale"),
        # Buildings of the loaded generation the twin linked to a permanent identity (wsp_id); 0 = no map.
        "identity_links": len(db.identity),
    }


@app.get("/health/dataset")
def dataset_health():
    """Dataset readiness of this process. 200 when it serves a validated generation whose
    database, manifest and bundle cache all carry the same id — even if a NEWER generation has
    since been activated (then `restart_required` is true: it keeps serving, and says so, the
    generation it loaded). 503 when it serves no validated generation (unversioned mode)."""
    state = _dataset_state()
    return JSONResponse(status_code=200 if state["data_ready"] else 503, content=state)


@app.get("/health/authority")
def authority_health():
    """Readiness: can this instance obtain session decisions right now? 503 → every data
    request is being refused (fail closed). Counts only, no tokens."""
    from app import session_authority
    ok, body = session_authority.health()
    body["decisions"] = session_authority.stats()
    return JSONResponse(status_code=200 if ok else 503, content=body)


@app.get("/aoi/{code}/bundle", dependencies=[Depends(rate_limit)])
async def aoi_bundle(code: str, request: Request) -> Response:
    """Binary bundle: header(JSON) + packed typed-array payload. Served from RAM.

    Caching: strong ETag derived from the payload bytes. `Cache-Control: no-cache`
    forces the browser to revalidate every load, but a matching `If-None-Match`
    short-circuits to a 5-byte 304. This avoids the trap of `immutable`, which
    would let a stale (pre-alignment-fix) bundle live in the browser cache
    forever and silently break parseBundle.
    """
    payload = db.bundles.get(code)
    if payload is None:
        raise HTTPException(404, f"unknown aoi '{code}'")
    etag = db.bundle_etags[code]
    if request.headers.get("if-none-match") == etag:
        # 304 revalidation: NOT metered. A legit frontend revalidates on every AOI re-open,
        # so a cached hit is the signature of normal use — only a fresh 200 (what a scraper
        # always gets) counts toward the §8 company-detection signal.
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})

    # Meter the full pull (only when a Weespas sink is wired). Runs AFTER the response is
    # sent (BackgroundTask), so the map never waits on it. This is what makes a direct
    # curl-the-bundle scraper visible to company-detection, not just frontend clicks.
    background = None
    if usage_metering_enabled():
        background = BackgroundTask(
            meter_bundle_fetch, request.headers.get("authorization"), code
        )
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={
            "ETag": etag,
            "Cache-Control": "no-cache",
            "Content-Length": str(len(payload)),
            "X-Dataset-Generation": db.dataset.get("generation_id") or "unversioned",
        },
        background=background,
    )


@app.get("/aois", response_model=list[AOI], dependencies=[Depends(rate_limit)])
def list_aois() -> list[AOI]:
    cur = db.cursor()
    rows = cur.execute(
        """
        SELECT aoi_code, name, center_lon, center_lat, side_m, phenomenon,
               footprint_source, narrative,
               bbox_minlon, bbox_minlat, bbox_maxlon, bbox_maxlat,
               reference_lon, reference_lat, reference_note
        FROM aoi_registry
        ORDER BY aoi_code
        """
    ).fetchall()
    return [
        AOI(
            aoi_code=r[0], name=r[1],
            center_lon=r[2], center_lat=r[3], side_m=r[4],
            phenomenon=r[5], footprint_source=r[6], narrative=r[7],
            bbox=[r[8], r[9], r[10], r[11]],
            reference=AOIReference(lon=r[12], lat=r[13], note=r[14]),
        )
        for r in rows
    ]


@app.get("/buildings", response_model=list[Building], dependencies=[Depends(rate_limit)])
def buildings_in_bbox(
    aoi: str = Query(..., description="AOI code; see /aois"),
    minlon: float = Query(...),
    minlat: float = Query(...),
    maxlon: float = Query(...),
    maxlat: float = Query(...),
    limit: int = Query(5000, le=20000),
) -> list[Building]:
    _require_aoi(aoi)
    cur = db.cursor()
    bbox_wkt = (
        f"POLYGON(({minlon} {minlat}, {maxlon} {minlat}, "
        f"{maxlon} {maxlat}, {minlon} {maxlat}, {minlon} {minlat}))"
    )
    rows = cur.execute(
        """
        SELECT
            v.building_id, v.aoi_code,
            ST_AsGeoJSON(v.geom),
            v.height_m, v.soil_class,
            v.riparian_dist_m, v.shoreline_dist_m, v.reclaimed_land,
            v.latest_velocity_mm_yr, v.latest_displacement_mm,
            v.latest_coherence, v.latest_composite_risk
        FROM v_building_latest v
        WHERE v.aoi_code = ?
          AND ST_Intersects(v.geom, ST_GeomFromText(?))
        LIMIT ?
        """,
        [aoi, bbox_wkt, limit],
    ).fetchall()
    return [
        Building(
            building_id=r[0], aoi_code=r[1],
            geometry=json.loads(r[2]),
            height_m=r[3], soil_class=r[4],
            riparian_dist_m=r[5], shoreline_dist_m=r[6], reclaimed_land=r[7],
            latest_velocity_mm_yr=_finite_or_none(r[8]),
            latest_displacement_mm=_finite_or_none(r[9]),
            latest_coherence=_finite_or_none(r[10]),
            latest_composite_risk=_finite_or_none(r[11]),
            wsp_id=db.identity.get((r[1], r[0])),
        )
        for r in rows
    ]


@app.get("/buildings/at-date", response_model=list[BuildingAtDate], dependencies=[Depends(rate_limit)])
def buildings_at_date(
    aoi: str = Query(...),
    minlon: float = Query(...),
    minlat: float = Query(...),
    maxlon: float = Query(...),
    maxlat: float = Query(...),
    obs_date: str = Query(..., description="YYYY-MM-DD; nearest <= will be used"),
    limit: int = Query(5000, le=20000),
) -> list[BuildingAtDate]:
    """Per-building displacement / velocity at the slider date. Drives the time animation."""
    _require_aoi(aoi)
    cur = db.cursor()
    bbox_wkt = (
        f"POLYGON(({minlon} {minlat}, {maxlon} {minlat}, "
        f"{maxlon} {maxlat}, {minlon} {maxlat}, {minlon} {minlat}))"
    )
    rows = cur.execute(
        """
        WITH at_date AS (
            SELECT s.building_id, s.aoi_code,
                   s.displacement_mm, s.velocity_mm_yr, s.coherence,
                   ROW_NUMBER() OVER (PARTITION BY s.aoi_code, s.building_id
                                      ORDER BY s.observation_date DESC) AS rn
            FROM subsidence_time_series s
            WHERE s.aoi_code = ?
              AND s.observation_date <= CAST(? AS DATE)
        )
        SELECT b.building_id, b.aoi_code, ST_AsGeoJSON(b.geom),
               b.height_m, b.soil_class,
               a.displacement_mm, a.velocity_mm_yr, a.coherence
        FROM buildings b
        JOIN at_date a
          ON a.building_id = b.building_id
         AND a.aoi_code   = b.aoi_code
         AND a.rn         = 1
        WHERE b.aoi_code = ?
          AND ST_Intersects(b.geom, ST_GeomFromText(?))
        LIMIT ?
        """,
        [aoi, obs_date, aoi, bbox_wkt, limit],
    ).fetchall()
    return [
        BuildingAtDate(
            building_id=r[0], aoi_code=r[1],
            geometry=json.loads(r[2]),
            height_m=r[3], soil_class=r[4],
            displacement_mm=r[5], velocity_mm_yr=r[6], coherence=r[7],
            wsp_id=db.identity.get((r[1], r[0])),
        )
        for r in rows
    ]


@app.get("/buildings/{building_id}/timeseries", response_model=BuildingTimeSeries,
         dependencies=[Depends(rate_limit)])
def building_timeseries(building_id: int, aoi: str = Query(...)) -> BuildingTimeSeries:
    _require_aoi(aoi)
    cur = db.cursor()
    meta = cur.execute(
        """
        SELECT soil_class, riparian_dist_m, shoreline_dist_m
        FROM buildings WHERE building_id = ? AND aoi_code = ?
        """,
        [building_id, aoi],
    ).fetchone()
    if meta is None:
        raise HTTPException(404, "building not found")
    rows = cur.execute(
        """
        SELECT observation_date, displacement_mm, velocity_mm_yr, coherence
        FROM subsidence_time_series
        WHERE building_id = ? AND aoi_code = ?
        ORDER BY observation_date
        """,
        [building_id, aoi],
    ).fetchall()
    return BuildingTimeSeries(
        building_id=building_id, aoi_code=aoi,
        soil_class=meta[0], riparian_dist_m=meta[1], shoreline_dist_m=meta[2],
        series=[
            TimeSeriesPoint(
                date=str(r[0]), displacement_mm=r[1],
                velocity_mm_yr=r[2], coherence=r[3],
            )
            for r in rows
        ],
        wsp_id=db.identity.get((aoi, building_id)),
    )


@app.get("/buildings/summaries", dependencies=[Depends(rate_limit)])
def building_summaries_page(
    aoi: str = Query(..., description="AOI code; see /aois"),
    limit: int = Query(1000, ge=1, le=5000),
    offset: int = Query(0, ge=0),
) -> dict:
    """Building-level InSAR summaries keyed by the permanent identity `wsp_id` (M7; scripts/
    building_summaries.py). `wsp_id` comes only from the identity map the twin produced for the
    loaded generation: an unlinked building is returned with `wsp_id: null` and `identity.state:
    "unresolved"`, never dropped. A building without a measured pixel is `unobserved` with coverage
    state `unavailable` — never stable. East-west drift appears only for a validated decomposition."""
    _require_aoi(aoi)
    if db.dataset.get("mode") != "generation" or aoi not in db.entries:
        raise HTTPException(409, "building summaries need a validated dataset generation (none is loaded)")
    gen_dir = datasets.generation_dir(Path(db.dataset["data_dir"]), db.dataset["generation_id"])
    manifest = {"generation_id": db.dataset["generation_id"], "aois": db.entries}
    try:
        ctx, rows = building_summaries.summaries(gen_dir, manifest, db.identity, aoi, con=db.cursor(),
                                                 limit=limit, offset=offset)
    except building_summaries.Refused as e:
        raise HTTPException(422, str(e)) from None
    return {"format": building_summaries.FORMAT, "generation_id": db.dataset["generation_id"],
            "manifest_sha256": db.dataset.get("manifest_sha256"), "aoi": ctx,
            "identity": {"mechanism": building_summaries.IDENTITY_MECHANISM, "links_loaded": len(db.identity)},
            "limit": limit, "offset": offset, "count": len(rows), "counts": building_summaries.counts(rows),
            "summaries": rows}


@app.get("/risk-summary", dependencies=[Depends(rate_limit)])
def risk_summary(aoi: str = Query(...)) -> dict:
    _require_aoi(aoi)
    cur = db.cursor()
    # Unmeasured buildings carry NaN velocity/coherence (and NULL composite): they are
    # counted separately and excluded from every statistic, so "no data" can neither
    # poison an average to NaN nor be averaged in as a reading.
    row = cur.execute(
        """
        WITH m AS (
            SELECT
                CASE WHEN isnan(latest_velocity_mm_yr) THEN NULL ELSE latest_velocity_mm_yr END AS vel,
                CASE WHEN isnan(latest_composite_risk) THEN NULL ELSE latest_composite_risk END AS risk,
                CASE WHEN isnan(latest_coherence)      THEN NULL ELSE latest_coherence      END AS coh
            FROM v_building_latest
            WHERE aoi_code = ?
        )
        SELECT
            COUNT(*),
            AVG(vel),
            QUANTILE_CONT(vel, 0.05),
            SUM(CASE WHEN vel < -10 THEN 1 ELSE 0 END),
            AVG(risk),
            AVG(coh),
            COUNT(*) - COUNT(vel)
        FROM m
        """,
        [aoi],
    ).fetchone()
    return {
        "aoi": aoi,
        "n_buildings": row[0],
        "avg_velocity_mm_yr": row[1],
        "p05_velocity_mm_yr": row[2],   # most-negative tail (worst subsiders)
        "n_severe_subsidence": row[3],
        "avg_composite_risk": row[4],
        "avg_coherence": row[5],
        "n_unmeasured": row[6],         # no InSAR measurement — excluded above, not "stable"
    }
