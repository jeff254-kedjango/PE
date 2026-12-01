"""Ingest a rainfall bundle into a DISPOSABLE twin database and check what was registered — the repeatable check
behind "twin ingestion verified" for a real-data bundle.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/rainfall/twin_ingest_check.py ~/.local/share/pe-rainfall/bundles/rainfall-bundle-<sha12>.json \\
        --data-root ~/.local/share/pe-rainfall [--out report.json]

What it does: starts a throwaway PostgreSQL cluster (the test suite's own helper), provisions and migrates a twin
database exactly as a deployment does (roles, grants, every migration), loads the bundle with every file re-hashed
against the data root, ingests it as `twin_worker`, runs the ingester's verification queries as the read-only
`twin_api`, ingests the SAME bundle a second time (it must register nothing), and removes the cluster. No live or
production database is touched and nothing is written to the data root.

The report says whether the bundle's layers hold provider data ("real_data": the bundle does not carry the word
SYNTHETIC in a layer's limitations) — a check on a synthetic bundle is never reported as real-data evidence.

Exit status 0: ingested, every verification count 0, the repeat registered nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin import ingest_rainfall as R
from PE.twin import migrate as M
from PE.twin.tests import conftest as C


COUNTS = {
    "dataset_generation": "SELECT count(*) FROM dataset_generation WHERE source_system = 'rainfall'",
    "raster_asset": "SELECT count(*) FROM raster_asset WHERE storage_area = 'PE_RAINFALL_DATA_ROOT'",
    "provenance": "SELECT count(*) FROM provenance WHERE scope LIKE 'rainfall:%'",
    "processing_input": "SELECT count(*) FROM processing_input",
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--data-root", type=Path, required=True, help="the rainfall data root the bundle was written in")
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    if C.pg_bin() is None:
        print("no PostgreSQL server with PostGIS found (PE_PG_BIN)", file=sys.stderr)
        return 2
    try:
        doc = R.load_bundle(a.bundle, a.data_root)             # format, self-hash, layers, units — and every file re-hashed
    except R.Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    cluster = C.Cluster().start()
    try:
        name = "twin_rain_" + uuid.uuid4().hex[:8]
        C.provision(cluster, name)
        db = C.TwinDB(cluster, name, P.TWIN)
        applied = db.migrate()
        worker, api, su = db.worker(), db.api(), db.superuser()
        try:
            t0 = time.perf_counter()
            first = R.ingest(worker, doc)
            seconds = time.perf_counter() - t0
            verification = R.verify(api)
            second = R.ingest(worker, doc)
            with su.connect() as c:
                rows = {name: c.execute(text(sql)).scalar() for name, sql in COUNTS.items()}
                layers = [dict(r._mapping) for r in c.execute(text("""
                    SELECT a.layer, p.source_id, a.attributes ->> 'units' AS units, a.attributes ->> 'provider' AS provider,
                           a.attributes ->> 'version' AS version, count(*) AS months, min(lower(a.period))::text AS first_month,
                           max(lower(a.period))::text AS last_month, sum(a.bytes)::bigint AS bytes
                      FROM raster_asset a JOIN provenance p USING (provenance_uid)
                     WHERE a.storage_area = 'PE_RAINFALL_DATA_ROOT' GROUP BY 1, 2, 3, 4, 5 ORDER BY 1"""))]
        finally:
            for e in (worker, api, su):
                e.dispose()
    finally:
        cluster.stop()
    synthetic = any("SYNTHETIC" in " ".join(v.get("limitations") or []) for v in doc["layers"].values())
    ok = first.get("registered") is True and not any(verification.values()) and second.get("registered") is False
    report = {"what": "a rainfall bundle ingested into a disposable twin database", "bundle": str(a.bundle),
              "bundle_sha256": doc["bundle_sha256"], "data_root": str(a.data_root), "files_rehashed": len(doc["files"]),
              "real_data": not synthetic, "schema_version": M.latest_version(), "migrations_applied": applied,
              "ingest": first, "ingest_seconds": round(seconds, 3), "verification": verification, "repeat_ingest": second,
              "rows": rows, "layers": layers, "status": "PASS" if ok else "FAIL"}
    out = json.dumps(report, indent=1, default=str)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(out + "\n")
    print(out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
