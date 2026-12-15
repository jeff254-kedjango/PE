"""Migration 0009 (M5.2 identity operations) on a database that already holds M5.1 identities.

The upgrade must not move, change or remove a row; must end in exactly the schema of a fresh install; must leave
every M5.1 rule in force; and the two functions it re-defines must behave as documented (one widened, one narrowed).
SYNTHETIC fixtures (tests/operations_support.py)."""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import migrate as MG
from PE.twin import schema_check
from PE.twin.identity import admission as A
from PE.twin.identity import importer as I
from PE.twin.identity import lifecycle as L
from PE.twin.identity import matching as M
from PE.twin.identity import registration as R

from .identity_support import catalog_lines, table_counts
from .operations_support import SYSTEM_POLICY, Ops, install_policies, ws1_runs  # noqa: F401

def GUARDS_AT_0010(model) -> tuple:
    """The guards a database at version 10 has: every guard of the model except the ones later migrations add
    (0012: the dwelling admission gate, tested in test_database_privilege_boundary.py; 0013: the native-reference
    check of M5.2 WS2, tested in test_identity_references.py)."""
    return tuple(g for g in model.guards if g.trigger not in ("trg_asset_real_dwelling_gate", "trg_asset_xref_native_reference")
                 and g.function not in _FUNCTIONS_AFTER_0010
                 and g.table not in _TABLES_AFTER_0010)       # M7 (0015, 0016): guards ON tables a version-10 database does not have


# Later migrations that add tables (M7: twin 0016, the CSV contribution) also add append-only tables, submitter tables,
# a restricted-read table and guards to the role model; a database at version 10 has none of them.
_TABLES_AFTER_0010 = frozenset(t for v, tables in schema_check.TABLES_BY_VERSION.items() if v > 10 for t in tables)
_FUNCTIONS_AFTER_0010 = ("twin_contribution_submission_stamp", "twin_contribution_original_check",
                         "twin_contribution_dataset_version_check",
                         # twin 0015 (Owner decisions D-1 / D-2): the guard it adds to a table that exists at version 10
                         "twin_match_label_separation",
                         # twin 0017 (M7 hardening): the authority check on asset_lineage, a table that exists at version 10
                         "twin_asset_lineage_operation_authority",
                         # twin 0020 (M7 hardening): who may record an independent reference, on a table that exists at 10
                         "twin_match_label_set_check",
                         # twin 0021 (M7 security hardening): the verified-filer check, on adjudication_request (a table of
                         # 0009). Missing from this list on 85389df: the two upgrade tests below failed there with
                         # "guard trg_adjudication_request_verified_reviewer on adjudication_request is MISSING".
                         "twin_verified_filer_check",
                         # twin 0024 (M8 closure): a flood coverage record says validated only behind a verified formal
                         # PASS — a guard on coverage_record, a table that exists at version 10
                         "twin_flood_coverage_validated_check",
                         # twin 0025 (M9 landslide screening): no landslide coverage record can say validated — likewise a
                         # guard on coverage_record
                         "twin_landslide_coverage_never_validated",
                         # twin 0026 (M10 infrastructure): the guard on coverage_record (no validated or synthetic
                         # infrastructure coverage) and the deferred check on asset (an infrastructure asset exists only
                         # with its register row) — both on tables that exist at version 10
                         "twin_infrastructure_coverage_check", "twin_asset_infrastructure_required")


def MODEL_AT_0010(model):
    """The role model as a database at version 10 satisfies it (for the privilege audit of that state)."""
    import dataclasses
    return dataclasses.replace(
        model, guards=GUARDS_AT_0010(model),
        append_only=tuple(t for t in model.append_only if t not in _TABLES_AFTER_0010),
        migration_only=tuple(t for t in model.migration_only if t not in _TABLES_AFTER_0010),   # 0015: match_config_promotion
        submitters=tuple((role, tuple(t for t in tables if t not in _TABLES_AFTER_0010)) for role, tables in model.submitters),
        # the read allow-list of a narrow submitter (twin 0022) names tables of later versions as well
        submitter_reads=tuple((role, tuple(t for t in tables if t not in _TABLES_AFTER_0010)) for role, tables in model.submitter_reads),
        restricted_read=tuple(t for t in model.restricted_read if t not in _TABLES_AFTER_0010))


NEW_TABLES = ("match_run", "match_proposal", "adjudication_request", "identity_adjudication", "identity_resolution",
              "identity_resolution_member", "asset_registration", "asset_hierarchy", "restricted_access_audit")


def test_migrations_0009_and_0010_are_the_m5_2_migrations_and_earlier_files_are_untouched():
    import hashlib
    import re
    import subprocess
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    all_files = sorted(p.name for p in (repo / "twin" / "migrations").glob("*.sql"))
    files = all_files[:10]
    assert files[-2:] == ["0009_m5_2_identity_operations.sql", "0010_m5_2_identity_hardening.sql"]
    # later migrations (0011 rainfall providers, …) follow; they are tested with their own feature
    assert all(int(n[:4]) > 10 for n in all_files[10:]) and MG.latest_version() == len(all_files)
    # 0001 … 0008 are byte-identical to the M5.1c commit, and 0009 to the WS1.a commit that introduced it: a
    # migration that may have been applied somewhere is never edited (its recorded checksum would stop the runner)
    for name in files[:-1]:
        rev = "00525e129891497f67146f86ddf0bd493ef26083" if name.startswith("0009") else "fe86151951f84fef8f09b12dcc3f9b8b6e887858"
        committed = subprocess.run(["git", "-C", str(repo), "show", f"{rev}:twin/migrations/{name}"], capture_output=True, check=True).stdout
        assert hashlib.sha256(committed).hexdigest() == hashlib.sha256((repo / "twin" / "migrations" / name).read_bytes()).hexdigest(), name
    drops = 0
    for name in files[-2:]:
        sql = re.sub(r"--[^\n]*", "", (repo / "twin" / "migrations" / name).read_text())       # statements only, no comments
        for destructive in ("DROP TABLE", "DROP COLUMN", "DROP INDEX", "DROP TRIGGER", "DROP FUNCTION", "DROP VIEW", "TRUNCATE ", "DELETE FROM",
                            "DISABLE TRIGGER", "GRANT ", "SECURITY DEFINER"):
            assert destructive not in sql.upper().replace("BEFORE UPDATE OR DELETE OR TRUNCATE ON", ""), (name, destructive)
        drops += sql.count("DROP CONSTRAINT")
        if name.startswith("0010"):
            # the one change of a table: the order column of asset_lineage
            assert re.findall(r"ALTER TABLE[^;]*;", sql) == ["ALTER TABLE asset_lineage ADD COLUMN event_seq bigint GENERATED ALWAYS AS IDENTITY;"]
        if name.startswith("0009"):
            # the one DROP is the event-type CHECK, re-created at once as a superset (as 0007 did)
            assert "DROP CONSTRAINT asset_lineage_event_type_check" in sql
    assert drops == 1


def test_the_recorded_migration_history_matches_the_files(new_twin):
    """What the runner recorded is what is on disk: one row per file, in order, each with the file's SHA-256 — after
    a fresh install and after an upgrade alike. Applying again changes nothing."""
    import hashlib
    from pathlib import Path
    mig = Path(__file__).resolve().parents[1] / "migrations"
    want = [(int(p.name[:4]), hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(mig.glob("*.sql"))]
    for start in (None, 8, 9):
        db = new_twin(target=start) if start is not None else new_twin()
        if start is not None:
            assert db.migrate() == list(range(start + 1, MG.latest_version() + 1))
        eng = db.superuser()
        with eng.connect() as c:
            cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = 'twin_schema_migrations'"))}
            sha = next(n for n in ("sha256", "checksum", "file_sha256") if n in cols)
            got = [(r[0], r[1]) for r in c.execute(text(f"SELECT version, {sha} FROM twin_schema_migrations WHERE version > 0 ORDER BY version"))]
        eng.dispose()
        assert got == want, start
        assert db.migrate() == []                                        # re-execution is a no-op


def test_an_m5_1_database_with_identities_upgrades_to_m5_2_without_touching_a_row(new_twin, ws1_runs):
    db = new_twin(target=8)                                              # the schema exactly as M5.1c left it
    ops = Ops(db, ws1_runs)
    ops.import_run("a")                                                  # evidence imported at version 8 …
    install_policies(db)
    a = ops.admit(ops.candidate("DUP"))                                  # … identities admitted …
    b = ops.admit(ops.candidate("DUP", "microsoft"))
    far = ops.admit(ops.candidate("FAR"))
    w = db.worker()
    # … and lifecycle events, written with the statements of M5.1's lifecycle.py as it was at version 8 (this
    # checkout's lifecycle code writes the 0009 columns and — like every runtime — is not run against an older schema)
    with w.begin() as c:
        ev = c.execute(text("""INSERT INTO asset_lineage (event_type, from_assets, to_assets, effective_date, evidence_ref)
                               VALUES ('duplicate_correction', ARRAY[CAST(:d AS uuid)], ARRAY[CAST(:k AS uuid)], NULL, :e)
                               RETURNING event_uid::text"""), {"d": b.asset_uid, "k": a.asset_uid,
                                                               "e": '{"actor": "registrar", "evidence_ref": null, "reason": "duplicate (synthetic)"}'}).scalar()
        c.execute(text("""
            WITH closed AS (UPDATE asset_xref SET valid_to = clock_timestamp() WHERE asset_uid = CAST(:d AS uuid) AND valid_to IS NULL
                            RETURNING source_id, external_id, source_version, match_confidence)
            INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence, review_state, valid_from)
            SELECT CAST(:k AS uuid), source_id, external_id, source_version, :m, match_confidence, 'reviewed', clock_timestamp() FROM closed"""),
                  {"d": b.asset_uid, "k": a.asset_uid, "m": "duplicate_correction:" + ev})
        c.execute(text("UPDATE asset SET status = 'retired', valid_to = current_date WHERE asset_uid = CAST(:d AS uuid)"), {"d": b.asset_uid})
    with w.begin() as c:
        c.execute(text("""INSERT INTO asset_lineage (event_type, from_assets, to_assets, effective_date, evidence_ref)
                          VALUES ('demolished', ARRAY[CAST(:u AS uuid)], '{}', DATE '2026-01-01', :e)"""),
                  {"u": far.asset_uid, "e": '{"actor": "county", "evidence_ref": null, "reason": "demolished (synthetic)"}'})
        c.execute(text("UPDATE asset SET status = 'demolished', valid_to = DATE '2026-01-01' WHERE asset_uid = CAST(:u AS uuid)"), {"u": far.asset_uid})
    sup = db.superuser()
    before_counts = table_counts(sup)
    before_rows = {t: ops.rows(f"SELECT md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x")
                   for t in ("asset", "asset_xref", "asset_geometry_version", "wsp_identity_ledger", "identity_admission",
                             "identity_admission_member", "identity_decision")}
    lineage_before = ops.rows("SELECT event_uid::text, event_type, change_class, from_assets::text, to_assets::text, evidence_ref, recorded_by, "
                              "recorded_at FROM asset_lineage ORDER BY 1")
    before = catalog_lines(sup)

    assert db.migrate(target=10) == [9, 10]                             # the M5.2 migrations (later ones are tested with their features)

    assert table_counts(sup) == before_counts                            # no row moved, changed or removed
    for t, digest in before_rows.items():
        assert ops.rows(f"SELECT md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x") == digest, t
    # lineage rows keep every value; the two new columns are NULL for events recorded before the upgrade
    assert ops.rows("SELECT event_uid::text, event_type, change_class, from_assets::text, to_assets::text, evidence_ref, recorded_by, "
                    "recorded_at FROM asset_lineage ORDER BY 1") == lineage_before
    assert ops.scalar("SELECT count(*) FROM asset_lineage WHERE actor_subject IS NOT NULL OR adjudication_request_uid IS NOT NULL") == 0
    assert all(ops.scalar(f"SELECT count(*) FROM {t}") == 0 for t in NEW_TABLES)                  # nothing was invented
    after = catalog_lines(sup)
    assert after == catalog_lines(new_twin(target=10).superuser())                # the schema of a fresh install
    # what the upgrade changed of the EXISTING schema — exactly three definitions, nothing lost otherwise
    lost = sorted(before - after)
    assert [x.split(" ")[:3 if x.startswith("con ") else 2] for x in lost] == [
        ["con", "asset_lineage", "asset_lineage_event_type_check"], ["fn", "twin_asset_lineage_check"],
        ["fn", "twin_asset_xref_source_record_check"]]
    widened = next(x for x in after if x.startswith("con asset_lineage asset_lineage_event_type_check "))
    for value in ("split", "merge", "demolished", "replaced_by", "geometry_refined", "extension", "duplicate_correction", "retirement",
                  "reinstatement", "source_reference_added", "source_reference_removed"):
        assert f"'{value}'" in widened
    assert not [x for x in after if x.startswith("fn ") and "secdef=true" in x]                    # no SECURITY DEFINER code
    with sup.begin() as c:
        assert P.audit(c, MODEL_AT_0010(db.model)) == []
    for role in ("twin_worker", "twin_api", "twin_reviewer"):
        with db.engine(role).connect() as c:
            # ready() at the 0010 state: the schema at version 10 AND no more than runtime privileges
            assert schema_check.findings(c, db.model, expected_version=10) + P.runtime_self_check(
                c, append_only=MODEL_AT_0010(db.model).append_only, guards=GUARDS_AT_0010(db.model), schema=db.model.schema,
                migration_only=MODEL_AT_0010(db.model).migration_only) == [], role

    # M5.1 rules still hold after the upgrade …
    with w.connect() as c:
        assert A.admission(c, wsp_id=a.wsp_id)["candidate_id"] == ops.candidate("DUP")
        assert [h["event_type"] for h in L.history(c, b.wsp_id)] == ["duplicate_correction"]
        assert L.identity_state(c, b.wsp_id)["current"] == [a.wsp_id]
    again = ops.admit(ops.candidate("DUP"))
    assert (again.outcome, again.wsp_id) == ("idempotent_replay", a.wsp_id)
    for sql, msg in (("UPDATE asset SET status = 'active', valid_to = NULL WHERE wsp_id = :w", "a final state"),
                     ("INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method) SELECT asset_uid, "
                      "'footprints.osm', 'srk1:' || repeat('0', 32), 'v', 'sneaked' FROM asset WHERE wsp_id = :w", "written only by the admission"),
                     ("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated')", "asset_wsp_id_key|wsp_identity_ledger_pkey")):
        with pytest.raises(DBAPIError, match=msg):
            with w.begin() as c:
                c.execute(text(sql), {"w": far.wsp_id})
    # … the duplicate correction made at version 8 carried its reference under the 0008 rule, and still reads so
    assert ops.rows("SELECT count(*) FILTER (WHERE x.valid_to IS NULL), count(*) FROM asset_xref x JOIN asset s USING (asset_uid) "
                    "WHERE s.wsp_id = :w", w=a.wsp_id) == [(2, 2)]
    # … and the M5.2 operations work on the upgraded database with the identities it already had
    rep = R.register_run(w, ops.rid, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor="after-upgrade")
    assert rep["identities_created"] > 20 and rep["outcomes"].get("refused") is None
    assert M.run_matching(w, ops.rid)["candidate_asset"]["proposals_stored"] > 0
    with w.connect() as c:
        assert R.registry_integrity(c)["status"] == "PASS"
    w.dispose()


def test_the_unique_current_geometry_index_refuses_an_upgrade_of_inconsistent_data_instead_of_guessing(new_twin):
    """0009 makes "one current geometry version per asset" a property of the table. A database that violated it
    (none can exist through the M5.1 code paths, which never wrote a second version) is refused by the upgrade —
    the migration is one transaction, so nothing of it is applied."""
    from .helpers import insert_assets_with_footprints, points, simulated_provenance
    db = new_twin(target=8)
    with db.worker().begin() as c:
        prov = simulated_provenance(c)
        insert_assets_with_footprints(c, prov, points(3))
        c.execute(text("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) "
                       "SELECT asset_uid, 2, geom, provenance_uid FROM asset_geometry_version LIMIT 1"))     # two 'current' versions
    with pytest.raises(Exception, match="ux_asset_geometry_current"):
        db.migrate()
    eng = db.superuser()
    with eng.connect() as c:
        assert c.execute(text("SELECT max(version) FROM twin_schema_migrations")).scalar() == 8          # still at 8, intact
        assert c.execute(text("SELECT to_regclass('match_proposal')")).scalar() is None
    # once the earlier version is closed (the correct state), the upgrade goes through
    with db.worker().begin() as c:
        c.execute(text("UPDATE asset_geometry_version SET superseded_at = now(), valid_to = now() WHERE version = 1 AND asset_uid IN "
                       "(SELECT asset_uid FROM asset_geometry_version WHERE version = 2)"))
    assert db.migrate(target=10) == [9, 10]                             # the M5.2 migrations (later ones are tested with their features)
    eng.dispose()


def test_an_incomplete_import_made_before_the_upgrade_is_still_unusable_and_still_resumable(new_twin, ws1_runs):
    db = new_twin(target=8)
    eng = db.worker()

    def stop(point, ctx):
        if point == "after_commit" and ctx["dataset"] == "source_footprints":
            raise KeyboardInterrupt("simulated stop")
    with pytest.raises(KeyboardInterrupt):
        I.import_run(eng, ws1_runs["a"], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None, batch_rows=20, fault=stop))
    assert db.migrate(target=10) == [9, 10]                             # the M5.2 migrations (later ones are tested with their features)
    install_policies(db)
    rid = ws1_runs["manifest_a"]["processing_run_id"]
    # nothing of an incomplete import is registered or matched
    with pytest.raises(RuntimeError, match="not complete"):
        M.run_matching(eng, rid)
    rep = R.register_run(eng, rid, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor="x")
    assert rep["identities_created"] == 0
    done = I.import_run(eng, ws1_runs["a"], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
    assert done["resumed"] and done["status"] == "PASS"
    assert R.register_run(eng, rid, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor="x")["identities_created"] > 20
    eng.dispose()


# ---- WS1.b: interrupted and failed migrations, and the upgrade of a database that already runs WS1.a ----------------
def _doctored(tmp_path, monkeypatch, version: int, tail: str):
    """A copy of the migration directory in which migration `version` ends with `tail` — the runner is pointed at it."""
    import shutil
    d = tmp_path / f"migrations-{version}"
    shutil.copytree(MG.MIGRATIONS_DIR, d)
    f = next(d.glob(f"{version:04d}_*.sql"))
    f.write_text(f.read_text() + "\n" + tail + "\n")
    monkeypatch.setattr(MG, "MIGRATIONS_DIR", d)


@pytest.mark.parametrize("version", [9, 10])
def test_a_migration_that_fails_at_its_very_end_leaves_no_trace_and_is_applied_on_retry(new_twin, tmp_path, monkeypatch, version):
    """The failure is injected AFTER the last statement of the migration, so everything it creates has been created
    when it fails: the catalogue must be exactly what it was (one transaction), no version recorded, and the
    genuine file applies afterwards."""
    real_dir = MG.MIGRATIONS_DIR
    db = new_twin(target=version - 1)
    sup = db.superuser()
    before, before_counts = catalog_lines(sup), table_counts(sup)
    _doctored(tmp_path, monkeypatch, version, "DO $$ BEGIN RAISE EXCEPTION 'injected failure at the end of the migration'; END $$;")
    with pytest.raises(Exception, match="injected failure at the end of the migration"):
        db.migrate(version)
    with sup.connect() as c:
        assert c.execute(text("SELECT max(version) FROM twin_schema_migrations")).scalar() == version - 1
    assert catalog_lines(sup) == before and table_counts(sup) == before_counts          # not one object, not one row
    for role in ("twin_worker", "twin_api"):                             # the database is still a working version-(n-1) database
        with db.engine(role).connect() as c:
            assert schema_check.findings(c, db.model, expected_version=version - 1) == [], role
    monkeypatch.setattr(MG, "MIGRATIONS_DIR", real_dir)
    assert db.migrate() == list(range(version, MG.latest_version() + 1))
    assert catalog_lines(sup) == catalog_lines(new_twin().superuser())
    sup.dispose()


GATE_KEY = 0x57533162          # an advisory-lock key of this test only (the runner's own key is MG._LOCK_KEY)


def test_a_migration_whose_backend_is_terminated_is_rolled_back_and_the_lock_is_released(new_twin, tmp_path, monkeypatch):
    """An interrupted migration, deterministically. Migration 0010 is made to wait — AFTER its last statement, inside
    its transaction — for an advisory lock this test holds. The backend that waits for that lock IS the backend that
    is executing 0010: it is identified by that wait (not by timing or by the text of a query), shown to hold the
    runner's migration lock and an exclusive lock on the table 0010 alters, with an open transaction and a transaction
    id — and exactly that backend is terminated. PostgreSQL discards the transaction: no object, no row, no version
    record and no lock of it remain; the next run applies the migration; a further run applies nothing."""
    import threading
    import time
    from .helpers import insert_assets_with_footprints, points, simulated_provenance
    real_dir = MG.MIGRATIONS_DIR
    db = new_twin(target=9)
    with db.worker().begin() as c:                                       # data the migration would touch: lineage rows
        prov = simulated_provenance(c)
        insert_assets_with_footprints(c, prov, points(3))
        c.execute(text("INSERT INTO asset_lineage (event_type, from_assets, to_assets, evidence_ref) "
                       "SELECT 'retirement', ARRAY[asset_uid], '{}', 'synthetic' FROM asset"))
    sup = db.superuser()
    tables = ("asset", "asset_lineage", "asset_geometry_version", "provenance", "twin_schema_migrations")
    rows = lambda: {t: _one(sup, f"SELECT count(*) || ':' || md5(coalesce(string_agg(md5(x::text), '' ORDER BY md5(x::text)), '')) FROM {t} x")   # noqa: E731
                    for t in tables}
    before, before_rows = catalog_lines(sup), rows()
    assert _one(sup, "SELECT count(*) FROM asset_lineage") == 3
    _doctored(tmp_path, monkeypatch, 10, f"SET LOCAL lock_timeout = 0;\nSELECT pg_advisory_xact_lock({GATE_KEY});")
    gate = sup.connect()
    gate.execute(text("SELECT pg_advisory_lock(:k)"), {"k": GATE_KEY})   # a SESSION lock: held until released below
    gate.commit()
    outcome = {}

    def run():
        try:
            outcome["done"] = db.migrate()
        except Exception as exc:                                         # noqa: BLE001 — the point of the test
            outcome["error"] = exc
    t = threading.Thread(target=run)
    t.start()
    try:
        # the backend that WAITS for the gate — there can be only one, and it is inside migration 0010
        pid, deadline = None, time.monotonic() + 120
        while pid is None and time.monotonic() < deadline and t.is_alive():
            waiting = _all(sup, "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = 0 AND objid = :k", k=GATE_KEY)
            pid = waiting[0][0] if waiting else None
            if pid is None:
                time.sleep(0.05)
        assert pid is not None, outcome
        assert len(waiting) == 1
        state = _all(sup, """SELECT datname = current_database(), state, wait_event_type, wait_event, xact_start IS NOT NULL,
                                    backend_xid IS NOT NULL, pid <> pg_backend_pid() FROM pg_stat_activity WHERE pid = :p""", p=pid)
        assert state == [(True, "active", "Lock", "advisory", True, True, True)], state      # its transaction is open and has written
        held = {(r[0], r[1]) for r in _all(sup, """
            SELECT CASE locktype WHEN 'advisory' THEN 'advisory:' || objid::text ELSE relation::regclass::text END, mode
              FROM pg_locks WHERE pid = :p AND granted AND (locktype = 'advisory' OR relation = 'asset_lineage'::regclass)""", p=pid)}
        assert (f"advisory:{MG._LOCK_KEY}", "ExclusiveLock") in held                          # it is the migration runner …
        assert ("asset_lineage", "AccessExclusiveLock") in held                               # … and 0010's ALTER TABLE has run in it
        # nothing of the open transaction is visible outside it
        assert _one(sup, "SELECT max(version) FROM twin_schema_migrations") == 9
        assert _one(sup, "SELECT count(*) FROM pg_stat_activity WHERE pid = :p", p=pid) == 1
        assert _one(sup, "SELECT pg_terminate_backend(:p)", p=pid) is True                    # exactly that backend
        t.join(timeout=60)
        assert not t.is_alive() and "error" in outcome and "done" not in outcome, outcome
        deadline = time.monotonic() + 30
        while _one(sup, "SELECT count(*) FROM pg_stat_activity WHERE pid = :p", p=pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _one(sup, "SELECT count(*) FROM pg_stat_activity WHERE pid = :p", p=pid) == 0  # the backend is gone
    finally:
        gate.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": GATE_KEY})
        gate.commit()
        gate.close()
        t.join(timeout=60)
    # no partial schema change, no version record, no partial data change, no lock left behind
    assert _one(sup, "SELECT max(version) FROM twin_schema_migrations") == 9
    assert _one(sup, "SELECT count(*) FROM twin_schema_migrations WHERE version = 10") == 0
    assert catalog_lines(sup) == before
    assert _one(sup, "SELECT to_regproc('twin_asset_unit_final_state')") is None
    assert _one(sup, "SELECT count(*) FROM information_schema.columns WHERE table_name = 'asset_lineage' AND column_name = 'event_seq'") == 0
    assert rows() == before_rows
    assert _all(sup, "SELECT locktype, mode FROM pg_locks WHERE locktype = 'advisory'") == []
    for role in ("twin_worker", "twin_api"):                             # still a working version-9 database
        with db.engine(role).connect() as c:
            assert schema_check.findings(c, db.model, expected_version=9) == [], role
    # retry, then idempotent re-execution
    monkeypatch.setattr(MG, "MIGRATIONS_DIR", real_dir)
    assert db.migrate(target=10) == [10]                                # the WS1.b migration
    assert db.migrate(target=10) == []
    assert _one(sup, "SELECT max(version) FROM twin_schema_migrations") == 10
    assert catalog_lines(sup) == catalog_lines(new_twin(target=10).superuser())
    assert _all(sup, "SELECT event_seq FROM asset_lineage ORDER BY event_seq") == [(1,), (2,), (3,)]      # the rows survived and are numbered
    assert {t: v for t, v in rows().items() if t not in ("asset_lineage", "twin_schema_migrations")} == {
        t: v for t, v in before_rows.items() if t not in ("asset_lineage", "twin_schema_migrations")}
    sup.dispose()


def _one(engine, sql: str, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


def _all(engine, sql: str, **kw):
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text(sql), kw)]


def test_a_database_that_runs_ws1a_upgrades_to_0010_without_touching_a_row_and_gains_the_new_rules(new_twin, ws1_runs, monkeypatch):
    """Version 9 is what WS1.a (commit 00525e1) deployed. A database with registrations, proposals, decisions of
    several outcomes and a property hierarchy made there is upgraded: every row digest is unchanged, the schema is
    that of a fresh install, exactly the documented definitions differ, the privilege audit is clean — and the rules
    0010 adds are in force on the old data."""
    import datetime as dt
    from PE.twin.identity import adjudication as J
    from PE.twin.identity import hierarchy as H
    from .operations_support import simulated_provenance
    from .test_identity_adjudication import cand_ref
    from .test_identity_matching import setup_scenarios
    from .test_identity_registry_ops import decide
    db = new_twin(target=9)
    ops = Ops(db, ws1_runs)
    ops.import_run("a")
    install_policies(db)
    s = setup_scenarios(ops)
    assert decide(ops, ops.proposal(candidate_id=ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id), "same",
                  key="decision-same-before-upgrade")["status"] == "applied"
    assert decide(ops, ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id), "merge", key="decision-duplicate-before-upgrade",
                  merge_kind="duplicate_correction")["status"] == "applied"
    # The split below is HISTORICAL data that the upgrade must carry untouched. The release that ran schema 9 had no
    # authority rule for a split; twin 0017 adds one, and this checkout's lifecycle code asks the database for it —
    # on a schema without it the code fails closed (the decision would be recorded as refused). The split is
    # therefore written as that release wrote it: with the authority question answered as it then was.
    from PE.twin.identity import lifecycle as L_
    with monkeypatch.context() as as_the_old_release:
        as_the_old_release.setattr(L_, "operation_authority",
                                   lambda cur, op, uids: {"operation": op, "scope": "test_fixture", "authorised": True})
        assert decide(ops, ops.proposal(candidate_id=ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id), "split",
                      key="decision-split-before-upgrade", payload={"children": [cand_ref(ops, "SPLIT_1"), cand_ref(ops, "SPLIT_2")]})["status"] == "applied"
    prov = simulated_provenance(db)
    far = s["assets"]["FAR"]
    w = db.worker()
    parcel = H.register_unit(w, kind="parcel", provenance_uid=prov, basis="synthetic", actor_subject="s", idempotency_key="parcel-before-upgrade",
                             geometry="SRID=4326;POLYGON((36.8 -1.3, 36.801 -1.3, 36.801 -1.299, 36.8 -1.299, 36.8 -1.3))")
    H.link(w, parent_wsp_id=parcel["wsp_id"], child_wsp_id=far.wsp_id, provenance_uid=prov, basis="synthetic", actor_subject="s",
           valid_from=dt.date(2020, 1, 1))
    dwelling = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="s", idempotency_key="dwelling-before-upgrade",
                               parent_wsp_id=far.wsp_id)
    pending_p = ops.proposal(candidate_id=ops.candidate("MERGE", "microsoft"), b_wsp=s["assets"]["MERGE_A"].wsp_id)
    from .operations_support import REVIEWER, reviewer_engine
    re = reviewer_engine(db)
    pending = J.submit(re, proposal_uid=pending_p["proposal_uid"], evidence_fingerprint=pending_p["evidence_fingerprint"], outcome="different",
                       reason="filed before the upgrade (synthetic)", idempotency_key="pending-before-upgrade", **REVIEWER)["request_uid"]
    re.dispose()
    sup = db.superuser()
    tables = [r[0] for r in ops.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename NOT LIKE 'm4_stage%' "
                                     "AND tablename <> 'twin_schema_migrations' AND tablename <> 'spatial_ref_sys' ORDER BY 1")]
    # asset_lineage gains its order column: its rows are compared column by column (every value they had)
    lineage_cols = [r[0] for r in ops.rows("SELECT column_name FROM information_schema.columns WHERE table_name = 'asset_lineage' "
                                          "ORDER BY ordinal_position")]
    row = lambda t: "x::text" if t != "asset_lineage" else "ROW(" + ", ".join(f"x.{c}" for c in lineage_cols) + ")::text"   # noqa: E731
    digest = lambda: {t: ops.rows(f'SELECT count(*), md5(coalesce(string_agg(md5({row(t)}), \'\' ORDER BY md5({row(t)})), \'\')) '   # noqa: E731
                                  f'FROM "{t}" x')[0] for t in tables}
    before_rows, before = digest(), catalog_lines(sup)
    assert before_rows["identity_adjudication"][0] == 3 and before_rows["asset_hierarchy"][0] == 2

    assert db.migrate(target=10) == [10]                                # the WS1.b migration

    assert digest() == before_rows                                       # every row of every table, value for value
    after = catalog_lines(sup)
    assert after == catalog_lines(new_twin(target=10).superuser())                # fresh install ≡ upgrade
    changed = sorted({" ".join(x.split(" ")[:2]) for x in (before - after)})
    assert changed == ["fn twin_adjudication_request_check", "fn twin_asset_hierarchy_check", "fn twin_asset_lineage_check",
                       "fn twin_identity_adjudication_check", "fn twin_identity_resolution_check"]
    gained = after - before
    # every changed function is there again under another body; exactly two functions are new
    assert sorted({" ".join(x.split(" ")[:2]) for x in gained if x.startswith("fn ")}) == sorted(
        changed + ["fn twin_asset_unit_final_state", "fn twin_restricted_access_audit_stamp"])
    # Everything else the upgrade added to the catalogue, line for line — nothing is waved through by a prefix:
    # the order column of asset_lineage, its unique index, the identity sequence behind it with the owner and the
    # grants the role model gives every sequence, and the two triggers. No table, no view, no other column or index.
    assert sorted(x for x in gained if not x.startswith("fn ")) == sorted([
        "col asset_lineage.event_seq bigint true ",
        "idx CREATE UNIQUE INDEX ux_asset_lineage_event_seq ON public.asset_lineage USING btree (event_seq)",
        "own asset_lineage_event_seq_seq twin_owner",
        "acl asset_lineage_event_seq_seq {twin_owner=rwU/twin_owner,twin_worker=rU/twin_owner,twin_api=r/twin_owner,"
        # the default privileges of the role model, not something migration 0010 grants. twin_contributor (the submitter
        # role of the M7 CSV contribution path) is NOT in it since the role model of twin 0022: the contribution
        # credential reads its allow-list only and gets nothing by default on a new table or sequence
        "twin_reviewer=r/twin_owner,twin_backup=r/twin_owner}",
        "trg asset O CREATE TRIGGER trg_asset_unit_final_state BEFORE UPDATE OF status ON public.asset FOR EACH ROW "
        "EXECUTE FUNCTION twin_asset_unit_final_state()",
        "trg restricted_access_audit O CREATE TRIGGER trg_restricted_access_audit_stamp BEFORE INSERT ON public.restricted_access_audit "
        "FOR EACH ROW EXECUTE FUNCTION twin_restricted_access_audit_stamp()"])
    assert {x.split(" ")[0] for x in (before - after)} == {"fn"}         # nothing but five function bodies was replaced
    # the column is an identity column that nobody can write, and the index is the one the catalogue line names
    assert ops.rows("""SELECT a.attidentity::text, i.indisunique, i.indisvalid FROM pg_attribute a
                         JOIN pg_index i ON i.indrelid = a.attrelid AND i.indkey::text = a.attnum::text
                        WHERE a.attrelid = 'asset_lineage'::regclass AND a.attname = 'event_seq'""") == [("a", True, True)]
    # events written before the upgrade are numbered once, each with its own position
    seq = [r[0] for r in ops.rows("SELECT event_seq FROM asset_lineage ORDER BY event_seq")]
    assert len(set(seq)) == len(seq) > 0
    assert not [x for x in after if x.startswith("fn ") and "secdef=true" in x]
    with sup.begin() as c:
        assert P.audit(c, MODEL_AT_0010(db.model)) == []
    for role in ("twin_worker", "twin_api", "twin_reviewer"):
        with db.engine(role).connect() as c:
            # ready() at the 0010 state: the schema at version 10 AND no more than runtime privileges
            assert schema_check.findings(c, db.model, expected_version=10) + P.runtime_self_check(
                c, append_only=MODEL_AT_0010(db.model).append_only, guards=GUARDS_AT_0010(db.model), schema=db.model.schema,
                migration_only=MODEL_AT_0010(db.model).migration_only) == [], role
    # the request filed before the upgrade is decided after it; the decisions made before it read as they did
    assert J.apply(w, pending)["status"] == "applied"
    assert ops.scalar("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'") == 4
    # the new rules hold on the old rows
    with pytest.raises(H.HierarchyRefused, match="in that period"):
        other = H.register_unit(w, kind="parcel", provenance_uid=prov, basis="synthetic", actor_subject="s", idempotency_key="parcel-after-upgrade",
                                geometry="SRID=4326;POLYGON((36.8 -1.3, 36.801 -1.3, 36.801 -1.299, 36.8 -1.299, 36.8 -1.3))")
        H.link(w, parent_wsp_id=other["wsp_id"], child_wsp_id=far.wsp_id, provenance_uid=prov, basis="synthetic", actor_subject="s",
               valid_from=dt.date(2021, 1, 1))
    L.demolish(w, far.wsp_id, actor="county", reason="demolished (synthetic)", effective_date=dt.date(2026, 8, 1))
    with pytest.raises(DBAPIError, match="a final state"):
        with w.begin() as c:
            c.execute(text("UPDATE asset SET status = 'active', valid_to = NULL WHERE wsp_id = :w"), {"w": dwelling["wsp_id"]})
    with w.connect() as c:
        assert R.registry_integrity(c)["status"] == "PASS"
    w.dispose()
    sup.dispose()
