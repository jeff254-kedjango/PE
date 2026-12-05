"""M5.1 identity foundation — operational commands.

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin      # password: PGPASSFILE

    python -m PE.twin.identity import RUN_DIR --evidence-class real_data        # import, or continue an interrupted import
    python -m PE.twin.identity import RUN_DIR --evidence-class real_data --replay   # complete import: prove a re-load stores nothing
    python -m PE.twin.identity preflight RUN_DIR --evidence-class real_data --data-dir PGDATA   # before a long import: files, memory, disk, state
    python -m PE.twin.identity status [--run RUN_ID] [--datasets]                # imports: complete / incomplete, rows (per dataset)
    python -m PE.twin.identity verify RUN_ID [--run-dir RUN_DIR [--deep]]        # reconcile again; re-hash; read every row back
    python -m PE.twin.identity sample RUN_DIR --out DIR [--candidates N --seed S]    # deterministic sample run directory (no database)
    python -m PE.twin.identity outcomes [--run RUN_ID]                           # candidates by identity state
    python -m PE.twin.identity show --run RUN_ID --candidate CANDIDATE_ID        # a candidate, its members, decisions, admission
    python -m PE.twin.identity show --wsp-id wsp:building:…                      # an asset's admission record, references, lineage
    python -m PE.twin.identity admit --run RUN_ID --candidate CANDIDATE_ID --policy ID/VERSION \\
                                     --idempotency-key KEY --actor WHO --reason WHY [--actor-kind system|reviewer]
    python -m PE.twin.identity decide --run RUN_ID --candidate CANDIDATE_ID --decision reject|hold_unresolved|reopen \\
                                      --basis WHAT --reason WHY --actor WHO [--actor-kind system|reviewer]
    python -m PE.twin.identity continuity RUN_ID_A RUN_ID_B                      # what two imported runs share, level by level

Owner decisions D-1 and D-2 (APPROVED, 4 December 2026 — migration 0015 installs the policies and the operating
configuration; D-3, the real-world evaluation, is DEFERRED):

    python -m PE.twin.identity register --run RUN_ID --owner-decisions --actor WHO   # D-1: admit under the installed policies
    python -m PE.twin.identity match --run RUN_ID                                # D-2: proposals with the OPERATING configuration
    python -m PE.twin.identity auto-match --run RUN_ID --actor WHO               # D-2: apply the unambiguous matches (automatic mode)
    python -m PE.twin.identity ranked --run RUN_ID [--limit N]                   # proposals ranked, with their class and uncertainty
    python -m PE.twin.identity withdraw --wsp-id wsp:building:… --actor WHO --reason WHY [--kind K] [--replacement wsp:…]
                                                                                 # an incorrect footprint leaves active use; nothing is erased
    python -m PE.twin.identity reverse-match --run RUN_ID --candidate CANDIDATE_ID --actor WHO --reason WHY
                                                                                 # undo a wrong automatic match or 'same'
    python -m PE.twin.identity configs                                           # matcher configurations, promotion status, the promotion record

Every command except `sample` (and `preflight --no-database`) connects with the twin RUNTIME credential (TWIN_DATABASE_URL, twin_worker — or
twin_api for the read-only commands) and passes the readiness gate first (schema version, privileges, guards).
`import` never creates an asset; `admit` is refused by the database without an approved policy in force for the
evidence (production: the D-1 policies of migration 0015; they do not admit a fixture or a sample).
The connection URL comes from the environment and is never printed. Output is JSON on stdout.
Exit status: 0 done, 1 refused / failed / findings, 2 usage / configuration / connection.
"""
from __future__ import annotations

import argparse
import datetime as dt
import decimal
import json
import sys
from pathlib import Path

import psycopg2
from sqlalchemy.exc import SQLAlchemyError


def _default(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    if isinstance(o, decimal.Decimal):
        return float(o)
    return str(o)


def _print(doc) -> None:
    print(json.dumps(doc, indent=1, default=_default, ensure_ascii=False))


def _engine(app: str):
    from PE.twin import db
    return db.runtime_engine(verify=True, application_name=app)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.identity", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("import", help="import (or continue) the evidence of one M4 run")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--evidence-class", choices=("real_data", "artificial_test_fixture"), default=None,
                   help="required for a full run; a sample directory states its own class")
    p.add_argument("--batch-rows", type=int, default=500_000, help="file rows per transaction (checkpoint granularity)")
    p.add_argument("--chunk-rows", type=int, default=50_000, help="file rows held in memory per COPY")
    p.add_argument("--memory-limit", default="1GB", help="DuckDB reader memory limit")
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--statement-timeout-s", type=int, default=900)
    p.add_argument("--replay", action="store_true", help="on a complete import: re-stage every row, store nothing")
    p.add_argument("--quiet", action="store_true", help="no progress line per committed batch")
    p.add_argument("--wait-for-lock-s", type=int, default=0,
                   help="wait up to this many seconds for the run's import lock (resuming right after a killed importer)")

    p = sub.add_parser("preflight", help="everything that can be checked before an import writes a row")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--evidence-class", choices=("real_data", "artificial_test_fixture"), default=None)
    p.add_argument("--data-dir", type=Path, default=None, help="the database cluster's directory (free-space check)")
    p.add_argument("--skip-hashes", action="store_true", help="compare file sizes only (the import re-hashes anyway)")
    p.add_argument("--no-database", action="store_true", help="do not connect: files, memory and disk only")
    p.add_argument("--memory-limit", default="1GB")
    p.add_argument("--threads", type=int, default=2)

    p = sub.add_parser("status", help="imports and whether their evidence is usable")
    p.add_argument("--run", default=None)
    p.add_argument("--datasets", action="store_true", help="per dataset: expected, checkpointed, stored, outstanding")

    p = sub.add_parser("verify", help="reconcile a run's import again")
    p.add_argument("run")
    p.add_argument("--run-dir", type=Path, default=None)
    p.add_argument("--deep", action="store_true", help="read every row back and compare it with the files")
    p.add_argument("--tmp-dir", type=Path, default=None)
    p.add_argument("--statement-timeout-s", type=int, default=1800)

    p = sub.add_parser("sample", help="write a deterministic sample of a run as a run directory (no database)")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--candidates", type=int, default=100_000)
    p.add_argument("--seed", default="m5.1")
    p.add_argument("--memory-limit", default="2GB")
    p.add_argument("--threads", type=int, default=4)

    p = sub.add_parser("outcomes", help="candidates by identity state")
    p.add_argument("--run", default=None)

    p = sub.add_parser("show", help="a candidate or an asset with everything that explains it")
    p.add_argument("--run", default=None)
    p.add_argument("--candidate", default=None)
    p.add_argument("--wsp-id", default=None)

    p = sub.add_parser("admit", help="admit one candidate under an approved policy")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--policy", required=True, help="POLICY_ID/VERSION")
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--actor-kind", choices=("system", "reviewer"), default="system")
    p.add_argument("--basis", default="policy_rule")
    p.add_argument("--reason", required=True)

    p = sub.add_parser("decide", help="reject, hold as unresolved, or reopen a candidate")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--decision", choices=("reject", "hold_unresolved", "reopen"), required=True)
    p.add_argument("--basis", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--actor-kind", choices=("system", "reviewer"), default="system")

    p = sub.add_parser("continuity", help="what two imported runs have in common, level by level")
    p.add_argument("run_a")
    p.add_argument("run_b")

    # ---- M5.2: identity operations ----
    p = sub.add_parser("register", help="register the open candidates of a run: create, reconcile or hold each one")
    p.add_argument("--run", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--policy", help="POLICY_ID/VERSION")
    g.add_argument("--owner-decisions", action="store_true",
                   help="every system policy in force for the run's evidence (production: the D-1 / D-2 policies of 0015)")
    p.add_argument("--actor", required=True)
    p.add_argument("--county", action="append", default=None)
    p.add_argument("--limit", type=int, default=None)

    p = sub.add_parser("auto-match", help="D-2: attach every candidate that is an unambiguous match of one active building "
                                          "to that building's identity (only where the automatic mode operates)")
    p.add_argument("--run", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--county", action="append", default=None)
    p.add_argument("--limit", type=int, default=None)

    p = sub.add_parser("ranked", help="stored proposals ranked: likely_same, ambiguous / conflicting, different — with scores "
                                      "(ranks, not probabilities) and what makes each uncertain")
    p.add_argument("--run", default=None)
    p.add_argument("--county", action="append", default=None)
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--all", action="store_true", help="also the proposals that are no longer open")

    p = sub.add_parser("withdraw", help="D-1: remove an incorrect footprint from active use (retirement with its reason; "
                                        "the identifier, history and evidence stay)")
    p.add_argument("--wsp-id", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--kind", default="other", help="not_a_building | wrong_location | wrong_shape | duplicate_record | "
                                                   "source_withdrawn | other")
    p.add_argument("--replacement", default=None, help="the wsp_id that carries the correct footprint")

    p = sub.add_parser("reverse-match", help="undo a candidate → building resolution that was wrong (automatic match or "
                                             "'same'): references closed, history kept, the candidate is open again")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--actor", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--actor-kind", choices=("system", "reviewer"), default="reviewer")

    sub.add_parser("configs", help="registered matcher configurations with their promotion status, and the promotion record")

    p = sub.add_parser("match", help="store match proposals: open candidates of a run against the assets, and assets "
                                     "against each other (non-authoritative; a repeated run stores nothing)")
    p.add_argument("--run", default=None)
    p.add_argument("--county", action="append", default=None)
    p.add_argument("--no-asset-pairs", action="store_true")

    p = sub.add_parser("queue-rate", help="the review-queue rate of a run with numerator, denominator and breakdowns")
    p.add_argument("--run", required=True)

    p = sub.add_parser("adjudications", help="apply the reviewer decisions that were filed through the API (the worker "
                                             "side of the reviewer write path)")
    p.add_argument("--watch", action="store_true", help="keep applying requests as they arrive")
    p.add_argument("--poll-s", type=float, default=0.25)
    p.add_argument("--reviewer-role", action="append", default=None, help="roles that decide reviews (default staff, admin)")

    p = sub.add_parser("link-references", help="register the native references of an application's reference bundle "
                                               "(M5.2 WS2: Weespas listings, Commerce shops, InSAR building records)")
    p.add_argument("bundle", type=Path)
    p.add_argument("--out", type=Path, required=True, help="the result document (written with mode 0600)")
    p.add_argument("--dry-run", action="store_true", help="decide every outcome and write nothing to the database")
    p.add_argument("--replace", action="store_true",
                   help="move an open reference that names ANOTHER building (default: report it as a conflict and leave it)")

    sub.add_parser("integrity", help="the registry's invariants, counted (every violation count must be 0)")

    p = sub.add_parser("identity", help="status, validity, history and successors of a permanent identity")
    p.add_argument("--wsp-id", required=True)

    a = ap.parse_args(argv)
    from PE.twin import db
    from . import adjudication as J, admission as A, importer as I, lifecycle as L, matching as MT, measure as M, registration as R
    try:
        if a.command == "sample":
            from .sample import build_sample
            _print(build_sample(a.run_dir, a.out, candidates=a.candidates, seed=a.seed, memory_limit=a.memory_limit,
                                threads=a.threads, log=lambda m: print(m, file=sys.stderr)))
            return 0
        if a.command == "preflight" and a.no_database:
            from .preflight import preflight
            rep = preflight(a.run_dir, evidence_class=a.evidence_class, data_dir=a.data_dir, skip_hashes=a.skip_hashes,
                            options=I.Options(memory_limit=a.memory_limit, threads=a.threads))
            _print(rep)
            return 1 if rep["status"] == "FAIL" else 0
        eng = _engine("twin-identity-" + a.command)
        try:
            if a.command == "preflight":
                from .preflight import preflight
                rep = preflight(a.run_dir, evidence_class=a.evidence_class, data_dir=a.data_dir, skip_hashes=a.skip_hashes,
                                engine=eng, options=I.Options(memory_limit=a.memory_limit, threads=a.threads))
                _print(rep)
                return 1 if rep["status"] == "FAIL" else 0
            if a.command == "import":
                opts = I.Options(batch_rows=a.batch_rows, chunk_rows=a.chunk_rows, memory_limit=a.memory_limit, threads=a.threads,
                                 statement_timeout_s=a.statement_timeout_s, replay=a.replay, progress=not a.quiet,
                                 lock_wait_s=a.wait_for_lock_s,
                                 log=lambda m: print(m, file=sys.stderr, flush=True))
                rep = I.import_run(eng, a.run_dir, evidence_class=a.evidence_class, options=opts)
                rep.get("reconciliation", {}).pop("accounting", None)       # kept in the database; too long for a terminal
                _print(rep)
                return 0
            if a.command == "verify":
                rep = I.verify(eng, a.run, run_dir=a.run_dir, deep=a.deep, tmp_dir=a.tmp_dir,
                               options=I.Options(statement_timeout_s=a.statement_timeout_s))
                rep["reconciliation"].pop("accounting", None)
                _print(rep)
                return 0 if rep["status"] == "PASS" else 1
            if a.command == "admit":
                pid, _, ver = a.policy.partition("/")
                if not ver.isdigit():
                    print("error: --policy is POLICY_ID/VERSION", file=sys.stderr)
                    return 2
                _print(A.admit(eng, processing_run_id=a.run, candidate_id=a.candidate, policy_id=pid, policy_version=int(ver),
                               idempotency_key=a.idempotency_key, actor=a.actor, actor_kind=a.actor_kind, basis=a.basis,
                               reason=a.reason).as_dict())
                return 0
            if a.command == "decide":
                _print({"decision_uid": A.decide(eng, processing_run_id=a.run, candidate_id=a.candidate, decision=a.decision,
                                                 basis=a.basis, reason=a.reason, actor=a.actor, actor_kind=a.actor_kind)})
                return 0
            if a.command == "register":
                if a.owner_decisions:
                    with eng.connect() as conn:
                        cur = conn.connection.cursor()
                        cur.execute("SELECT evidence_class FROM m4_run WHERE processing_run_id = %s", (a.run,))
                        row = cur.fetchone()
                        if row is None:
                            raise A.NotFound(f"no imported M4 run {a.run}")
                        pols = R.owner_decision_policies(conn, MT.scope_of(row[0]) or "none")
                    if not pols:
                        raise A.AdmissionRefused(f"no admission policy is in force for the evidence of {a.run} ({row[0]})")
                    _print(R.register_run(eng, a.run, policies=pols, actor=a.actor, counties=a.county, limit=a.limit))
                    return 0
                pid, _, ver = a.policy.partition("/")
                if not ver.isdigit():
                    print("error: --policy is POLICY_ID/VERSION", file=sys.stderr)
                    return 2
                _print(R.register_run(eng, a.run, policy_id=pid, policy_version=int(ver), actor=a.actor, counties=a.county,
                                      limit=a.limit))
                return 0
            if a.command == "auto-match":
                _print(MT.apply_automatic_matches(eng, a.run, actor=a.actor, counties=a.county, limit=a.limit))
                return 0
            if a.command == "withdraw":
                _print(L.withdraw_incorrect_footprint(eng, a.wsp_id, actor=a.actor, reason=a.reason, kind=a.kind,
                                                      replacement_wsp_id=a.replacement))
                return 0
            if a.command == "reverse-match":
                _print(R.reverse_resolution(eng, a.run, a.candidate, actor=a.actor, reason=a.reason, actor_kind=a.actor_kind))
                return 0
            if a.command == "link-references":
                from . import references as XR
                try:
                    res = XR.apply_bundle(eng, XR.load_bundle(a.bundle), dry_run=a.dry_run, replace=a.replace)
                except XR.Refused as exc:
                    print(f"REFUSED: {exc}", file=sys.stderr)
                    return 1
                XR.write_private(a.out, res)
                _print({k: res[k] for k in ("source_id", "references", "counts", "changed", "dry_run", "result_sha256")} | {"out": str(a.out)})
                return 0
            if a.command == "match":
                _print(MT.run_matching(eng, a.run, counties=a.county, asset_pairs=not a.no_asset_pairs))
                return 0
            if a.command == "adjudications":
                roles = tuple(a.reviewer_role) if a.reviewer_role else J.REVIEWER_ROLES
                if a.watch:
                    try:
                        J.serve(eng, poll_s=a.poll_s, reviewer_roles=roles, log=lambda m: print(m, file=sys.stderr, flush=True))
                    except KeyboardInterrupt:
                        pass
                    return 0
                _print(J.apply_pending(eng, reviewer_roles=roles))
                return 0
            with eng.connect() as conn:
                if a.command == "queue-rate":
                    _print(MT.review_queue_rate(conn, a.run))
                elif a.command == "ranked":
                    _print(MT.ranked(conn, a.run, counties=a.county, limit=a.limit, open_only=not a.all))
                elif a.command == "configs":
                    from . import evaluation as E
                    _print({"configurations": E.config_status(conn), "promotions": E.promotions(conn)})
                elif a.command == "integrity":
                    rep = R.registry_integrity(conn)
                    _print(rep)
                    return 0 if rep["status"] == "PASS" else 1
                elif a.command == "identity":
                    _print({"identity": L.identity_state(conn, a.wsp_id), "lineage": L.history(conn, a.wsp_id),
                            "xrefs": A.xrefs(conn, wsp_id=a.wsp_id)})
                elif a.command == "status":
                    cur = conn.connection.cursor()
                    cur.execute("SELECT to_jsonb(v) FROM v_m4_import_status v WHERE %(r)s::text IS NULL OR v.processing_run_id = %(r)s "
                                "ORDER BY v.started_at", {"r": a.run})
                    doc = [r[0] for r in cur.fetchall()]
                    if a.datasets:
                        cur.execute("SELECT to_jsonb(v) FROM v_m4_import_accounting v WHERE %(r)s::text IS NULL "
                                    "OR v.processing_run_id = %(r)s ORDER BY v.processing_run_id, v.path", {"r": a.run})
                        doc = {"imports": doc, "datasets": [r[0] for r in cur.fetchall()]}
                    _print(doc)
                elif a.command == "outcomes":
                    _print(A.outcomes(conn, a.run))
                elif a.command == "continuity":
                    _print(M.run_continuity(conn, a.run_a, a.run_b))
                elif a.command == "show":
                    if a.wsp_id:
                        _print({"admission": A.admission(conn, wsp_id=a.wsp_id), "xrefs": A.xrefs(conn, wsp_id=a.wsp_id),
                                "lineage": L.history(conn, a.wsp_id)})
                    elif a.run and a.candidate:
                        _print({"candidate": A.candidate(conn, a.run, a.candidate),
                                "members": A.candidate_members(conn, a.run, a.candidate),
                                "decisions": A.decisions(conn, a.run, a.candidate),
                                "admission": A.admission(conn, processing_run_id=a.run, candidate_id=a.candidate)})
                    else:
                        print("error: show needs --wsp-id, or --run with --candidate", file=sys.stderr)
                        return 2
            return 0
        finally:
            eng.dispose()
    except (I.Refused, I.ImportFailed, A.AdmissionRefused, A.IdempotencyConflict, A.NotFound, L.LifecycleRefused, LookupError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except (db.ConfigurationError, db.NotReady, SQLAlchemyError, psycopg2.Error) as exc:
        # psycopg2.Error: the M5.2 operations use DB-API connections directly — a refusal of the database (a
        # credential that may not write, a lost connection) is reported like every other one, without a traceback
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
