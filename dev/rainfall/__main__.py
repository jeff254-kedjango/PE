"""python3 -m rainfall <command> --provider tamsat|imerg --start YYYY-MM --end YYYY-MM   (from dev/, system Python + GDAL)

  plan      what would be fetched: URLs, published sizes, the download limit (no data download)
  acquire   download the provider files (resumable; IMERG needs NASA Earthdata Login: ~/.netrc or EARTHDATA_*)
  process   cut the corrected M3 processing window from every acquired month (native cells, native unit)
  validate  completeness, integrity, grid, value-range, NoData and unit checks → reports/…/validation-*.json
  bundle    a twin-ingestion bundle (both providers may be given: --provider tamsat --provider imerg)
  status    what the data root holds for the provider

Exit status: 0 success / PASS, 1 failures or FAIL, 2 usage or configuration error, 3 blocked by missing credentials.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import fetch, pipeline
from .providers import months, parse_month


def _ranges(a):
    out = []
    for key in a.provider:
        p = pipeline.provider(key)
        start = parse_month(a.start) if a.start else p.first_month
        end = parse_month(a.end) if a.end else p.last_month
        out.append((p, start, end))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m rainfall", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "acquire", "process", "validate", "bundle", "status"))
    ap.add_argument("--provider", action="append", required=True, choices=("tamsat", "imerg"))
    ap.add_argument("--start", help="first month YYYY-MM (default: the provider's first month)")
    ap.add_argument("--end", help="last month YYYY-MM (default: the latest month verified on the archive)")
    ap.add_argument("--data-root", type=Path, default=None, help="default $PE_RAINFALL_DATA_ROOT or ~/.local/share/pe-rainfall")
    ap.add_argument("--derived-root", type=Path, default=None, help="M3 derived area with the corrected extents")
    ap.add_argument("--timeout", type=int, default=fetch.MAX_READ_TIMEOUT_S,
                    help=f"read inactivity timeout, 5-{fetch.MAX_READ_TIMEOUT_S} s (connections: {fetch.CONNECT_TIMEOUT_S} s)")
    ap.add_argument("--retries", type=int, default=6)
    a = ap.parse_args(argv)
    if not 5 <= a.timeout <= fetch.MAX_READ_TIMEOUT_S or a.retries < 1:
        ap.error(f"--timeout must be 5-{fetch.MAX_READ_TIMEOUT_S} and --retries >= 1")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = (a.data_root or pipeline.default_root()).expanduser().resolve()
    try:
        reqs = _ranges(a)
        for p, s, e in reqs:
            from .providers import check_range
            check_range(p, s, e)
    except ValueError as exc:
        ap.error(str(exc))
    if a.command == "bundle":
        path, doc = pipeline.bundle(reqs, root)
        print(json.dumps({"bundle": str(path), "bundle_sha256": doc["bundle_sha256"],
                          "layers": {k: v["gate"] for k, v in doc["layers"].items()},
                          "raster_assets": len(doc["raster_assets"])}, indent=1))
        return 0 if all(v["gate"] == "PASS" for v in doc["layers"].values()) else 1
    rc = 0
    for p, s, e in reqs:
        if a.command == "plan":
            out = {"provider": p.key, "months": sum(1 for _ in months(s, e)), "first_url": p.url(*s), "last_url": p.url(*e),
                   "download_limit_bytes": p.download_limit, "largest_verified": p.largest_verified_ref,
                   "auth": p.auth or "none", "credentials_found": (fetch.earthdata_credentials() is not None)
                   if p.auth == "earthdata" else None}
        elif a.command == "acquire":
            out = pipeline.acquire(p, s, e, root, timeout=a.timeout, retries=a.retries)
            if any(v.startswith("BLOCKED") for v in out["failed"].values()):
                rc = max(rc, 3)
            elif out["failed"]:
                rc = max(rc, 1)
        elif a.command == "process":
            out = pipeline.process(p, s, e, root, extent=pipeline.m3_extent(a.derived_root))
            rc = max(rc, 1 if out["failed"] else 0)
        elif a.command == "validate":
            out = pipeline.validate(p, s, e, root)
            rc = max(rc, 0 if out["status"] == "PASS" else 1)
        else:
            man = pipeline.load_manifest(root) if (root / "manifest.json").exists() else {"files": {}}
            recs = [r for r in man["files"].values() if r.get("provider") == p.key]
            out = {"provider": p.key, "data_root": str(root),
                   "originals": sum(r["role"] == "provider_original" for r in recs),
                   "crops": sum(r["role"] == "processed_crop" for r in recs),
                   "months": sorted({r["month"] for r in recs})[:3] + ["…"] if len(recs) > 3 else sorted({r["month"] for r in recs})}
        print(json.dumps(out, indent=1, default=str))
    return rc


if __name__ == "__main__":
    sys.exit(main())
