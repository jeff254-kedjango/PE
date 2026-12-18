"""Phase "identities" (twin virtualenv): DEVELOPMENT building identities for the candidates of the location plan.

The seeder does not issue identities. It hands the plan's distinct candidates to the twin's own development identity
pathway (twin/identity/development.py: M6 tiles → M4 pipeline → import as an artificial fixture → registration under
the development policy = the twin's normal admission), and records what came back: per county, how many candidates
got an identity now, already had one, or could not be registered (with the reason).

It runs only with the M6 location source (the plan names the candidates) and only where the twin's own gates let it:
TWIN_ENV = development, a twin database marked for development data that holds no real-data identity evidence. The
credentials are the twin's: ``PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL`` (twin_worker — the registrar) and
``PE_DEMO_SEED_TWIN_MIGRATION_DATABASE_URL`` (twin_migrator — used once, for the development policy row). Both must
name the SAME database as the twin target and pass the seeder's own target gates (loopback, explicit port, marker,
no privileged login).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from PE.dev.seed import safety
from PE.dev.seed.config import COUNTIES

ENTITY = "development_identities"
REPORT_NAME = "development-identities.json"


def twin_env(env) -> dict:
    """The twin's environment for the development pathway — built from the seeder's settings, never inherited."""
    if (os.environ.get("TWIN_ENV") or "development").strip().lower() != "development":
        raise safety.Refused(f"TWIN_ENV={os.environ.get('TWIN_ENV')}: development identities are never issued outside "
                             "a development twin")
    out = {"TWIN_ENV": "development", "TWIN_DATABASE_URL": env.twin_worker_url.replace("+psycopg2", "")}
    if env.twin_migration_url:
        out["TWIN_MIGRATION_DATABASE_URL"] = env.twin_migration_url.replace("+psycopg2", "")
    for k in ("TWIN_STATEMENT_TIMEOUT_MS", "TWIN_LOCK_TIMEOUT_MS", "TWIN_IDLE_TX_TIMEOUT_MS", "PGPASSFILE", "HOME",
              "PE_M3_DATA_ROOT"):
        if os.environ.get(k):
            out[k] = os.environ[k]
    out.setdefault("TWIN_STATEMENT_TIMEOUT_MS", "600000")          # an import batch / a registration page
    out.setdefault("TWIN_IDLE_TX_TIMEOUT_MS", "600000")
    return out


def worker_spec(env) -> safety.TargetSpec:
    """The twin WRITE credential, gated like every write target — and bound to the twin target's database."""
    if not env.twin_worker_url:
        raise safety.Refused("PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL is required: development identities are "
                             "registered (and shop references resolved) by the twin's own worker credential")
    spec = safety.parse_target("twin", env.twin_worker_url)
    twin = safety.parse_target("twin", env.twin_url)
    if (spec.host, spec.port, spec.database) != (twin.host, twin.port, twin.database):
        raise safety.Refused("the twin worker URL must name the same database as the twin target")
    safety.refuse_for_apply(spec, env)
    if env.twin_migration_url:
        mig = safety.parse_target("twin", env.twin_migration_url)
        if (mig.host, mig.port, mig.database) != (twin.host, twin.port, twin.database):
            raise safety.Refused("the twin migration URL must name the same database as the twin target")
    return spec


def check_target(env) -> dict:
    """Read-only probe of the twin write target + the --apply gates (marker, opt-in, login). Raises Refused."""
    spec = worker_spec(env)
    facts = safety.probe(spec)
    why = safety.apply_refusals(spec, facts, env)
    if why:
        raise safety.Refused("development identities refused (nothing was written):\n  " + "\n  ".join(why))
    return facts


def execute(env, layout, m, *, plan_path: str, log=print) -> dict:
    from PE.twin import db as twin_db
    from PE.twin.identity import development as D
    started = time.monotonic()
    safety.refuse_production()
    safety.install_network_guard()
    check_target(env)
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    selection = D.selection_from_plan(plan)
    county_of = {c["candidate_id"]: c["county"] for c in selection["candidates"]}
    m.start()
    for county in COUNTIES:
        n = sum(1 for c in county_of.values() if c == county)
        m.set_plan(ENTITY, county, n, n)
    tenv = twin_env(env)
    state = Path(m.path).parent
    work = Path(env.state_dir) / "development-identities"
    eng = twin_db.runtime_engine(tenv, verify=True, application_name="pe-dev-seed:identities")
    try:
        rep = D.register(eng, tileset=plan["tileset"]["root"], selection=selection, work=work,
                         actor="pe-dev-seed development identity registration", env=tenv, log=log)
    except D.Refused as exc:
        raise safety.Refused(f"the twin refused the development identity pathway: {exc}") from None
    finally:
        eng.dispose()
    outcome_of = {"registered": "created", "already_registered": "already_present"}
    for cid, r in rep["candidates"].items():
        outcome = outcome_of.get(r["outcome"], "blocked")
        m.count(ENTITY, county_of[cid], outcome, reason=None if outcome != "blocked" else
                f"not registered: {r.get('reason')}", example=cid if outcome == "blocked" else None)
    D.write_private(state / REPORT_NAME, rep)
    m.note("development_identities", {k: rep.get(k) for k in (
        "evidence_class", "policy", "policy_scope", "policy_state", "origin_class", "limitation", "footprint_caveat",
        "selected", "already_registered", "to_register", "outcomes", "by_county", "registry_integrity",
        "admissions_by_evidence_class", "real_data_admissions", "buildings_not_simulated", "development_run", "timings",
        "seconds")} | {"report": str(state / REPORT_NAME), "issued_by": "the twin (twin/identity/development.py → "
                       "registration.register_run → admission.admit); the seeder issues no identity"})
    m.note("identities_seconds", round(time.monotonic() - started, 1))
    m.note("tripwire", safety.TRIPWIRE.report())
    m.finish()
    return m.data
