#!/usr/bin/env python3
"""Independent check of the M6 geoid service (twin/tiles3d/geoid.py) against PROJ.

PROJ's own EPSG operation from EGM2008 height to WGS 84 ellipsoidal height (EPSG:9518 -> EPSG:4979, "Inverse of WGS
84 to EGM2008 height (1)": vgridshift +multiplier=1 on us_nga_egm08_25.tif) is applied with `cs2cs` to seeded random
points over the model window, to grid nodes, to cell edges and to cell centres; the service computes h = H + N for
the same points. Writes a JSON report with the largest difference.

    PYTHONPATH=<repository parent> .ci-work/venvs/twin/bin/python dev/m6/geoid-proj-comparison.py \\
        <GEOID_DIR>/window <GEOID_DIR>/source <REPORT.json>

<GEOID_DIR>/source must hold the verified us_nga_egm08_25.tif. Needs PROJ's `cs2cs` (8.x); no network.
"""
import json
import os
import shutil
import subprocess  # nosec B404  # runs PROJ's cs2cs (resolved by shutil.which) with argument lists, never a shell
import sys
from pathlib import Path

import numpy as np

from PE.twin.tiles3d import geoid


def main(window_dir: str, source_dir: str, report: str) -> int:
    g = geoid.load(Path(window_dir))
    rng = np.random.default_rng(20261204)
    w, s, e, n = g.west, g.south, g.east, g.north
    pts = [np.column_stack([rng.uniform(w, e, 20000), rng.uniform(s, n, 20000)])]
    jj, ii = np.meshgrid(np.arange(0, g.cols, 7), np.arange(0, g.rows, 7))
    nodes = np.column_stack([w + jj.ravel() * g.dx, n - ii.ravel() * g.dy])
    pts += [nodes, nodes[:-1] + [g.dx / 2, 0], nodes[:-1] + [0, -g.dy / 2], nodes[:-1] + [g.dx / 2, -g.dy / 2]]
    p = np.vstack(pts)
    p = p[(p[:, 0] <= e) & (p[:, 1] >= s)]
    big_h = rng.uniform(-50.0, 4500.0, len(p))                     # orthometric heights across the counties' range
    lines = "".join(f"{lat:.12f} {lon:.12f} {h:.6f}\n" for lon, lat, h in zip(p[:, 0], p[:, 1], big_h))
    env = dict(os.environ, PROJ_LIB=f"{source_dir}:/usr/share/proj", PROJ_NETWORK="OFF")
    cs2cs = shutil.which("cs2cs")
    if not cs2cs:
        print("PROJ's cs2cs is needed", file=sys.stderr)
        return 1
    out = subprocess.run([cs2cs, "-d", "9", "EPSG:9518", "EPSG:4979"], input=lines, capture_output=True, text=True,  # nosec B603  # argument list, no shell: cs2cs resolved by shutil.which, literal EPSG codes, coordinates written by this script on stdin
                         env=env, check=True).stdout.split("\n")
    proj_h = np.array([float(line.split()[2]) for line in out if line.strip()])
    ours = g.ellipsoidal(big_h, p[:, 0], p[:, 1])
    if len(proj_h) != len(ours):
        print("cs2cs returned a different number of points", file=sys.stderr)
        return 1
    diff = np.abs(ours - proj_h)
    k = int(np.argmax(diff))
    applied = float(np.abs(proj_h - big_h).min())                  # PROJ really applied a separation (not a no-op)
    res = {"what": "geoid service h = H + N vs PROJ cs2cs EPSG:9518 -> EPSG:4979 (vgridshift on us_nga_egm08_25.tif)",
           "proj": subprocess.run([cs2cs], capture_output=True, text=True).stderr.strip().splitlines()[0],  # nosec B603  # argument list, no shell: the same resolved cs2cs, no arguments (prints its version)
           "model_window_sha256": g.meta["sha256"], "source_sha256": g.meta["source"]["sha256"],
           "points": int(len(p)), "random": 20000, "nodes": int(len(nodes)),
           "max_abs_difference_m": float(diff.max()), "mean_abs_difference_m": float(diff.mean()),
           "worst_point": {"lon": float(p[k, 0]), "lat": float(p[k, 1]), "H": float(big_h[k]),
                           "service_h": float(ours[k]), "proj_h": float(proj_h[k])},
           "smallest_separation_applied_by_proj_m": applied,
           "n_range_m": [float((proj_h - big_h).min()), float((proj_h - big_h).max())],
           "tolerance_m": 0.001, "pass": bool(diff.max() <= 0.001 and applied > 5.0)}
    Path(report).write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({k: res[k] for k in ("points", "max_abs_difference_m", "n_range_m", "pass")}))
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
