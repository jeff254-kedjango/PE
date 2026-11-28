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

NEW_TABLES = ("match_run", "match_proposal", "adjudication_request", "identity_adjudication", "identity_resolution",
              "identity_resolution_member", "asset_registration", "asset_hierarchy", "restricted_access_audit")


def test_migration_0009_is_the_only_new_migration_and_earlier_files_are_untouched():
    import hashlib
    import subprocess
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    files = sorted(p.name for p in (repo / "twin" / "migrations").glob("*.sql"))
    assert files[-1] == "0009_m5_2_identity_operations.sql" and len(files) == 9 and MG.latest_version() == 9
    # 0001 … 0008 are byte-identical to the starting commit (migration checksums and history are preserved)
    for name in files[:-1]:
        committed = subprocess.run(["git", "-C", str(repo), "show", f"fe86151951f84fef8f09b12dcc3f9b8b6e887858:twin/migrations/{name}"],
                                   capture_output=True, check=True).stdout
        assert hashlib.sha256(committed).hexdigest() == hashlib.sha256((repo / "twin" / "migrations" / name).read_bytes()).hexdigest(), name
    import re
    sql = re.sub(r"--[^\n]*", "", (repo / "twin" / "migrations" / files[-1]).read_text())       # statements only, no comments
    for destructive in ("DROP TABLE", "DROP COLUMN", "DROP INDEX", "DROP TRIGGER", "DROP FUNCTION", "DROP VIEW", "TRUNCATE ", "DELETE FROM",
                        "DISABLE TRIGGER", "GRANT ", "SECURITY DEFINER"):
        assert destructive not in sql.upper().replace("BEFORE UPDATE OR DELETE OR TRUNCATE ON", ""), destructive
    # the one DROP is the event-type CHECK, re-created at once as a superset (as 0007 did)
    assert sql.count("DROP CONSTRAINT") == 1 and "DROP CONSTRAINT asset_lineage_event_type_check" in sql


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

    assert db.migrate() == [9]

    assert table_counts(sup) == before_counts                            # no row moved, changed or removed
    for t, digest in before_rows.items():
        assert ops.rows(f"SELECT md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x") == digest, t
    # lineage rows keep every value; the two new columns are NULL for events recorded before the upgrade
    assert ops.rows("SELECT event_uid::text, event_type, change_class, from_assets::text, to_assets::text, evidence_ref, recorded_by, "
                    "recorded_at FROM asset_lineage ORDER BY 1") == lineage_before
    assert ops.scalar("SELECT count(*) FROM asset_lineage WHERE actor_subject IS NOT NULL OR adjudication_request_uid IS NOT NULL") == 0
    assert all(ops.scalar(f"SELECT count(*) FROM {t}") == 0 for t in NEW_TABLES)                  # nothing was invented
    after = catalog_lines(sup)
    assert after == catalog_lines(new_twin().superuser())                # the schema of a fresh install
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
        assert P.audit(c, db.model) == []
    for role in ("twin_worker", "twin_api", "twin_reviewer"):
        with db.engine(role).connect() as c:
            assert schema_check.ready(c, db.model) == [], role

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
    assert db.migrate() == [9]
    eng.dispose()


def test_an_incomplete_import_made_before_the_upgrade_is_still_unusable_and_still_resumable(new_twin, ws1_runs):
    db = new_twin(target=8)
    eng = db.worker()

    def stop(point, ctx):
        if point == "after_commit" and ctx["dataset"] == "source_footprints":
            raise KeyboardInterrupt("simulated stop")
    with pytest.raises(KeyboardInterrupt):
        I.import_run(eng, ws1_runs["a"], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None, batch_rows=20, fault=stop))
    assert db.migrate() == [9]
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
