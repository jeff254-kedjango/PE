"""M12 — the TWIN side of the Weespas owner journey (weespas-frontend/e2e/property-condition.e2e.cjs), started by
weespas-frontend/e2e/run-auth-e2e.sh when E2E_TWIN=1 (default off: every other journey is untouched).

    python -m PE.twin.e2e.m12_twin_side serve --work DIR --port N --weespas-url URL --jwt-public-key PEM
        --introspection-secret S --authority-public-key PEM --authority-kid KID --points POINTS.json --state STATE.json
    python -m PE.twin.e2e.m12_twin_side link  --state STATE.json BUNDLE.json --out RESULT.json
    python -m PE.twin.e2e.m12_twin_side query --state STATE.json "SELECT …"        (read-only, JSON rows on stdout)

`serve` reuses twin/e2e/stack.py for everything it already does (a disposable PostgreSQL + PostGIS cluster, the
provisioned role model, every migration incl. 0028) and then, for THIS journey:

  * trusts the REAL Weespas of the run: the twin API verifies session tokens and ownership attestations with Weespas's
    own RS256 public key, introspects every session at Weespas's /internal/auth/introspect, and the twin database
    verifies the assertions Weespas's session authority signs (its public key is registered here, profile twin-session,
    as an operator registers it). No authority stub takes part;
  * issues ONE development building identity with the DEVDATA pathway (PE.twin.identity.development.register) for a
    GENUINE M4 candidate footprint read from the M6 tiles (--points names the candidate) — origin simulated, admission
    evidence artificial_test_fixture: a development identity, never a real-data admission;
  * writes a SYNTHETIC IFC file georeferenced onto that footprint (twin/tests/m12_bim_fixtures.py) and one outside the
    supported profile, for the upload steps;
  * starts the real twin API (TWIN_ENV=development, TWIN_BIM_ROOT in the work directory) and waits until it is ready.

`link` is the twin worker's half of the EXISTING reference workflow (python -m PE.twin.identity link-references):
it resolves the listings of a Weespas reference bundle against the registry and writes the result Weespas applies.
`query` reads the twin database for the spec's assertions (superuser of the throwaway cluster, read-only transaction).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from PE.twin.e2e import stack

DISPOSABLE = "pe-demo-seed:disposable (M12 owner journey, throwaway cluster)"


def _serve(a) -> int:
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool
    from PE.ops.db import assertions as A
    from PE.twin.identity import development as DEV
    from PE.twin.tests import m12_bim_fixtures as F

    work = a.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    logs = work / "logs"
    logs.mkdir(exist_ok=True)
    api = None
    cluster = None
    try:
        seeded = stack.seed(work)
        cluster, db = seeded["cluster"], seeded["db"]
        # the REAL Weespas session authority's database-assertion key, registered as an operator does
        prof = A.PROFILES["twin-session"]
        su = create_engine(cluster.url(db.name), poolclass=NullPool)
        with su.begin() as c:
            A.register_key(c, kid=a.authority_kid, issuer=prof["issuer"], audience=prof["audience"],
                           public_pem=a.authority_public_key.read_text(), purposes=prof["purposes"],
                           presenters=list(prof["presenters"]), max_lifetime_s=300)
        cluster.admin(f"COMMENT ON DATABASE {db.name} IS '{DISPOSABLE}'")
        source = json.loads(a.points.read_text())
        pt = source["points"][a.point]
        selection = {"format": DEV.SELECTION_FORMAT,
                     "candidates": [{"candidate_id": pt["candidate_id"], "county": "nairobi", "tile": pt["tile"]}]}
        worker = db.worker()
        try:
            with open(logs / "development-identity.log", "w") as log:
                report = DEV.register(worker, tileset=Path(source["source"]), selection=selection, work=work / "development-identities",
                                      actor="m12-owner-journey", log=lambda m: log.write(f"{m}\n"),
                                      env={"TWIN_ENV": "development", "TWIN_MIGRATION_DATABASE_URL": db.url(db.model.migrator)})
        finally:
            worker.dispose()
        wsp_id = report["candidates"][pt["candidate_id"]].get("wsp_id")
        if not wsp_id:
            raise RuntimeError(f"no development identity was issued: {report.get('outcomes')}")
        with su.connect() as c:
            lon, lat, origin, evidence = c.execute(text(
                """SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)), s.origin_class::text, ad.evidence_class
                     FROM asset s JOIN asset_geometry_version v USING (asset_uid) JOIN v_identity_admission ad USING (asset_uid)
                    WHERE s.wsp_id = :w AND v.superseded_at IS NULL"""), {"w": wsp_id}).one()
        su.dispose()
        ifc, bad = work / "m12-synthetic-building.ifc", work / "m12-synthetic-unsupported.ifc"
        ifc.write_bytes(F.ifc_at_lonlat(float(lon), float(lat)))
        bad.write_bytes(F.synthetic_ifc4(file_schema="IFC4X3_ADD2"))
        bim_root = work / "bim-products"
        bim_root.mkdir(exist_ok=True)
        env = {**os.environ, "TWIN_ENV": "development", "TWIN_STATEMENT_TIMEOUT_MS": "30000",
               "TWIN_DATABASE_URL": db.url(db.model.readonly[0]), "TWIN_REVIEW_DATABASE_URL": db.url(db.model.submitter_roles[0]),
               "TWIN_JWT_PUBLIC_KEY_PATH": str(a.jwt_public_key), "TWIN_JWT_SCOPE": stack.SCOPE, "TWIN_WEESPAS_URL": a.weespas_url,
               "TWIN_WEESPAS_INTROSPECTION_SECRET": a.introspection_secret, "TWIN_BIM_ROOT": str(bim_root),
               "TWIN_API_CONTRIBUTIONS_PER_MINUTE": "100"}
        api = subprocess.Popen([sys.executable, "-m", "PE.twin.api", "--port", str(a.port)], env=env,
                               stdout=open(logs / "twin-api.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
        url = f"http://127.0.0.1:{a.port}"
        stack.wait_http(f"{url}/readyz", name="twin API", timeout=180)
        state = {"api_url": url, "wsp_id": wsp_id, "candidate_id": pt["candidate_id"],
                 "listing_point": {"lon": pt["lon"], "lat": pt["lat"]}, "footprint_centre": {"lon": float(lon), "lat": float(lat)},
                 "identity": {"origin_class": origin, "evidence_class": evidence,
                              "label": "DEVELOPMENT identity for a genuine M4 candidate footprint — not a real-data admission"},
                 "ifc_path": str(ifc), "unsupported_ifc_path": str(bad), "bim_root": str(bim_root),
                 "database": {"superuser_url": cluster.url(db.name), "worker_url": db.url(db.model.readwrite[0])},
                 "logs": str(logs), "note": "SYNTHETIC IFC fixtures; throwaway cluster; nothing here is real-data evidence"}
        tmp = a.state.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, a.state)
        print(f"[m12-twin] ready: {url} (development identity issued; state {a.state})", flush=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, signal.default_int_handler)
        signal.pause()
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        if api is not None:
            try:
                os.killpg(api.pid, signal.SIGTERM)
                api.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
        if a.keep_logs:
            import shutil
            shutil.copytree(logs, a.keep_logs, dirs_exist_ok=True)
        if cluster is not None:
            cluster.stop()


def _link(a) -> int:
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    from PE.twin.identity import references as XR
    state = json.loads(a.state.read_text())
    eng = create_engine(state["database"]["worker_url"], poolclass=NullPool)
    try:
        res = XR.apply_bundle(eng, XR.load_bundle(a.bundle))
    except XR.Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    finally:
        eng.dispose()
    XR.write_private(a.out, res)
    print(json.dumps({"counts": res["counts"], "references": res["references"]}))      # counts only: never an identifier
    return 0


def _query(a) -> int:
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool
    state = json.loads(a.state.read_text())
    eng = create_engine(state["database"]["superuser_url"], poolclass=NullPool)
    try:
        with eng.connect() as c:
            c.execute(text("SET TRANSACTION READ ONLY"))
            rows = [list(r) for r in c.execute(text(a.sql), json.loads(a.params))]
    finally:
        eng.dispose()
    print(json.dumps(rows, default=str))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.e2e.m12_twin_side", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--work", type=Path, required=True)
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--weespas-url", required=True)
    s.add_argument("--jwt-public-key", type=Path, required=True)
    s.add_argument("--introspection-secret", required=True)
    s.add_argument("--authority-public-key", type=Path, required=True)
    s.add_argument("--authority-kid", required=True)
    s.add_argument("--points", type=Path, required=True, help="JSON of genuine M4 candidate points (source tileset + candidates)")
    s.add_argument("--point", default="kilimani")
    s.add_argument("--state", type=Path, required=True)
    s.add_argument("--keep-logs", type=Path)
    k = sub.add_parser("link")
    k.add_argument("--state", type=Path, required=True)
    k.add_argument("bundle", type=Path)
    k.add_argument("--out", type=Path, required=True)
    q = sub.add_parser("query")
    q.add_argument("--state", type=Path, required=True)
    q.add_argument("sql")
    q.add_argument("--params", default="{}")
    a = ap.parse_args(argv)
    return {"serve": _serve, "link": _link, "query": _query}[a.command](a)


if __name__ == "__main__":
    sys.exit(main())
