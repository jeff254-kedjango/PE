"""Exact response equivalence of two InSAR API trees serving the SAME active generation.

    InSAR venv, from the repository root:
    python dev/bench/insar_response_equivalence.py --data DATA_DIR --tree cur=TREE --tree cand=TREE --out FILE

Each tree is imported in its own fresh process (INSAR_DATA_DIR=DATA_DIR, development, auth inert) and
asked the same requests: every AOI bundle (bytes + ETag + generation header), /aois, a bbox of
/buildings and /buildings/at-date per AOI, three /buildings/{id}/timeseries per AOI, /risk-summary
per AOI, and /health/dataset (compared on its pre-existing keys; the candidate adds
`startup_validation` and `startup_ms`). Bodies are compared byte for byte via SHA-256.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess  # nosec B404  # starts the code under test with fixed argv
import sys
from pathlib import Path

NEW_HEALTH_KEYS = {"startup_validation", "startup_ms"}


def collect() -> dict:
    sys.path.insert(0, os.getcwd())
    from fastapi.testclient import TestClient
    from app import main
    out = {}
    with TestClient(main.app) as c:
        aois = c.get("/aois").json()
        out["/aois"] = c.get("/aois").content
        for a in sorted(x["code"] if isinstance(x, dict) and "code" in x else x["aoi_code"] for x in aois):
            r = c.get(f"/aoi/{a}/bundle")
            out[f"/aoi/{a}/bundle"] = r.content
            out[f"/aoi/{a}/bundle#headers"] = json.dumps({k: r.headers.get(k) for k in ("etag", "x-dataset-generation",
                                                                                        "content-type")}).encode()
            meta = next(x for x in aois if (x.get("code") or x.get("aoi_code")) == a)
            bb = meta.get("bbox") or [meta.get(k) for k in ("bbox_minlon", "bbox_minlat", "bbox_maxlon", "bbox_maxlat")]
            q = f"aoi={a}&minlon={bb[0]}&minlat={bb[1]}&maxlon={bb[2]}&maxlat={bb[3]}"
            r = c.get(f"/buildings?{q}&limit=500")
            out[f"/buildings?{a}"] = r.content
            ids = [b["building_id"] for b in r.json()[:3]] if r.status_code == 200 else []
            out[f"/buildings/at-date?{a}"] = c.get(f"/buildings/at-date?{q}&obs_date=2025-06-30&limit=500").content
            for i in ids:
                out[f"/buildings/{i}/timeseries?{a}"] = c.get(f"/buildings/{i}/timeseries?aoi={a}").content
            out[f"/risk-summary?{a}"] = c.get(f"/risk-summary?aoi={a}").content
        h = c.get("/health/dataset").json()
        out["/health/dataset#common"] = json.dumps({k: v for k, v in h.items() if k not in NEW_HEALTH_KEYS},
                                                   sort_keys=True).encode()
    return {k: {"sha256": hashlib.sha256(v).hexdigest(), "bytes": len(v)} for k, v in out.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data")
    ap.add_argument("--tree", action="append", default=[])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--_collect", action="store_true")
    a = ap.parse_args()
    if a._collect:
        print(json.dumps(collect()))
        return 0
    res = {}
    for spec in a.tree:
        name, tree = spec.split("=", 1)
        env = {k: v for k, v in os.environ.items() if not k.startswith("INSAR_")}
        env.update(INSAR_DATA_DIR=a.data, INSAR_ENV="development", PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--_collect"], cwd=tree, env=env,  # nosec B603  # this interpreter re-running this file with the literal --_collect; no shell
                           capture_output=True, text=True, check=True)
        res[name] = json.loads(p.stdout.strip().splitlines()[-1])
    names = list(res)
    keys = sorted(set().union(*[set(r) for r in res.values()]))
    diffs = [k for k in keys if len({json.dumps(res[n].get(k)) for n in names}) != 1]
    out = {"data": a.data, "trees": dict(x.split("=", 1) for x in a.tree), "responses": len(keys),
           "identical": not diffs, "differences": diffs, "per_tree": res}
    if a.out:
        a.out.write_text(json.dumps(out, indent=1))
    print(json.dumps({"responses": len(keys), "identical": not diffs, "differences": diffs}))
    return 0 if not diffs else 1


if __name__ == "__main__":
    sys.exit(main())
