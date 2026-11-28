"""M5.1 migration acceptance (assignment §12.1): three independent fresh installs and three independent upgrades
from the M2/M3 baseline (schema version 5), each in its OWN disposable PostgreSQL cluster.

Per instance: provision + migrate exactly as production; the privilege audit and the readiness gate; and a set of
probes that attempt what must be refused. Upgrades additionally seed version-5 data first and compare the schema
catalog line by line before and after: every object that existed must still exist unchanged, apart from the one
documented widening. All six final catalogs must be identical. Exit status 0 only if every check passed.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.ops.db import privileges as P  # noqa: E402
from PE.twin import migrate as M  # noqa: E402
from PE.twin import schema_check  # noqa: E402
from PE.twin.tests.helpers import insert_assets_with_footprints, insert_observations, points, simulated_provenance  # noqa: E402
from PE.twin.tests.identity_support import catalog_lines  # noqa: E402

M2_TABLES = ("asset", "asset_geometry_version", "asset_xref", "asset_lineage", "attribute_assertion", "observation",
             "data_source", "provenance", "dataset_generation")
WSP = "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV"


def refused(engine, sql: str, expect: str, params=None, commit: bool = True) -> dict:
    """The statement must be refused by the server with a message containing `expect`."""
    try:
        with engine.connect() as c:
            c.execute(text(sql), params or {})
            if commit:
                c.commit()
        return {"probe": sql[:110], "status": "FAIL", "detail": "was accepted"}
    except DBAPIError as exc:
        msg = str(exc.orig).splitlines()[0]
        return {"probe": sql[:110], "status": "PASS" if expect in str(exc.orig) else "FAIL", "detail": msg[:200]}


def probes(db, cluster) -> list[dict]:
    w, owner = db.worker(), db.migration_engine()
    out = []
    # wsp_id format, kind binding, uniqueness; asset_uid stays a UUID key
    with db.superuser().connect() as c:
        types = dict(c.execute(text("""SELECT column_name, data_type FROM information_schema.columns
                                       WHERE table_name = 'asset' AND column_name IN ('asset_uid', 'wsp_id')""")).fetchall())
    out.append({"probe": "asset.asset_uid is uuid, asset.wsp_id is text", "status": "PASS" if types == {"asset_uid": "uuid", "wsp_id": "text"} else "FAIL",
                "detail": str(types)})
    out.append(refused(w, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:lowercase-not-ulid', 'building', 'simulated')", "asset_wsp_id_check"))
    out.append(refused(w, f"INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('{WSP}', 'parcel', 'simulated')", "asset_check"))
    out.append(refused(w, f"INSERT INTO asset (wsp_id, kind, status, origin_class) VALUES ('{WSP}', 'building', 'provisional', 'simulated')", "asset_status_check"))
    with w.begin() as c:
        uid = c.execute(text(f"INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('{WSP}', 'building', 'simulated') RETURNING asset_uid::text")).scalar()
    out.append(refused(w, f"INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('{WSP}', 'building', 'simulated')", "duplicate key"))
    # immutability and no deletion — for the runtime role and for the owner role
    for eng, who in ((w, "twin_worker"), (owner, "twin_owner")):
        out.append(refused(eng, f"UPDATE asset SET wsp_id = 'wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAW' WHERE wsp_id = '{WSP}'", "only (status, valid_to) may change"))
        out.append(refused(eng, f"DELETE FROM asset WHERE wsp_id = '{WSP}'", "never deleted"))
        out[-1]["probe"] += f" [{who}]"
    # a physically deleted identity (superuser, guard switched off) is still not reusable
    cluster.admin("ALTER TABLE asset DISABLE TRIGGER trg_asset_guard", db=db.name)
    cluster.admin(f"DELETE FROM asset WHERE wsp_id = '{WSP}'", db=db.name)
    cluster.admin("ALTER TABLE asset ENABLE TRIGGER trg_asset_guard", db=db.name)
    out.append(refused(w, f"INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('{WSP}', 'building', 'simulated')", "wsp_identity_ledger_pkey"))
    out[-1]["probe"] = "re-issue of a physically deleted wsp_id"
    out.append(refused(w, "DELETE FROM wsp_identity_ledger", "permission denied"))
    out.append(refused(owner, "DELETE FROM wsp_identity_ledger", "append-only"))
    # a real building identity only through an admission; no policy is installed
    out.append(refused(w, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('building'), 'building', 'external_reference')", "has no admission record"))
    with db.superuser().connect() as c:
        n = c.execute(text("SELECT (SELECT count(*) FROM identity_policy) + (SELECT count(*) FROM match_validation)")).scalar()
    out.append({"probe": "no admission policy or validation record is installed", "status": "PASS" if n == 0 else "FAIL", "detail": f"{n} rows"})
    out.append(refused(w, "INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds, candidate_statuses, max_sources, allow_review_required, geometry_basis, approval_ref, approved_at, effective_from) VALUES ('x', 1, 'production', 'x', 'building', '{system}', '{single_source}', 1, true, 'm4_representative_member_geometry', 'x', now(), now())", "permission denied"))
    # append-only lineage: runtime role and owner role
    out.append(refused(w, "UPDATE asset_lineage SET evidence_ref = 'x'", "permission denied"))
    out.append(refused(w, "DELETE FROM asset_lineage", "permission denied"))
    out.append(refused(owner, "UPDATE asset_lineage SET evidence_ref = 'x'", "append-only"))
    out.append(refused(owner, "TRUNCATE asset_lineage", "append-only"))
    # candidate state is not an asset state: no such column, no such status
    with db.superuser().connect() as c:
        cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'm4_candidate'"))}
        chk = c.execute(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'asset_status_check'")).scalar()
    ok = not (cols & {"wsp_id", "asset_uid", "admission_state"}) and all(s not in chk for s in ("provisional", "unresolved", "rejected", "candidate"))
    out.append({"probe": "candidate review state and asset lifecycle are separate structures", "status": "PASS" if ok else "FAIL", "detail": chk})
    # the read-only API role
    out.append(refused(db.api(), "INSERT INTO identity_decision (run_no, candidate_id, decision, basis, reason, actor, actor_kind, evidence) VALUES (1, 'x', 'reject', 'b', 'r', 'a', 'system', '{}')", "permission denied"))
    owner.dispose()
    return out


def run_instance(root: Path, path: str, n: int) -> dict:
    cluster = X.BenchCluster(root, settings={"fsync": "off", "max_connections": "50"}).start()
    t0 = time.time()
    rec = {"path": path, "instance": n, "cluster_system_identifier": cluster.system_identifier()}
    try:
        name = f"twin_{path}_{n}"
        if path == "fresh":
            db = X.new_database(cluster, name)
            rec["applied"] = "0..7 on an empty database"
        else:
            db = X.new_database(cluster, name, target=5)
            with db.worker().begin() as c:
                prov = simulated_provenance(c)
                insert_observations(c, prov, points(200))
                insert_assets_with_footprints(c, prov, points(150))
            before = catalog_lines(db.superuser())
            with db.superuser().connect() as c:
                counts = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in M2_TABLES}
                ids = c.execute(text("SELECT md5(string_agg(wsp_id || asset_uid::text || status, ',' ORDER BY wsp_id)) FROM asset")).scalar()
            applied = db.migrate()
            after = catalog_lines(db.superuser())
            with db.superuser().connect() as c:
                counts2 = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in M2_TABLES}
                ids2 = c.execute(text("SELECT md5(string_agg(wsp_id || asset_uid::text || status, ',' ORDER BY wsp_id)) FROM asset")).scalar()
                ledger = c.execute(text("SELECT count(*) FROM asset a JOIN wsp_identity_ledger l USING (wsp_id, asset_uid)")).scalar()
            lost = sorted(before - after)
            explained = [l for l in lost if l.startswith("con asset_lineage asset_lineage_event_type_check ")]
            rec.update(applied=f"0..5, seeded, then {applied}", catalog_lines_before=len(before), catalog_lines_after=len(after),
                       objects_lost_or_changed=lost, objects_lost_unexplained=[l for l in lost if l not in explained],
                       explained_change="asset_lineage.event_type CHECK re-created as a superset (three event types added)",
                       m2_row_counts_before=counts, m2_row_counts_after=counts2,
                       rows_preserved=all(counts2[t] == counts[t] for t in M2_TABLES if t != "data_source")
                       and counts2["data_source"] == counts["data_source"] + 2 and ids == ids2,
                       data_source_rows_added=counts2["data_source"] - counts["data_source"],
                       preexisting_identities_on_ledger=f"{ledger} of {counts['asset']}")
        lines = catalog_lines(db.superuser())
        rec["catalog_sha256"] = hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()
        with db.superuser().connect() as c:
            rec["schema_versions"] = [r[0] for r in c.execute(text("SELECT version FROM twin_schema_migrations ORDER BY 1"))]
            rec["privilege_audit_findings"] = P.audit(c, db.model)
            rec["tables"] = len(M.own_tables(c))
        with db.worker().connect() as c:
            rec["readiness_findings_twin_worker"] = schema_check.ready(c, db.model)
        with db.api().connect() as c:
            rec["readiness_findings_twin_api"] = schema_check.ready(c, db.model)
        rec["probes"] = probes(db, cluster)
        with db.superuser().connect() as c:
            rec["privilege_audit_findings_after_probes"] = P.audit(c, db.model)
        ok = (rec["schema_versions"] == list(range(0, 8)) and not rec["privilege_audit_findings"]
              and not rec["readiness_findings_twin_worker"] and not rec["readiness_findings_twin_api"]
              and not rec["privilege_audit_findings_after_probes"] and all(p["status"] == "PASS" for p in rec["probes"]))
        if path == "upgrade":
            ok = ok and not rec["objects_lost_unexplained"] and rec["rows_preserved"] and len(rec["objects_lost_or_changed"]) == 1 \
                and rec["preexisting_identities_on_ledger"] == "150 of 150"
        rec["status"] = "PASS" if ok else "FAIL"
    finally:
        cluster.stop()
    rec["seconds"] = round(time.time() - t0, 1)
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--repetitions", type=int, default=3)
    a = ap.parse_args()
    out = X.guard_out(a.out)
    runs = [run_instance(out / "pg", path, n) for path in ("fresh", "upgrade") for n in range(1, a.repetitions + 1)]
    hashes = sorted({r["catalog_sha256"] for r in runs})
    ok = all(r["status"] == "PASS" for r in runs) and len(hashes) == 1
    doc = {"what": "M5.1 migration acceptance: independent disposable PostgreSQL clusters, one per run",
           "environment": X.environment(), "migrations": [f"{m.version:04d}_{m.name} sha256 {m.sha256}" for m in M.migrations()],
           "runs": runs, "distinct_final_catalogs": len(hashes), "final_catalog_sha256": hashes,
           "summary": {"fresh_installs": sum(r["path"] == "fresh" for r in runs), "upgrades": sum(r["path"] == "upgrade" for r in runs),
                       "passed": sum(r["status"] == "PASS" for r in runs), "probes_per_instance": len(runs[0]["probes"]),
                       "probes_failed": sum(p["status"] != "PASS" for r in runs for p in r["probes"])},
           "status": "PASS" if ok else "FAIL"}
    X.write_json(out / "migration-acceptance.json", doc)
    print(f"migration acceptance: {doc['status']} ({doc['summary']})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
