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
    db.migrate()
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
    return {"cluster": cluster, "db": db, "state": state}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.e2e.stack", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output", type=Path, default=None, help="where the Playwright report and artifacts go (default: a temp dir)")
    ap.add_argument("--keep-running", action="store_true", help="start the stack, print its addresses and wait (no tests)")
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
        priv, pub = write_keys(work)
        authority_port, api_port, web_port = free_ports(3)
        secret = "twin-e2e-introspection-secret-" + os.urandom(12).hex()
        web = f"http://127.0.0.1:{web_port}"
        authority = f"http://127.0.0.1:{authority_port}"
        api = f"http://127.0.0.1:{api_port}"
        py = sys.executable
        spawn("authority", [py, "-m", "uvicorn", "PE.twin.e2e.authority_stub:app", "--host", "127.0.0.1", "--port", authority_port,
                            "--log-level", "warning"],
              {"TWIN_E2E_PRIVATE_KEY_PATH": str(priv), "TWIN_E2E_PUBLIC_KEY_PATH": str(pub), "TWIN_E2E_INTROSPECTION_SECRET": secret,
               "TWIN_E2E_WEB_ORIGIN": web, "TWIN_E2E_SCOPE": SCOPE})
        base = {"TWIN_ENV": "development", "TWIN_STATEMENT_TIMEOUT_MS": "30000"}
        spawn("twin-api", [py, "-m", "PE.twin.api", "--port", api_port],
              {**base, "TWIN_DATABASE_URL": db.url(db.model.readonly[0]), "TWIN_REVIEW_DATABASE_URL": db.url(db.model.submitter_roles[0]),
               "TWIN_JWT_PUBLIC_KEY_PATH": str(pub), "TWIN_JWT_SCOPE": SCOPE, "TWIN_WEESPAS_URL": authority,
               "TWIN_WEESPAS_INTROSPECTION_SECRET": secret, "TWIN_API_DECISION_WAIT_S": "10"})
        spawn("adjudication-worker", [py, "-m", "PE.twin.identity", "adjudications", "--watch", "--poll-s", "0.1"],
              {**base, "TWIN_DATABASE_URL": db.url(db.model.readwrite[0])})
        spawn("web", ["npm", "run", "dev", "--", "--port", web_port, "--strictPort", "--host", "127.0.0.1"],
              {"VITE_WEESPAS_API": f"{authority}/api/v1", "VITE_WEESPAS_LOGIN_URL": f"{authority}/login", "VITE_TWIN_API_TARGET": api},
              cwd=FRONTEND)
        wait_http(f"{authority}/login", name="test authority")
        wait_http(f"{api}/readyz", name="twin API")
        wait_http(f"{web}/", name="web client")
        state.update({"web_url": web, "authority_url": authority, "api_url": api, "scope": SCOPE})
        (out / "state.json").write_text(json.dumps(state, indent=1, default=str) + "\n")
        print(f"[twin-e2e] stack ready in {time.monotonic() - t0:.1f}s: web {web} · twin API {api} · TEST authority {authority}", flush=True)
        if a.keep_running:
            print("[twin-e2e] --keep-running: Ctrl-C to stop", flush=True)
            signal.pause()
            return 0
        node_path = os.environ.get("NODE_PATH") or str(REPO / "ci" / "e2e-tools" / "node_modules")
        cmd = [str(Path(node_path) / ".bin" / "playwright"), "test", "-c", str(E2E / "playwright.config.cjs"), *a.playwright_args]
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
