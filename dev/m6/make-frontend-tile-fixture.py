#!/usr/bin/env python3
"""Writes the SYNTHETIC tile fixtures of the web client's unit tests with the real encoder — a cross-language
contract: what `twin/tiles3d` writes is what `InSAR-Final-main/frontend/src/lib/twin3d` reads.

    PYTHONPATH=<the repository's parent, so that `PE` is importable> \\
        .ci-work/venvs/twin/bin/python dev/m6/make-frontend-tile-fixture.py

Run from the repository root after a change of the tile format; the output is deterministic (the same bytes every
time). Three buildings, no real one: building 0 stands on 1600 m, building 1 on a genuine 0 m and has a courtyard,
building 2 has NO surface elevation and is drawn at the fallback 1600 m. Format /4: positions are WGS 84 ellipsoidal,
h = H + N, with N from the SYNTHETIC test geoid (tiles3d_support.write_geoid: a plane, −16 m at Nairobi) — so the
client tests see a geoid undulation that differs between buildings, like the real one.
"""
import json
import tempfile
from pathlib import Path

import numpy as np

from PE.twin.tests import tiles3d_support as S
from PE.twin.tiles3d import FORMAT, NO_ELEVATION, geodesy, geoid, glb, mesh, validate, wire

ORIGIN = (36.8, -1.3, 1600.0)
OUT = Path("InSAR-Final-main/frontend/src/test-utils/fixtures")
WSP = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC"                 # a TEST identity (scope "test")


def square(x, y, side):
    return [(x, y), (x + side, y), (x + side, y + side), (x, y + side)]


def main() -> int:
    geoms = [[[S.ring_at(ORIGIN, square(0, 0, 10))]],
             [[S.ring_at(ORIGIN, square(40, 0, 20)), S.ring_at(ORIGIN, square(45, 5, 5))[::-1]]],
             [[S.ring_at(ORIGIN, square(100, 50, 8))]]]
    known = np.array([1600.0, 0.0, NO_ELEVATION])
    drawn = np.array([1600.0, 0.0, 1600.0])
    height = np.array([3.0, 12.0, 3.0])
    lonlat = [S.local_to_lonlat(ORIGIN, x, y) for x, y in [(5, 5), (50, 10), (104, 54)]]
    with tempfile.TemporaryDirectory() as tmp:
        model = geoid.load(S.write_geoid(Path(tmp) / "geoid"))
    n_geoid = model.undulation([p[0] for p in lonlat], [p[1] for p in lonlat])
    base_h = drawn + n_geoid                                  # ellipsoidal: where the prism stands in the scene
    origin = (ORIGIN[0], ORIGIN[1], round(float(base_h.mean()), 1))
    m = mesh.build(geoms, base_h - 3.0, base_h + height, origin)
    cands = [f"m4cand:0123456789ab:{k:020x}" for k in range(3)]
    base = {"identity_kind": ["wsp_id", "candidate", "candidate"], "wsp_id": [WSP, "", ""], "candidate_id": cands,
            "evidence_status": ["matched_across_sources", "single_source_record", "under_review"],
            "canonical_source": ["google", "osm", "microsoft"],
            "canonical_footprint_id": ["gob:aaaa", "osm:way/1", "msb:bbbb"],
            "n_sources": np.array([3, 1, 1], np.uint8), "height_m": height.astype(np.float32),
            "height_kind": ["nominal_height_unknown", "source_reported", "nominal_height_unknown"],
            "levels": np.array([-1, 4, -1], np.int16), "base_elevation_m": known.astype(np.float32),
            "drawn_base_m": drawn.astype(np.float32), "geoid_undulation_m": n_geoid.astype(np.float32)}
    transform = geodesy.enu_to_ecef_matrix(*origin)
    extras = {"county": "nairobi", "tile": "r", "processing_run_id": "m4run-0123456789abcdef"}

    # 1. a tile where one building has a permanent identity: building_ref is stored
    data = glb.encode(m.positions, m.feature_ids, m.indices, dict(base, building_ref=[WSP, cands[1], cands[2]]),
                      dict(extras, identity_scope="test"))
    found = validate.check_tile(glb.decode(data), True, 3.0, 400.0, 3.0, "test", transform, model)
    if found:
        raise SystemExit(f"the fixture tile does not validate: {found}")
    (OUT / "m6-tile.glb").write_bytes(data)

    # 2. the same geometry, candidates only: neither building_ref nor wsp_id is stored
    only = dict(base, identity_kind=["candidate"] * 3)
    del only["wsp_id"]
    data2 = glb.encode(m.positions, m.feature_ids, m.indices, only, dict(extras, identity_scope="none"))
    tile2 = glb.decode(data2)
    found = validate.check_tile(tile2, True, 3.0, 400.0, 3.0, "none", transform, model)
    if found or "building_ref" in tile2.table or "wsp_id" in tile2.table:
        raise SystemExit(f"the candidates-only fixture tile is not what it should be: {found}")
    (OUT / "m6-tile-candidates.glb").write_bytes(data2)

    # 3. the wire form of both (tiles3d/wire.py: what the API sends to a client that asks for it): the client's decoder
    #    must give back the .glb beside it, byte for byte
    for name, body in (("m6-tile", data), ("m6-tile-candidates", data2)):
        sent = wire.encode(body)
        if wire.decode(sent) != body:
            raise SystemExit(f"the wire form of {name} does not decode to it")
        (OUT / f"{name}.delta1").write_bytes(sent)

    lon, lat = zip(*lonlat)
    label = (f"SYNTHETIC — written by PE/twin/tiles3d (glb.encode, format {FORMAT}); no real building. Building 0 "
             "stands on 1600 m, building 1 on a genuine 0 m (it has a courtyard), building 2 has NO surface elevation "
             "and is drawn at the fallback 1600 m. Positions are ellipsoidal: drawn + undulation (SYNTHETIC geoid). m6-tile.glb: building 0 has a (test) wsp_id; "
             "m6-tile-candidates.glb: the same geometry, candidates only (no building_ref / wsp_id columns)")
    info = {"label": label, "format": FORMAT, "transform": geodesy.column_major(transform), "origin": origin, "count": 3,
            "vertices": int(len(m.positions)), "triangles": int(len(m.indices)),
            "centres": [[lon[k], lat[k]] for k in range(3)], "base": [1600.0, 0.0, None], "drawn": drawn.tolist(),
            "no_data": NO_ELEVATION, "height": height.tolist(),
            "undulation": [float(np.float32(v)) for v in n_geoid], "wsp_id": WSP, "candidates": cands}
    (OUT / "m6-tile.json").write_text(json.dumps(info, indent=1) + "\n")
    print(f"wrote {OUT}/m6-tile.glb ({len(data)} B), m6-tile-candidates.glb ({len(data2)} B), their .delta1 wire forms, "
          "m6-tile.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
