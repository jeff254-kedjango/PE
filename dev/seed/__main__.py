"""python -m PE.dev.seed — the development-data seeder (docs/commerce/development-seed.md).

Run from the directory that CONTAINS the PE checkout (or with an import root on PYTHONPATH), with the targets in the
environment:

  PE_DEMO_SEED_WEESPAS_DATABASE_URL   the Weespas runtime role on a DISPOSABLE cluster (loopback, explicit port)
  PE_DEMO_SEED_COMMERCE_DATABASE_URL  the Commerce runtime role (commerce_app) on a disposable cluster
  PE_DEMO_SEED_TWIN_DATABASE_URL      a twin role (read only: the plan, the probes and the verification only READ)
  PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL / PE_DEMO_SEED_TWIN_MIGRATION_DATABASE_URL
                                      the twin's own registrar (twin_worker) and migration credential (twin_migrator):
                                      phase `identities` hands the plan's candidates to the twin's DEVELOPMENT identity
                                      pathway (twin/identity/development.py); phase `links` lets the twin resolve the
                                      shop references. The seeder issues no identity and writes no wsp_id itself
  PE_DEMO_SEED_COMMERCE_REFERENCES_DATABASE_URL
                                      optional: the Commerce references purpose credential (commerce_references) for
                                      building_references export / apply; without it the development fallback is used
  PE_DEMO_SEED_STANDING_DEVELOPMENT=1 the operator's opt-in for the STANDING development environment (127.0.0.1:5433;
                                      every target database must also be marked 'pe-demo-seed:development')
  PE_DEMO_SEED_ALLOW=1                the explicit opt-in for --apply / --simulate-browsing
  PE_DEMO_SEED_PASSWORD[_FILE]        the ONE development password of every synthetic account (never logged)
  PE_DEMO_SEED_AUTHORITY_KEY / _KID   the development session-authority key registered in the Commerce database
  PE_DEMO_SEED_REDIS_URL              optional: a disposable Redis (the order denylist check needs one)
  PE_DEMO_SEED_STATE_DIR              manifests and location plans (default ~/.local/share/pe-demo-seed)
  PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL / _SET_ROLE
                                      the MIGRATION credential of the same disposable Commerce database (commerce_migrator
                                      → commerce_owner): the only writer of synthetic_provenance / dev_shop_placements /
                                      dev_simulated_sales and of the simulator's retention cleanup; bulk reconciliation
                                      reads (READ ONLY transactions)
  PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles + PE_DEMO_SEED_M6_TILESET=<dir>
                                      the geographic development location source (locations.py; allowlisted tileset;
                                      genuine ADM1 counties must be loaded in the disposable twin)

Modes (exactly one):
  --dry-run              validate configuration, targets, identity and authority; print the plan. ZERO writes: every
                         database read runs in a READ-ONLY transaction
  --apply                write (gated: safety.py). --phase all runs [locations (twin venv, when configured)],
                         accounts (Weespas venv), identities (twin venv), commerce, links, sales and financial
                         (Commerce venv) as child processes; a single phase runs in this interpreter. `identities`
                         and `links` — the development tap — run with the m6-tiles location source only
  --prepare-locations    build the placement plan of the m6-tiles location source (twin venv; read-only on the twin)
  --simulate-browsing    the opt-in heartbeat simulator (browsing.py); never started by anything else
  --simulator-cleanup    the simulator's bounded retention cleanup alone (only simulator rows with provenance)
  --status               read-only: what the databases hold of the seed (provenance by kind, development identities
                         and links) and, per phase, the manifest's planned / created / already-present / skipped /
                         blocked by entity × county with the per-step timing and progress

Exit status: 0 done · 2 usage / configuration error · 3 refused by a safety gate (nothing written) · 4 a phase failed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404 — runs only this module again, under the configured service interpreters (list argv)
import sys
import time
from pathlib import Path

from PE.dev.seed import NAMESPACE_VERSION, safety
from PE.dev.seed import config as C
from PE.dev.seed import manifest as M
from PE.dev.seed.plan import Layout

PHASES = ("accounts", "identities", "commerce", "links", "sales", "financial")
BUILDING_PHASES = ("identities", "links")          # the development tap: only with the m6-tiles location source
REPO = Path(__file__).resolve().parents[2]


def _args(argv):
    ap = argparse.ArgumentParser(prog="python -m PE.dev.seed", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--simulate-browsing", action="store_true")
    mode.add_argument("--prepare-locations", action="store_true")
    mode.add_argument("--simulator-cleanup", action="store_true")
    mode.add_argument("--status", action="store_true")
    ap.add_argument("--profile", default="test", choices=sorted(C.PROFILES))
    ap.add_argument("--target", action="append", default=[], metavar="ENTITY=N",
                    help=f"override one target ({', '.join(C.ENTITIES)})")
    ap.add_argument("--batch-size", type=int, default=C.DEFAULT_BATCH)
    ap.add_argument("--workers", type=int, default=C.DEFAULT_WORKERS,
                    help=f"commerce phase: worker processes (1..{C.MAX_WORKERS}), each with its own client/session")
    ap.add_argument("--threads", type=int, default=C.DEFAULT_THREADS,
                    help=f"commerce phase: API requests in flight per worker (1..{C.MAX_THREADS})")
    ap.add_argument("--steps", default=None,
                    help="commerce phase: run only these steps, in the phase's order (comma-separated: "
                         "account_provenance, businesses, shops, managers, staff, profiles, listings, offers, orders, "
                         "fulfilment) — e.g. up to `shops`, then --phase links, then the rest")
    ap.add_argument("--force", action="store_true", help="--prepare-locations: rebuild an existing complete plan")
    ap.add_argument("--phase", default="all", choices=("all",) + PHASES)
    ap.add_argument("--county-weights", default=None, help="nairobi=N,mombasa=N,nakuru=N (overrides --county-basis)")
    ap.add_argument("--county-basis", default="auto", choices=("auto", "nominal", "twin"),
                    help="twin: only counties with an admitted genuine boundary in the target twin, equal weights; "
                         "nominal: 2:1:1; auto: twin when it covers all three counties, else nominal")
    ap.add_argument("--report", default=None, help="also write the JSON report to this file")
    ap.add_argument("--duration", type=float, default=60.0, help="--simulate-browsing: seconds (≤ 3600)")
    ap.add_argument("--concurrency", type=int, default=2, help="--simulate-browsing: threads (≤ 8)")
    ap.add_argument("--rate", type=float, default=4.0, help="--simulate-browsing: heartbeats per second (≤ 50)")
    ap.add_argument("--sessions", type=int, default=3, help="--simulate-browsing: session pool per shop")
    ap.add_argument("--shops", type=int, default=60, help="--simulate-browsing: shops visited (spread over the counties)")
    ap.add_argument("--retain-seconds", type=float, default=3600.0,
                    help="--simulate-browsing / --simulator-cleanup: delete simulator view rows idle this long")
    return ap.parse_args(argv)


def _weights(a, facts: dict, plan: dict | None = None):
    explicit = C.parse_weights(a.county_weights)
    if explicit:
        return explicit, "explicit (--county-weights)"
    if plan is not None:
        return dict(plan["weights"]), plan["county_basis"]
    covered = (facts.get("twin") or {}).get("counties_admitted") or []
    if a.county_basis == "twin" or (a.county_basis == "auto" and len(covered) == 3):
        if not covered:
            raise C.ConfigError("--county-basis twin: the target twin holds no admitted county boundary")
        return {c: (1 if c in covered else 0) for c in C.COUNTIES}, \
            f"twin: admitted genuine county boundaries in the target twin ({', '.join(covered)}), equal weights"
    return dict(C.NOMINAL_COUNTY_WEIGHTS), ("nominal 2:1:1 — the target twin holds no admitted boundary of all three "
                                            "counties; a county is a plan label only")


def location_state(a, env, targets) -> dict:
    """The configured location source: {"kind": None | "m6-tiles" | "test-fixture", "path", "plan" (or None),
    "refusal"}. Never raises for a dry run; the apply paths raise on a refusal."""
    from PE.dev.seed import locations
    if os.environ.get("PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS") == "1" and not locations.configured():
        return {"kind": "test-fixture", "path": None, "plan": None, "refusal": None}
    if not locations.configured():
        return {"kind": None, "path": None, "plan": None, "refusal": None,
                "note": "no location source configured (PE_DEMO_SEED_LOCATION_SOURCE): shops stay unmapped"}
    try:
        cfg = locations.check_config()
        twin = safety.parse_target("twin", env.twin_url)
        key = locations.plan_key(cfg, targets.as_dict(), C.parse_weights(a.county_weights), twin)
        path = locations.plan_path(env.state_dir, key)
        plan = locations.load_plan(path) if path.exists() else None
        return {"kind": "m6-tiles", "path": str(path), "plan": plan, "cfg": cfg, "refusal": None if plan else
                f"location plan {path} not prepared: run --prepare-locations (twin venv) first"}
    except safety.Refused as exc:
        return {"kind": "m6-tiles", "path": None, "plan": None, "refusal": str(exc)}


def _authority_rows(facts) -> bool:
    v = (facts.get("commerce") or {}).get("financial_authority_rows")
    return isinstance(v, int) and v > 0


def _context(a, env, *, for_apply_kinds=()):
    targets = C.Targets.from_profile(a.profile, C.parse_targets(a.target))
    batch = C.check_batch(a.batch_size)
    C.check_workers(a.workers)
    C.check_threads(a.threads)
    if for_apply_kinds:
        # before ANY connection: an --apply never even opens a session on a standing cluster it would write to
        safety.refuse_production()
        safety.refuse_live_providers()
        specs = safety.parse_targets(env)
        for k in for_apply_kinds:
            safety.refuse_for_apply(specs[k], env)
    assessed = safety.assess(env, for_apply=False, schema_check=not for_apply_kinds,
                             tolerate_unreachable=not for_apply_kinds)
    for k in for_apply_kinds:
        why = assessed["apply_refusals"].get(k) or []
        if why:
            raise safety.Refused(f"--apply refused for {k} (nothing was written):\n  " + "\n  ".join(why))
    facts = assessed["targets"]
    loc = location_state(a, env, targets)
    if for_apply_kinds and loc["kind"] == "m6-tiles":
        if loc["refusal"]:
            raise safety.Refused(loc["refusal"])
        twin_uid = (facts.get("twin") or {}).get("twin_instance_uid")
        if loc["plan"]["twin"]["instance_uid"] != twin_uid:
            raise safety.Refused("the location plan was prepared against another twin database")
        if loc["plan"]["targets"] != targets.as_dict():
            raise safety.Refused("the location plan was prepared for other targets")
    weights, basis = _weights(a, facts, loc["plan"])
    specs = safety.parse_targets(env)
    rid = M.run_id(targets.as_dict(), weights, specs)
    layout = Layout.build(targets, weights=weights, county_basis=basis,
                          listings_possible=loc["kind"] == "m6-tiles" and loc["plan"] is not None)
    state = Path(env.state_dir) / rid
    return targets, batch, assessed, layout, rid, state, loc


def dry_run(a, env) -> dict:
    targets, batch, assessed, layout, rid, state, loc = _context(a, env)
    in_force = _authority_rows(assessed["targets"])
    table = layout.table(authority_in_force=in_force)
    devdata_check = "not configured (PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL)"
    if env.commerce_migration_url:
        try:
            spec = safety.parse_target("commerce", env.commerce_migration_url)
            devdata_check = {"target": spec.label, "apply_refusals": safety.apply_refusals(
                spec, safety.probe(spec), env) if not env.commerce_url or spec.database == safety.parse_target(
                "commerce", env.commerce_url).database else ["names another database than the Commerce target"]}
        except Exception as exc:                                    # noqa: BLE001 — reported in a dry run
            devdata_check = f"refused / unreachable: {type(exc).__name__}: {str(exc)[:200]}"
    return {
        "mode": "dry-run", "namespace": NAMESPACE_VERSION, "run_id": rid, "state_dir": str(state),
        "writes": 0, "database_access": "read-only transactions only (default_transaction_read_only=on + SET "
                                        "TRANSACTION READ ONLY, verified)",
        "environment": env.described(), "profile": a.profile, "targets": targets.as_dict(), "batch_size": batch,
        "county_basis": layout.county_basis, "county_weights": layout.weights,
        "facts": assessed["targets"], "apply_permitted": assessed["apply_permitted"],
        "apply_refusals": assessed["apply_refusals"],
        "plan": _compact(table), "accounts_planned": layout.accounts,
        "layout": {"businesses": layout.businesses, "shops": layout.shops, "shop_managers": layout.shop_managers,
                   "business_managers": layout.business_managers},
        "financial_authority_in_force": in_force,
        "buildings": _buildings_plan(env, assessed, loc),
        "simulator": "off (only --simulate-browsing starts it)",
        "location_source": {"kind": loc["kind"], "plan": loc["path"], "plan_ready": loc["plan"] is not None,
                            "refusal": loc.get("refusal"), "note": loc.get("note"),
                            "coverage": (loc["plan"] or {}).get("coverage")},
        "development_data_writer": devdata_check,
        "workers": a.workers,
        "tripwire": safety.TRIPWIRE.report(),
    }


def _buildings_plan(env, assessed, loc) -> dict:
    """What the development tap would do (dry run; read-only): identities for the plan's candidates, then the
    reference round. Nothing is written and no identity is issued by a dry run."""
    twin = assessed["targets"].get("twin") or {}
    plan = loc.get("plan")
    out = {"genuine_admitted_identities_in_target_twin": twin.get("admitted_building_identities"),
           "development_identities_in_target_twin": twin.get("development_building_identities"),
           "pathway": "development tap: the twin issues a DEVELOPMENT identity (origin simulated; evidence class "
                      "artificial_test_fixture; not a real-data admission) for each candidate of the placement plan, "
                      "and the reference workflow (export → twin → apply) links the seeded shops to them",
           "candidates_in_plan": len({s["candidate_id"] for s in plan["shops"]}) if plan else None,
           "building_linked_shops_planned": len(plan["shops"]) if plan else 0,
           "twin_worker_url": bool(env.twin_worker_url), "twin_migration_url": bool(env.twin_migration_url)}
    if loc.get("kind") != "m6-tiles":
        out["note"] = "no m6-tiles location source: no candidate is named, so no development identity is planned"
    elif env.twin_worker_url:
        try:
            from PE.dev.seed import identities
            spec = identities.worker_spec(env)
            out["twin_write_target"] = {"target": spec.label, "apply_refusals": safety.apply_refusals(
                spec, safety.probe(spec), env)}
        except Exception as exc:                                    # noqa: BLE001 — reported in a dry run
            out["twin_write_target"] = f"refused / unreachable: {type(exc).__name__}: {str(exc)[:300]}"
    else:
        out["twin_write_target"] = "not configured (PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL)"
    return out


def _compact(table: dict) -> dict:
    rows = {}
    for entity, by_county in table["rows"].items():
        rows[entity] = {c: v for c, v in by_county.items() if v["requested"] or v["planned"]}
    return {"rows": rows, "reasons": table["reasons"], "managers": table["managers"]}


def _python_for(phase: str, env) -> str:
    if phase == "accounts":
        return env.weespas_python or str(REPO / ".ci-work" / "venvs" / "weespas" / "bin" / "python")
    if phase in ("locations", "identities"):
        return env.twin_python or str(REPO / ".ci-work" / "venvs" / "twin" / "bin" / "python")
    return env.commerce_python or str(REPO / ".ci-work" / "venvs" / "commerce" / "bin" / "python")


def _strip(argv, flag):
    out, skip = [], False
    for x in argv:
        if skip:
            skip = False
        elif x == flag:
            skip = True
        elif not x.startswith(flag + "="):
            out.append(x)
    return out


def apply_all(a, argv, env) -> int:
    from PE.dev.seed import locations
    base = _strip(argv, "--phase")
    if locations.configured():
        # the plan first (twin venv; read-only on the twin): every later phase derives its county weights from it
        cmd = [_python_for("locations", env), "-m", "PE.dev.seed", "--prepare-locations",
               *[x for x in base if x != "--apply"]]
        print(f"[pe-dev-seed] locations: {cmd[0]}", flush=True)
        rc = subprocess.run(cmd, check=False).returncode            # nosec B603 — list argv, own module
        if rc != 0:
            print(f"[pe-dev-seed] locations exited {rc}; no phase started", file=sys.stderr)
            return rc
    # every gate first, in THIS process (read-only), so a refused run starts no child at all
    ctx = _context(a, env, for_apply_kinds=("weespas", "commerce"))
    state, loc = ctx[-2], ctx[-1]
    if loc["kind"] == "m6-tiles":
        from PE.dev.seed import identities
        identities.check_target(env)                 # the twin write target too, before any child starts
    for phase in PHASES:
        if phase in BUILDING_PHASES and loc["kind"] != "m6-tiles":
            print(f"[pe-dev-seed] phase {phase}: skipped (no m6-tiles location source: no building to identify)",
                  flush=True)
            continue
        cmd = [_python_for(phase, env), "-m", "PE.dev.seed", *base, "--phase", phase]
        print(f"[pe-dev-seed] phase {phase}: {cmd[0]}", flush=True)
        rc = subprocess.run(cmd, check=False).returncode            # nosec B603 — list argv, own module
        if rc != 0:
            print(f"[pe-dev-seed] phase {phase} exited {rc}; later phases not started", file=sys.stderr)
            return rc
    print("[pe-dev-seed] summary " + json.dumps(summary(state), sort_keys=True, default=str), flush=True)
    return 0


def prepare_locations(a, env, log=print) -> dict:
    from PE.dev.seed import locations
    safety.refuse_production()
    targets = C.Targets.from_profile(a.profile, C.parse_targets(a.target))
    cfg = locations.check_config()
    twin = safety.parse_target("twin", env.twin_url)
    weights = C.parse_weights(a.county_weights)
    path = locations.plan_path(env.state_dir, locations.plan_key(cfg, targets.as_dict(), weights, twin))
    if path.exists() and not a.force:
        try:
            plan = locations.load_plan(path)
            return {"mode": "prepare-locations", "status": "already prepared", "plan": str(path),
                    "coverage": plan["coverage"], "verification": plan["verification"], "weights": plan["weights"]}
        except safety.Refused:
            pass
    plan = locations.prepare(env, cfg, targets, weights, path, log=log)
    return {"mode": "prepare-locations", "status": "prepared", "plan": str(path), "coverage": plan["coverage"],
            "verification": plan["verification"], "weights": plan["weights"], "seconds": plan["seconds"],
            "phase_seconds": plan["phase_seconds"], "max_rss_mb": plan["max_rss_mb"], "tripwire": plan["tripwire"]}


def apply_phase(a, env, *, log=print) -> dict:
    kinds = {"accounts": ("weespas",), "commerce": ("commerce",), "sales": ("commerce",),
             "financial": ("commerce",), "identities": ("twin",), "links": ("commerce", "twin")}[a.phase]
    # An operator's HOLD: <state dir>/HOLD stops new --apply phases without touching a running one (e.g. while a
    # service's code is being changed). Empty file = every phase; otherwise the phases it names (whitespace-separated).
    hold = Path(env.state_dir) / "HOLD"
    if hold.exists():
        named = hold.read_text(encoding="utf-8").split()
        if not named or a.phase in named:
            raise safety.Refused(f"held: {hold} holds phase {a.phase} — remove the file (or the phase from it) to "
                                 "continue; nothing was written")
    targets, batch, assessed, layout, rid, state, loc = _context(a, env, for_apply_kinds=kinds)
    location = None
    if a.phase != "accounts":
        if loc["kind"] == "test-fixture":
            # TEST HARNESS ONLY: commerce.Run refuses it unless the Commerce database carries the test-fixture marker
            location = {"kind": "test-fixture"}
            layout = Layout.build(targets, weights=layout.weights, county_basis=layout.county_basis,
                                  listings_possible=True)
        elif loc["kind"] == "m6-tiles":
            location = {"kind": "m6-tiles", "path": loc["path"]}
    man = M.Manifest(state / f"manifest-{a.phase}.json", run=rid, phase=a.phase)
    man.note("configuration", {"profile": a.profile, "targets": targets.as_dict(), "batch_size": batch,
                               "workers": a.workers, "threads": a.threads, "county_basis": layout.county_basis,
                               "county_weights": layout.weights, "namespace": NAMESPACE_VERSION,
                               "location_source": (location or {}).get("kind"),
                               "location_plan": (location or {}).get("path")})
    if a.phase == "accounts":
        from PE.dev.seed import accounts
        return accounts.run(env, layout, man, batch=batch, log=log)
    if a.phase in BUILDING_PHASES:
        if (location or {}).get("kind") != "m6-tiles":
            raise safety.Refused(f"phase {a.phase} needs the m6-tiles location source (the placement plan names the "
                                 "genuine M4 candidates): development identities are issued for those, never invented")
        if a.phase == "identities":
            from PE.dev.seed import identities
            return identities.execute(env, layout, man, plan_path=location["path"], log=log)
        from PE.dev.seed import devdata, links
        dev = devdata.DevData(env, run_id=rid, application_name="pe-dev-seed:links")
        try:
            return links.execute(env, layout, man, dev=dev, plan_path=location["path"], run_id=rid, log=log)
        finally:
            dev.dispose()
    if a.phase == "sales":
        from PE.dev.seed import sales
        return sales.execute(env, layout, man, run_id=rid, batch=batch, log=log)
    from PE.dev.seed import commerce
    if a.phase == "commerce":
        run = commerce.Run(env, layout, man, batch=batch, facts=assessed, run_id=rid, location=location,
                           workers=a.workers, threads=a.threads, log=log)
        run.write_plan(layout.table(authority_in_force=False))
        if a.steps:
            want = [x.strip() for x in a.steps.split(",") if x.strip()]
            unknown = [x for x in want if x not in commerce.STEPS]
            if unknown:
                raise C.ConfigError(f"--steps: unknown step(s) {', '.join(unknown)} (one of {', '.join(commerce.STEPS)})")
            return run.execute(steps=tuple(st for st in commerce.STEPS if st in want))
        return run.execute()
    from PE.dev.seed import financial
    run = commerce.InProcess(env, layout, man, batch=batch, facts=assessed, run_id=rid, location=location, log=log)
    return financial.execute(run)


def browse(a, env) -> dict:
    _targets, batch, assessed, layout, rid, state, _loc = _context(a, env, for_apply_kinds=("commerce",))
    from PE.dev.seed import browsing, commerce
    man = M.Manifest(state / "manifest-browsing.json", run=rid, phase="browsing")
    man.start()
    run = commerce.InProcess(env, layout, man, batch=batch, facts=assessed, run_id=rid)
    out = browsing.run(run, duration=a.duration, concurrency=a.concurrency, rate=a.rate, sessions=a.sessions,
                       shops=a.shops, retain_seconds=a.retain_seconds, log=lambda m: print(m, file=sys.stderr))
    man.note("simulation", out)
    man.note("tripwire", safety.TRIPWIRE.report())
    man.finish("complete")
    run.dev.dispose()
    return out


def simulator_cleanup(a, env) -> dict:
    rid = _context(a, env, for_apply_kinds=("commerce",))[4]
    from PE.dev.seed import browsing, devdata
    dev = devdata.DevData(env, run_id=rid, application_name="pe-dev-seed:cleanup")
    try:
        n = browsing.cleanup(dev, a.retain_seconds)
    finally:
        dev.dispose()
    return {"mode": "simulator-cleanup", "deleted_simulator_view_rows": n, "retain_seconds": a.retain_seconds,
            "rule": "simulator prefix AND view_event + browsing_session provenance AND disposable marker"}


def status(a, env) -> dict:
    """Read-only: the seed as the databases and the manifests show it now."""
    targets, _batch, assessed, layout, rid, state, loc = _context(a, env)
    out = {"mode": "status", "writes": 0, "run_id": rid, "state_dir": str(state), "targets": targets.as_dict(),
           "database_access": "read-only transactions only", "database": {}, "phases": {}}
    facts = assessed["targets"]
    if "unreachable" not in (facts.get("commerce") or {"unreachable": 1}):
        spec = safety.parse_target("commerce", env.commerce_url)
        with safety.ReadOnly(spec) as r:
            # synthetic_provenance / dev_shop_placements are readable in full by the runtime role (pe_read)
            from sqlalchemy import text
            sp = r.conn.begin_nested()
            try:
                kinds = dict(r.conn.execute(text("SELECT entity_kind, count(*) FROM synthetic_provenance "
                                                 "GROUP BY 1 ORDER BY 1")).all())
                sp.commit()
            except Exception as exc:                                # noqa: BLE001 — reported
                sp.rollback()
                kinds = f"not readable ({type(exc).__name__}): the development-data tables are missing?"
            out["database"]["commerce"] = {
                "marker": facts["commerce"].get("marker"), "synthetic_provenance_by_kind": kinds,
                "dev_shop_placements": r.try_scalar("SELECT count(*) FROM dev_shop_placements"),
                "note": "simulated sales are rows of dev_simulated_sales (never payments); a 'shop_building_link' is "
                        "a development link written by the reference workflow"}
    twin = facts.get("twin") or {}
    if "unreachable" not in twin:
        out["database"]["twin"] = {k: twin.get(k) for k in ("marker", "admitted_building_identities",
                                                            "development_building_identities", "counties_admitted")}
    for phase, data in summary(state)["phases"].items():
        cells = {}
        for entity, by_county in data["counters"].items():
            cells[entity] = {c: v for c, v in by_county.items() if any(v.values())}
        out["phases"][phase] = {"status": data["status"], "runs": data["runs"], "started_at": data["started_at"],
                                "finished_at": data["finished_at"], "counters": cells,
                                "blocked_reasons": {e: {k: v["count"] for k, v in rs.items()}
                                                    for e, rs in data["reasons"].items()},
                                "step_seconds": data["notes"].get("step_seconds"),
                                "progress": data["notes"].get("progress")}
    out["location_source"] = {"kind": loc["kind"], "plan": loc["path"], "plan_ready": loc["plan"] is not None}
    return out


def summary(state: Path) -> dict:
    out = {"phases": {}}
    for phase in PHASES + ("browsing",):
        data = M.load(state / f"manifest-{phase}.json")
        if data:
            out["phases"][phase] = {"status": data["status"], "runs": data["runs"], "counters": data["counters"],
                                    "reasons": data["reasons"], "notes": data["notes"],
                                    "started_at": data.get("started_at"), "finished_at": data.get("finished_at")}
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = _args(argv)
    try:
        safety.refuse_production()
        env = C.Environment.read()
        if a.dry_run:
            out = dry_run(a, env)
        elif a.status:
            out = status(a, env)
        elif a.prepare_locations:
            out = prepare_locations(a, env, log=lambda m: print(m, file=sys.stderr, flush=True))
        elif a.simulate_browsing or a.simulator_cleanup:
            if not env.allow:
                raise safety.Refused("--simulate-browsing / --simulator-cleanup need PE_DEMO_SEED_ALLOW=1")
            out = browse(a, env) if a.simulate_browsing else simulator_cleanup(a, env)
        elif a.phase == "all":
            return apply_all(a, argv, env)
        else:
            t0 = time.monotonic()
            data = apply_phase(a, env, log=lambda m: print(m, file=sys.stderr, flush=True))
            out = {"mode": "apply", "phase": a.phase, "run_id": data["run_id"], "status": data["status"],
                   "seconds": round(time.monotonic() - t0, 1), "counters": data["counters"],
                   "reasons": data["reasons"], "notes": data["notes"]}
            if data["status"] not in ("complete", "steps_pending"):
                print(json.dumps(out, indent=1, sort_keys=True, default=str))
                print(f"phase {a.phase} ended {data['status']}: rerun the same command to resume", file=sys.stderr)
                return 4
    except safety.Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return safety.EXIT_REFUSED
    except C.ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(out, indent=1, sort_keys=True, default=str)
    print(text)
    if a.report:
        p = Path(a.report)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
