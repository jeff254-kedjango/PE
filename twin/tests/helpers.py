"""Deterministic, explicitly SIMULATED test records for the spatial tests and benchmarks. Every row is
labelled: source_system 'test', origin 'simulated', a limitation saying it is a test fixture. The
county extents below are approximate bounding boxes used only to spread synthetic test geometry —
they are not boundaries and are never stored as such."""
from __future__ import annotations

import json
import random

from sqlalchemy import text

# Approximate lon/lat bounding boxes (W, S, E, N) — TEST PLACEMENT ONLY, not county boundaries.
COUNTY_TEST_BBOXES = {
    "nairobi": (36.66, -1.45, 37.10, -1.16),
    "mombasa": (39.56, -4.13, 39.75, -3.94),
    "nakuru": (35.40, -1.20, 36.60, 0.10),
}
FIXTURE_LIMITATION = "synthetic TEST FIXTURE: not an observation, not a real place or building"


def simulated_provenance(conn, *, label: str = "test", layer: str = "test_points", seed: int = 0) -> str:
    """A simulated generation → simulation run → provenance chain (as any role allowed to insert)."""
    gen = conn.execute(text("""
        INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
            manifest_schema_version, created_at, producer, origin_summary, manifest)
        VALUES ('test', :g, repeat('0', 64), 0, now(), CAST(:p AS jsonb), '{simulated}', CAST(:m AS jsonb))
        RETURNING generation_uid::text"""), {"g": f"gen-{label}", "p": json.dumps({"tool": "twin/tests/helpers.py"}),
                                             "m": json.dumps({"fixture": True, "label": label})}).scalar()
    run = conn.execute(text("""
        INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, missing_metadata)
        VALUES (CAST(:g AS uuid), :s, 'simulation', 'twin/tests/helpers.py', 'test', NULL, '{config_id}')
        RETURNING run_uid::text"""), {"g": gen, "s": f"test:{label}"}).scalar()
    conn.execute(text("""
        INSERT INTO simulation_run (run_uid, generator, generator_version, random_seed, seed_derivation, scenario,
            parameters, crs, units, missing_metadata)
        VALUES (CAST(:r AS uuid), 'twin/tests/helpers.py', 'test', :seed, 'fixed', 'uniform test points',
            '{}', 'EPSG:4326', '{"value": "1"}', '{}')"""), {"r": run, "seed": seed})
    return conn.execute(text("""
        INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id,
            source_classification, run_uid, run_kind, method, limitations)
        VALUES (CAST(:g AS uuid), :s, :l, 'simulated', '{simulated}', 'insar.simulation.seed_synthetic', 'synthetic',
            CAST(:r AS uuid), 'simulation', 'uniform random test geometry', ARRAY[:lim])
        RETURNING provenance_uid::text"""), {"g": gen, "s": f"test:{label}", "l": layer, "r": run,
                                             "lim": FIXTURE_LIMITATION}).scalar()


def points(n: int, seed: int = 42) -> list[tuple[float, float, str]]:
    """n deterministic points spread over the three counties' test boxes, weighted by area."""
    rng = random.Random(seed)
    boxes = list(COUNTY_TEST_BBOXES.items())
    weights = [(e - w) * (nn - s) for _, (w, s, e, nn) in boxes]
    out = []
    for _ in range(n):
        name, (w, s, e, nn) = rng.choices(boxes, weights)[0]
        out.append((rng.uniform(w, e), rng.uniform(s, nn), name))
    return out


def insert_observations(conn, prov: str, pts, *, quantity: str = "test_value", page: int = 5000) -> int:
    from psycopg2.extras import execute_values
    cur = conn.connection.cursor()
    rows = [(prov, f"{i}:{quantity}", f"test:point:{i}", quantity, float(i % 97), lon, lat)
            for i, (lon, lat, _c) in enumerate(pts)]
    try:
        for i in range(0, len(rows), page):
            execute_values(cur, """
                INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity, value,
                    unit, uncertainty, uncertainty_kind, observed_at, geom, position_accuracy_m,
                    position_accuracy_basis, method)
                VALUES %s""", rows[i:i + page],
                template="(%s::uuid, 'simulated', %s, %s, %s, %s, '1', NULL, 'unknown', '2026-01-01T00:00:00Z', "
                         "ST_SetSRID(ST_MakePoint(%s, %s), 4326), NULL, 'not_assessed', 'test fixture')",
                page_size=page)
    finally:
        cur.close()
    return len(rows)


def new_ulid(rng: random.Random) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    return "".join(rng.choice(alphabet) for _ in range(26))


def insert_assets_with_footprints(conn, prov: str, pts, *, half_m: float = 6.0, seed: int = 7) -> int:
    """One simulated 'building' asset per point with a square footprint of side 2·half_m metres."""
    from psycopg2.extras import execute_values
    rng = random.Random(seed)
    cur = conn.connection.cursor()
    try:
        ids = [f"wsp:building:{new_ulid(rng)}" for _ in pts]
        execute_values(cur, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES %s",
                       [(i,) for i in ids], template="(%s, 'building', 'simulated')", page_size=5000)
        rows = [(i, lon, lat) for i, (lon, lat, _c) in zip(ids, pts)]
        for k in range(0, len(rows), 5000):
            execute_values(cur, f"""
                INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
                SELECT a.asset_uid, 1,
                       ST_Transform(ST_Expand(ST_Transform(ST_SetSRID(ST_MakePoint(v.lon, v.lat), 4326), 32737),
                                              {half_m}), 4326),
                       CAST('{prov}' AS uuid)
                  FROM (VALUES %s) AS v(wsp_id, lon, lat) JOIN asset a ON a.wsp_id = v.wsp_id""",
                           rows[k:k + 5000], page_size=5000)
    finally:
        cur.close()
    return len(pts)
