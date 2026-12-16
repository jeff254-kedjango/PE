"""python -m PE.dev.seed — the development-data seeder (docs/commerce/development-seed.md).

Run from the directory that CONTAINS the PE checkout (or with an import root on PYTHONPATH), with the targets in the
environment:

  PE_DEMO_SEED_WEESPAS_DATABASE_URL   the Weespas runtime role on a DISPOSABLE cluster (loopback, explicit port)
  PE_DEMO_SEED_COMMERCE_DATABASE_URL  the Commerce runtime role (commerce_app) on a disposable cluster
  PE_DEMO_SEED_TWIN_DATABASE_URL      a twin role (read only: identities / boundaries are only ever READ)
  PE_DEMO_SEED_ALLOW=1                the explicit opt-in for --apply / --simulate-browsing
  PE_DEMO_SEED_PASSWORD[_FILE]        the ONE development password of every synthetic account (never logged)
  PE_DEMO_SEED_AUTHORITY_KEY / _KID   the development session-authority key registered in the Commerce database
  PE_DEMO_SEED_REDIS_URL              optional: a disposable Redis (the order denylist check needs one)
  PE_DEMO_SEED_STATE_DIR              manifests (default ~/.local/share/pe-demo-seed)

Modes (exactly one):
  --dry-run              validate configuration, targets, identity and authority; print the plan. ZERO writes: every
                         database read runs in a READ-ONLY transaction
  --apply                write (gated: safety.py). --phase all runs accounts (Weespas venv), commerce and financial
                         (Commerce venv) as child processes; a single phase runs in this interpreter
  --simulate-browsing    the opt-in heartbeat simulator (browsing.py); never started by anything else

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

PHASES = ("accounts", "commerce", "financial")
REPO = Path(__file__).resolve().parents[2]


def _args(argv):
    ap = argparse.ArgumentParser(prog="python -m PE.dev.seed", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--simulate-browsing", action="store_true")
    ap.add_argument("--profile", default="test", choices=sorted(C.PROFILES))
    ap.add_argument("--target", action="append", default=[], metavar="ENTITY=N",
                    help=f"override one target ({', '.join(C.ENTITIES)})")
    ap.add_argument("--batch-size", type=int, default=C.DEFAULT_BATCH)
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
    return ap.parse_args(argv)


def _weights(a, facts: dict):
    explicit = C.parse_weights(a.county_weights)
    if explicit:
        return explicit, "explicit (--county-weights)"
    covered = (facts.get("twin") or {}).get("counties_admitted") or []
    if a.county_basis == "twin" or (a.county_basis == "auto" and len(covered) == 3):
        if not covered:
            raise C.ConfigError("--county-basis twin: the target twin holds no admitted county boundary")
        return {c: (1 if c in covered else 0) for c in C.COUNTIES}, \
            f"twin: admitted genuine county boundaries in the target twin ({', '.join(covered)}), equal weights"
    return dict(C.NOMINAL_COUNTY_WEIGHTS), ("nominal 2:1:1 — the target twin holds no admitted boundary of all three "
                                            "counties; a county is a plan label only")


def _authority_rows(facts) -> bool:
    v = (facts.get("commerce") or {}).get("financial_authority_rows")
    return isinstance(v, int) and v > 0


def _context(a, env, *, for_apply_kinds=()):
    targets = C.Targets.from_profile(a.profile, C.parse_targets(a.target))
    batch = C.check_batch(a.batch_size)
    if for_apply_kinds:
        # before ANY connection: an --apply never even opens a session on a standing cluster it would write to
        safety.refuse_production()
        safety.refuse_live_providers()
        specs = safety.parse_targets(env)
        for k in for_apply_kinds:
            safety.refuse_for_apply(specs[k])
    assessed = safety.assess(env, for_apply=False, schema_check=not for_apply_kinds,
                             tolerate_unreachable=not for_apply_kinds)
    for k in for_apply_kinds:
        why = assessed["apply_refusals"].get(k) or []
        if why:
            raise safety.Refused(f"--apply refused for {k} (nothing was written):\n  " + "\n  ".join(why))
    facts = assessed["targets"]
    weights, basis = _weights(a, facts)
    specs = safety.parse_targets(env)
    rid = M.run_id(targets.as_dict(), weights, specs)
    layout = Layout.build(targets, weights=weights, county_basis=basis, listings_possible=False)
    state = Path(env.state_dir) / rid
    return targets, batch, assessed, layout, rid, state


def dry_run(a, env) -> dict:
    targets, batch, assessed, layout, rid, state = _context(a, env)
    in_force = _authority_rows(assessed["targets"])
    table = layout.table(authority_in_force=in_force)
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
        "buildings": {"building_linked_shops_planned": 0,
                      "admitted_identities_in_target_twin": assessed["targets"]["twin"].get(
                          "admitted_building_identities")},
        "simulator": "off (only --simulate-browsing starts it)",
        "tripwire": safety.TRIPWIRE.report(),
    }


def _compact(table: dict) -> dict:
    rows = {}
    for entity, by_county in table["rows"].items():
        rows[entity] = {c: v for c, v in by_county.items() if v["requested"] or v["planned"]}
    return {"rows": rows, "reasons": table["reasons"], "managers": table["managers"]}


def _python_for(phase: str, env) -> str:
    if phase == "accounts":
        return env.weespas_python or str(REPO / ".ci-work" / "venvs" / "weespas" / "bin" / "python")
    return env.commerce_python or str(REPO / ".ci-work" / "venvs" / "commerce" / "bin" / "python")


def apply_all(a, argv, env) -> int:
    # every gate first, in THIS process (read-only), so a refused run starts no child at all
    state = _context(a, env, for_apply_kinds=("weespas", "commerce"))[-1]
    base, skip = [], False
    for x in argv:
        if skip:
            skip = False
        elif x == "--phase":
            skip = True
        elif not x.startswith("--phase="):
            base.append(x)
    for phase in PHASES:
        cmd = [_python_for(phase, env), "-m", "PE.dev.seed", *base, "--phase", phase]
        print(f"[pe-dev-seed] phase {phase}: {cmd[0]}", flush=True)
        rc = subprocess.run(cmd, check=False).returncode            # nosec B603 — list argv, own module
        if rc != 0:
            print(f"[pe-dev-seed] phase {phase} exited {rc}; later phases not started", file=sys.stderr)
            return rc
    print("[pe-dev-seed] summary " + json.dumps(summary(state), sort_keys=True, default=str), flush=True)
    return 0


def apply_phase(a, env, *, location_source=None, log=print) -> dict:
    kinds = {"accounts": ("weespas",), "commerce": ("commerce",), "financial": ("commerce",)}[a.phase]
    targets, batch, assessed, layout, rid, state = _context(a, env, for_apply_kinds=kinds)
    if location_source is None and os.environ.get("PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS") == "1" \
            and a.phase != "accounts":
        # TEST HARNESS ONLY: commerce.Run refuses it unless the Commerce database carries the test-fixture marker
        from PE.dev.seed.commerce import TestFixtureLocations
        location_source = TestFixtureLocations()
    if location_source is not None:
        layout = Layout.build(targets, weights=layout.weights, county_basis=layout.county_basis,
                              listings_possible=True)
    man = M.Manifest(state / f"manifest-{a.phase}.json", run=rid, phase=a.phase)
    man.note("configuration", {"profile": a.profile, "targets": targets.as_dict(), "batch_size": batch,
                               "county_basis": layout.county_basis, "county_weights": layout.weights,
                               "namespace": NAMESPACE_VERSION})
    if a.phase == "accounts":
        from PE.dev.seed import accounts
        return accounts.run(env, layout, man, batch=batch, log=log)
    from PE.dev.seed import commerce
    run = commerce.Run(env, layout, man, batch=batch, facts=assessed, location_source=location_source, log=log)
    if a.phase == "commerce":
        run.write_plan(layout.table(authority_in_force=False))
        return run.execute()
    from PE.dev.seed import financial
    return financial.execute(run)


def browse(a, env) -> dict:
    targets, batch, assessed, layout, rid, state = _context(a, env, for_apply_kinds=("commerce",))
    from PE.dev.seed import browsing, commerce
    man = M.Manifest(state / "manifest-browsing.json", run=rid, phase="browsing")
    run = commerce.Run(env, layout, man, batch=batch, facts=assessed)
    out = browsing.run(run, duration=a.duration, concurrency=a.concurrency, rate=a.rate, sessions=a.sessions,
                       log=lambda m: print(m, file=sys.stderr))
    man.note("simulation", out)
    man.note("tripwire", safety.TRIPWIRE.report())
    man.finish("complete")
    return out


def summary(state: Path) -> dict:
    out = {"phases": {}}
    for phase in PHASES + ("browsing",):
        data = M.load(state / f"manifest-{phase}.json")
        if data:
            out["phases"][phase] = {"status": data["status"], "runs": data["runs"], "counters": data["counters"],
                                    "reasons": data["reasons"], "notes": data["notes"]}
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = _args(argv)
    try:
        safety.refuse_production()
        env = C.Environment.read()
        if a.dry_run:
            out = dry_run(a, env)
        elif a.simulate_browsing:
            if not env.allow:
                raise safety.Refused("--simulate-browsing needs PE_DEMO_SEED_ALLOW=1")
            out = browse(a, env)
        elif a.phase == "all":
            return apply_all(a, argv, env)
        else:
            t0 = time.monotonic()
            data = apply_phase(a, env, log=lambda m: print(m, file=sys.stderr, flush=True))
            out = {"mode": "apply", "phase": a.phase, "run_id": data["run_id"], "status": data["status"],
                   "seconds": round(time.monotonic() - t0, 1), "counters": data["counters"],
                   "reasons": data["reasons"], "notes": data["notes"]}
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
