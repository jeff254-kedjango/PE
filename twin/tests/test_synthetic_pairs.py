"""The synthetic labelled pairs of dev/m5/synthetic_pairs.py (M5.2 WS1.b): the generator is deterministic, its
labels follow from its invented world and never from the matcher, every geometry it writes is read by PostGIS as
intended, and its own projection formulas agree with the database's.

This tests the GENERATOR and the plumbing of the evaluation — not matching quality. Results on synthetic pairs are
synthetic validation; operational matching quality on real data is NOT VERIFIED (12 §12b)."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.twin.identity import matching as M

DEV = Path(__file__).resolve().parents[2] / "dev" / "m5"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"ws1b_{name}", DEV / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("synthetic_pairs")
# The dataset of generator 1.0.0, seed 5201, 600 pairs per profile. A change of this value means the published
# synthetic results no longer describe the dataset the generator writes: bump G.VERSION and re-run the evaluation.
SHA256_V1_SEED_5201 = "8500a5bc8ba0c10334b8fbee59c7931c1bf8b55ac23a951f5bf7b0f0fc190292"


def test_the_dataset_is_reproducible_and_large_enough():
    pairs = G.generate()
    data = G.serialise(pairs)
    assert hashlib.sha256(data).hexdigest() == SHA256_V1_SEED_5201 == hashlib.sha256(G.serialise(G.generate())).hexdigest()
    assert (G.GENERATOR, G.VERSION, G.DEFAULT_SEED) == ("pe-m5-2-synthetic-pairs", "1.0.0", 5201)
    m = G.manifest(pairs, data, 600, G.DEFAULT_SEED)
    assert m["pairs"] == len(pairs) >= 1500 and len(m["by_profile"]) == 3
    assert all(v["pairs"] >= 500 for v in m["by_profile"].values())
    assert set(m["by_truth"]) == {"same", "different", "partial", "not_comparable"}
    assert set(m["by_scenario"]) == set(G.SCENARIOS) and all(n > 0 for n in m["by_scenario"].values())
    for profile in m["by_profile"].values():                             # every scenario occurs in every profile
        assert set(profile["by_scenario"]) == set(G.SCENARIOS)
    for condition in ("shared_wall", "near_neighbour", "replacement", "one_to_many", "many_to_one", "changed_footprint", "multipart",
                      "invalid_ring", "large", "mixed_crs", "crs:4326", "crs:3857", "crs:32736", "height_missing", "within_source",
                      "temporal_update", "merge_event", "split_event", "regularised"):
        assert m["by_condition"].get(condition, 0) >= 10, condition
    assert len({p["pair_id"] for p in pairs}) == len(pairs)
    assert hashlib.sha256(G.serialise(G.generate(seed=5202))).hexdigest() != SHA256_V1_SEED_5201       # the seed matters
    assert "SYNTHETIC" in m["label"] and "not real data" in m["label"]


def test_labels_follow_from_the_invented_world_and_nothing_of_the_matcher_is_used():
    pairs = G.generate(120)
    G.check_labels(pairs)                                                # truth == f(depicted true buildings, lineage)
    for p in pairs:
        a, b = set(p["a_true_buildings"]), set(p["b_true_buildings"])
        if p["truth"] == "same":
            assert a == b and len(a) == 1
        elif p["truth"] == "different":
            assert not ({x.split("#")[0] for x in a} & {x.split("#")[0] for x in b})
    # a wrong label is caught
    broken = [dict(pairs[0], truth="different" if pairs[0]["truth"] == "same" else "same")]
    with pytest.raises(AssertionError):
        G.check_labels(broken)
    # independence: the generator imports the standard library only — no twin package, no database driver
    tree = ast.parse((DEV / "synthetic_pairs.py").read_text())
    imported = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | {
        (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported == {"__future__", "argparse", "hashlib", "json", "math", "random", "sys", "pathlib"}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"twin_match_evaluate", "iou", "ST_Intersection", "psycopg2", "evaluate"}


def test_the_generators_projections_agree_with_the_database_and_its_geometry_is_read_as_intended(twin):
    eng = twin.api()                                                     # the read-only role: evaluation writes nothing
    with eng.connect() as c:
        # own formulas vs PROJ: control points of every profile, written in each CRS and transformed back
        for p in G.PROFILES.values():
            e0, n0 = G.utm_forward(*p["origin"], G.METRIC_SRID)
            lon, lat = G.utm_inverse(e0, n0, G.METRIC_SRID)
            assert abs(lon - p["origin"][0]) < 1e-9 and abs(lat - p["origin"][1]) < 1e-9
            for srid in G.OTHER_CRS:
                for dx, dy in ((0, 0), (7000, -3000), (-12000, 15000)):
                    x, y = G.to_srid(e0 + dx, n0 + dy, srid)
                    d = c.execute(text("SELECT ST_Distance(ST_Transform(ST_SetSRID(ST_MakePoint(:x, :y), :s), 32737), "
                                       "ST_SetSRID(ST_MakePoint(:e, :n), 32737))"), {"x": x, "y": y, "s": srid, "e": e0 + dx, "n": n0 + dy}).scalar()
                    assert d < 0.001, (srid, d)                         # under a millimetre
        pairs = G.generate(60)
        cfg = json.dumps(M.canonical_config())
        seen = set()
        for p in pairs:
            f = c.execute(text("SELECT twin_match_evaluate(ST_GeomFromEWKT(:a), ST_GeomFromEWKT(:b), CAST(:cfg AS jsonb), :ha, :hb, :ca, :cb)"),
                          {"a": p["a_ewkt"], "b": p["b_ewkt"], "cfg": cfg, "ha": p["a_height_m"], "hb": p["b_height_m"],
                           "ca": p["a_confidence"], "cb": p["b_confidence"]}).scalar()
            assert f["band"] in M.BANDS and f["metric_crs"] == "EPSG:32737"
            # unusable data is recognised as such, and usable data is always compared — whatever its CRS or validity
            assert (f["band"] == "not_comparable") == (p["truth"] == "not_comparable"), (p["pair_id"], p["conditions"], f)
            if p["a_srid"] not in (0, G.METRIC_SRID) and f["comparable"]:
                assert f"transformed_from_epsg_{p['a_srid']}" in f["a_geometry_ops"]
            if "multipart" in p["conditions"]:
                assert "multipart" in f["a_geometry_ops"]
            if f["comparable"] and "far" in p["conditions"]:
                assert f["rule"] == "R0_no_overlap"
            assert f["score"] is None or 0 <= f["score"] <= 1
            seen.add(f["band"])
        assert seen == set(M.BANDS)
        c.rollback()
    eng.dispose()
