"""The throwaway stack of the twin browser suite, and its runner.

    python -m PE.twin.e2e.stack [--keep-running] [--output DIR] [-- playwright args…]

What it does, in order (everything under a private temporary directory; nothing outside it is written except
the Playwright report in --output):

    1  a disposable PostgreSQL cluster (initdb, a free localhost port, trust on loopback) — never a live database
    2  a twin database provisioned with the TWIN role model and migrated (the production procedure)
    3  a SYNTHETIC M4 run built by the M4 pipeline, imported as `artificial_test_fixture`; TEST policies; the
       scenario identities admitted, the run registered and matched (twin/tests/operations_support.py)
    4  a TEST authority standing in for Weespas (authority_stub.py), with a key pair generated for the run
    5  the twin API (twin_api + twin_reviewer credentials, readiness gate ON) and the adjudication worker (twin_worker)
    6  the twin web client: the Vite dev server of InSAR-Final-main/frontend, pointed at 4 and 5
    7  Playwright (the locked tooling of ci/e2e-tools, resolved through NODE_PATH) with state.json describing the
       fixture (identifiers, coordinates) — then everything is stopped and removed

Exit status: Playwright's. Needs: PostgreSQL + PostGIS binaries, the twin virtualenv, `npm ci` done in
InSAR-Final-main/frontend and ci/e2e-tools, and the Playwright Chromium build (ci/test-twin-e2e.sh does all of it).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "InSAR-Final-main" / "frontend"
E2E = Path(__file__).resolve().parent
SCOPE = "insar_telemetry"


def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


def wait_http(url: str, *, timeout: float = 90.0, headers: dict | None = None, name: str = "") -> None:
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=3) as r:
                if r.status < 500:
                    return
        except Exception as exc:                                  # noqa: BLE001 — retried until the deadline
            last = exc
        time.sleep(0.3)
    raise RuntimeError(f"{name or url} did not become ready: {last}")


def write_keys(d: Path) -> tuple[Path, Path]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv, pub = d / "test-authority-private.pem", d / "test-authority-public.pem"
    priv.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    pub.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    priv.chmod(0o600)
    return priv, pub


def seed(work: Path) -> dict:
    """Steps 1–3. Returns the cluster, the database and what the browser tests need to know about the fixture."""
    from PE.ops.db import privileges as P
    from PE.twin.identity import hierarchy as H, matching as M, registration as R
    from PE.twin.tests import inventory_fixture as F
    from PE.twin.tests.conftest import Cluster, TwinDB, pg_bin, provision
    from PE.twin.tests.helpers import simulated_provenance
    from PE.twin.tests.identity_support import build_m4_run
    from PE.twin.tests.operations_support import MS_SCENARIO, SCENARIO, SYSTEM_POLICY, Ops, install_policies, point, ws1_extra

    if pg_bin() is None:
        raise RuntimeError("PostgreSQL server binaries with PostGIS are not installed")
    cluster = Cluster().start()
    provision(cluster, "twin_e2e")
    db = TwinDB(cluster, "twin_e2e", P.TWIN)
    # M7 security hardening: the stub authority's database-assertion key, registered as an operator does
    # (profile twin-session), and the SYNTHETIC reviewers designated in this throwaway database (twin 0021).
    from PE.ops.db import assertions as A
    from PE.twin.tests.conftest import designate_test_operators
    signer, public_pem = A.generate_signer("twin-e2e-authority", A.ISSUER_AUTHORITY)
    key_path = work / "authority-db-assertion.pem"
    key_path.write_text(signer.private_pem)
    os.chmod(key_path, 0o600)
    su = db.superuser()
    try:
        with su.begin() as c:
            prof = A.PROFILES["twin-session"]
            A.register_key(c, kid=signer.kid, issuer=prof["issuer"], audience=prof["audience"], public_pem=public_pem,
                           purposes=prof["purposes"], presenters=list(prof["presenters"]))
    finally:
        su.dispose()
    db.migrate()
    designate_test_operators(db)
    # Two more synthetic pairs for the browser tests only (WS1.b: 'different' and 'not a building' are recorded in
    # the interface too): a Google square and a Microsoft square shifted 4 m — the review band, like SAME.
    extra = ws1_extra()
    e2e_pairs = {"E2E_DIFFERENT": (1500, 1450, 20, 10), "E2E_NOT_A_BUILDING": (1700, 1450, 20, 10)}
    for i, (name, (x, y, wd, h)) in enumerate(e2e_pairs.items()):
        extra["google_183"].append((f"W_{name}", f"6GCRPR00+E{i:03d}", 0.90, F.wkt(F.rect("nairobi", x, y, wd, h))))
        extra["ms_102"].append(F.ms_feature(F.rect("nairobi", x + 4, y, wd, h)))
    info = F.build_raw(work / "raw", extra)
    run_dir, _, _ = build_m4_run(work, raw=work / "raw", info=info)
    runs = {"a": run_dir, "manifest_a": json.loads((Path(run_dir) / "run-manifest.json").read_text())}
    ops = Ops(db, runs)
    ops.import_run("a")
    install_policies(db)
    assets = {name: ops.admit(ops.candidate(name)).wsp_id for name in ("SPLIT", "MERGE_A", "MERGE_B", "DUP", "SAME", "FAR")}
    assets["DUP_M"] = ops.admit(ops.candidate("DUP", "microsoft")).wsp_id

    def candidate_at(box, source: str) -> str:
        """The single-source candidate of an e2e-only pair, found where it was drawn."""
        x, y, wd, h = box
        lon, lat = point((x + (4 if source == "microsoft" else 0), y, wd, h))
        found = ops.rows("""SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
                             WHERE r.processing_run_id = :run AND c.member_sources = ARRAY[:src]
                               AND ST_Intersects(c.geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))""", run=ops.rid, src=source, lon=lon, lat=lat)
        if len(found) != 1:
            raise RuntimeError(f"e2e fixture: {len(found)} {source} candidates at {box}")
        return found[0][0]
    # The Google side of each e2e-only pair gets its identity FIRST, like the scenarios above: registration then
    # holds the Microsoft candidate for review against it and the matcher proposes the pair. (Left to registration,
    # whichever of the two candidates sorts first would become the identity — and the proposal the browser tests
    # open might not exist: this stack failed that way before any browser started.)
    for name, box in e2e_pairs.items():
        assets[name] = ops.admit(candidate_at(box, "google")).wsp_id
    w = db.worker()
    try:
        reg = R.register_run(w, ops.rid, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor="e2e-seed")
        matching = M.run_matching(w, ops.rid)
        with w.begin() as c:
            prov = simulated_provenance(c, label="e2e-units", layer="synthetic_units")
        part = H.register_unit(w, kind="building_part", provenance_uid=prov, basis="synthetic e2e unit", actor_subject="e2e-seed",
                               idempotency_key="e2e-part-000001", parent_wsp_id=assets["FAR"], attributes={"levels": 2})
        dwelling = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic e2e unit", actor_subject="e2e-seed",
                                   idempotency_key="e2e-dwelling-0001", parent_wsp_id=assets["FAR"], attributes={"level": 1})
    finally:
        w.dispose()

    def proposal(cand=None, a=None, b=None) -> str:
        return ops.proposal(candidate_id=cand, a_wsp=a, b_wsp=b)["proposal_uid"]
    cands = {name: ops.candidate(name, "microsoft") for name in ("SAME", "SPLIT_1", "SPLIT_2", "MERGE")}

    for name, box in e2e_pairs.items():
        cands[name] = candidate_at(box, "microsoft")
    state = {
        "label": "SYNTHETIC FIXTURE — no real building, no real account",
        "processing_run_id": ops.rid, "assets": assets, "candidates": cands,
        "points": {name: point(box) for name, box in SCENARIO.items()},
        "ms_points": {name: point(box) for name, box in MS_SCENARIO.items()},
        "proposals": {"SAME": proposal(cands["SAME"], b=assets["SAME"]), "SPLIT_1": proposal(cands["SPLIT_1"], b=assets["SPLIT"]),
                      "MERGE_A": proposal(cands["MERGE"], b=assets["MERGE_A"]), "DUP": proposal(a=assets["DUP"], b=assets["DUP_M"]),
                      **{name: proposal(cands[name], b=assets[name]) for name in e2e_pairs}},
        "units": {"part": part["wsp_id"], "dwelling": dwelling["wsp_id"]},
        "counts": {"identities": ops.scalar("SELECT count(*) FROM asset WHERE kind = 'building'"),
                   "open_review_items": ops.scalar("""SELECT count(*) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                                                       WHERE v.state = 'open' AND p.review_required"""),
                   "registration": reg["outcomes"], "proposals_stored": matching["candidate_asset"]["proposals_stored"]
                   + matching["asset_asset"]["proposals_stored"]},
    }
    return {"cluster": cluster, "db": db, "state": state, "run_dir": Path(run_dir)}


E2E_SURFACE_M = 1500.0      # the level surface of the synthetic terrain AND of the synthetic elevation grid
E2E_HOLE_WEST = 36.8150     # east of this longitude the synthetic elevation grid has no value


def m12_fixture(work: Path, db, state: dict) -> dict:
    """M12: a SYNTHETIC IFC file (twin/tests/m12_bim_fixtures.py — labelled synthetic in its own header) georeferenced
    onto the registered footprint of the admitted fixture building FAR, for the owner-BIM browser journey."""
    from PE.twin.tests import m12_bim_fixtures as F
    eng = db.engine(db.model.readonly[0])
    try:
        with eng.connect() as conn:
            lon, lat = conn.exec_driver_sql(
                """SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a JOIN asset_geometry_version v
                   USING (asset_uid) WHERE a.wsp_id = %s AND v.superseded_at IS NULL""", (state["assets"]["FAR"],)).one()
    finally:
        eng.dispose()
    path = work / "m12-synthetic-building.ifc"
    path.write_bytes(F.ifc_at_lonlat(float(lon), float(lat)))
    return {"wsp_id": state["assets"]["FAR"], "ifc_path": str(path), "lon": float(lon), "lat": float(lat),
            "note": "SYNTHETIC IFC fixture on a development (test) identity — not a real building, not an owner's file"}


def content_3d(work: Path, db, state: dict, run_dir: Path) -> dict:
    """M6: LoD1 tiles of the synthetic run, with the identities of THIS disposable registry (identity scope 'test'),
    and a synthetic level terrain. Built with the real builder and checked with the real validator."""
    from PE.twin.tests import tiles3d_support as S
    from PE.twin.tiles3d import NO_ELEVATION, builder, identity, validate
    grids = S.write_grids(work / "elevation", flat_m=E2E_SURFACE_M)
    # 14 §13: scene heights are ellipsoidal, h = H + N. A SYNTHETIC geoid (a plane with real-world gradients, −16 m at
    # Nairobi) is applied by the real builder to the buildings and by the real converter to the terrain
    geoid_dir = S.write_geoid(work / "geoid")
    # M6-E02/E03: the building grid has NO value east of E2E_HOLE_WEST, so some synthetic buildings have an unknown
    # surface elevation (the terrain tiles stay level: the hole is in what the builder knows, not in the scene)
    S.edit_grid(grids, "nairobi", lambda data, lon, _lat: data.__setitem__((slice(None), lon >= E2E_HOLE_WEST), float("nan")))
    # zoom 12 like the real terrain output (its deepest level): the map over-zooms it at building scale
    terrain = S.write_terrain(work / "terrain", zoom=12, elevation_m=E2E_SURFACE_M, geoid_dir=geoid_dir)
    eng = db.engine(db.model.readonly[0])
    try:
        with eng.connect() as conn:
            doc, stats = identity.export_from_registry(conn, state["processing_run_id"], "test",
                                                       "disposable e2e registry (SYNTHETIC)")
            conn.rollback()
    finally:
        eng.dispose()
    (work / "identity-map.json").write_text(json.dumps(doc))
    tiles = work / "tiles3d"
    # Tiny tiles (the fixture has tens of buildings; the tree must have depth). error_scale: an inner tile of this
    # fixture leaves out buildings ~10 m across, which the default error keeps out of a view from a kilometre away —
    # as it should; the browser tests look for particular buildings, so here every tile in view is refined to its leaves.
    result = builder.build(run_dir, tiles, grids, workers=1, identity_map=work / "identity-map.json", max_per_tile=8,
                           parent_keep=3, error_scale=12.0, subtree_max_tiles=4, geoid_dir=geoid_dir,
                           log=lambda *_: None)
    summary, findings = validate.validate(tiles, deep=True, inventory_run=run_dir, geoid_dir=geoid_dir)
    if findings:
        raise RuntimeError(f"e2e 3D tiles do not validate: {findings[:5]}")
    rows = S.table_rows(tiles)
    by_wsp = {r["wsp_id"]: c for c, r in rows.items() if r.get("wsp_id")}
    # The candidate the browser tests select must be one a click can single out: the synthetic inventory holds
    # footprints that overlap one another (ambiguous and held-for-review cases), and two roofs at one place answer a
    # pick with whichever was drawn last. So: a candidate whose footprint touches no other candidate's.
    import duckdb
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial")
        alone = {r[0] for r in con.execute(f"""
            WITH c AS (SELECT candidate_id, geometry AS g FROM read_parquet('{run_dir}/inventory/building_candidates/*.parquet'))
            SELECT a.candidate_id FROM c a
            WHERE NOT EXISTS (SELECT 1 FROM c b WHERE b.candidate_id <> a.candidate_id AND ST_Intersects(a.g, b.g))""").fetchall()}
    finally:
        con.close()
    candidates = sorted(c for c, r in rows.items() if not r.get("wsp_id") and r["county"] == "nairobi" and c in alone)
    state["twin3d"] = {
        "identity_scope": "test", "surface_m": E2E_SURFACE_M, "buildings": result["totals"]["buildings"],
        "tiles": result["totals"]["tiles"], "wsp_id_rows": summary["wsp_id_rows"], "identity_map": stats,
        # an admitted building and a candidate the browser tests select (by reference; found in the tiles in view)
        "admitted": {"name": "FAR", "wsp_id": state["assets"]["FAR"], "candidate_id": by_wsp.get(state["assets"]["FAR"])},
        "candidate": {"candidate_id": candidates[0]} if candidates else None,
        # building references (wsp_id or candidate) with an UNKNOWN and with a KNOWN surface elevation
        "unknown_elevation": next((r["building_ref"] for c, r in sorted(rows.items())
                                   if r["county"] == "nairobi" and r["base_elevation_m"] == NO_ELEVATION), None),
        "known_elevation": next((r["building_ref"] for c, r in sorted(rows.items())
                                 if r["county"] == "nairobi" and r["base_elevation_m"] != NO_ELEVATION), None),
        "no_surface": summary["no_surface_elevation_rows"],
    }
    return {"tiles": tiles, "terrain": terrain}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.e2e.stack", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output", type=Path, default=None, help="where the Playwright report and artifacts go (default: a temp dir)")
    ap.add_argument("--keep-running", action="store_true", help="start the stack, print its addresses and wait (no tests)")
    ap.add_argument("--tiles3d-root", type=Path, default=None,
                    help="serve this M6 tile output instead of the synthetic one (the bounded REAL-data pilot check)")
    ap.add_argument("--terrain-root", type=Path, default=None, help="serve this M6 terrain output instead of the synthetic one")
    ap.add_argument("--web-build", action="store_true",
                    help="serve a PRODUCTION build of the web client (vite build + vite preview) instead of the dev "
                         "server; built with VITE_TWIN_E2E_HOOKS=1 so the 3D view's test hook exists. For the M6 "
                         "performance campaign (dev/bench/twin/m6): the bundle as shipped, plus that hook")
    ap.add_argument("--config", default="playwright.config.cjs",
                    help="Playwright configuration in twin/e2e (playwright.pilot.config.cjs for the pilot check)")
    ap.add_argument("playwright_args", nargs="*")
    a = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="twin-e2e-"))
    out = (a.output or work / "report").resolve()
    out.mkdir(parents=True, exist_ok=True)
    logs = out / "logs"
    logs.mkdir(exist_ok=True)
    procs: list[subprocess.Popen] = []
    cluster = None

    def spawn(name: str, cmd: list, env: dict, cwd: Path = REPO) -> subprocess.Popen:
        log = open(logs / f"{name}.log", "w")
        p = subprocess.Popen([str(c) for c in cmd], env={**os.environ, **env}, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
        procs.append(p)
        return p

    try:
        t0 = time.monotonic()
        seeded = seed(work)
        cluster, db, state = seeded["cluster"], seeded["db"], seeded["state"]
        print(f"[twin-e2e] database seeded in {time.monotonic() - t0:.1f}s: {state['counts']}", flush=True)
        content = content_3d(work, db, state, seeded["run_dir"])
        if a.tiles3d_root is not None:
            content["tiles"] = a.tiles3d_root.resolve()
            manifest = json.loads((content["tiles"] / "tileset-manifest.json").read_text())
            state["twin3d_pilot"] = {"tiles3d_root": str(content["tiles"]), "identity_scope": manifest["identity"]["scope"],
                                     "processing_run_id": manifest["input"]["processing_run_id"],
                                     "buildings": manifest["totals"]["buildings"], "tiles": manifest["totals"]["tiles"],
                                     "counties": {c: m["buildings"] for c, m in manifest["counties"].items()}}
        if a.terrain_root is not None:
            content["terrain"] = a.terrain_root.resolve()
        print(f"[twin-e2e] 3D content: tiles {content['tiles']} · terrain {content['terrain']} · {state['twin3d']['buildings']} "
              f"synthetic buildings, {state['twin3d']['wsp_id_rows']} with a TEST identity", flush=True)
        priv, pub = write_keys(work)
        authority_port, api_port, web_port, insar_port = free_ports(4)
        secret = "twin-e2e-introspection-secret-" + os.urandom(12).hex()
        web = f"http://127.0.0.1:{web_port}"
        authority = f"http://127.0.0.1:{authority_port}"
        api = f"http://127.0.0.1:{api_port}"
        insar = f"http://127.0.0.1:{insar_port}"
        py = sys.executable
        spawn("authority", [py, "-m", "uvicorn", "PE.twin.e2e.authority_stub:app", "--host", "127.0.0.1", "--port", authority_port,
                            "--log-level", "warning"],
              {"TWIN_E2E_PRIVATE_KEY_PATH": str(priv), "TWIN_E2E_PUBLIC_KEY_PATH": str(pub), "TWIN_E2E_INTROSPECTION_SECRET": secret,
               "TWIN_E2E_WEB_ORIGIN": web, "TWIN_E2E_SCOPE": SCOPE,
               "TWIN_E2E_DB_ASSERTION_KEY_PATH": str(work / "authority-db-assertion.pem"),
               "TWIN_E2E_DB_ASSERTION_KID": "twin-e2e-authority"})
        base = {"TWIN_ENV": "development", "TWIN_STATEMENT_TIMEOUT_MS": "30000"}
        bim_root = work / "bim-products"
        bim_root.mkdir()
        state["m12"] = m12_fixture(work, db, state)
        spawn("twin-api", [py, "-m", "PE.twin.api", "--port", api_port],
              {**base, "TWIN_DATABASE_URL": db.url(db.model.readonly[0]), "TWIN_REVIEW_DATABASE_URL": db.url(db.model.submitter_roles[0]),
               "TWIN_JWT_PUBLIC_KEY_PATH": str(pub), "TWIN_JWT_SCOPE": SCOPE, "TWIN_WEESPAS_URL": authority,
               "TWIN_WEESPAS_INTROSPECTION_SECRET": secret, "TWIN_API_DECISION_WAIT_S": "10",
               "TWIN_TILES3D_ROOT": str(content["tiles"]), "TWIN_TERRAIN_ROOT": str(content["terrain"]),
               # 14 §16: the fixture tiles are built ONCE, before the browser tests; the identity tests of the same
               # run then end identities in this disposable registry (a duplicate correction retires one), after
               # which the API would refuse the tiles as stale. This development stack serves them marked stale
               # (/v1/3d says so); the refusal itself is tested in twin/tests/test_tiles3d_withdrawal.py
               "TWIN_TILES3D_SERVE_STALE": "true",
               # M12: where accepted owner BIM products are written (one directory per product; this run only)
               "TWIN_BIM_ROOT": str(bim_root)})
        spawn("adjudication-worker", [py, "-m", "PE.twin.identity", "adjudications", "--watch", "--poll-s", "0.1"],
              {**base, "TWIN_DATABASE_URL": db.url(db.model.readwrite[0])})
        # The workspace asks the InSAR read app for its study areas on every page; this stack has none (see the stub).
        spawn("insar-absent", [py, "-m", "uvicorn", "PE.twin.e2e.insar_absent_stub:app", "--host", "127.0.0.1", "--port", insar_port,
                               "--log-level", "warning"], {})
        web_env = {"VITE_WEESPAS_API": f"{authority}/api/v1", "VITE_WEESPAS_LOGIN_URL": f"{authority}/login",
                   "VITE_TWIN_API_TARGET": api, "VITE_INSAR_API_TARGET": insar}
        if a.web_build:
            dist = work / "web-dist"
            with open(logs / "web-build.log", "w") as log:
                subprocess.run(["npm", "run", "build", "--", "--outDir", str(dist), "--emptyOutDir"], cwd=FRONTEND, check=True,
                               env={**os.environ, **web_env, "VITE_TWIN_E2E_HOOKS": "1"}, stdout=log, stderr=subprocess.STDOUT)
            spawn("web", ["npx", "--no-install", "vite", "preview", "--outDir", dist, "--port", web_port, "--strictPort",
                          "--host", "127.0.0.1"], web_env, cwd=FRONTEND)
            state["web_build"] = "production build with VITE_TWIN_E2E_HOOKS=1, served by vite preview"
        else:
            spawn("web", ["npm", "run", "dev", "--", "--port", web_port, "--strictPort", "--host", "127.0.0.1"], web_env,
                  cwd=FRONTEND)
        wait_http(f"{authority}/login", name="test authority")
        wait_http(f"{api}/readyz", name="twin API")
        wait_http(f"{insar}/healthz", name="InSAR stand-in (no study areas)")
        wait_http(f"{web}/", name="web client")
        state.update({"web_url": web, "authority_url": authority, "api_url": api, "scope": SCOPE})
        (out / "state.json").write_text(json.dumps(state, indent=1, default=str) + "\n")
        print(f"[twin-e2e] stack ready in {time.monotonic() - t0:.1f}s: web {web} · twin API {api} · TEST authority {authority}", flush=True)
        if a.keep_running:
            # stoppable by SIGTERM too, and by SIGINT even when started in the background of a script (where the
            # shell leaves SIGINT ignored): both end in the same teardown
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, signal.default_int_handler)
            print("[twin-e2e] --keep-running: Ctrl-C (or SIGTERM) to stop", flush=True)
            signal.pause()
            return 0
        node_path = os.environ.get("NODE_PATH") or str(REPO / "ci" / "e2e-tools" / "node_modules")
        cmd = [str(Path(node_path) / ".bin" / "playwright"), "test", "-c", str(E2E / a.config), *a.playwright_args]
        rc = subprocess.run(cmd, cwd=E2E, env={**os.environ, "NODE_PATH": node_path, "TWIN_E2E_STATE": str(out / "state.json"),
                                               "TWIN_E2E_WEB_URL": web, "E2E_OUTPUT_DIR": str(out)}).returncode
        print(f"[twin-e2e] playwright exit {rc}; report {out / 'results.json'}", flush=True)
        return rc
    except KeyboardInterrupt:
        return 130
    finally:
        for p in reversed(procs):
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if cluster is not None:
            if os.environ.get("TWIN_PG_KEEP_LOG") is None:
                try:
                    shutil.copy(cluster.dir / "log", logs / "postgres.log")
                except OSError:
                    pass
            cluster.stop()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
