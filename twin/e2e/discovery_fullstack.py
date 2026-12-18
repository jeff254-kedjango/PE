"""WP-C11 LIVE full-stack discovery journey: REAL Weespas + Commerce + Twin processes on disposable databases, driven by
headless Chromium (discovery-fullstack.live.cjs).

    python -m PE.twin.e2e.discovery_fullstack --output DIR [-- playwright args…]

Nothing is mocked in the services: the Twin web client presents a REAL Weespas telemetry token (a real account, signed
up through the Weespas API with the test-only SMS outbox) to the REAL Weespas discovery door, which decides the session
and mints the short-lived read:feed Commerce token server-side; the REAL Commerce answers as ``commerce_app`` on its
provisioned role model; the REAL twin API answers identity questions (introspecting the same Weespas session
authority). What is NOT real-world data:

  * Commerce data: SYNTHETIC DEVELOPMENT shops created here through the real Commerce API by real (throwaway) accounts,
    each recorded in ``synthetic_provenance`` (this database carries the disposable marker). The Kilimani butcher and
    the Westlands butcher stand at GENUINE M4 candidate interior points (M6 LoD1 leaf tiles; internal engineering, D-4;
    points read by --points JSON) — a published shop point, NOT a building link.
  * Twin — THE DEVELOPMENT TAP (TWIN_ENV=development, APP_ENV=test, COMMERCE_ENV=development). Two kinds of
    DEVELOPMENT-class identity, both origin ``simulated`` with an ``artificial_test_fixture`` admission, both answered
    by the REAL twin with ``discovery_eligibility.development_data = true`` (nothing is rewritten in the browser):
      (a) the disposable TEST registry of twin/e2e/stack.py (a SYNTHETIC M4 run — synthetic footprints) and ITS 3D
          tiles: the identities whose roofs are drawn, so the ones that can carry building MARKERS here;
      (b) DEVELOPMENT identities issued by the twin's own identity authority for GENUINE M4 candidate footprints of
          the M6 tiles (PE.twin.identity.development.register — the DEVDATA pathway; --points names the candidates).
          No tileset of this run draws those roofs, so they are exercised in the lists, profiles, the Weespas door's
          building answer and /trade/discover — a marker over them is NOT shown here (a marker needs a drawn feature).
    No genuine admitted real-data wsp_id exists anywhere: nothing here is genuine linked-shop evidence.
  * Shop → building links: the REAL reference workflow, end to end, for every shop — Commerce exports its reference
    bundle (services/building_identity.export_bundle), the twin resolves each shop's own published point against its
    registry (twin/identity/references.apply_bundle: link / ambiguous / unresolved …) and writes a
    ``pe-identity-reference-result/1``, Commerce applies it (apply_result). No result is hand-written. (Run with this
    disposable database's migration credential, not the operators' purpose credentials — those are proven elsewhere.)

A control server (127.0.0.1, this run only) lets the spec pause / resume Commerce or the twin API (SIGSTOP / SIGCONT —
a genuine timeout) and demolish a test identity in the twin (the lifecycle path).

Needs: the venvs of ci/lib.sh (twin: this interpreter; weespas, commerce), PostgreSQL + PostGIS, redis-server, npm ci in
InSAR-Final-main/frontend and weespas-frontend, ci/e2e-tools Playwright.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PE.twin.e2e import stack

REPO = stack.REPO
VENVS = REPO / ".ci-work" / "venvs"
WEESPAS_FE = REPO / "weespas-frontend"
DISPOSABLE = "pe-demo-seed:disposable (WP-C11 live journey, throwaway cluster)"
SEED_NS = "wpc11-live"


def py(svc: str) -> str:
    return str(VENVS / svc / "bin" / "python")


def run(cmd, env=None, cwd=None, log=None):
    r = subprocess.run([str(c) for c in cmd], env={**os.environ, **(env or {})}, cwd=cwd, capture_output=True, text=True)
    if log is not None:
        log.write(f"$ {' '.join(map(str, cmd))}\n{r.stdout}\n{r.stderr}\nexit {r.returncode}\n")
        log.flush()
    if r.returncode:
        raise RuntimeError(f"{cmd[:4]} failed ({r.returncode}): {r.stderr[-2000:]}")
    return r.stdout


def public_pem(private_path: Path, out: Path) -> Path:
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    out.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return out


# ----------------------------- seeding through the real APIs -----------------------------

class Api:
    def __init__(self, base: str, token: str | None = None):
        import httpx
        self.c = httpx.Client(base_url=base.rstrip("/") + "/", timeout=20.0,
                              headers={"Authorization": f"Bearer {token}"} if token else {})

    def call(self, method, path, expect=(200, 201), **kw):
        r = self.c.request(method, path, **kw)
        if r.status_code not in (expect if isinstance(expect, tuple) else (expect,)):
            raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:400]}")
        return r.json() if r.content else None


def sign_up(weespas: str, outbox: Path, tag: str) -> dict:
    """A real, verified Weespas account (test-only SMS outbox; NDC 199 — the numbering plan's network-testing range)."""
    n = secrets.randbelow(10**6)
    person = {"name": f"WP-C11 synthetic {tag} {n:06d}", "email": f"wpc11-{tag}-{n:06d}@synthetic.example",
              "phone": f"+254199{n:06d}", "password": "Wpc11-Synthetic-" + secrets.token_hex(6)}
    api = Api(weespas)
    seen = len(outbox.read_text().splitlines()) if outbox.exists() else 0
    start = api.call("POST", "auth/register", expect=202, json={k: person[k] for k in ("name", "email", "phone", "password")})
    code = None
    for _ in range(100):
        lines = outbox.read_text().splitlines() if outbox.exists() else []
        mine = [json.loads(x) for x in lines[seen:] if x.strip()]
        mine = [m for m in mine if m.get("to") == person["phone"]]
        if mine:
            code = mine[-1]["code"]
            break
        time.sleep(0.1)
    if code is None:
        raise RuntimeError("no sign-up code in the test outbox")
    done = api.call("POST", "auth/register/verify", expect=201, json={"registration_id": start["registration_id"], "otp": code})
    person.update(token=done["token"], id=done["user"]["id"])
    person["commerce"] = Api(weespas, person["token"]).call("GET", "commerce/session-token")["token"]
    return person


def seed_commerce(weespas: str, commerce: str, outbox: Path, points: dict) -> dict:
    """SYNTHETIC development shops through the real Commerce API (each owner acts with their own session token)."""
    kil, wes = points["kilimani"], points["westlands"]
    out = {"label": "SYNTHETIC DEVELOPMENT DATA (WP-C11 live journey) — no real business, shop or person", "accounts": {},
           "businesses": {}, "shops": {}, "items": {}, "points": points}
    people = {tag: sign_up(weespas, outbox, tag) for tag in ("owner1", "owner2", "customer")}
    for tag, p in people.items():
        out["accounts"][tag] = {"id": p["id"], "email": p["email"], "password": p["password"], "phone": p["phone"]}
    c1, c2 = Api(f"{commerce}/api/v1", people["owner1"]["commerce"]), Api(f"{commerce}/api/v1", people["owner2"]["commerce"])
    out["businesses"]["meats"] = c1.call("POST", "businesses", json={"trading_name": "Synthetic Kilimani Meats (DEV)"})["business_id"]
    out["businesses"]["bakes"] = c2.call("POST", "businesses", json={"trading_name": "Synthetic Nairobi Bakes (DEV)"})["business_id"]

    def shop(api, key, biz, name, cat, lat, lng, **extra):
        s = api.call("POST", "shops", json={"name": name, "display_name": name, "business_id": out["businesses"][biz],
                                             "category": cat, "lat": lat, "lng": lng,
                                             "description": "SYNTHETIC DEVELOPMENT SHOP (WP-C11 live journey)", **extra})
        out["shops"][key] = {"id": str(s["id"]), "name": name, "lat": lat, "lng": lng, "seller_id": str(s.get("seller_id"))}
        return str(s["id"])

    def item(api, key, shop_key, title, cents, cat, stock=20):
        sid = out["shops"][shop_key]["id"]
        it = api.call("POST", f"shops/{sid}/catalogue/items", json={"title": title, "price_cents": cents, "stock_qty": stock,
                                                                    "product_category": cat})
        api.call("POST", f"shops/{sid}/catalogue/items/{it['id']}/publish")
        out["items"][key] = {"id": str(it["id"]), "shop": shop_key, "title": title}

    # the Kilimani butcher and a greengrocer of ANOTHER business at a GENUINE M4 candidate interior point: the twin's
    # reference workflow links both to that candidate's DEVELOPMENT identity (two shops, two businesses, one building)
    shop(c1, "kilimani_butcher", "meats", "Synthetic Kilimani Butchery (DEV)", "butchery", kil["lat"], kil["lng"])
    shop(c2, "kilimani_grocer", "bakes", "Synthetic Kilimani Greengrocer (DEV)", "greengrocer", kil["lat"], kil["lng"])
    shop(c2, "kilimani_bakery", "bakes", "Synthetic Kilimani Bakery (DEV)", "bakery", kil["lat"] - 0.0015, kil["lng"] + 0.0015)
    shop(c1, "westlands_butcher", "meats", "Synthetic Westlands Butchery (DEV)", "butchery", wes["lat"], wes["lng"])
    # a shop that NAMES a building in its own fields but has no applied twin reference: never under a marker
    shop(c1, "unapplied", "meats", "Synthetic Unreferenced Butchery (DEV)", "butchery", kil["lat"] + 0.001, kil["lng"] - 0.001,
         floor="2", unit="B", wayfinding="says it is in the tower next door — no twin reference applied")
    # a shop shown only as a SIMULATED development placement (development-only route)
    shop(c2, "simulated", "bakes", "Synthetic Simulated-Placement Bakery (DEV)", "bakery", kil["lat"] + 0.004, kil["lng"] + 0.004)
    for key in ("kilimani_butcher", "kilimani_bakery", "westlands_butcher"):
        sid = out["shops"][key]["id"]
        api = c1 if "butcher" in key else c2
        api.call("PATCH", f"shops/{sid}/settings", json={"delivery_offered": True, "preparation_minutes": 15})
        api.call("PUT", f"shops/{sid}/hours", json={"weekly": [{"weekday": d, "opens": "00:00", "closes": "23:59"} for d in range(7)]})
    item(c1, "steak", "kilimani_butcher", "Synthetic sirloin steak (DEV)", 120000, "meat-fish")
    item(c1, "mince", "westlands_butcher", "Synthetic beef mince (DEV)", 80000, "meat-fish")
    item(c2, "bread", "kilimani_bakery", "Synthetic sourdough loaf (DEV)", 45000, "bakery-goods")
    return {"seed": out, "people": people}


def seed_fixture_shops(commerce: str, people: dict, building_points: dict, out: dict) -> dict:
    """Shops published INSIDE the synthetic footprints of TEST-registry buildings (``building_points``: name → the
    centre lon / lat of that building's footprint). Nothing links them here: the twin's reference workflow does, from
    each shop's own point. Returns {shop key: the building name its point stands in}."""
    c1, c2 = Api(f"{commerce}/api/v1", people["owner1"]["commerce"]), Api(f"{commerce}/api/v1", people["owner2"]["commerce"])
    specs = [(f"fx_far_{i}", c1 if i % 2 else c2, "meats" if i % 2 else "bakes", "butchery" if i % 2 else "bakery") for i in range(1, 9)]
    specs += [(f"fx_diff_{i}", c1 if i % 2 else c2, "meats" if i % 2 else "bakes", "butchery") for i in range(1, 4)]
    specs += [("fx_same", c2, "bakes", "bakery"), ("fx_merge", c1, "meats", "butchery"), ("fx_dup", c1, "meats", "butchery"),
              ("fx_split", c2, "bakes", "bakery")]
    where = {**{f"fx_far_{i}": "FAR" for i in range(1, 9)}, **{f"fx_diff_{i}": "E2E_DIFFERENT" for i in range(1, 4)},
             "fx_same": "SAME", "fx_merge": "MERGE_A", "fx_dup": "DUP", "fx_split": "SPLIT"}
    for i, (key, api, biz, cat) in enumerate(specs):
        name = f"TEST-FIXTURE shop {key} (DEV)"
        lng, lat = building_points[where[key]]
        # within ~1 m of the footprint's centre (the smallest footprint is 10 m × 10 m): each shop its own point
        lng, lat = lng + 0.000004 * ((i % 3) - 1), lat + 0.000004 * ((i // 3 % 3) - 1)
        s = api.call("POST", "shops", json={"name": name, "display_name": name, "business_id": out["businesses"][biz],
                                             "category": cat, "lat": lat, "lng": lng, "floor": str(i),
                                             "description": "TEST FIXTURE — a shop published inside a TEST-registry footprint"})
        out["shops"][key] = {"id": str(s["id"]), "name": name, "seller_id": str(s.get("seller_id")), "lat": lat, "lng": lng}
    return where


PRIVILEGED = r'''
import hashlib, json, sys, uuid
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from PE.commerce.services import building_identity as bi
url, marker, ns, plan = sys.argv[1], sys.argv[2], sys.argv[3], json.loads(sys.argv[4])
eng = create_engine(url)
@event.listens_for(eng, "connect")
def _owner(dbapi, _rec):
    cur = dbapi.cursor(); cur.execute("SET ROLE commerce_owner"); cur.close(); dbapi.commit()
with eng.begin() as c:
    c.execute(text(f"COMMENT ON DATABASE {c.execute(text('SELECT current_database()')).scalar()} IS :m".replace(":m", "'" + marker.replace("'", "") + "'")))
    for kind, ident in plan["provenance"]:
        c.execute(text("INSERT INTO synthetic_provenance (id, entity_kind, entity_id, seed_namespace, seed_run_id) VALUES (:i,:k,:e,:n,:r)"),
                  {"i": str(uuid.uuid4()), "k": kind, "e": ident, "n": ns, "r": plan["run"]})
    for p in plan["placements"]:
        c.execute(text("INSERT INTO dev_shop_placements (shop_id, m4_processing_run_id, candidate_id, county_code, lat, lng, placement_method, tile_ref, seed_run_id, label) "
                       "VALUES (:s,:m,:cand,:cc,:lat,:lng,:pm,:t,:r,'simulated_development_placement')"), {**p, "r": plan["run"]})
# the REAL reference workflow, Commerce's two halves: export the bundle for the twin / apply the twin's result
if plan.get("export_to"):
    with Session(bind=eng) as db:
        bundle, stats = bi.export_bundle(db)
        db.rollback()
    with open(plan["export_to"], "w") as fh:
        json.dump(bundle, fh)
    print(json.dumps({"exported": len(bundle.get("references", [])), **{k: v for k, v in stats.items() if isinstance(v, int)}}))
if plan.get("apply_from"):
    with open(plan["apply_from"]) as fh:
        doc = json.load(fh)
    with Session(bind=eng) as db:
        print(json.dumps(bi.apply_result(db, doc)["counts"]))
        db.commit()
'''


# ----------------------------- the run -----------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.e2e.discovery_fullstack", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--points", type=Path, required=True, help="JSON of genuine M4 candidate interior points (kilimani, westlands)")
    ap.add_argument("playwright_args", nargs="*")
    a = ap.parse_args(argv)
    out = a.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    logs = out / "logs"
    logs.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="wpc11-live-"))
    setup_log = open(logs / "setup.log", "w")
    procs: dict[str, subprocess.Popen] = {}
    cluster = None
    root = work / "root"
    root.mkdir()
    (root / "PE").symlink_to(REPO)
    base_env = {"PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}

    def spawn(name, cmd, env, cwd=REPO):
        log = open(logs / f"{name}.log", "w")
        procs[name] = subprocess.Popen([str(c) for c in cmd], env={**os.environ, **base_env, **env}, cwd=cwd, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        return procs[name]

    try:
        t0 = time.monotonic()
        source = json.loads(a.points.read_text())
        points = source["points"]
        for pt in points.values():
            pt.setdefault("lng", pt.get("lon"))
        seeded = stack.seed(work)
        cluster, tdb, state = seeded["cluster"], seeded["db"], seeded["state"]
        content = stack.content_3d(work, tdb, state, seeded["run_dir"])
        print(f"[wpc11-live] twin TEST registry + synthetic tiles ready ({time.monotonic() - t0:.0f}s)", flush=True)
        # ---- keys and secrets of this run only ----
        priv, pub = stack.write_keys(work)                                       # Weespas RS256 (telemetry + commerce tokens)
        authority_key = work / "authority-db-assertion.pem"                      # registered in the twin DB by stack.seed
        authority_pub = public_pem(authority_key, work / "authority-db-assertion.pub.pem")
        api_key, api_pub = work / "weespas-api.pem", work / "weespas-api.pub.pem"
        run([py("weespas"), "-m", "PE.ops.db.assertion_keys", "generate", "--bits", "2048", "--private", api_key, "--public", api_pub],
            env=base_env, cwd=work, log=setup_log)
        secrets_ = {k: secrets.token_urlsafe(32) for k in ("commerce", "twin", "insar", "secret")}
        ports = dict(zip(("weespas", "commerce", "twin", "web", "weespas_web", "insar", "redis", "control"), stack.free_ports(8)))
        U = {k: f"http://127.0.0.1:{v}" for k, v in ports.items()}
        su = cluster.superuser
        # ---- Weespas and Commerce databases in the same disposable cluster, the production role model ----
        for db in ("weespas_e2e", "commerce_e2e"):
            cluster.admin(f"CREATE DATABASE {db}")
        admin = lambda db: f"postgresql+psycopg2://{su}@127.0.0.1:{cluster.port}/{db}"  # noqa: E731
        run([py("weespas"), "-m", "PE.ops.db", "provision", "--service", "weespas", "--database", "weespas_e2e"],
            env={**base_env, "PE_DB_ADMIN_URL": admin("weespas_e2e")}, cwd=work, log=setup_log)
        run([py("weespas"), "-m", "PE.ops.db", "assertion-key-register", "--service", "weespas", "--database", "weespas_e2e",
             "--profile", "weespas-api", "--kid", "wpc11-weespas-api", "--public-key", api_pub],
            env={**base_env, "PE_DB_ADMIN_URL": admin("weespas_e2e")}, cwd=work, log=setup_log)
        run([py("weespas"), "-m", "PE.weespas.scripts.db_migrate", "install"],
            env={**base_env, "ALEMBIC_DATABASE_URL": f"postgresql+psycopg2://weespas_migrator@127.0.0.1:{cluster.port}/weespas_e2e",
                 "ALEMBIC_SET_ROLE": "weespas_owner", "APP_ENV": "test", "SECRET_KEY": secrets_["secret"],
                 "DATABASE_URL": f"postgresql://weespas_app@127.0.0.1:{cluster.port}/weespas_e2e",
                 "DB_ASSERTION_KEY_PATH": str(api_key), "DB_ASSERTION_KID": "wpc11-weespas-api", "DB_ASSERTION_ISSUER": "weespas-api"},
            cwd=work, log=setup_log)
        cdb_app = f"postgresql+psycopg2://commerce_app@127.0.0.1:{cluster.port}/commerce_e2e"
        cdb_mig = f"postgresql+psycopg2://commerce_migrator@127.0.0.1:{cluster.port}/commerce_e2e"
        run([py("commerce"), "-m", "PE.ops.db", "provision", "--service", "commerce", "--database", "commerce_e2e"],
            env={**base_env, "PE_DB_ADMIN_URL": admin("commerce_e2e"), "DATABASE_URL": cdb_app}, cwd=work, log=setup_log)
        run([py("commerce"), "-m", "PE.ops.db", "assertion-key-register", "--service", "commerce", "--database", "commerce_e2e",
             "--profile", "commerce-tenant", "--kid", "twin-e2e-authority", "--public-key", authority_pub],
            env={**base_env, "PE_DB_ADMIN_URL": admin("commerce_e2e")}, cwd=work, log=setup_log)
        run([py("commerce"), "-m", "PE.commerce.scripts.db_migrate", "apply"],
            env={**base_env, "COMMERCE_ENV": "development", "DATABASE_URL": cdb_app, "COMMERCE_MIGRATION_DATABASE_URL": cdb_mig,
                 "COMMERCE_MIGRATION_SET_ROLE": "commerce_owner"}, cwd=work, log=setup_log)
        print(f"[wpc11-live] weespas + commerce schemas installed ({time.monotonic() - t0:.0f}s)", flush=True)
        # ---- processes ----
        spawn("redis", ["redis-server", "--port", ports["redis"], "--bind", "127.0.0.1", "--save", "", "--appendonly", "no",
                        "--dir", work], {})
        outbox = work / "sms-outbox.jsonl"
        weespas_env = {
            "APP_ENV": "test", "SMS_PROVIDER": "test_outbox", "SMS_TEST_OUTBOX_PATH": str(outbox), "SECRET_KEY": secrets_["secret"],
            "COOKIE_SECURE": "false", "REDIS_URL": f"redis://127.0.0.1:{ports['redis']}/0",
            "CELERY_BROKER_URL": f"redis://127.0.0.1:{ports['redis']}/1", "CELERY_RESULT_BACKEND": f"redis://127.0.0.1:{ports['redis']}/1",
            "CORS_ORIGINS": f"{U['weespas_web']},{U['web']}", "OTP_SEND_COOLDOWN_S": "1",
            "DATABASE_URL": f"postgresql://weespas_app@127.0.0.1:{cluster.port}/weespas_e2e",
            "AUTHORITY_DATABASE_URL": f"postgresql://weespas_authority@127.0.0.1:{cluster.port}/weespas_e2e",
            "DATABASE_SCHEMA_STARTUP": "verify",
            "DB_ASSERTION_KEY_PATH": str(api_key), "DB_ASSERTION_KID": "wpc11-weespas-api", "DB_ASSERTION_ISSUER": "weespas-api",
            "AUTHORITY_DB_ASSERTION_KEY_PATH": str(authority_key), "AUTHORITY_DB_ASSERTION_KID": "twin-e2e-authority",
            "INSAR_JWT_PRIVATE_KEY_PATH": str(priv), "INSAR_JWT_PUBLIC_KEY_PATH": str(pub),
            "COMMERCE_INTROSPECTION_SECRET": secrets_["commerce"], "INSAR_INTROSPECTION_SECRET": secrets_["insar"],
            "TWIN_INTROSPECTION_SECRET": secrets_["twin"], "COMMERCE_PUBLIC_URL": U["commerce"], "INSAR_PUBLIC_URL": U["web"],
            "COMMERCE_READ_TIMEOUT_S": "3", "INSAR_DISCOVERY_DEV_PLACEMENTS": "true", "AT_API_KEY": "",
            # WP-C11 (2026-12-17): the Twin registry Weespas asks, server-side, before any shop is passed on under a building
            "TWIN_API_URL": U["twin"], "TWIN_READ_TIMEOUT_S": "3",
        }
        spawn("weespas", [py("weespas"), "-m", "uvicorn", "PE.weespas.main:app", "--host", "127.0.0.1", "--port", ports["weespas"],
                          "--workers", "1", "--log-level", "info"], weespas_env, cwd=work)
        spawn("commerce", [py("commerce"), "-m", "uvicorn", "PE.commerce.main:app", "--host", "127.0.0.1", "--port", ports["commerce"]],
              {"COMMERCE_ENV": "development", "DATABASE_SCHEMA_STARTUP": "verify", "DATABASE_URL": cdb_app,
               "COMMERCE_JWT_PUBLIC_KEY_PATH": str(pub), "REDIS_URL": f"redis://127.0.0.1:{ports['redis']}/3",
               "WEESPAS_URL": U["weespas"], "WEESPAS_INTROSPECTION_SECRET": secrets_["commerce"],
               "CORS_ORIGINS": U["weespas_web"], "COMMERCE_DISCOVERY_DEV_PLACEMENTS": "1"}, cwd=work)
        tbase = {"TWIN_ENV": "development", "TWIN_STATEMENT_TIMEOUT_MS": "30000"}
        spawn("twin-api", [sys.executable, "-m", "PE.twin.api", "--port", ports["twin"]],
              {**tbase, "TWIN_DATABASE_URL": tdb.url(tdb.model.readonly[0]), "TWIN_REVIEW_DATABASE_URL": tdb.url(tdb.model.submitter_roles[0]),
               "TWIN_JWT_PUBLIC_KEY_PATH": str(pub), "TWIN_JWT_SCOPE": stack.SCOPE, "TWIN_WEESPAS_URL": U["weespas"],
               "TWIN_WEESPAS_INTROSPECTION_SECRET": secrets_["twin"], "TWIN_TILES3D_ROOT": str(content["tiles"]),
               "TWIN_TERRAIN_ROOT": str(content["terrain"]), "TWIN_TILES3D_SERVE_STALE": "true"})
        spawn("insar-absent", [sys.executable, "-m", "uvicorn", "PE.twin.e2e.insar_absent_stub:app", "--host", "127.0.0.1",
                               "--port", ports["insar"], "--log-level", "warning"], {})
        spawn("web", ["npm", "run", "dev", "--", "--port", ports["web"], "--strictPort", "--host", "127.0.0.1"],
              {"VITE_WEESPAS_API": f"{U['weespas']}/api/v1", "VITE_WEESPAS_LOGIN_URL": f"{U['weespas_web']}/login",
               "VITE_TWIN_API_TARGET": U["twin"], "VITE_INSAR_API_TARGET": U["insar"], "VITE_DISCOVERY_DEV_PLACEMENTS": "1",
               "VITE_DISCOVERY_REVALIDATE_MS": "4000"}, cwd=stack.FRONTEND)
        dist = work / "weespas-dist"
        run(["node", WEESPAS_FE / "node_modules/vite/bin/vite.js", "build", "--outDir", dist, "--emptyOutDir", "--logLevel", "warn"],
            env={"VITE_API_BASE_URL": f"{U['weespas']}/api/v1", "WEESPAS_ALLOW_LOOPBACK_BUILD": "1"}, cwd=WEESPAS_FE, log=setup_log)
        spawn("weespas-web", ["node", WEESPAS_FE / "node_modules/vite/bin/vite.js", "preview", "--outDir", dist, "--host", "127.0.0.1",
                              "--port", ports["weespas_web"], "--strictPort"], {}, cwd=WEESPAS_FE)
        stack.wait_http(f"{U['weespas']}/health", name="weespas", timeout=180)
        stack.wait_http(f"{U['commerce']}/health", name="commerce", timeout=180)
        stack.wait_http(f"{U['twin']}/readyz", name="twin API", timeout=180)
        stack.wait_http(f"{U['insar']}/healthz", name="insar stand-in")
        stack.wait_http(f"{U['web']}/", name="twin web", timeout=180)
        stack.wait_http(f"{U['weespas_web']}/", name="weespas web", timeout=180)
        print(f"[wpc11-live] services up ({time.monotonic() - t0:.0f}s)", flush=True)
        # ---- seeding through the real APIs ----
        seeded_c = seed_commerce(f"{U['weespas']}/api/v1", U["commerce"], outbox, points)
        seed = seeded_c["seed"]
        fx_view = (36.8135, -1.2885)
        from PE.twin.tests.operations_support import point as scenario_point
        building_points = {**{k: tuple(v) for k, v in state["points"].items()}, "E2E_DIFFERENT": scenario_point((1500, 1450, 20, 10))}
        target = seed_fixture_shops(U["commerce"], seeded_c["people"], building_points, seed)
        A = state["assets"]
        # ---- (b) DEVELOPMENT identities for the GENUINE M4 candidate footprints of --points (the DEVDATA pathway) ----
        from PE.twin.identity import development as DEV
        from PE.twin.identity import references as XR
        cluster.admin(f"COMMENT ON DATABASE {tdb.name} IS '{DISPOSABLE}'")
        selection = {"format": DEV.SELECTION_FORMAT,
                     "candidates": [{"candidate_id": pt["candidate_id"], "county": "nairobi", "tile": pt["tile"]} for pt in points.values()]}
        worker = tdb.worker()
        try:
            dev_report = DEV.register(worker, tileset=Path(source["source"]), selection=selection, work=work / "development-identities",
                                      actor="wpc11-live-journey", log=lambda m: setup_log.write(f"[development] {m}\n"),
                                      env={"TWIN_ENV": "development", "TWIN_MIGRATION_DATABASE_URL": tdb.url(tdb.model.migrator)})
            development = {name: dev_report["candidates"][pt["candidate_id"]].get("wsp_id") for name, pt in points.items()}
            if not all(development.values()):
                raise RuntimeError(f"development identities not issued: {dev_report.get('outcomes')} {dev_report['candidates']}")
            print(f"[wpc11-live] development identities issued for {len(development)} genuine M4 candidate footprints "
                  f"({dev_report.get('outcomes')}; {time.monotonic() - t0:.0f}s)", flush=True)
            # ---- the provenance / placement rows of this run, then THE REAL REFERENCE WORKFLOW ----
            sim, kb = seed["shops"]["simulated"], seed["shops"]["kilimani_butcher"]
            provenance = [("account", p["id"]) for p in seed["accounts"].values()] + \
                         [("business", b) for b in seed["businesses"].values()] + \
                         [("shop", s["id"]) for s in seed["shops"].values()] + [("listing", i["id"]) for i in seed["items"].values()] + \
                         [("shop_placement", sim["id"]), ("shop_placement", kb["id"])]
            placement = {"m": "m4run-315a9a014dfc261d", "cand": points["kilimani"]["candidate_id"], "cc": "KE-30",
                         "pm": "wpc11-live-journey-offset-of-genuine-candidate-point", "t": points["kilimani"]["tile"]}
            bundle_path, result_path = work / "reference-bundle.json", work / "reference-result.json"
            plan = {"run": f"{SEED_NS}-{uuid.uuid4().hex[:8]}", "provenance": provenance, "export_to": str(bundle_path),
                    # the second placement is of a shop the workflow LINKS: its simulated placement is superseded
                    "placements": [{"s": sim["id"], "lat": sim["lat"], "lng": sim["lng"], **placement},
                                   {"s": kb["id"], "lat": kb["lat"] + 0.0005, "lng": kb["lng"] + 0.0005, **placement}]}
            cenv = {**base_env, "DATABASE_URL": cdb_app, "COMMERCE_ENV": "development", "COMMERCE_JWT_PUBLIC_KEY_PATH": str(pub)}
            exported = run([py("commerce"), "-c", PRIVILEGED, cdb_mig, DISPOSABLE, SEED_NS, json.dumps(plan)], env=cenv, cwd=work, log=setup_log)
            result = XR.apply_bundle(worker, XR.load_bundle(bundle_path))            # the twin resolves every shop's point
            XR.write_private(result_path, result)
        finally:
            worker.dispose()
        counts = run([py("commerce"), "-c", PRIVILEGED, cdb_mig, DISPOSABLE, SEED_NS,
                      json.dumps({"run": plan["run"], "provenance": [], "placements": [], "apply_from": str(result_path)})],
                     env=cenv, cwd=work, log=setup_log)
        by_shop = {r["external_id"]: r for r in result["results"]}
        key_of = {s["id"]: k for k, s in seed["shops"].items()}
        seed["reference_workflow"] = {
            "label": "the REAL reference workflow (export → twin resolve → apply); no hand-written result",
            "exported": json.loads(exported.strip().splitlines()[-1]), "twin_counts": result["counts"],
            "applied": json.loads(counts.strip().splitlines()[-1]),
            "outcomes": {key_of[sid]: {"status": r["status"], "wsp_id": r.get("wsp_id")} for sid, r in sorted(by_shop.items()) if sid in key_of}}
        seed["link_counts"] = seed["reference_workflow"]["applied"]
        seed["expected_building"] = {k: {"name": v, "wsp_id": A[v]} for k, v in target.items()}
        seed["development_identities"] = {
            "label": "DEVELOPMENT identities for genuine M4 candidate footprints (origin simulated, artificial_test_fixture "
                     "admission) — never real-data admissions, never genuine linked-shop evidence",
            "wsp_id": development, "policy": dev_report.get("policy"), "evidence_class": dev_report.get("evidence_class"),
            "limitation": dev_report.get("limitation"), "outcomes": dev_report.get("outcomes")}
        # what the journey relies on — refuse to start the browser on a stack that did not link as designed
        linked = {k: o["wsp_id"] for k, o in seed["reference_workflow"]["outcomes"].items() if o["status"] in ("linked", "already_linked")}
        want = {**{k: A[v] for k, v in target.items() if v != "DUP"}, "kilimani_butcher": development["kilimani"],
                "kilimani_grocer": development["kilimani"], "westlands_butcher": development["westlands"]}
        if linked != want:
            raise RuntimeError(f"the reference workflow did not link as designed: {seed['reference_workflow']['outcomes']}")
        print(f"[wpc11-live] seeded: {len(seed['shops'])} synthetic shops; reference workflow {result['counts']} → applied "
              f"{seed['link_counts']} ({time.monotonic() - t0:.0f}s)", flush=True)

        # ---- the control server (pause / resume a service; demolish a TEST identity) ----
        def demolish(name: str) -> str:
            from PE.twin.identity import lifecycle as L
            w = tdb.worker()
            try:
                L.demolish(w, A[name], actor="wpc11-live", reason="TEST FIXTURE: identity withdrawn during the journey",
                           effective_date=dt.date.today())
            finally:
                w.dispose()
            return A[name]

        class Control(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                parts = self.path.strip("/").split("/")
                try:
                    if parts[0] in ("pause", "resume") and parts[1] in ("commerce", "twin-api"):
                        os.killpg(procs[parts[1]].pid, signal.SIGSTOP if parts[0] == "pause" else signal.SIGCONT)
                        body = {"ok": True}
                    elif parts[0] == "demolish" and parts[1] in A:
                        body = {"ok": True, "wsp_id": demolish(parts[1])}
                    else:
                        self.send_response(404); self.end_headers(); return
                except Exception as exc:  # noqa: BLE001 — reported to the spec
                    body = {"ok": False, "error": str(exc)[:500]}
                data = json.dumps(body).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        ctl = ThreadingHTTPServer(("127.0.0.1", ports["control"]), Control)
        threading.Thread(target=ctl.serve_forever, daemon=True).start()
        live = {"label": "WP-C11 LIVE full-stack journey — real processes, disposable databases, SYNTHETIC development data; "
                         "DEVELOPMENT TAP (development-class identities, workflow-linked shops) — not genuine linked-shop evidence",
                "urls": {**U, "weespas_api": f"{U['weespas']}/api/v1"}, "seed": seed, "twin": {k: state[k] for k in ("assets", "twin3d")},
                "fixture_view": {"center": list(fx_view), "zoom": 15.6, "pitch": 55, "bearing": -15}}
        (out / "live-state.json").write_text(json.dumps(live, indent=1, default=str))
        # no secret in the state file: the throwaway accounts' passwords are needed by the spec only — removed afterwards
        node_path = os.environ.get("NODE_PATH") or str(REPO / "ci" / "e2e-tools" / "node_modules")
        cmd = [str(Path(node_path) / ".bin" / "playwright"), "test", "-c", str(stack.E2E / "playwright.discovery.config.cjs"),
               *a.playwright_args]
        rc = subprocess.run(cmd, cwd=stack.E2E, env={**os.environ, "NODE_PATH": node_path, "WPC11_LIVE_STATE": str(out / "live-state.json"),
                                                      "E2E_OUTPUT_DIR": str(out)}).returncode
        print(f"[wpc11-live] playwright exit {rc}", flush=True)
        ctl.shutdown()
        return rc
    except KeyboardInterrupt:
        return 130
    finally:
        for p in procs.values():
            try:
                os.killpg(p.pid, signal.SIGCONT)
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for p in procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        state_file = out / "live-state.json"
        if state_file.exists():          # throwaway passwords never stay in the evidence
            s = json.loads(state_file.read_text())
            for acc in s.get("seed", {}).get("accounts", {}).values():
                acc.pop("password", None)
            state_file.write_text(json.dumps(s, indent=1, default=str))
        if cluster is not None:
            cluster.stop()
        setup_log.close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
