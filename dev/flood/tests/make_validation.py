"""TEST FIXTURE ONLY — validation records of a SYNTHETIC flood run, for the twin's formal-validation tests
(twin/tests/test_flood_formal_validation.py).

    PYTHONPATH=dev /usr/bin/python3 dev/flood/tests/make_validation.py RUN_DIR OUT_DIR

RUN_DIR is the run directory of dev/flood/tests/make_bundle.py. Everything made here is INVENTED: the "observed
extents" are derived from the synthetic product itself with some cells changed (so that the files differ and a score
other than 1.0 results), their "source" is a made-up description, and the "approvals" are TEST-ONLY stand-ins written
to temporary files that replace dev/flood/owner-approvals.json for the duration of one call by patching the module
constant — the harness has no public way to supply an approval. Nothing here is an observation, a validation of any
flood product, or a decision of the Project Owner; none of it ships as policy.

Prints {"records": {name: record}, "approvals": {"threshold": entry, "rule": entry, …}} as JSON on the last line."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import numpy as np
from osgeo import gdal

from flood import validation

gdal.UseExceptions()
LAYER = "flood_terrain_twi"                                             # the synthetic HAND grid has no valid cell
OP = ">="
SOURCE = {"source_id": "TEST-ONLY.synthetic-event-extent", "event": "TEST FIXTURE — no real event",
          "event_date": "2020-04-15", "mapping_method": "TEST FIXTURE — derived from the synthetic product, cells changed",
          "licence": "TEST FIXTURE — none", "authorisation": "TEST FIXTURE — none (not an authorised observation)"}
BY = "TEST FIXTURE (not the Project Owner)"
THRESHOLD = {"id": "TEST-ONLY-threshold-0.6", "decision": "APPROVED", "kind": "csi_threshold", "metric": "csi",
             "threshold": 0.6, "approved_by": BY, "date": "2020-01-01", "reference": "TEST-ONLY"}


def _rule(value: float, layer: str = LAYER) -> dict:
    return {"id": f"TEST-ONLY-rule-{layer}-ge-{value:g}", "decision": "APPROVED", "kind": "binary_extent_rule", "layer": layer,
            "op": OP, "value": value, "approved_by": BY, "date": "2020-01-01", "reference": "TEST-ONLY"}


def _observed(product: Path, out: Path, value: float, keep: float, drop_from_end: bool = False) -> Path:
    """An 'observed extent' on the product's grid: flooded where the product is >= value, with only the first `keep`
    share of those cells kept flooded (the rest become false alarms of the prediction). NoData stays NoData."""
    ds = gdal.Open(str(product))
    band = ds.GetRasterBand(1)
    a = band.ReadAsArray().astype(np.float64)
    ok = np.isfinite(a) & (a != band.GetNoDataValue())
    flooded = np.flatnonzero((ok & (a >= value)).ravel())
    n = max(1, int(round(len(flooded) * keep)))
    obs = np.where(ok, 0, 255).astype(np.uint8).ravel()
    obs[flooded[-n:] if drop_from_end else flooded[:n]] = 1
    drv = gdal.GetDriverByName("GTiff")
    dst = drv.Create(str(out), ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Byte, ["COMPRESS=DEFLATE"])
    dst.SetGeoTransform(ds.GetGeoTransform())
    dst.SetProjection(ds.GetProjection())
    dst.GetRasterBand(1).SetNoDataValue(255)
    dst.GetRasterBand(1).WriteArray(obs.reshape(a.shape))
    dst.FlushCache()
    dst = None
    return out


def _median(product: Path) -> float:
    ds = gdal.Open(str(product))
    band = ds.GetRasterBand(1)
    a = band.ReadAsArray().astype(np.float64)
    ok = np.isfinite(a) & (a != band.GetNoDataValue())
    return float(np.round(np.median(a[ok]), 3))


def main(run_dir: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    bundle = json.loads((run_dir / "flood-bundle.json").read_text(encoding="utf-8"))
    path = {p["county_iso"]: run_dir / p["path"] for p in bundle["products"] if p["layer"] == LAYER}
    v = _median(path["KE-30"])
    v2 = float(np.round(v + 1.0, 3))                                      # ANOTHER rule value
    v28 = _median(path["KE-28"])
    n = [0]

    def rec(name, product, value, keep, approvals, evidence="independent_real", **kw):
        """One record under a TEST-ONLY approvals file (None: the shipped, empty one)."""
        n[0] += 1
        obs = _observed(product, out / f"TEST-ONLY-observed-{n[0]:02d}-{name}.tif", value, keep, **kw)
        score = validation.score_files(product, obs, rule={"op": OP, "value": value})
        args = dict(evidence_class=evidence)
        if evidence == "independent_real":
            args.update(observed_source=SOURCE, run_bundle=bundle)
        if approvals is None:
            return validation.record(score, **args)
        f = out / f"TEST-ONLY-owner-approvals-{n[0]:02d}.json"
        f.write_text(json.dumps({"format": validation.APPROVALS_FORMAT, "approvals": approvals}))
        with mock.patch.object(validation, "OWNER_APPROVALS", f):
            return validation.record(score, **args)

    both = [THRESHOLD, _rule(v)]
    records = {
        # the shipped approvals file (empty)
        "synthetic": rec("synthetic", path["KE-30"], v, 1.0, None, evidence="synthetic_fixture"),
        "exploratory": rec("exploratory", path["KE-30"], v, 0.9, None),
        # one of the two approvals only
        "rule_only": rec("rule-only", path["KE-30"], v, 0.9, [_rule(v)]),
        "threshold_only": rec("threshold-only", path["KE-30"], v, 0.9, [THRESHOLD]),
        # both (TEST-ONLY) approvals
        "formal_pass": rec("formal-pass", path["KE-30"], v, 0.9, both),
        "formal_pass_again": rec("formal-pass-again", path["KE-30"], v, 0.8, both),
        "formal_fail": rec("formal-fail", path["KE-30"], v, 0.2, both),
        # formal for the harness under approvals the twin's registry will NOT hold: another rule value, another threshold
        "formal_other_rule": rec("formal-other-rule", path["KE-30"], v2, 0.9, [THRESHOLD, _rule(v2)]),
        "formal_other_threshold": rec("formal-other-threshold", path["KE-30"], v, 0.9, [{**THRESHOLD, "id": "TEST-ONLY-threshold-0.5",
                                                                                       "threshold": 0.5}, _rule(v)]),
        # another product (another county) of the same run
        "formal_pass_other_product": rec("formal-pass-ke28", path["KE-28"], v28, 0.9, [THRESHOLD, _rule(v28)]),
        "formal_fail_other_product": rec("formal-fail-ke28", path["KE-28"], v28, 0.2, [THRESHOLD, _rule(v28)]),
    }
    return {"records": records, "approvals": {"threshold": THRESHOLD, "rule": _rule(v), "rule_other_product": _rule(v28)},
            "rule_value": v, "other_rule_value": v2}


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]), Path(sys.argv[2]))))
