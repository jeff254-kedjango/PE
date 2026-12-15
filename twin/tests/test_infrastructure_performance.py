"""The bounded spatial reads of the M10 infrastructure API, measured on a SYNTHETIC workload of stated size in a
throwaway PostgreSQL (EXPLAIN ANALYZE + repeated timings).

THIS IS SYNTHETIC-WORKLOAD EVIDENCE AND NOTHING MORE: invented records spread uniformly over three invented county
squares, on a disposable cluster with fsync off, on whatever machine runs the test. It shows that each read is
bounded and which index it uses — it is not a capacity statement, not a latency commitment and says nothing about a
real infrastructure dataset (none exists). Set TWIN_M10_PERF_OUT to keep the measurement; TWIN_M10_PERF_PER_CELL
sets the workload (records per county × family; default 1000 → 15 000 records)."""
from __future__ import annotations

import json
import os
import statistics
import time

from PE.twin.api import infrastructure as API

from .infrastructure_support import AUTHORITY, compact_box, county_squares, grant, ingest, q, restricted, reviewer_engine, synthetic_bundle

PER_CELL = int(os.environ.get("TWIN_M10_PERF_PER_CELL", "1000"))
REPEATS = 15
BOX = compact_box("KE-30")                       # about 87 km² (the API's largest configurable box is 100 km²)
GENEROUS_MS = 1500.0                             # a regression guard, not a target


def _timed(fn, k=REPEATS) -> dict:
    fn()                                         # warm
    ms = []
    for _ in range(k):
        t0 = time.perf_counter()
        fn()
        ms.append((time.perf_counter() - t0) * 1000)
    return {"runs": k, "median_ms": round(statistics.median(ms), 2), "p95_ms": round(sorted(ms)[int(0.95 * (k - 1))], 2),
            "max_ms": round(max(ms), 2)}


def test_the_bounded_infrastructure_reads_on_a_synthetic_workload(twin):
    twin.units = county_squares(twin)
    t0 = time.perf_counter()
    rep = ingest(twin, synthetic_bundle(per_cell=PER_CELL, spread=True, c4_public_disclosure="generalised",
                                        decision_ref="TEST FIXTURE: stands in for an Owner decision (synthetic)"))
    ingest_s = time.perf_counter() - t0
    n = PER_CELL * 15
    assert rep["assets"] == n
    with twin.superuser().connect() as c:
        c.exec_driver_sql("ANALYZE")
    grant(twin, AUTHORITY, "utility", "KE-30")
    api, rev = twin.api().raw_connection(), reviewer_engine(twin)
    out = {"evidence": "SYNTHETIC workload on a disposable PostgreSQL (fsync off) — software verification only; not a capacity "
                       "or latency statement about any real dataset",
           "workload": {"records": n, "per_county_per_family": PER_CELL, "counties": 3, "families": 5,
                        "c4_records": rep["by_sensitivity_class"]["C4"], "placement": "uniform over three synthetic county squares",
                        "generalised_cells": q(twin, "SELECT count(*) FROM infrastructure_public_generalised")[0][0]},
           "ingest_seconds": round(ingest_s, 2), "bbox": BOX, "queries": {}}
    try:
        cur = api.cursor()

        def measure(name, sql, params, expect_index=None):
            cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
            plan = "\n".join(r[0] for r in cur.fetchall())
            cur.execute(sql, params)
            rows = len(cur.fetchall())
            t = _timed(lambda: (cur.execute(sql, params), cur.fetchall()))
            out["queries"][name] = {"role": "twin_api (row security on)", "rows": rows, **t, "plan": plan.splitlines()}
            if expect_index:                      # one of the indexes this read is designed for — never a bare sequential scan
                assert any(ix in plan for ix in expect_index.split("|")), (name, plan)
            out["queries"][name]["index_used"] = [ix for ix in (expect_index or "").split("|") if ix and ix in plan]
            assert t["median_ms"] < GENEROUS_MS, (name, t)
            return rows

        page = (*BOX, None, None, None, None, True, None, None, 101)
        got = measure("public assets in a bounding box (page of 100)", API.ASSETS_IN_BBOX_SQL, page, "ix_asset_geometry_geom")
        assert 0 < got <= 101
        roads = (*BOX, "road", "road", "KE-30", "KE-30", True, None, None, 501)
        measure("public roads of one county in a bounding box (page of 500)", API.ASSETS_IN_BBOX_SQL, roads,
                "ix_asset_geometry_geom|ix_infrastructure_asset_lookup")       # the planner picks the more selective of the two
        wsp = q(twin, "SELECT a.wsp_id FROM infrastructure_asset i JOIN asset a USING (asset_uid) WHERE i.sensitivity_class = 'C0' LIMIT 1")[0][0]
        assert measure("one public asset by permanent identifier", API.ASSET_BY_ID_SQL, (wsp, True)) == 1
        cells = (*BOX, None, None, None, None, True, 101)
        measure("generalised cells of sensitive assets in a bounding box", API.GENERALISED_IN_BBOX_SQL, cells,
                "ix_infrastructure_public_generalised_cell")
        # the public reader finds no sensitive row however large the table is
        cur.execute("SELECT count(*) FROM infrastructure_asset WHERE sensitivity_class = 'C4'")
        assert cur.fetchone()[0] == 0
        api.rollback()
        # the audited read of C4 (request + read, two transactions, an audit row per asset): timing of the whole path
        k = [0]

        def audited():
            k[0] += 1
            doc = restricted(rev, {"mode": "area", "county": "KE-30", "family": "utility", "bbox": list(BOX), "limit": 100},
                             "performance measurement (synthetic)", f"req-perf-{k[0]:06d}", AUTHORITY, "authority")
            assert 0 < doc["count"] <= 100
            return doc
        t = _timed(audited, k=8)
        out["queries"]["audited read of sensitive assets in a bounding box (page of 100, incl. audit rows)"] = {
            "role": "twin_reviewer + verified session + grant", "rows": audited()["count"], **t}
        assert t["median_ms"] < 4 * GENEROUS_MS, t
    finally:
        api.close()
        rev.dispose()
    path = os.environ.get("TWIN_M10_PERF_OUT")
    if path:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
