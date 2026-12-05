"""Phase-A pre-join gates: assert the MintPy run produced honest, joinable data.

Run from backend/:  python -m scripts._verify_prejoin --aoi huruma --track ASCENDING/57

The same gates run inside the join itself (scripts/join_insar.run_join, `gate_record`): this stage is the
early, read-only check of `hyp3_pipeline process`; the join's own gates are what no route can skip.

Exits non-zero (and prints what failed) unless every gate passes:
  - troposphericDelay.method == gacos   → clears the join's dry-run guard + honesty
  - velocity grid is real                → not all-zero / not all-NaN
  - epochs >= 24                         → emit_parquet's hard floor (scripts/quality.MIN_EPOCHS)
  - velocity distribution is sane        → single-to-low-double-digit mm/yr, subsidence negative

Reported, never a pass and never hidden (docs/insar-city-digital-twin/05 §6.6):
  - temporal gaps > 36 days (provisional limit, scripts/quality.MAX_GAP_DAYS) are FLAGGED on
    stderr; the join records them in the generation's manifest.

This is a gate, not a transform: it never writes. It exists so we never join a
fallback (height_correlation) or degenerate velocity field by accident.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

from scripts import quality
from scripts.aois import by_code

BACKEND_DIR = Path(__file__).resolve().parents[1]
MINTPY_DIR = BACKEND_DIR / "data" / "mintpy"


def evaluate(tropo: str, epsg: int, vel: np.ndarray, dates: list | None, *, log=print) -> tuple[list[str], list[str]]:
    """The gates on values already read from a MintPy run: (failures, flags). `dates` is the stack's
    epoch list (None when timeseries.h5 is missing). Pure — no file access — so the gates are
    testable without h5py."""
    fails: list[str] = []
    flags: list[str] = []
    tropo = (tropo or "").lower()
    if tropo != "gacos":
        fails.append(f"tropo method = '{tropo or 'unset'}' (expected 'gacos' — "
                     f"GACOS fell back; join guard will refuse this)")
    if epsg != 4326:
        fails.append(f"EPSG = {epsg} (expected 4326 — reprojection did not take)")

    finite = np.isfinite(vel)
    if not finite.any():
        fails.append("velocity is entirely NaN")
    elif np.allclose(vel[finite], 0.0):
        fails.append("velocity is entirely zero (degenerate inversion)")
    else:
        mm = 1e3 * vel[finite]
        med = float(np.median(mm))
        p5, p95 = (float(x) for x in np.percentile(mm, [5, 95]))
        log(f"  velocity {vel.shape}: median {med:+.2f} mm/yr, p5/p95 {p5:+.2f}/{p95:+.2f}")
        if not (abs(med) < 50 and abs(p5) < 200 and abs(p95) < 200):
            fails.append(f"velocity magnitudes implausible "
                         f"(median {med:+.2f}, p5/p95 {p5:+.2f}/{p95:+.2f} mm/yr)")

    if dates is None:
        fails.append("timeseries.h5 missing")
    else:
        t = quality.temporal_check(dates)
        log(f"  epochs: {t['n_epochs']}")
        if not t["meets_min_epochs"]:
            fails.append(f"only {t['n_epochs']} epochs (emit_parquet requires >= {quality.MIN_EPOCHS})")
        for g in t["gaps_over_limit"]:
            flags.append(f"temporal gap of {g['days']} days ({g['from']} → {g['to']}) exceeds the provisional "
                         f"{quality.MAX_GAP_DAYS}-day limit — FLAGGED, recorded with the generation")
    return fails, flags


GATE_FORMAT = "pe-insar-prejoin-gates/1"


def gate_record(stack: str, tropo: str, epsg: int, vel: np.ndarray, dates: list | None, *,
                missing_products: list[str] | tuple = ()) -> dict:
    """The gates of ONE stack as the record a join keeps in its manifest entry (`quality.prejoin_gates`):
    `passed` is True only when every gate passed. `vel` in m/yr along the line of sight, as in velocity.h5.
    The SAME checks as this stage's CLI (`evaluate`), so joining by any route — `hyp3_pipeline process`, a
    manual or resumed `join_insar`, a Celery join or rebuild, a county `join_many` — applies them, and the
    manifest validator (scripts/quality.entry_gate_errors) refuses a measured entry without a passing record
    at finalize, activation, rollback, serving and twin publication."""
    fails, flags = evaluate(tropo, epsg, vel, dates, log=lambda *a, **k: None)
    if missing_products:
        fails.insert(0, f"MintPy products missing: {', '.join(missing_products)} (product incomplete)")
    return {"format": GATE_FORMAT, "stack": stack, "passed": not fails, "failures": fails, "flags": flags,
            "tropo_method": (tropo or "").lower() or None, "epsg": epsg,
            "checks": ["products_complete", "troposphere_gacos", "epsg_4326", "velocity_not_nodata",
                       "velocity_not_degenerate", "velocity_plausible", f"epochs_ge_{quality.MIN_EPOCHS}"]}


def verify(run_dir: Path) -> list[str]:
    """Return a list of failure messages (empty ⇒ all gates pass). Flags go to stderr."""
    import h5py

    vel_path = run_dir / "velocity.h5"
    ts_path = run_dir / "timeseries.h5"

    if not vel_path.exists():
        return [f"velocity.h5 missing in {run_dir} — MintPy did not finish"]

    with h5py.File(vel_path) as f:
        tropo = str(f.attrs.get("mintpy.troposphericDelay.method", "")).lower()
        epsg = int(f.attrs.get("EPSG", 4326))
        vel = np.asarray(f["velocity"], dtype=np.float32)

    dates = None
    if ts_path.exists():
        with h5py.File(ts_path) as f:
            dates = [d.decode() if isinstance(d, bytes) else str(d) for d in np.asarray(f["date"])]
    fails, flags = evaluate(tropo, epsg, vel, dates)
    for m in flags:
        print(f"  ⚠ {m}", file=sys.stderr)
    return fails


def main() -> None:
    p = argparse.ArgumentParser(description="Phase-A pre-join verification gates")
    p.add_argument("--aoi", required=True)
    p.add_argument("--track", default=None,
                   help='"<flight>/<path>"; required where the AOI does not name exactly one ascending track '
                        '(scripts/aois.resolve_track)')
    args = p.parse_args()

    aoi = by_code(args.aoi)
    from scripts.aois import TrackRequired, resolve_track
    try:
        track = resolve_track(aoi, args.track)
    except (TrackRequired, ValueError) as e:
        sys.exit(f"ERROR: {e}")
    run_dir = MINTPY_DIR / f"{aoi.code}_{track.replace('/', '_')}"
    print(f"  checking {run_dir}")
    fails = verify(run_dir)
    if fails:
        print("\n  ✗ PRE-JOIN GATES FAILED:", file=sys.stderr)
        for m in fails:
            print(f"    - {m}", file=sys.stderr)
        sys.exit(1)
    print("\n  ✓ all pre-join gates passed — safe to join")


if __name__ == "__main__":
    main()
