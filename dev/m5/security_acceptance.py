"""M5.1b security and privilege acceptance — the EFFECTIVE permissions of every role on the identity objects, on one
disposable PostgreSQL cluster (never a developer's or a live database; removed afterwards).

    PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=<directory in which this checkout is importable as PE>
    $PY dev/m5/security_acceptance.py --out .ci-work/m5-1b/evidence

A twin database is provisioned and migrated exactly as production (ops/db provision, twin/migrate apply), an
ARTIFICIAL M4 run is imported as twin_worker and one candidate of it is admitted under an explicit TEST policy.
Then, for the owner (migration credential), twin_worker, twin_api and twin_backup:

  matrix      has_table_privilege for SELECT / INSERT / UPDATE / DELETE / TRUNCATE on every identity object,
              compared with what the role model (ops/db/privileges.py) says the role may hold — no more, no less
  probes      statements that must be REFUSED by the server (and a few that must be accepted), each run for real
  defaults    a table created by a future migration gets the model's grants without any further statement
  secrets     the tracked M5 sources and the evidence directory contain no credential or private key

Exit status 0 = PASS. Output: security-acceptance.json and security-acceptance.md under --out.
"""
from __future__ import annotations

import argparse
import re
import subprocess  # nosec B404  # runs only git, resolved to an absolute path by common.executable(), to list the files of the secrets scan; list argv, no shell
import sys
import tempfile
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.ops.db import privileges as P  # noqa: E402
from PE.twin import migrate as MIG  # noqa: E402
from PE.twin import schema_check  # noqa: E402
from PE.twin.identity import admission as A  # noqa: E402
from PE.twin.identity import importer as I  # noqa: E402
from PE.twin.tests.identity_support import STAGING_TABLES, add_policy, build_m4_run  # noqa: E402

PRIVS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
APPEND_ONLY = tuple(t for t in P.TWIN.append_only if t.startswith(("m4_", "source_", "identity_", "wsp_", "match_label")))
MIGRATION_ONLY = ("identity_policy", "match_validation")
MUTABLE = ("m4_import", "asset", "asset_xref", "asset_geometry_version") + STAGING_TABLES
VIEWS = ("v_source_record", "v_m4_import_status", "v_m4_import_accounting", "v_candidate_identity", "v_identity_admission",
         "v_match_label_measure")
SECRET_PATTERNS = (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"postgres(?:ql)?(?:\+\w+)?://[^\s:/@'\"]+:[^\s@'\"{}$<>%]+@",
                   r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\s*[=:]\s*['\"][^'\"\s]{8,}['\"]", r"AKIA[0-9A-Z]{16}")


def expected(role: str, table: str) -> set:
    """What the role model lets `role` hold on `table` (PostgreSQL grants; triggers narrow it further)."""
    if role == "owner":
        return set(PRIVS)
    if role in ("twin_api", "twin_backup") or table in MIGRATION_ONLY:
        return {"SELECT"}
    if table in VIEWS:
        # The role model grants a view what it grants a mutable table. None of these views is updatable (each is a
        # join or an aggregate), so the write privileges have no effect — probed below, statement by statement.
        return {"SELECT", "INSERT", "UPDATE", "DELETE"}
    if table in APPEND_ONLY or table == "asset_lineage":
        return {"SELECT", "INSERT"}
    return {"SELECT", "INSERT", "UPDATE", "DELETE"}                  # mutable tables: never TRUNCATE


def matrix(db) -> tuple[list[dict], int]:
    roles = {"owner": db.model.owner, "twin_worker": "twin_worker", "twin_api": "twin_api", "twin_backup": db.model.backup}
    out, bad = [], 0
    with db.superuser().connect() as c:
        for table in (*APPEND_ONLY, "asset_lineage", *MIGRATION_ONLY, *MUTABLE, *VIEWS):
            row = {"object": table}
            for name, role in roles.items():
                have = {p for p in PRIVS if c.execute(text("SELECT has_table_privilege(:r, :t, :p)"),
                                                      {"r": role, "t": table, "p": p}).scalar()}
                want = expected(name, table)
                ok = have == want
                bad += not ok
                row[name] = {"held": sorted(have), "status": "PASS" if ok else "FAIL", **({} if ok else {"expected": sorted(want)})}
            out.append(row)
    return out, bad


def probe(out: list, who: str, engine, sql: str, expect: str, what: str, params=None, role: str | None = None) -> None:
    """The statement must be refused with a message containing `expect` ('' = it must be ACCEPTED; rolled back)."""
    try:
        with engine.connect() as c:
            tx = c.begin()
            if role:
                c.execute(text(f"SET LOCAL ROLE {role}"))
            c.execute(text(sql), params or {})
            if expect:
                tx.commit()
            else:
                tx.rollback()
        status, detail = ("PASS", "accepted (rolled back)") if not expect else ("FAIL", "was ACCEPTED")
    except DBAPIError as exc:
        msg = str(exc.orig).splitlines()[0][:220]
        status, detail = ("PASS" if expect and re.search(expect, str(exc.orig)) else "FAIL"), msg
    out.append({"role": who, "attempt": what, "must": "be accepted" if not expect else f"be refused ({expect})", "status": status,
                "detail": detail})


def probes(db, run_no: int, cand_free: str, asset_uid: str, wsp_id: str, src: tuple) -> list[dict]:
    out: list = []
    sup, w, api, bak = db.superuser(), db.worker(), db.api(), db.engine(db.model.backup)
    own = db.model.owner
    uid, path = None, None
    with sup.connect() as c:
        uid, path = c.execute(text("SELECT import_uid::text, path FROM m4_import_dataset WHERE disposition = 'load' ORDER BY path LIMIT 1")).one()
    policy = ("INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds, candidate_statuses, "
              "max_sources, allow_review_required, geometry_basis, approval_ref, approved_at, effective_from) VALUES "
              "('forged', 1, 'production', 'x', 'building', '{system}', '{single_source}', 1, true, "
              "'m4_representative_member_geometry', 'self-approved', now(), now())")
    batch = ("INSERT INTO m4_import_batch (import_uid, path, batch_no, first_row, rows_read, rows_inserted, rows_existing) "
             "VALUES (CAST(:i AS uuid), :p, 99, 0, 1, 1, 0)")
    xref = ("INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method) "
            "VALUES (CAST(:u AS uuid), :s, :k, 'UNKNOWN', 'forged')")
    pair = ("INSERT INTO m4_match_pair SELECT (json_populate_record(p, json_build_object('pair_id', 'forged'))).* "
            "FROM m4_match_pair p WHERE p.run_no = :r ORDER BY p.pair_id LIMIT 1")
    cand = ("INSERT INTO m4_candidate SELECT (json_populate_record(c, json_build_object('candidate_id', "
            "'m4cand:000000000000:ffffffffffffffffffff'))).* FROM m4_candidate c WHERE c.run_no = :r ORDER BY c.candidate_id LIMIT 1")
    decision = ("INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, policy_id, policy_version, actor, "
                "actor_kind, evidence) VALUES (:r, :c, 'admit', 'forged', 'forged', 'test.single-source', 1, 'x', 'system', '{}')")

    # ---- twin_api and twin_backup: read everything, write nothing ------------------------------------------------
    for who, eng in (("twin_api", api), ("twin_backup", bak)):
        probe(out, who, eng, "SELECT count(*) FROM v_candidate_identity", "", "read the identity views")
        probe(out, who, eng, "SELECT count(*) FROM v_m4_import_accounting", "", "read the import accounting view")
        for t in ("m4_candidate", "identity_decision", "identity_admission", "asset", "asset_xref", "asset_lineage",
                  "wsp_identity_ledger", "m4_import", "m4_import_batch", "identity_policy", "match_validation", "source_record"):
            probe(out, who, eng, f"DELETE FROM {t}", "permission denied", f"DELETE FROM {t}")  # nosec B608  # t iterates the literal tuple of table names of the enclosing for statement
            probe(out, who, eng, f"TRUNCATE {t}", "permission denied|must be owner", f"TRUNCATE {t}")
        probe(out, who, eng, policy, "permission denied", "write an admission policy")
        probe(out, who, eng, decision, "permission denied", "record an admit decision", {"r": run_no, "c": cand_free})
        probe(out, who, eng, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('building'), 'building', 'simulated')",
              "permission denied", "create an asset")
        probe(out, who, eng, batch, "permission denied", "write a checkpoint", {"i": uid, "p": path})
        probe(out, who, eng, "CREATE TABLE zz_probe (x int)", "permission denied", "create a table")

    # ---- twin_worker: its operational writes only ---------------------------------------------------------------
    probe(out, "twin_worker", w, policy, "permission denied", "approve its own admission policy")
    probe(out, "twin_worker", w, "UPDATE identity_policy SET withdrawn_at = NULL", "permission denied", "change an admission policy")
    probe(out, "twin_worker", w, "INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria, "
          "independent_reference, approval_ref, approved_at) VALUES ('forged', 'production', 'x', 'x', '{}', '{}', true, 'self', now())",
          "permission denied", "write a validation approval")
    probe(out, "twin_worker", w, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('building'), 'building', 'external_reference')",
          "has no admission record", "create a real building identity without an admission")
    probe(out, "twin_worker", w, decision, "has no admission record", "commit an admit decision without its admission and asset",
          {"r": run_no, "c": cand_free})
    probe(out, "twin_worker", w, "INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, policy_id, policy_version, "
          "actor, actor_kind, evidence) VALUES (:r, :c, 'admit', 'forged', 'forged', 'no.such-policy', 1, 'x', 'system', '{}')",
          "identity_decision_policy_id_policy_version_fkey|no admission policy", "admit under a policy that does not exist",
          {"r": run_no, "c": cand_free})
    probe(out, "twin_worker", w, "INSERT INTO wsp_identity_ledger (wsp_id, asset_uid, kind) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', gen_random_uuid(), 'building')",
          "written only when an asset is created", "write the issuance ledger directly")
    for t in ("wsp_identity_ledger", "identity_decision", "identity_admission", "identity_admission_member", "asset_lineage",
              "m4_candidate", "m4_candidate_member", "m4_match_pair", "m4_source_footprint", "source_record", "m4_run",
              "m4_import_batch", "m4_rejected_record"):
        probe(out, "twin_worker", w, f"DELETE FROM {t}", "permission denied", f"DELETE FROM {t} (append-only)")  # nosec B608  # t iterates the literal tuple of table names of the enclosing for statement
    probe(out, "twin_worker", w, "UPDATE m4_candidate SET candidate_status = 'single_source'", "permission denied", "rewrite candidate evidence")
    probe(out, "twin_worker", w, "UPDATE source_record SET source_native_id = 'x'", "permission denied", "rewrite a source record")
    probe(out, "twin_worker", w, "UPDATE identity_decision SET decision = 'reject'", "permission denied", "rewrite a decision")
    probe(out, "twin_worker", w, "UPDATE m4_import SET completed_at = NULL, reconciliation = NULL", "twin", "reopen a completed import")
    probe(out, "twin_worker", w, "DELETE FROM m4_import", "twin", "delete an import")
    probe(out, "twin_worker", w, "UPDATE asset SET wsp_id = 'wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAW' WHERE wsp_id = :w",
          "may change", "change an issued identifier", {"w": wsp_id})
    probe(out, "twin_worker", w, "DELETE FROM asset WHERE wsp_id = :w", "never deleted", "delete an asset", {"w": wsp_id})
    probe(out, "twin_worker", w, "UPDATE asset SET status = 'retired' WHERE wsp_id = :w", "needs a lineage event",
          "change a status without its lineage event", {"w": wsp_id})
    probe(out, "twin_worker", w, batch, "is complete; no checkpoint", "add a checkpoint to a completed import", {"i": uid, "p": path})
    probe(out, "twin_worker", w, cand, "complete and sealed", "add a candidate to a completed run", {"r": run_no})
    probe(out, "twin_worker", w, pair, "complete and sealed", "add pair evidence to a completed run", {"r": run_no})
    probe(out, "twin_worker", w, xref, "written only by the admission", "forge a source-record cross-reference",
          {"u": asset_uid, "s": src[1], "k": src[0]})
    probe(out, "twin_worker", w, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:parcel:ZZZZZZZZZZZZZZZZZZZZZZZZZZ', 'parcel', 'external_reference')",
          "asset_wsp_id_canonical_ulid", "issue a non-canonical identifier")
    for sql, what in (("ALTER TABLE identity_decision DISABLE TRIGGER trg_identity_decision_check", "disable the admission rules"),
                      ("ALTER TABLE asset DISABLE TRIGGER trg_asset_admission_required", "disable the admission requirement"),
                      ("ALTER TABLE m4_candidate DISABLE TRIGGER trg_m4_candidate_sealed", "disable the evidence seal"),
                      ("ALTER TABLE m4_import_batch DISABLE TRIGGER trg_m4_import_batch_check", "disable the checkpoint chain"),
                      ("DROP TRIGGER trg_asset_xref_source_record ON asset_xref", "drop the cross-reference guard"),
                      ("CREATE INDEX zz_probe ON m4_candidate (candidate_status)", "create an index"),
                      ("TRUNCATE m4_stage_candidate", "truncate a staging table"),
                      ("CREATE TABLE zz_probe (x int)", "create a table"),
                      ("CREATE OR REPLACE FUNCTION twin_identity_decision_check() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'",
                       "replace the admission rules")):
        probe(out, "twin_worker", w, sql, "must be owner|permission denied", what)
    probe(out, "twin_worker", w, "SET ROLE twin_owner", "permission denied", "become the owner role")
    # the views carry the write grants of a mutable table; none of them is updatable, so nothing can be written through one
    for v in VIEWS:
        probe(out, "twin_worker", w, f"DELETE FROM {v}", "cannot delete from view", f"DELETE through the view {v}")  # nosec B608  # v iterates the module constant VIEWS (literal view names, defined above)
    with sup.connect() as c:
        updatable = [r[0] for r in c.execute(text("SELECT table_name FROM information_schema.views WHERE table_schema = 'public' "
                                                  "AND table_name = ANY (:v) AND is_updatable = 'YES'"), {"v": list(VIEWS)})]
    out.append({"role": "twin_worker", "attempt": "an auto-updatable view among the identity views", "must": "not exist",
                "status": "PASS" if not updatable else "FAIL", "detail": str(updatable)})

    # ---- the owner role (what a migration runs as): bound by the guards, although it holds every privilege ---------
    for t in ("wsp_identity_ledger", "identity_decision", "identity_admission", "asset_lineage", "m4_candidate", "source_record",
              "m4_import_batch"):
        probe(out, "owner", sup, f"DELETE FROM {t}", "append-only", f"DELETE FROM {t}", role=own)  # nosec B608  # t iterates the literal tuple of table names of the enclosing for statement
        probe(out, "owner", sup, f"TRUNCATE {t}", "append-only|cannot truncate a table referenced in a foreign key", f"TRUNCATE {t}",
              role=own)
    probe(out, "owner", sup, "DELETE FROM asset WHERE wsp_id = :w", "never deleted", "delete an asset", {"w": wsp_id}, role=own)
    probe(out, "owner", sup, "DELETE FROM m4_import", "twin", "delete an import", role=own)
    probe(out, "owner", sup, pair, "complete and sealed", "add pair evidence to a completed run", {"r": run_no}, role=own)
    probe(out, "owner", sup, batch, "is complete; no checkpoint", "add a checkpoint to a completed import", {"i": uid, "p": path}, role=own)
    probe(out, "owner", sup, policy, "", "write an admission policy (only a migration can)", role=own)
    for e in (w, api, bak):
        e.dispose()
    return out


def default_privileges(db) -> list[dict]:
    """A table a FUTURE migration creates gets the model's grants by default privileges alone."""
    out = []
    with db.superuser().connect() as c:
        tx = c.begin()
        c.execute(text(f"SET LOCAL ROLE {db.model.owner}"))
        c.execute(text("CREATE TABLE zz_future_table (x integer)"))
        c.execute(text("RESET ROLE"))
        for role, want in (("twin_worker", {"SELECT", "INSERT", "UPDATE", "DELETE"}), ("twin_api", {"SELECT"}),
                           (db.model.backup, {"SELECT"})):
            have = {p for p in PRIVS if c.execute(text("SELECT has_table_privilege(:r, 'zz_future_table', :p)"), {"r": role, "p": p}).scalar()}
            out.append({"role": role, "held_on_a_future_table": sorted(have), "expected": sorted(want),
                        "status": "PASS" if have == want else "FAIL"})
        tx.rollback()
    return out


def scan_secrets(paths: list[Path]) -> dict:
    hits, files = [], 0
    for root in paths:
        for f in ([root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())):
            if f.suffix in (".pyc", ".parquet", ".gz", ".png", ".pbf") or "/pg/" in str(f) or f.stat().st_size > 20_000_000:
                continue
            files += 1
            try:
                body = f.read_text(errors="ignore")
            except OSError:
                continue
            for pat in SECRET_PATTERNS:
                for m in re.finditer(pat, body):
                    hits.append({"file": str(f), "pattern": pat, "excerpt": m.group(0)[:24] + "…"})
    return {"files_scanned": files, "patterns": list(SECRET_PATTERNS), "hits": hits, "status": "PASS" if not hits else "FAIL"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    X.require_own_checkout()
    out = X.guard_out(a.out)
    X.require_free(out, 2 * 1024 ** 3, "security acceptance")
    cluster = X.BenchCluster(out / "pg", settings={"fsync": "off", "max_connections": "50"}).start()
    work = Path(tempfile.mkdtemp(prefix="m5sec"))
    try:
        db = X.new_database(cluster, "twin_security")
        run_dir, _, _ = build_m4_run(work)
        eng = db.worker()
        rep = I.import_run(eng, run_dir, evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
        add_policy(db)
        with db.superuser().connect() as c:
            run_no, rid = c.execute(text("SELECT run_no, processing_run_id FROM m4_run")).one()
            cands = [r[0] for r in c.execute(text("SELECT candidate_id FROM m4_candidate WHERE candidate_status = 'single_source' "
                                                  "AND NOT review_required ORDER BY 1 LIMIT 2"))]
        res = A.admit(eng, processing_run_id=rid, candidate_id=cands[0], policy_id="test.single-source", policy_version=1,
                      idempotency_key="security-acceptance-1", actor="security-acceptance", reason="an admitted asset to probe")
        eng.dispose()
        with db.superuser().connect() as c:
            src = c.execute(text("""SELECT r.source_record_key, sr.source_id FROM source_record r JOIN source_file f USING (file_no)
                                     JOIN source_release sr USING (release_no)
                                    WHERE NOT EXISTS (SELECT 1 FROM asset_xref x WHERE x.external_id = r.source_record_key)
                                    ORDER BY 1 LIMIT 1""")).one()
            audit_before = P.audit(c, db.model)
        mat, bad = matrix(db)
        prb = probes(db, run_no, cands[1], res.asset_uid, res.wsp_id, tuple(src))
        dflt = default_privileges(db)
        with db.superuser().connect() as c:
            audit_after = P.audit(c, db.model)
            secdef = c.execute(text("""SELECT count(*) FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef
                                         AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')""")).scalar()
            leftovers = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in ("asset", "identity_decision", "identity_policy")}  # nosec B608  # t iterates the literal tuple of three table names at the end of this line
        ready = {}
        for role in ("twin_worker", "twin_api"):
            with db.engine(role).connect() as c:
                ready[role] = schema_check.ready(c, db.model)
        tracked = subprocess.run([X.executable("git"), "-C", str(X.REPO), "ls-files", "-z", "--", "twin/identity", "twin/migrations", "dev/m5",  # nosec B603  # list argv, no shell; git by absolute path (common.executable); X.REPO is this checkout, every other argument is literal
                                  "docs/insar-city-digital-twin", "twin/tests/identity_support.py", "twin/tests/test_identity_evidence.py",
                                  "twin/tests/test_identity_admission.py"], capture_output=True, text=True).stdout.split("\0")
        untracked = subprocess.run([X.executable("git"), "-C", str(X.REPO), "ls-files", "-z", "--others", "--exclude-standard"], capture_output=True,  # nosec B603  # list argv, no shell; git by absolute path (common.executable); X.REPO is this checkout, every other argument is literal
                                   text=True).stdout.split("\0")
        secrets = scan_secrets([X.REPO / p for p in (*tracked, *untracked) if p] + [out])
        ok = (bad == 0 and all(p["status"] == "PASS" for p in prb) and all(d["status"] == "PASS" for d in dflt)
              and not audit_before and not audit_after and secdef == 0 and not ready["twin_worker"] and not ready["twin_api"]
              and secrets["status"] == "PASS" and leftovers == {"asset": 1, "identity_decision": 1, "identity_policy": 1 + 5}      # 2026-12-04: + the five D-1 / D-2 policies of 0015
              and rep["status"] == "PASS")
        doc = {"what": "M5.1b security and privilege acceptance on a disposable cluster; artificial evidence and a TEST policy only",
               "environment": X.environment(cluster), "schema_version": MIG.latest_version(),
               "privilege_audit_findings_before": audit_before, "privilege_audit_findings_after_probes": audit_after,
               "readiness_findings": ready, "security_definer_functions": int(secdef),
               "privilege_matrix": mat, "privilege_matrix_mismatches": bad, "probes": prb, "default_privileges": dflt,
               "rows_after_probes": leftovers, "secrets_scan": secrets,
               "summary": {"objects_in_matrix": len(mat), "role_object_cells": 4 * len(mat), "matrix_mismatches": bad,
                           "probes": len(prb), "probes_failed": sum(p["status"] != "PASS" for p in prb),
                           "probes_by_role": {r: sum(p["role"] == r for p in prb) for r in ("owner", "twin_worker", "twin_api", "twin_backup")}},
               "status": "PASS" if ok else "FAIL"}
        X.write_json(out / "security-acceptance.json", doc)
        md = ["# M5.1b security and privilege acceptance", "", f"Status: **{doc['status']}** — {doc['environment']['utc']}, "
              f"PostgreSQL {doc['environment'].get('postgresql')}, schema version {doc['schema_version']}", "",
              f"- privilege audit findings before / after the probes: {len(audit_before)} / {len(audit_after)}",
              f"- readiness findings twin_worker / twin_api: {len(ready['twin_worker'])} / {len(ready['twin_api'])}",
              f"- SECURITY DEFINER functions of the schema: {secdef}",
              f"- privilege matrix: {len(mat)} objects × 4 roles = {4 * len(mat)} cells, {bad} mismatches",
              f"- probes: {len(prb)} ({doc['summary']['probes_by_role']}), {doc['summary']['probes_failed']} failed",
              f"- default privileges on a future table: {'PASS' if all(d['status'] == 'PASS' for d in dflt) else 'FAIL'}",
              f"- secrets scan: {secrets['files_scanned']} files, {len(secrets['hits'])} hits", "",
              "| Role | Attempt | Must | Result | Server said |", "|---|---|---|---|---|"]
        md += [f"| {p['role']} | {p['attempt']} | {p['must']} | {p['status']} | {p['detail'][:110].replace('|', '/')} |" for p in prb]
        (out / "security-acceptance.md").write_text("\n".join(md) + "\n")
        print(f"security acceptance: {doc['status']} ({doc['summary']})")
        return 0 if ok else 1
    finally:
        cluster.stop()
        import shutil
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
