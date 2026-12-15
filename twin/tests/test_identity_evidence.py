"""M5.1 — evidence persistence: migrations, source-record keys, the M4 importer (repeat, resume, replay, refusal),
provenance, pair evidence, accounting. Real PostgreSQL + PostGIS; M4 runs built by the M4 pipeline from the
artificial acquisition fixture (never real data: imported as `artificial_test_fixture`)."""
from __future__ import annotations

import json
import shutil

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check
from PE.twin.identity import importer as I
from PE.twin.identity import keys as K
from PE.twin.identity import measure
from PE.twin.identity.__main__ import main as cli

from .helpers import insert_assets_with_footprints, insert_observations, points, simulated_provenance
from .identity_support import (EVIDENCE_TABLES, IDENTITY_TABLES, STAGING_TABLES, catalog_lines, idb, m4runs, rows,  # noqa: F401
                               scalar, table_counts, template)

QUIET = I.Options(log=lambda m: None)
FIXTURE = "artificial_test_fixture"


def _import(db, run_dir, cls=FIXTURE, **kw):
    eng = db.worker()
    try:
        return I.import_run(eng, run_dir, evidence_class=cls, options=I.Options(log=lambda m: None, **kw))
    finally:
        eng.dispose()


# ---- migrations ------------------------------------------------------------------------------------------------
def test_upgrade_from_the_m2_m3_baseline_keeps_every_object_and_row(new_twin):
    db = new_twin(target=5)                                  # the schema as it was before M5.1
    with db.worker().begin() as c:
        prov = simulated_provenance(c)
        insert_observations(c, prov, points(20))
        insert_assets_with_footprints(c, prov, points(15))
    before = catalog_lines(db.superuser())
    counts = table_counts(db.superuser(), ("asset", "asset_geometry_version", "observation", "provenance", "data_source"))
    ids = rows(db.superuser(), "SELECT wsp_id, asset_uid::text, status FROM asset ORDER BY 1")
    assert db.migrate() == list(range(6, M.latest_version() + 1))   # 0008 (M5.1b), 0009 (M5.2), 0010 (WS1.b), 0011 (rainfall) are additive
    after = catalog_lines(db.superuser())
    lost = sorted(before - after)
    # The TWO definitions that changed, each re-created as a superset: the event-type list of asset_lineage (0009)
    # and the storage-area list of raster_asset (0011, rainfall).
    lineage = [x for x in lost if x.startswith("con asset_lineage asset_lineage_event_type_check ")]
    storage = [x for x in lost if x.startswith("con raster_asset raster_asset_storage_area_check ")]
    assert len(lost) == 2 and len(lineage) == 1 and len(storage) == 1
    widened = [x for x in after if x.startswith("con asset_lineage asset_lineage_event_type_check ")]
    assert len(widened) == 1
    for value in ("split", "merge", "demolished", "replaced_by", "geometry_refined", "extension"):
        assert f"'{value}'" in lineage[0] and f"'{value}'" in widened[0]       # nothing that was allowed is refused now
    areas = [x for x in after if x.startswith("con raster_asset raster_asset_storage_area_check ")]
    assert len(areas) == 1
    for value in ("PE_M3_DATA_ROOT", "PE_M3_DERIVED_ROOT"):
        assert f"'{value}'" in storage[0] and f"'{value}'" in areas[0]
    assert "'PE_RAINFALL_DATA_ROOT'" in areas[0] and "'PE_RAINFALL_DATA_ROOT'" not in storage[0]
    after_counts = table_counts(db.superuser(), ("asset", "asset_geometry_version", "observation", "provenance", "data_source"))
    assert {k: after_counts[k] for k in ("asset", "asset_geometry_version", "observation", "provenance")} == \
           {k: counts[k] for k in ("asset", "asset_geometry_version", "observation", "provenance")}
    assert after_counts["data_source"] == counts["data_source"] + 13           # Microsoft footprints, M4 candidates; TAMSAT, IMERG; 0013: the three native reference namespaces (M5.2 WS2); 0015: project-held footprints (Owner decision D-1, 2026-12-04); 0023: the M8 flood screening source; 0025: the M9 landslide screening source; 0026: the M10 infrastructure SYNTHETIC fixture source; 0027: two more SIMULATED M10 sources for reconciliation tests (no real infrastructure source is registered)
    assert rows(db.superuser(), "SELECT wsp_id, asset_uid::text, status FROM asset ORDER BY 1") == ids
    # identities issued before the upgrade are on the ledger
    assert rows(db.superuser(), "SELECT wsp_id, asset_uid::text FROM wsp_identity_ledger ORDER BY 1") == [(w, u) for w, u, _ in ids]
    with db.superuser().begin() as c:
        assert P.audit(c, db.model) == []
    with db.worker().connect() as c:
        assert schema_check.ready(c, db.model) == []


def test_fresh_install_and_upgrade_give_the_same_schema(new_twin):
    fresh, upgraded = new_twin(), new_twin(target=5)
    upgraded.migrate()
    assert catalog_lines(fresh.superuser()) == catalog_lines(upgraded.superuser())
    assert M.latest_version() >= 15         # 2026-12-04 (M7): 0015 Owner decisions D-1 / D-2 (0016, 0017 belong to other M7 workstreams); 0014: status of the reference namespaces corrected (0013: native application references, M5.2 WS2; 12: dwelling admission gate; 11: rainfall providers; 10: M5.2 WS1.b; 9: M5.2 identity operations; 8: M5.1b; 7: M5.1a)


def test_asset_identity_columns_keep_their_m2_semantics(twin):
    cols = dict(rows(twin.superuser(), """SELECT column_name, data_type FROM information_schema.columns
                                          WHERE table_name = 'asset' AND column_name IN ('asset_uid', 'wsp_id', 'status')"""))
    assert cols == {"asset_uid": "uuid", "wsp_id": "text", "status": "text"}
    w = twin.worker()
    for sql, msg in (
            ("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:not-a-ulid', 'building', 'simulated')", "asset_wsp_id_check"),
            ("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:parcel:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'simulated')", "asset_check"),
            ("INSERT INTO asset (wsp_id, kind, status, origin_class) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'provisional', 'simulated')", "asset_status_check"),
            ("INSERT INTO asset (wsp_id, kind, status, origin_class) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'unresolved', 'simulated')", "asset_status_check")):
        with w.connect() as c, pytest.raises(DBAPIError, match=msg):
            c.execute(text(sql))
    with w.begin() as c:
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'simulated')"))
    with w.connect() as c, pytest.raises(DBAPIError, match="asset_wsp_id_key|wsp_identity_ledger_pkey"):
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES ('wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'building', 'simulated')"))
    # the candidate table has no place for a permanent identity or an asset lifecycle state
    cand_cols = {r[0] for r in rows(twin.superuser(), "SELECT column_name FROM information_schema.columns WHERE table_name = 'm4_candidate'")}
    assert not cand_cols & {"wsp_id", "asset_uid", "status", "admission_state"}


def test_no_asset_inventory_exists_before_any_admission(idb):
    """M2 left the asset tables empty; importing 37 candidates leaves them empty."""
    counts = table_counts(idb.superuser(), IDENTITY_TABLES)
    assert counts == {t: 0 for t in IDENTITY_TABLES}
    assert scalar(idb.superuser(), "SELECT count(*) FROM m4_candidate") == 37


# ---- privileges ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("sql", [
    "UPDATE m4_candidate SET candidate_status = 'single_source'",
    "DELETE FROM m4_candidate_member",
    "UPDATE m4_match_pair SET match_band = 'likely_same'",
    "DELETE FROM source_record",
    "UPDATE m4_run SET evidence_class = 'real_data'",
    "DELETE FROM m4_import_batch",
    "UPDATE wsp_identity_ledger SET wsp_id = 'x'",
    "DELETE FROM identity_decision",
    "UPDATE identity_admission SET idempotency_key = 'changed-key'",
    "INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds, candidate_statuses, max_sources, "
    "allow_review_required, geometry_basis, approval_ref, approved_at, effective_from) VALUES ('evil', 1, 'production', 'x', 'building', "
    "'{system}', '{single_source}', 1, true, 'm4_representative_member_geometry', 'self-approved', now(), now())",
    "UPDATE identity_policy SET withdrawn_at = NULL",
    "INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria, independent_reference, "
    "approval_ref, approved_at) VALUES ('evil', 'production', 'x', 'x', '{}', '{}', true, 'self-approved', now())",
    "TRUNCATE m4_stage_candidate",
    "CREATE INDEX evil ON m4_candidate (county_key)",
    "ALTER TABLE asset DISABLE TRIGGER trg_asset_admission_required",
])
def test_worker_cannot_rewrite_evidence_or_approve_its_own_policy(idb, sql):
    with idb.worker().connect() as c, pytest.raises(DBAPIError, match="permission denied|must be owner"):
        c.execute(text(sql))


def test_api_role_stays_read_only_and_can_read_the_identity_evidence(idb):
    api = idb.api()
    with api.connect() as c:
        assert c.execute(text("SELECT count(*) FROM v_candidate_identity")).scalar() == 37
        assert c.execute(text("SELECT count(*) FROM v_source_record")).scalar() > 0
        assert P.runtime_self_check(c, append_only=idb.model.append_only, guards=idb.model.guards,
                                    migration_only=idb.model.migration_only) == []
    for sql in ("INSERT INTO m4_stage_member (candidate_id) VALUES ('x')", "INSERT INTO identity_decision (run_no, candidate_id, "
                "decision, basis, reason, actor, actor_kind, evidence) VALUES (1, 'x', 'reject', 'b', 'r', 'a', 'system', '{}')",
                "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('building'), 'building', 'simulated')",
                "UPDATE m4_import SET completed_at = now()"):
        with api.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text(sql))


def test_privilege_model_is_clean_after_an_import(idb):
    with idb.superuser().connect() as c:
        assert P.audit(c, idb.model) == []
    with idb.worker().connect() as c:
        assert schema_check.ready(c, idb.model) == []
    with idb.engine("twin_backup").connect() as c:
        assert P.backup_self_check(c) == []
    # no function a runtime role can call runs with another role's rights
    # (the exceptions are the audited dwelling read — since twin 0021 a committed request and the read — executable by
    # twin_reviewer alone: P.audit checks them)
    assert scalar(idb.superuser(), "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND prosecdef "
                                   "AND proname LIKE 'twin%' "
                                   "AND proname NOT IN ('twin_restricted_read', 'twin_restricted_read_request', "
                                   # twin 0026 (M10): the audited read of C4 infrastructure — likewise twin_reviewer alone
                                   "'twin_infrastructure_read', 'twin_infrastructure_read_request')") == 0


def test_guards_bind_the_owner_role_too(idb):
    eng = idb.migration_engine()
    for sql, msg in (("UPDATE m4_candidate SET review_required = false", "append-only"),
                     ("DELETE FROM m4_match_pair", "append-only"),
                     ("TRUNCATE m4_import_batch", "append-only"),
                     ("UPDATE m4_import SET completed_at = now()", "already set"),
                     ("UPDATE m4_import SET manifest_sha256 = repeat('a', 64)", "only"),
                     ("DELETE FROM m4_import", "never deleted"),
                     ("INSERT INTO wsp_identity_ledger (wsp_id, asset_uid, kind) VALUES ('x', gen_random_uuid(), 'building')",
                      "written only when an asset is created")):
        with eng.connect() as c, pytest.raises(DBAPIError, match=msg) as exc:
            c.execute(text(sql))
        assert exc.value.orig.pgcode == "23001"
    eng.dispose()


# ---- source-record keys ----------------------------------------------------------------------------------------
def test_source_record_key_is_deterministic_and_recomputes_inside_and_outside_the_database(idb, new_twin, m4runs):
    recs = rows(idb.worker(), """SELECT source_record_key, source_id, source_release, file_sha256, source_locator, record_sha256
                                   FROM v_source_record ORDER BY 1""")
    assert len(recs) == 72 and len({r[0] for r in recs}) == 72
    for key, sid, rel, sha, loc, rec in recs:
        assert K.SOURCE_RECORD_KEY_RE.match(key) and not K.WSP_ID_RE.match(key)
        assert K.source_record_key(sid, rel, sha, loc, rec) == key                         # the Python rule
    assert scalar(idb.worker(), """SELECT count(*) FROM v_source_record WHERE source_record_key <>
                                   twin_source_record_key(source_id, source_release, file_sha256, source_locator, record_sha256)""") == 0
    # the database rule and the Python rule agree on awkward text too (backslashes, quotes, non-ASCII, no record hash)
    for args in (("src.a", "rel\\1", "a" * 64, "csv_data_row:7", "b" * 64), ("src.a", "Nairobi — é ü 建物", "a" * 64, 'x"y\'z', None),
                 ("src.a", "r\\n\\001", "0" * 64, "osm_element:way/1", None)):
        assert scalar(idb.worker(), "SELECT twin_source_record_key(:a, :b, :c, :d, :e)",
                      a=args[0], b=args[1], c=args[2], d=args[3], e=args[4]) == K.source_record_key(*args)
    other = new_twin()                                       # the same release and files imported elsewhere: the same keys
    _import(other, m4runs["a"])
    assert {r[0] for r in rows(other.worker(), "SELECT source_record_key FROM source_record")} == {r[0] for r in recs}
    # another release, another file or another locator is another key
    base = ("footprints.osm", "extract-A", "a" * 64, "osm_element:way/1", None)
    variants = {K.source_record_key(*base), K.source_record_key("footprints.osm", "extract-B", "a" * 64, "osm_element:way/1", None),
                K.source_record_key("footprints.osm", "extract-A", "b" * 64, "osm_element:way/1", None),
                K.source_record_key("footprints.osm", "extract-A", "a" * 64, "osm_element:relation/1", None),
                K.source_record_key("footprints.google_open_buildings", "extract-A", "a" * 64, "osm_element:way/1", None)}
    assert len(variants) == 5


def test_source_native_identifiers_are_kept_and_never_trusted_as_keys(idb):
    w = idb.worker()
    # Google: one plus code on two different footprints — kept as native id, distinguished by key, file and locator
    dup = rows(w, """SELECT source_native_id, count(DISTINCT f.footprint_id), count(DISTINCT f.source_record_key)
                       FROM m4_source_footprint f WHERE source_key = 'google' GROUP BY 1 HAVING count(DISTINCT f.footprint_id) > 1""")
    assert dup and all(n_fp == n_key >= 2 for _, n_fp, n_key in dup)
    assert scalar(w, "SELECT bool_and(NOT source_native_id_unique) FROM m4_source_footprint WHERE source_native_id = :p",
                  p=dup[0][0]) is True
    # Microsoft: no native id at all; every record still has its own key, file checksum, line locator and record hash
    ms = rows(w, """SELECT r.source_native_id, r.source_locator, r.record_sha256, r.file_sha256, r.locator_kind FROM v_source_record r
                     WHERE r.source_id = 'footprints.microsoft_global_ml_buildings'""")
    assert ms and all(nid is None and loc.startswith("geojsonl_line:") and len(rec) == 64 and len(sha) == 64
                      and kind == "geojsonl_line" for nid, loc, rec, sha, kind in ms)
    # OSM: element type and id kept with the extract's release; the key is not the element id
    osm = rows(w, """SELECT r.source_native_id, r.source_locator, r.source_release, r.source_record_key FROM v_source_record r
                      WHERE r.source_id = 'footprints.osm'""")
    assert osm and all(nid.split("/")[0] in ("way", "relation") and loc == "osm_element:" + nid and rel.startswith("extract-")
                       and key != nid for nid, loc, rel, key in osm)
    assert {n.split("/")[0] for n, *_ in osm} == {"way", "relation"}
    # exact duplicates and variants of one footprint are separate occurrences with their own keys
    roles = dict(rows(w, "SELECT occurrence_role, count(*) FROM m4_source_occurrence GROUP BY 1"))
    assert roles == {"primary": 63, "exact_duplicate_in_source": 5, "variant_of_footprint_in_source": 4}


# ---- persistence and provenance --------------------------------------------------------------------------------
def test_import_stores_every_dataset_row_and_reconciles(idb, m4runs):
    man = m4runs["manifest_a"]
    expected = {}
    for o in man["outputs"]:
        expected[o["dataset"]] = expected.get(o["dataset"], 0) + o["rows"]
    w = idb.worker()
    assert scalar(w, "SELECT count(*) FROM m4_source_occurrence") == expected["source_occurrences"] == 72
    assert scalar(w, "SELECT count(*) FROM m4_source_footprint") == expected["source_footprints"] == 47
    assert scalar(w, "SELECT count(*) FROM m4_candidate") == expected["building_candidates"] == 37
    assert scalar(w, "SELECT count(*) FROM m4_candidate_member") == expected["candidate_members"] == 46
    assert scalar(w, "SELECT count(*) FROM m4_match_pair") == expected["match_pairs"] == 17
    assert scalar(w, "SELECT count(*) FROM m4_shared_origin_pair") == expected["shared_origin_pairs"]
    assert scalar(w, "SELECT count(*) FROM m4_coverage_flag") == expected["coverage_flags"]
    assert scalar(w, "SELECT count(*) FROM m4_rejected_record") == expected["rejected_records"] == 15
    diag = dict(rows(w, "SELECT dataset, count(*) FROM m4_diagnostic_record GROUP BY 1"))
    assert diag == {k: expected[k] for k in ("osm_relations", "osm_relation_members", "h3_r9_frame")}
    status = rows(w, "SELECT status, rows_checkpointed, rows_expected, datasets_to_load FROM v_m4_import_status")
    assert status == [("complete", sum(expected.values()) - expected["county_boundaries"],
                       sum(expected.values()) - expected["county_boundaries"], 27)]
    # the one dataset that is not loaded is registered with its checksum and the reason
    reg = rows(w, "SELECT dataset, disposition, sha256, disposition_reason FROM m4_import_dataset WHERE disposition <> 'load'")
    assert len(reg) == 1 and reg[0][0] == "county_boundaries" and len(reg[0][2]) == 64 and "admin_boundary_version" in reg[0][3]
    rec = scalar(w, "SELECT reconciliation FROM m4_import")
    assert rec["status"] == "PASS" and set(rec["integrity"].values()) == {0}
    assert rec["m4_source_accounting"]["status"] == "PASS"
    by = {s["source_key"]: s for s in rec["m4_source_accounting"]["by_source"]}
    # M4's own accounting, restated from what is stored: included + excluded match; records outside the prefilter
    # were counted by M4 and never listed — quantified, not hidden
    assert (by["google"]["m4_rows_read"], by["google"]["stored_included_footprints"], by["google"]["m4_exact_duplicates"],
            by["google"]["m4_variants"], by["google"]["outside_extent_counted_by_m4_but_never_listed"]) == (32, 22, 3, 2, 1)
    assert all(s["m4_unaccounted"] == 0 for s in by.values())
    # staging is transient
    assert table_counts(idb.superuser(), STAGING_TABLES) == {t: 0 for t in STAGING_TABLES}


def test_run_provenance_is_complete_and_immutable(idb, m4runs):
    man = m4runs["manifest_a"]
    w = idb.worker()
    gen = rows(w, """SELECT source_system, external_generation_id, manifest_sha256, manifest_schema_version, origin_summary::text,
                            contains_simulated, manifest FROM dataset_generation""")
    assert len(gen) == 1
    sysname, ext, msha, ver, origins, simulated, stored = gen[0]
    assert (sysname, ext, ver, simulated) == ("m4_inventory", man["execution_id"], 2, True) and origins == "{simulated,derived}"
    assert msha == I.sha256_file(m4runs["a"] / "run-manifest.json") and stored == man          # verbatim
    run = rows(w, """SELECT processing_run_id, evidence_class, pipeline, output_schema, config_sha256, match_ruleset_id,
                            parameters, match_ruleset, engine, run_identity FROM m4_run""")[0]
    assert run[:6] == (man["processing_run_id"], FIXTURE, man["pipeline"], "pe-m4-inventory/2", man["config_sha256"],
                       "m4-rule-baseline/1")
    assert run[6] == man["parameters"] and run[6]["match_iou"] == 0.5 and run[6]["match_centroid_m"] == 3.0
    assert "PROVISIONAL" in run[7]["status"] and run[8] == man["engine"] and run[9]["scheme"] == "pe-m4-run-identity/2"
    pr = rows(w, "SELECT run_kind, tool, tool_version, config_id FROM processing_run ORDER BY run_kind")
    assert pr == [("derivation", man["pipeline"], man["pipeline_version"], man["config_sha256"]),
                  ("simulation", "artificial M4 acquisition fixture", None, None)]
    inputs = {p: s for p, s in rows(w, "SELECT input_path, sha256 FROM processing_input WHERE role = 'raw_input'")}
    assert inputs == {i["path"]: i["sha256"] for i in man["inputs"]}
    assert scalar(w, "SELECT count(*) FROM processing_input WHERE role = 'm4_run_manifest' AND sha256 = :s", s=msha) == 1
    layers = rows(w, """SELECT layer, origin_class::text, source_id, source_ref, rests_on_simulation, review_state,
                               array_to_string(limitations, ' | ') FROM provenance ORDER BY layer""")
    assert [(l[0], l[1], l[2], l[4], l[5]) for l in layers] == [
        ("building_candidates", "derived", "m4.building_candidates", True, "unreviewed"),
        ("source_footprints:google", "simulated", "footprints.google_open_buildings", True, "unreviewed"),
        ("source_footprints:microsoft", "simulated", "footprints.microsoft_global_ml_buildings", True, "unreviewed"),
        ("source_footprints:osm", "simulated", "footprints.osm", True, "unreviewed")]
    assert all("ARTIFICIAL TEST FIXTURE" in l[6] and "PROVISIONAL" in l[6] for l in layers)
    assert all("not verified" in l[6] for l in layers if l[0].startswith("source_footprints"))
    rel = rows(w, "SELECT source_id, source_release FROM source_release ORDER BY 1")
    assert rel == sorted((s["source_id"], str(s["source_release"])) for s in man["sources"].values())
    files = rows(w, "SELECT file_path, file_sha256 FROM source_file ORDER BY 1")
    assert files and all(inputs[p] == s for p, s in files)
    # the catalogue records what was found; nothing is cleared
    lic = rows(w, """SELECT source_id, licence_verified, internal_use, distribution_clearance, legal_review FROM data_source
                      WHERE source_id LIKE 'footprints.%' OR source_id = 'm4.building_candidates' ORDER BY 1""")
    # 2026-12-04: five rows — 0015 adds footprints.project_held (Owner decision D-1) and clears nothing either
    assert len(lic) == 5 and all(r[1:] == (False, "not_authorized", "pending_legal_review", "pending") for r in lic)
    # a correction is a new event beside the record; the record itself cannot be edited by anyone
    eng = idb.worker()
    ev = I.record_correction(eng, man["processing_run_id"], note="the acquisition date was recorded a day late", actor="test")
    eng.dispose()
    assert scalar(w, "SELECT detail->>'note' FROM m4_import_event WHERE event_uid = CAST(:e AS uuid)", e=ev).startswith("the acquisition")
    assert scalar(w, "SELECT manifest_sha256 FROM dataset_generation") == msha
    owner = idb.migration_engine()
    for sql in ("UPDATE dataset_generation SET manifest = '{}'", "UPDATE m4_run SET parameters = '{}'",
                "DELETE FROM m4_import_event", "UPDATE processing_input SET sha256 = repeat('0', 64)"):
        with owner.connect() as c, pytest.raises(DBAPIError, match="append-only"):
            c.execute(text(sql))
    owner.dispose()


def test_candidates_members_and_pair_evidence_are_queryable_by_run_and_candidate(idb, m4runs):
    rid = m4runs["manifest_a"]["processing_run_id"]
    w = idb.worker()
    amb = rows(w, """SELECT v.candidate_id, v.member_count, v.n_sources, c.review_reasons, v.identity_state, v.wsp_id
                       FROM v_candidate_identity v JOIN m4_candidate c ON c.run_no = v.run_no AND c.candidate_id = v.candidate_id
                      WHERE v.processing_run_id = :r AND v.m4_candidate_status = 'ambiguous'""", r=rid)
    assert len(amb) == 1 and amb[0][1:] == (3, 3, ["ambiguous_grouping"], "candidate", None)
    members = rows(w, """SELECT m.footprint_id, m.source_key, m.is_representative, f.source_record_key, ST_IsValid(f.geom),
                                f.geom_source_wkb IS NOT NULL
                           FROM m4_candidate_member m JOIN m4_source_footprint f USING (run_no, footprint_id)
                          WHERE m.candidate_id = :c ORDER BY 1""", c=amb[0][0])
    assert len(members) == 3 and sum(m[2] for m in members) == 1 and all(m[4] and m[5] for m in members)
    # the group is a chain, not a clique: its own pair evidence says so, and it is all there
    bands = sorted(r[0] for r in rows(w, """
        SELECT p.match_band FROM m4_match_pair p
          JOIN m4_candidate_member a ON a.run_no = p.run_no AND a.footprint_id = p.a_footprint_id
          JOIN m4_candidate_member b ON b.run_no = p.run_no AND b.footprint_id = p.b_footprint_id
         WHERE a.candidate_id = :c AND b.candidate_id = :c""", c=amb[0][0]))
    assert bands.count("likely_same") == 2 and len(bands) == 3 and bands != ["likely_same"] * 3
    # pairs that link DIFFERENT candidates (review / distinct) are kept too — not only the ones that formed groups
    cross = rows(w, """SELECT p.match_band, count(*) FROM m4_match_pair p
                         JOIN m4_candidate_member a ON a.run_no = p.run_no AND a.footprint_id = p.a_footprint_id
                         JOIN m4_candidate_member b ON b.run_no = p.run_no AND b.footprint_id = p.b_footprint_id
                        WHERE a.candidate_id <> b.candidate_id GROUP BY 1 ORDER BY 1""")
    assert dict(cross).get("review", 0) >= 1 and "likely_same" not in dict(cross)
    feat = rows(w, """SELECT iou, overlap_of_smaller, centroid_distance_m, hausdorff_m, area_ratio, rule, match_confidence, relation,
                             height_agreement FROM m4_match_pair WHERE match_band = 'likely_same' LIMIT 1""")[0]
    assert all(v is not None for v in feat[:8]) and feat[5].startswith("R1_")
    so = rows(w, "SELECT relationship, threshold_status, threshold_min_iou FROM m4_shared_origin_pair")
    assert so and all(r == ("suspected_shared_origin", "PROPOSED", 0.98) for r in so)
    # attribute conflicts and their recorded values survive
    conf = rows(w, "SELECT source_attribute_conflicts, source_attribute_values FROM m4_source_footprint WHERE cardinality(source_attribute_conflicts) > 0")
    assert conf and all(vals and json.loads(vals) for _, vals in conf)
    # rejected records are listed with their reason and raw text
    rej = rows(w, "SELECT exclusion_reason, raw_excerpt FROM m4_rejected_record")
    assert len(rej) == 15 and all(r and x for r, x in rej)


def test_every_row_reads_back_identical_to_the_m4_files(idb, m4runs, tmp_path):
    eng = idb.worker()
    rep = I.verify(eng, m4runs["manifest_a"]["processing_run_id"], run_dir=m4runs["a"], deep=True, options=QUIET, tmp_dir=tmp_path)
    eng.dispose()
    assert rep["status"] == "PASS" and rep["files"]["status"] == "PASS" and len(rep["deep"]) == 27
    assert all(d["status"] == "PASS" and d["rows_file"] == d["rows_database"] for d in rep["deep"])
    assert sum(d["rows_file"] for d in rep["deep"]) == 408
    assert scalar(idb.worker(), "SELECT count(*) FROM m4_import_event WHERE event_type = 'verified'") == 1


# ---- repeat, replay, resume ------------------------------------------------------------------------------------
def test_three_imports_of_one_run_create_no_duplicates(new_twin, m4runs):
    db = new_twin()
    first = _import(db, m4runs["a"], batch_rows=20, chunk_rows=6)      # a batch (transaction) spans several COPY chunks
    assert first["outcome"] == "completed" and sum(d["rows_inserted"] for d in first["datasets"]) == 408
    sizes = [r[0] for r in rows(db.superuser(), "SELECT rows_read FROM m4_import_batch")]
    assert max(sizes) == 24 and sum(sizes) == 408                       # 4 chunks of 6 reach the batch size of 20
    counts = table_counts(db.superuser())
    second = _import(db, m4runs["a"])
    third = _import(db, m4runs["a"], batch_rows=5)
    assert second["outcome"] == third["outcome"] == "already_complete"
    assert table_counts(db.superuser()) == counts
    # and when every row is pushed through staging again, none of them is new
    replay = _import(db, m4runs["a"], replay=True, batch_rows=13)
    assert replay["outcome"] == "replayed" and replay["replay"] == {"rows_read": 408, "rows_inserted": 0}
    assert all(d["rows_existing"] == d["rows_read"] for d in replay["datasets"])
    assert table_counts(db.superuser()) == counts
    for table, key in (("m4_run", "processing_run_id"), ("source_record", "file_no, source_locator"),
                       ("m4_candidate", "run_no, candidate_id"), ("m4_candidate_member", "run_no, footprint_id"),
                       ("m4_match_pair", "run_no, a_footprint_id, b_footprint_id"), ("dataset_generation", "external_generation_id")):
        assert scalar(db.superuser(), f"SELECT count(*) FROM (SELECT 1 FROM {table} GROUP BY {key} HAVING count(*) > 1) x") == 0


def test_interrupted_import_is_incomplete_then_resumes_to_the_same_result(new_twin, m4runs, tmp_path):
    db = new_twin()
    seen = []

    def crash(point, ctx):
        seen.append((point, ctx["dataset"]))
        if point == "before_commit" and ctx["dataset"] == "building_candidates" and ctx["batch_no"] == 1:
            raise KeyboardInterrupt("simulated crash inside a batch transaction")
    with pytest.raises(KeyboardInterrupt):
        _import(db, m4runs["a"], batch_rows=10, fault=crash)
    sup = db.superuser()
    assert rows(sup, "SELECT status FROM v_m4_import_status") == [("incomplete",)]
    # the failed batch left nothing behind: exactly the checkpointed rows are stored, staging is empty
    stored = scalar(sup, "SELECT count(*) FROM m4_candidate")
    assert 0 < stored < 37 and stored == scalar(
        sup, "SELECT sum(rows_read) FROM m4_import_batch b JOIN m4_import_dataset d USING (import_uid, path) "
             "WHERE d.dataset = 'building_candidates'")
    assert scalar(sup, "SELECT count(*) FROM m4_candidate_member") == 0
    assert table_counts(sup, STAGING_TABLES) == {t: 0 for t in STAGING_TABLES}
    # an incomplete import is not usable evidence: the database refuses to admit from it, whatever the policy
    from PE.twin.identity import admission as A
    from .identity_support import add_policy
    add_policy(db)
    cid = scalar(sup, "SELECT candidate_id FROM m4_candidate WHERE candidate_status = 'single_source' AND NOT review_required LIMIT 1")
    eng = db.worker()
    with pytest.raises(A.AdmissionRefused, match="is not complete"):
        A.admit(eng, processing_run_id=m4runs["manifest_a"]["processing_run_id"], candidate_id=cid, policy_id="test.single-source",
                policy_version=1, idempotency_key="incomplete-import-1", actor="test", reason="must be refused")
    eng.dispose()
    assert table_counts(sup, IDENTITY_TABLES) == {t: 0 for t in IDENTITY_TABLES}
    # the same command continues after the last checkpoint
    rep = _import(db, m4runs["a"], batch_rows=10)
    assert rep["resumed"] and rep["outcome"] == "completed" and rep["status"] == "PASS"
    cand = [d for d in rep["datasets"] if d["dataset"] == "building_candidates"]
    assert sum(d["rows_already_checkpointed"] for d in cand) == stored and sum(d["rows_existing"] for d in rep["datasets"]) == 0
    assert sum(d["rows_read"] + d["rows_already_checkpointed"] for d in rep["datasets"]) == 408
    assert [e[0] for e in rows(sup, "SELECT event_type FROM m4_import_event ORDER BY at")] == ["started", "resumed", "completed"]
    eng = db.worker()
    deep = I.verify(eng, m4runs["manifest_a"]["processing_run_id"], run_dir=m4runs["a"], deep=True, options=QUIET, tmp_dir=tmp_path)
    eng.dispose()
    assert deep["status"] == "PASS"


def test_interruption_between_batches_and_a_changed_batch_size_still_resume(new_twin, m4runs):
    db = new_twin()

    def crash(point, ctx):
        if point == "after_commit" and ctx["dataset"] == "match_pairs":
            raise RuntimeError("simulated loss of the importer process")
    with pytest.raises(RuntimeError, match="simulated loss"):
        _import(db, m4runs["a"], batch_rows=6, fault=crash)
    assert rows(db.superuser(), "SELECT status FROM v_m4_import_status") == [("incomplete",)]
    rep = _import(db, m4runs["a"], batch_rows=1000)            # another batch size: checkpoints are row ranges
    assert rep["outcome"] == "completed" and scalar(db.superuser(), "SELECT count(*) FROM m4_match_pair") == 17
    assert scalar(db.superuser(), "SELECT (reconciliation->>'status') FROM m4_import") == "PASS"


def test_a_concurrent_import_of_the_same_run_is_refused(new_twin, m4runs):
    db = new_twin()
    holder = db.worker().connect()
    holder.execute(text("SELECT pg_advisory_lock(hashtextextended(:k, 0))"), {"k": "twin.m4.import:" + m4runs["manifest_a"]["processing_run_id"]})
    try:
        with pytest.raises(I.Refused, match="another import"):
            _import(db, m4runs["a"])
    finally:
        holder.close()
    assert scalar(db.superuser(), "SELECT count(*) FROM dataset_generation") == 0


# ---- refusals: a changed run is never mistaken for a repeat ---------------------------------------------------
def _copy_run(src, dst):
    shutil.copytree(src, dst)
    return dst


def test_changed_manifest_tampered_file_and_unknown_dataset_are_refused(idb, m4runs, tmp_path):
    before = table_counts(idb.superuser())
    # the same execution id with another manifest
    a = _copy_run(m4runs["a"], tmp_path / "changed-manifest")
    man = json.loads((a / "run-manifest.json").read_text())
    man["parameters"]["match_iou"] = 0.4
    (a / "run-manifest.json").write_text(json.dumps(man))
    with pytest.raises(I.Refused, match="already registered with another manifest"):
        _import(idb, a)
    # a data file that is not the one the manifest describes
    b = _copy_run(m4runs["a"], tmp_path / "tampered")
    f = b / "inventory/candidate_members/county=nairobi.parquet"
    f.write_bytes(f.read_bytes() + b"x")
    with pytest.raises(I.Refused, match="does not match its manifest"):
        _import(idb, b)
    # a dataset this importer does not know is refused, not skipped
    c = _copy_run(m4runs["a"], tmp_path / "unknown")
    man = json.loads((c / "run-manifest.json").read_text())
    man["outputs"].append({**man["outputs"][0], "dataset": "new_dataset", "path": "inventory/new.parquet"})
    (c / "run-manifest.json").write_text(json.dumps(man))
    with pytest.raises(I.Refused, match="not known to this importer"):
        _import(idb, c)
    # an incomplete M4 run, an unsupported schema, and a run whose class is not stated
    for edit, msg in ((lambda m: m.update(status="failed"), "not complete"), (lambda m: m.update(schema="pe-m4-inventory/3"), "not supported")):
        d = _copy_run(m4runs["a"], tmp_path / f"bad-{msg.split()[1]}")
        man = json.loads((d / "run-manifest.json").read_text())
        edit(man)
        (d / "run-manifest.json").write_text(json.dumps(man))
        with pytest.raises(I.Refused, match=msg):
            _import(idb, d)
    with pytest.raises(I.Refused, match="state what the run is"):
        _import(idb, m4runs["a"], cls=None)
    with pytest.raises(I.Refused, match="recorded as artificial_test_fixture"):
        _import(idb, m4runs["a"], cls="real_data")              # a fixture never becomes real evidence
    assert table_counts(idb.superuser()) == before


def test_a_batch_that_fails_validation_is_not_stored_and_is_reported_with_counts(new_twin, m4runs, tmp_path):
    """A run whose member file names a candidate that is not in the candidate file (consistent checksums, so the
    file gate passes): the batch is refused in staging with the number of offending rows, nothing of it is
    stored, nothing is dropped silently, and the import stays incomplete."""
    bad = _copy_run(m4runs["a"], tmp_path / "inconsistent")
    con = I.open_duck("512MB", 1)
    f = bad / "inventory/building_candidates/county=nairobi.parquet"
    victim, members = con.execute(f"""SELECT c.candidate_id, c.member_count FROM read_parquet('{f}') c
                                       WHERE c.member_count = 3 ORDER BY 1 LIMIT 1""").fetchone()
    con.execute(f"""COPY (SELECT * EXCLUDE (geometry), geometry::GEOMETRY('EPSG:4326') AS geometry FROM read_parquet('{f}')
                          WHERE candidate_id <> '{victim}') TO '{f}.new' (FORMAT parquet)""")
    con.close()
    (bad / "inventory/building_candidates/county=nairobi.parquet.new").replace(f)
    man = json.loads((bad / "run-manifest.json").read_text())
    for o in man["outputs"]:
        if o["path"] == "inventory/building_candidates/county=nairobi.parquet":
            o.update(rows=o["rows"] - 1, bytes=f.stat().st_size, sha256=I.sha256_file(f))
    (bad / "run-manifest.json").write_text(json.dumps(man))
    db = new_twin()
    with pytest.raises(I.ImportFailed, match=f"{members} member of a candidate that was not imported") as exc:
        _import(db, bad)
    assert "candidate_members/county=nairobi.parquet batch 0" in str(exc.value) and "was not stored" in str(exc.value)
    sup = db.superuser()
    assert rows(sup, "SELECT status FROM v_m4_import_status") == [("incomplete",)]
    assert scalar(sup, "SELECT count(*) FROM m4_candidate") == 36
    assert scalar(sup, "SELECT count(*) FROM m4_candidate_member WHERE county_key = 'nairobi'") == 0
    assert table_counts(sup, STAGING_TABLES) == {t: 0 for t in STAGING_TABLES}
    with pytest.raises(I.ImportFailed, match="member of a candidate that was not imported"):
        _import(db, bad)                                           # running it again does not get past the defect either
    assert rows(sup, "SELECT status FROM v_m4_import_status") == [("incomplete",)]


def test_another_execution_of_the_same_run_is_recorded_only_when_it_is_identical(idb, m4runs, tmp_path):
    before = table_counts(idb.superuser())
    twin_exec = _copy_run(m4runs["a"], tmp_path / "second-execution")
    man = json.loads((twin_exec / "run-manifest.json").read_text())
    man["execution_id"] = man["processing_run_id"] + "-20990101T000000Z"
    (twin_exec / "run-manifest.json").write_text(json.dumps(man))
    rep = _import(idb, twin_exec)
    assert rep["outcome"] == "equivalent_execution_recorded" and rep["import_kind"] == "equivalent_execution"
    after = table_counts(idb.superuser())
    changed = {k: (before[k], after[k]) for k in before if before[k] != after[k]}
    assert set(changed) == {"m4_import", "dataset_generation", "processing_run", "processing_input"}   # no evidence row
    assert rows(idb.superuser(), "SELECT import_kind, status FROM v_m4_import_status ORDER BY started_at") == [
        ("evidence_load", "complete"), ("equivalent_execution", "complete")]
    assert _import(idb, twin_exec)["outcome"] == "equivalent_execution_recorded"            # and repeating it adds nothing
    assert table_counts(idb.superuser()) == after
    # an execution that claims the same run id with other content is refused — and the refusal is on record
    other = _copy_run(m4runs["a"], tmp_path / "third-execution")
    man = json.loads((other / "run-manifest.json").read_text())
    man["execution_id"] = man["processing_run_id"] + "-20990202T000000Z"
    man["outputs"][0]["content_digest"] = "xor-md5-lower64:1"
    (other / "run-manifest.json").write_text(json.dumps(man))
    with pytest.raises(I.Refused, match="not an equivalent execution"):
        _import(idb, other)
    assert table_counts(idb.superuser()) == after
    assert scalar(idb.superuser(), "SELECT count(*) FROM publication_event WHERE action = 'refused' AND source_system = 'm4_inventory'") == 1


def test_a_second_run_is_a_distinct_run_sharing_the_same_source_records(idb, m4runs):
    a, b = m4runs["manifest_a"]["processing_run_id"], m4runs["manifest_b"]["processing_run_id"]
    assert a != b
    records = scalar(idb.superuser(), "SELECT count(*) FROM source_record")
    rep = _import(idb, m4runs["b"])
    assert rep["outcome"] == "completed"
    sup = idb.superuser()
    assert scalar(sup, "SELECT count(*) FROM source_record") == records              # the same occurrences: no second copy
    assert rep["reconciliation"]["source_records_first_stored_by_this_run"] == 0
    assert sorted(r[0] for r in rows(sup, "SELECT processing_run_id FROM m4_run")) == sorted([a, b])
    assert scalar(sup, "SELECT count(*) FROM m4_source_occurrence") == 2 * records
    # candidate ids are scoped to their run: none of B's ids exists in A
    assert scalar(sup, """SELECT count(*) FROM m4_candidate x JOIN m4_candidate y ON y.candidate_id = x.candidate_id
                           WHERE x.run_no <> y.run_no""") == 0
    with idb.worker().connect() as c:
        cont = measure.run_continuity(c, a, b)
    assert cont["source_record_key_stability"]["fraction"] == 1.0
    assert cont["footprint_content_continuity"]["fraction"] == 1.0
    assert 0 < cont["candidate_continuity"]["fraction"] < 1.0                        # another parameter, other groups
    assert cont["canonical_wsp_id_stability"]["status"] == "NOT_VERIFIED"


# ---- measurement scaffolding -----------------------------------------------------------------------------------
def test_match_quality_is_not_verified_without_an_independent_reference(idb, m4runs):
    rid = m4runs["manifest_a"]["processing_run_id"]
    with idb.worker().connect() as c:
        none = measure.match_quality(c, "no.such.set")
    assert none["status"] == "NOT_VERIFIED" and none["targets_status"].startswith("PROPOSED")
    w = idb.worker()
    with w.begin() as c:
        c.execute(text("""INSERT INTO match_label_set (label_set_id, run_no, reference_class, description)
                          SELECT 'test.labels', run_no, 'artificial_test_fixture', 'hand labels on the artificial fixture' FROM m4_run
                           WHERE processing_run_id = :r"""), {"r": rid})
        # label every evaluated pair of Nairobi: 'same' for all likely_same but one, 'different' otherwise
        c.execute(text("""
            INSERT INTO match_label (label_set_id, run_no, a_footprint_id, b_footprint_id, pair_id, county_key, label, labelled_by, evidence_ref)
            SELECT 'test.labels', run_no, least(a_footprint_id, b_footprint_id), greatest(a_footprint_id, b_footprint_id), pair_id,
                   county_key, CASE WHEN match_band = 'likely_same' AND k > 1 THEN 'same' WHEN match_band = 'review' AND k = 1 THEN 'same'
                                    ELSE 'different' END, 'test', 'artificial'
              FROM (SELECT p.*, row_number() OVER (PARTITION BY match_band ORDER BY pair_id) AS k FROM m4_match_pair p
                     WHERE county_key = 'nairobi') p"""))
    with w.connect() as c:
        q = measure.match_quality(c, "test.labels")
    nai = next(x for x in q["counties"] if x["county_key"] == "nairobi")
    n_same_band = scalar(w, "SELECT count(*) FROM m4_match_pair WHERE county_key = 'nairobi' AND match_band = 'likely_same'")
    assert nai["labelled_pairs"] == 15 and nai["auto_band_pairs"] == n_same_band
    assert nai["auto_merge_precision"] == pytest.approx((n_same_band - 1) / n_same_band)
    assert nai["match_recall"] == pytest.approx((n_same_band - 1) / n_same_band)             # one 'same' sits in the review band
    # measured, yet never a verdict: artificial labels, far below 500 pairs per county
    assert q["status"] == "NOT_VERIFIED" and all(x["status"] == "NOT_VERIFIED" for x in q["counties"])
    with w.connect() as c, pytest.raises(DBAPIError, match="permission denied"):
        c.execute(text("UPDATE match_label SET label = 'same'"))


# ---- sample runs -----------------------------------------------------------------------------------------------
def test_sample_of_a_run_is_deterministic_closed_and_never_passes_for_the_inventory(new_twin, m4runs, tmp_path):
    from PE.twin.identity.sample import build_sample
    kw = dict(candidates=8, min_per_stratum=1, excluded_per_source=1, outside_per_source=1, memory_limit="512MB", threads=1,
              log=lambda m: None)
    s1 = build_sample(m4runs["a"], tmp_path / "s1", **kw)
    s2 = build_sample(m4runs["a"], tmp_path / "s2", **kw)
    m1 = json.loads((tmp_path / "s1/run-manifest.json").read_text())
    m2 = json.loads((tmp_path / "s2/run-manifest.json").read_text())
    assert s1["processing_run_id"] == s2["processing_run_id"] and K.PROCESSING_RUN_ID_RE.match(s1["processing_run_id"])
    assert [(o["path"], o["rows"], o["content_digest"]) for o in m1["outputs"]] == \
           [(o["path"], o["rows"], o["content_digest"]) for o in m2["outputs"]]
    assert s1["strata_without_core_candidate"] == 0 and s1["core_candidates"] >= 8
    assert build_sample(m4runs["a"], tmp_path / "s3", seed="other", **kw)["processing_run_id"] != s1["processing_run_id"]
    with pytest.raises(I.Refused, match="not empty"):
        build_sample(m4runs["a"], tmp_path / "s1", **kw)
    db = new_twin()
    rep = _import(db, tmp_path / "s1", cls=None)                                   # a sample states its own class
    assert rep["status"] == "PASS" and rep["evidence_class"] == "real_data_sample"
    assert rep["reconciliation"]["m4_source_accounting"]["status"] == "NOT_APPLICABLE"
    run = rows(db.superuser(), "SELECT processing_run_id, evidence_class, subset_of FROM m4_run")
    assert run == [(s1["processing_run_id"], "real_data_sample", m4runs["manifest_a"]["processing_run_id"])]
    assert scalar(db.superuser(), "SELECT count(*) FROM m4_candidate") == s1["candidates"]
    assert scalar(db.superuser(), "SELECT count(*) FROM m4_match_pair") == s1["pairs"] >= s1["pairs_touching_core"]
    with pytest.raises(I.Refused, match="real_data_sample"):
        _import(db, tmp_path / "s1", cls="real_data")
    # the full run is another run: importing it afterwards is not confused with the sample
    full = _import(db, m4runs["a"])
    assert full["outcome"] == "completed" and scalar(db.superuser(), "SELECT count(*) FROM m4_run") == 2
    # a production policy cannot admit anything of a sample (database rule)
    from PE.twin.identity import admission as A
    from .identity_support import add_policy
    add_policy(db, "prod.single-source", scope="production")
    cid = scalar(db.superuser(), """SELECT candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no) WHERE r.evidence_class = 'real_data_sample'
                                    AND c.candidate_status = 'single_source' AND NOT c.review_required LIMIT 1""")
    eng = db.worker()
    with pytest.raises(A.AdmissionRefused, match="production policy cannot admit candidates of a real_data_sample run"):
        A.admit(eng, processing_run_id=s1["processing_run_id"], candidate_id=cid, policy_id="prod.single-source", policy_version=1,
                idempotency_key="sample-admission-1", actor="test", reason="must be refused")
    eng.dispose()


# ---- command line ----------------------------------------------------------------------------------------------
def test_command_line_import_status_verify_and_inspection(new_twin, m4runs, monkeypatch, capsys):
    db = new_twin()
    monkeypatch.setenv("TWIN_DATABASE_URL", db.url("twin_worker"))
    rid = m4runs["manifest_a"]["processing_run_id"]
    assert cli(["import", str(m4runs["a"])]) == 1                                     # the evidence class must be stated
    assert "state what the run is" in capsys.readouterr().err
    assert cli(["import", str(m4runs["a"]), "--evidence-class", FIXTURE, "--batch-rows", "20"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["outcome"] == "completed" and out["reconciliation"]["status"] == "PASS"
    assert cli(["status"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["status"] == "complete"
    assert cli(["verify", rid, "--run-dir", str(m4runs["a"]), "--deep"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "PASS"
    assert cli(["outcomes"]) == 0
    assert json.loads(capsys.readouterr().out) == [{"processing_run_id": rid, "evidence_class": FIXTURE, "candidates": 37,
                                                    "admitted": 0, "rejected": 0, "unresolved": 0, "candidate_level_only": 37}]
    cid = scalar(db.superuser(), "SELECT candidate_id FROM m4_candidate WHERE candidate_status = 'single_source' AND NOT review_required LIMIT 1")
    assert cli(["show", "--run", rid, "--candidate", cid]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["candidate"]["identity_state"] == "candidate" and shown["admission"] is None and len(shown["members"]) == 1
    # no policy is installed: admission is refused by the database, and nothing is created
    assert cli(["admit", "--run", rid, "--candidate", cid, "--policy", "none/1", "--idempotency-key", "cli-test-0001",
                "--actor", "test", "--reason", "no policy exists"]) == 1
    assert "no admission policy" in capsys.readouterr().err
    assert scalar(db.superuser(), "SELECT count(*) FROM asset") == 0
    monkeypatch.delenv("TWIN_DATABASE_URL")
    monkeypatch.setenv("DATABASE_URL", db.url("twin_worker"))                         # never a fallback to another service's URL
    assert cli(["status"]) == 2
    assert "TWIN_DATABASE_URL is not set" in capsys.readouterr().err
