"""M5.2 WS1.b — database acceptance of the identity schema (migrations 0001 … 0010), as INDEPENDENT runs.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/m5/identity_db_acceptance.py --out .ci-work/m5-2/ws1b-closure/evidence/database-acceptance [--runs 3]

ONE RUN is one test session of the acceptance set below. A session creates its OWN PostgreSQL cluster with initdb in
a new temporary directory (twin/tests/conftest.py), provisions every database in it with the production role model
(ops/db/privileges.py) and the production migration runner (twin/migrate.py), and removes the cluster at its end.
Runs share nothing: each record carries the cluster's system identifier, which initdb makes unique — the report
fails if two runs show the same one. No other database is contacted: the session has no connection settings but
those of the cluster it created.

For every run this writes, under <out>/run-N/:
    cluster.json            system identifier, PostgreSQL / PostGIS / GEOS / PROJ versions, non-default settings
    migrations.json         the migration files in order with their SHA-256 (and the commit each is identical to)
    junit.xml, pytest.log   the session: every test with its outcome
    postgres.log            the cluster's own server log
    result.json             every acceptance requirement with PASS / FAIL and the tests it rests on
and <out>/acceptance-summary.{json,md} over all runs. A requirement is PASS only if every test it names RAN and
passed; a test that was skipped, deselected or missing makes it FAIL. Exit status 0 only if every requirement of
every run is PASS and the runs are independent.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess  # nosec B404  # runs this checkout's own test suite and git with fixed argument vectors
import sys
import time
import xml.etree.ElementTree as ET  # nosec B405  # parses the JUnit file this script's own pytest run wrote
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
T = "tests/"
M52 = T + "test_identity_m5_2_migration.py::"
HARD = T + "test_identity_ws1b_hardening.py"
APIH = T + "test_twin_api_hardening.py::"

# What a session runs: whole files, and single tests of the larger M5.1 files.
SELECTION = [
    T + "test_provisioning.py", T + "test_privileges.py", T + "test_identity_m5_2_migration.py", HARD, T + "test_property_hierarchy.py",
    T + "test_identity_adjudication.py", T + "test_identity_registry_ops.py",
    T + "test_identity_evidence.py::test_fresh_install_and_upgrade_give_the_same_schema",
    T + "test_identity_evidence.py::test_upgrade_from_the_m2_m3_baseline_keeps_every_object_and_row",
    T + "test_identity_hardening.py::test_an_m5_1a_database_with_evidence_an_admission_and_an_interrupted_import_upgrades_and_resumes",
    APIH + "test_every_database_role_holds_exactly_what_the_role_model_gives_it",
    APIH + "test_the_api_refuses_database_credentials_that_are_not_what_the_role_model_says",
]

# requirement → the tests it rests on (a name, or a file: every test of that file).
REQUIREMENTS = {
    "fresh installation through migration 0010": [
        "test_provisioning.py::test_fresh_database_is_provisioned_migrated_and_ready",
        "test_identity_evidence.py::test_fresh_install_and_upgrade_give_the_same_schema",
        "test_identity_m5_2_migration.py::test_the_recorded_migration_history_matches_the_files"],
    "upgrade of a WS1.a (version 9) database with decisions and hierarchy to version 10": [
        "test_identity_m5_2_migration.py::test_a_database_that_runs_ws1a_upgrades_to_0010_without_touching_a_row_and_gains_the_new_rules"],
    "upgrade from the M5.1c baseline (version 8)": [
        "test_identity_m5_2_migration.py::test_an_m5_1_database_with_identities_upgrades_to_m5_2_without_touching_a_row"],
    "upgrade from the M5.1a baseline (version 7)": [
        "test_identity_hardening.py::test_an_m5_1a_database_with_evidence_an_admission_and_an_interrupted_import_upgrades_and_resumes"],
    "upgrade from the M2 / M3 baseline (version 5)": [
        "test_identity_evidence.py::test_upgrade_from_the_m2_m3_baseline_keeps_every_object_and_row"],
    "migration ordering and checksums (files untouched; recorded history equals the files; an edited migration stops the run)": [
        "test_identity_m5_2_migration.py::test_migrations_0009_and_0010_are_the_only_new_migrations_and_earlier_files_are_untouched",
        "test_identity_m5_2_migration.py::test_the_recorded_migration_history_matches_the_files",
        "test_provisioning.py::test_edited_applied_migration_stops_the_run"],
    "data preservation across upgrades (row digests before = after)": [
        "test_identity_m5_2_migration.py::test_a_database_that_runs_ws1a_upgrades_to_0010_without_touching_a_row_and_gains_the_new_rules",
        "test_identity_m5_2_migration.py::test_an_m5_1_database_with_identities_upgrades_to_m5_2_without_touching_a_row",
        "test_identity_m5_2_migration.py::test_an_incomplete_import_made_before_the_upgrade_is_still_unusable_and_still_resumable"],
    "catalogue integrity (fresh install ≡ every upgrade path; the difference 9 → 10 line for line)": [
        "test_identity_m5_2_migration.py::test_a_database_that_runs_ws1a_upgrades_to_0010_without_touching_a_row_and_gains_the_new_rules",
        "test_identity_evidence.py::test_fresh_install_and_upgrade_give_the_same_schema"],
    "database privileges and readiness (role matrix from the catalogue; prohibited operations; API credentials)": [
        "test_twin_api_hardening.py::test_every_database_role_holds_exactly_what_the_role_model_gives_it",
        "test_twin_api_hardening.py::test_the_api_refuses_database_credentials_that_are_not_what_the_role_model_says",
        "test_privileges.py"],
    "interrupted migration: failure injected after the last statement (0009 and 0010)": [
        "test_identity_m5_2_migration.py::test_a_migration_that_fails_at_its_very_end_leaves_no_trace_and_is_applied_on_retry[9]",
        "test_identity_m5_2_migration.py::test_a_migration_that_fails_at_its_very_end_leaves_no_trace_and_is_applied_on_retry[10]"],
    "backend termination during migration 0010 (the exact backend; no partial schema, data, version record or lock)": [
        "test_identity_m5_2_migration.py::test_a_migration_whose_backend_is_terminated_is_rolled_back_and_the_lock_is_released"],
    "rollback and retry (inconsistent data refused as a whole; retry succeeds)": [
        "test_identity_m5_2_migration.py::test_the_unique_current_geometry_index_refuses_an_upgrade_of_inconsistent_data_instead_of_guessing",
        "test_identity_m5_2_migration.py::test_a_migration_whose_backend_is_terminated_is_rolled_back_and_the_lock_is_released"],
    "repeated migration is idempotent": [
        "test_provisioning.py::test_provisioning_and_migration_are_idempotent",
        "test_identity_m5_2_migration.py::test_the_recorded_migration_history_matches_the_files"],
    "identity registry integrity after registration, matching and every adjudication outcome": [
        "test_identity_registry_ops.py", "test_identity_adjudication.py", "test_identity_ws1b_hardening.py"],
    "hierarchy integrity (kinds, valid time, one building per dwelling, units end with their building)": [
        "test_property_hierarchy.py",
        "test_identity_ws1b_hardening.py::test_a_building_is_on_one_parcel_on_any_date",
        "test_identity_ws1b_hardening.py::test_a_dwelling_is_in_one_building_and_no_asset_is_its_own_parent",
        "test_identity_ws1b_hardening.py::test_units_end_with_their_building_and_stay_ended",
        "test_identity_ws1b_hardening.py::test_a_duplicate_correction_carries_the_units_and_a_retirement_withdraws_them"],
    "lineage integrity (shapes, order, split / merge / duplicate correction / replacement)": [
        "test_identity_ws1b_hardening.py::test_lineage_events_name_each_asset_once_and_a_merge_never_succeeds_itself",
        "test_identity_adjudication.py::test_demolition_and_replacement_on_the_same_site",
        "test_identity_adjudication.py::test_split_retires_the_parent_and_creates_child_identities_with_lineage",
        "test_identity_adjudication.py::test_merge_as_a_physical_merge_retires_both_and_mints_one_new_identity",
        "test_identity_adjudication.py::test_merge_as_duplicate_correction_keeps_the_earlier_identity_by_rule_not_by_choice"],
}


def git(*a: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout   # nosec B603, B607  # git from PATH, argument vector, no shell; callers pass literals


def migrations() -> list[dict]:
    out = []
    for f in sorted((REPO / "twin" / "migrations").glob("*.sql")):
        sha = hashlib.sha256(f.read_bytes()).hexdigest()
        same_as = [rev for rev in ("fe86151951f84fef8f09b12dcc3f9b8b6e887858", "00525e129891497f67146f86ddf0bd493ef26083",
                                   "cc001a77d71ad1dbef80e5a9f33a3bdd1c37e9a5")
                   if hashlib.sha256(subprocess.run(["git", "-C", str(REPO), "show", f"{rev}:twin/migrations/{f.name}"],   # nosec B603, B607  # git from PATH, no shell; rev is a literal above, f.name a file of this checkout
                                                    capture_output=True).stdout).hexdigest() == sha]
        out.append({"version": int(f.name[:4]), "file": f.name, "sha256": sha, "bytes": f.stat().st_size,
                    "byte_identical_to_commits": [r[:7] for r in same_as]})
    return out


def outcomes(junit: Path) -> dict:
    """test id (file.py::name) → passed | failed | error | skipped."""
    res = {}
    for tc in ET.parse(junit).getroot().iter("testcase"):   # nosec B314  # the JUnit file this script's own pytest run wrote
        key = tc.get("classname", "").split(".")[-1] + ".py::" + tc.get("name")
        res[key] = ("failed" if tc.find("failure") is not None else "error" if tc.find("error") is not None
                    else "skipped" if tc.find("skipped") is not None else "passed")
    return res


def judge(res: dict) -> list[dict]:
    rows = []
    for req, tests in REQUIREMENTS.items():
        used, problems = [], []
        for t in tests:
            if "::" in t:
                got = {t: res.get(t)}
            else:
                got = {k: v for k, v in res.items() if k.startswith(t + "::")}
                if not got:
                    got = {t: None}
            for k, v in got.items():
                used.append(k)
                if v != "passed":
                    problems.append(f"{k}: {v or 'NOT EXECUTED'}")
        rows.append({"requirement": req, "status": "PASS" if not problems else "FAIL", "tests": len(used), "problems": problems})
    return rows


def one_run(n: int, out: Path, python: str, alias: str) -> dict:
    d = out / f"run-{n}"
    d.mkdir(parents=True, exist_ok=True)
    for stale in ("cluster.json", "junit.xml", "result.json", "postgres.log"):
        (d / stale).unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TWIN_", "PG", "DATABASE_URL"))}     # nothing but the session's own cluster
    env.update(PYTHONPATH=f"{alias}:{REPO / 'ci'}", PE_REPO_ROOT=str(REPO), PE_CI_GUARD="1", TWIN_REQUIRE_PG_TESTS="1",
               TWIN_CLUSTER_RECORD=str(d / "cluster.json"), TWIN_PG_KEEP_LOG=str(d / "postgres.log"))
    cmd = [python, "-m", "pytest", "-p", "pytest_pe_guard", "-p", "no:cacheprovider", "-rfEs", "-q", f"--junitxml={d / 'junit.xml'}",
           "-o", "junit_family=xunit2", *SELECTION]
    t0 = time.time()
    with open(d / "pytest.log", "w") as log:
        rc = subprocess.run(cmd, cwd=str(REPO / "twin"), env=env, stdout=log, stderr=subprocess.STDOUT).returncode   # nosec B603  # the given interpreter running pytest; fixed vector, no shell, TWIN_/PG* stripped from env
    res = outcomes(d / "junit.xml") if (d / "junit.xml").exists() else {}
    counts = {k: sum(1 for v in res.values() if v == k) for k in ("passed", "failed", "error", "skipped")}
    cluster = json.loads((d / "cluster.json").read_text()) if (d / "cluster.json").exists() else None
    mig = migrations()
    (d / "migrations.json").write_text(json.dumps(mig, indent=1) + "\n")
    reqs = judge(res)
    doc = {"run": n, "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0)), "seconds": round(time.time() - t0),
           "command": " ".join(cmd), "working_directory": str(REPO / "twin"), "pytest_exit_status": rc, "tests": {"total": len(res), **counts},
           "cluster": cluster, "migrations": mig, "requirements": reqs,
           "status": "PASS" if rc == 0 and cluster and counts["skipped"] == 0 and all(r["status"] == "PASS" for r in reqs) else "FAIL"}
    (d / "result.json").write_text(json.dumps(doc, indent=1) + "\n")
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args(argv)
    out = a.out.expanduser().resolve()
    ignored = REPO / ".ci-work"
    if (REPO == out or REPO in out.parents) and ignored not in out.parents:
        raise SystemExit(f"{out} is inside the repository: write under {ignored} or outside it")
    out.mkdir(parents=True, exist_ok=True)
    import PE
    alias = str(Path(list(PE.__path__)[0]).parent)
    if Path(list(PE.__path__)[0]).resolve() != REPO.resolve():
        raise SystemExit("package PE is not this checkout (set PYTHONPATH to a directory in which this checkout is importable as PE)")
    runs = []
    for n in range(1, a.runs + 1):
        doc = one_run(n, out, sys.executable, alias)
        runs.append(doc)
        c = doc["cluster"] or {}
        print(f"run {n}: {doc['status']} — {doc['tests']} — cluster {c.get('system_identifier')} PostgreSQL {c.get('server_version')} — {doc['seconds']} s",
              flush=True)
    ids = [(r["cluster"] or {}).get("system_identifier") for r in runs]
    independent = None not in ids and len(set(ids)) == len(ids)
    summary = {
        "what": "M5.2 WS1.b database acceptance: independent runs, each on its own disposable PostgreSQL / PostGIS cluster",
        "git_head": git("rev-parse", "HEAD").strip(), "working_tree_changes": git("status", "--porcelain").splitlines(),
        "working_tree_diff_sha256": hashlib.sha256(git("diff", "HEAD").encode()).hexdigest(),
        "runs": [{k: r[k] for k in ("run", "started_utc", "seconds", "status", "tests", "pytest_exit_status")}
                 | {"system_identifier": (r["cluster"] or {}).get("system_identifier"), "server_version": (r["cluster"] or {}).get("server_version"),
                    "postgis": (r["cluster"] or {}).get("postgis_lib_version")} for r in runs],
        "independent_clusters": independent, "cluster_system_identifiers": ids,
        "migrations": runs[0]["migrations"] if runs else [],
        "requirements": [{"requirement": req, "by_run": [next(x["status"] for x in r["requirements"] if x["requirement"] == req) for r in runs]}
                         for req in REQUIREMENTS],
        "status": "PASS" if runs and independent and all(r["status"] == "PASS" for r in runs) else "FAIL"}
    (out / "acceptance-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    md = [f"# Database acceptance — {summary['status']}", "",
          "| run | status | tests (passed / failed / errors / skipped) | cluster system identifier | PostgreSQL | PostGIS | seconds |", "|---|---|---|---|---|---|---:|"]
    for r in summary["runs"]:
        t = r["tests"]
        md.append(f"| {r['run']} | {r['status']} | {t['total']} ({t['passed']} / {t['failed']} / {t['error']} / {t['skipped']}) | "
                  f"`{r['system_identifier']}` | {r['server_version']} | {r['postgis']} | {r['seconds']} |")
    md += ["", f"Independent clusters (distinct system identifiers): **{independent}**", "",
           "| requirement | " + " | ".join(f"run {r['run']}" for r in runs) + " |", "|---|" + "---|" * len(runs)]
    md += [f"| {x['requirement']} | " + " | ".join(x["by_run"]) + " |" for x in summary["requirements"]]
    md += ["", "| migration | SHA-256 | byte-identical to commit |", "|---|---|---|"]
    md += [f"| `{m['file']}` | `{m['sha256']}` | {', '.join(m['byte_identical_to_commits']) or 'working tree only'} |" for m in summary["migrations"]]
    (out / "acceptance-summary.md").write_text("\n".join(md) + "\n")
    print("\n".join(md[:8]))
    return 0 if summary["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
