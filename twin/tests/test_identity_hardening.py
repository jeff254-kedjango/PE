"""M5.1b — hardening of the identity foundation: canonical ULIDs, source-record keys across releases and files, the
importer as a REAL child process killed with SIGKILL, the checkpoint chain, the seal on completed evidence, complete
accounting, races between different requests, source-record cross-references, role permissions on the new objects.

Real PostgreSQL + PostGIS (disposable clusters). Every run is built by the M4 pipeline from the ARTIFICIAL fixture
and imported as `artificial_test_fixture`; every policy is an explicit TEST policy. Nothing here is real data, an
owner policy, a threshold or a validation result.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import schema_check
from PE.twin.identity import IMPORTER_VERSION
from PE.twin.identity import admission as A
from PE.twin.identity import importer as I
from PE.twin.identity import keys as K
from PE.twin.identity import lifecycle as L
from PE.twin.identity import measure
from PE.twin.identity.preflight import preflight
from PE.twin.inventory.config import Params

from .identity_support import (CLEAN_SINGLE, IDENTITY_TABLES, STAGING_TABLES, ChildExitedEarly, ImporterProcess, add_policy,  # noqa: F401
                               build_bulk_run, build_m4_run, idb, m4runs, package_alias, pick, rows, scalar, table_counts, template,
                               wait_for_backends_gone, wait_for_checkpoints)

FIXTURE = "artificial_test_fixture"
POLICY = ("test.single-source", 1)
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
# Target table of each loaded dataset (one checkpointed file row = one stored row of this table).
TARGET = {"source_occurrences": "m4_source_occurrence", "source_footprints": "m4_source_footprint",
          "rejected_records": "m4_rejected_record", "building_candidates": "m4_candidate", "candidate_members": "m4_candidate_member",
          "match_pairs": "m4_match_pair", "shared_origin_pairs": "m4_shared_origin_pair", "coverage_flags": "m4_coverage_flag"}


def _import(db, run_dir, cls=FIXTURE, **kw):
    eng = db.worker()
    try:
        return I.import_run(eng, run_dir, evidence_class=cls, options=I.Options(log=lambda m: None, **kw))
    finally:
        eng.dispose()


def _refused(engine, sql: str, match: str, **params) -> None:
    with pytest.raises(DBAPIError, match=match):
        with engine.begin() as c:
            c.execute(text(sql), params)


# ---- identifiers -------------------------------------------------------------------------------------------------
def _independent_decode(ulid: str) -> int:
    """The 130-bit value of 26 Crockford characters, by another route than keys.decode_ulid: the alphabet is
    translated to the one Python's int() reads in base 32."""
    return int(ulid.translate(str.maketrans(CROCKFORD, "0123456789abcdefghijklmnopqrstuv")), 32)


def test_ulid_encoding_is_deterministic_and_only_canonical_text_is_accepted():
    ms, rnd = 1_795_824_000_123, bytes(range(10))
    ulid = K.encode_ulid(ms, rnd)
    assert ulid == K.encode_ulid(ms, rnd) and len(ulid) == 26                       # one value, one text
    assert K.decode_ulid(ulid) == (ms, rnd)
    assert _independent_decode(ulid) == (ms << 80) | int.from_bytes(rnd, "big")
    assert K.ulid_timestamp_ms(f"wsp:building:{ulid}") == ms == K.parse_wsp_id(f"wsp:building:{ulid}")["timestamp_ms"]
    # the extremes of the 128-bit range
    assert K.encode_ulid(0, bytes(10)) == "0" * 26
    top = K.encode_ulid(K.ULID_MAX_TIMESTAMP_MS, b"\xff" * 10)
    assert top == "7" + "Z" * 25 and K.decode_ulid(top) == (K.ULID_MAX_TIMESTAMP_MS, b"\xff" * 10)
    # lexicographic order is time order (what makes a ULID sortable)
    assert K.encode_ulid(1000, b"\xff" * 10) < K.encode_ulid(1001, bytes(10))
    for bad_ms, bad_rnd in ((-1, bytes(10)), (K.ULID_MAX_TIMESTAMP_MS + 1, bytes(10)), (0, bytes(9)), (0, bytes(11))):
        with pytest.raises(ValueError):
            K.encode_ulid(bad_ms, bad_rnd)
    # not canonical: more than 128 bits, a wrong length, the excluded letters, lower case, a foreign prefix or kind
    for bad in ("8" + "0" * 25, "Z" * 26, "0" * 25, "0" * 27, "0" * 25 + "I", "0" * 25 + "L", "0" * 25 + "O", "0" * 25 + "U",
                ulid.lower()):
        with pytest.raises(ValueError):
            K.decode_ulid(bad)
        assert not K.is_canonical_wsp_id(f"wsp:building:{bad}")
    assert K.is_canonical_wsp_id(f"wsp:building:{ulid}") and K.is_canonical_wsp_id(f"wsp:dam_reservoir:{ulid}")
    for bad in (f"WSP:building:{ulid}", f"wsp:Building:{ulid}", f"wsp::{ulid}", f"wsp:building:{ulid} ", f"srk1:{ulid}", "", None):
        assert not K.is_canonical_wsp_id(bad)


def test_minted_identifiers_are_canonical_ulids_stamped_with_the_server_clock(twin):
    with twin.worker().connect() as c:
        before = c.execute(text("SELECT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint")).scalar()
        ids = [r[0] for r in c.execute(text("SELECT twin_mint_wsp_id('building') FROM generate_series(1, 3000)"))]
        after = c.execute(text("SELECT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint")).scalar()
    assert len(set(ids)) == 3000
    stamps = []
    for w in ids:
        parsed = K.parse_wsp_id(w)                                       # canonical: 26 characters, first one 0–7
        assert parsed["kind"] == "building"
        ms, rnd = K.decode_ulid(parsed["ulid"])
        assert K.encode_ulid(ms, rnd) == parsed["ulid"]                  # the database's text IS the canonical encoding
        assert _independent_decode(parsed["ulid"]) >> 80 == ms
        stamps.append(ms)
    assert before <= min(stamps) and max(stamps) <= after                # the timestamp is the server's clock, nothing else
    assert stamps == sorted(stamps)                                       # minted in time order
    # the random part is not a counter and not constant: 3000 identifiers, 3000 different random parts
    assert len({K.decode_ulid(K.parse_wsp_id(w)["ulid"])[1] for w in ids}) == 3000


def test_an_identity_that_is_not_simulated_must_be_a_canonical_ulid(twin):
    w = twin.worker()
    oversize = "wsp:parcel:" + "Z" * 26                                   # passes the 0002 format rule; is not a 128-bit value
    _refused(w, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'parcel', 'external_reference')",
             "asset_wsp_id_canonical_ulid", w=oversize)
    _refused(w, "INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'parcel', 'field_observation')",
             "asset_wsp_id_canonical_ulid", w="wsp:parcel:8" + "0" * 25)
    with w.begin() as c:                                                  # canonical: accepted (another kind than building)
        # (a facility: since 0009 a parcel that is not simulated also needs its registration — M5.2 gave parcels,
        #  building parts and dwellings their admission basis, tests/test_property_hierarchy.py; the ULID rule
        #  tested here is the same for every kind)
        # (a natural unit, no longer a facility: since 0026 — M10 infrastructure — a road segment, bridge, dam /
        #  reservoir, utility asset or facility exists only with its register row and sensitivity class,
        #  tests/test_infrastructure_database.py; the ULID rule tested here is unchanged and the same for every kind)
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'natural_unit', 'external_reference')"),
                  {"w": "wsp:natural_unit:7" + "Z" * 25})
        # simulated assets (fixtures, never a real building) keep the 0002 rule only — unchanged behaviour
        c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'parcel', 'simulated')"), {"w": oversize})
    assert scalar(twin.superuser(), "SELECT count(*) FROM wsp_identity_ledger") == 2


def test_source_record_keys_separate_releases_files_locators_content_and_sources(twin):
    sha_a, sha_b, rec = "a" * 64, "b" * 64, "c" * 64
    base = ("footprints.google_open_buildings", "v3", sha_a, "csv_data_row:17", rec)
    variants = {
        "another release, the same file": ("footprints.google_open_buildings", "v4", sha_a, "csv_data_row:17", rec),
        "another file, the same locator": ("footprints.google_open_buildings", "v3", sha_b, "csv_data_row:17", rec),
        "another locator in the same file": ("footprints.google_open_buildings", "v3", sha_a, "csv_data_row:18", rec),
        "changed content at the same locator": ("footprints.google_open_buildings", "v3", sha_a, "csv_data_row:17", "d" * 64),
        "another source, everything else equal": ("footprints.microsoft_global_ml_buildings", "v3", sha_a, "csv_data_row:17", rec),
        "an OSM way": ("footprints.osm", "extract-2026-11-23T21:21:17Z", sha_a, "osm_element:way/5", None),
        "an OSM relation with the same number": ("footprints.osm", "extract-2026-11-23T21:21:17Z", sha_a, "osm_element:relation/5", None),
        "the same OSM way in the next extract": ("footprints.osm", "extract-2026-11-24T21:21:17Z", sha_a, "osm_element:way/5", None),
    }
    keys = {"base": K.source_record_key(*base), **{name: K.source_record_key(*v) for name, v in variants.items()}}
    assert len(set(keys.values())) == len(keys), keys                    # every difference gives another key
    assert K.source_record_key(*base) == keys["base"]                     # and the same record always the same key
    assert all(K.SOURCE_RECORD_KEY_RE.match(k) for k in keys.values())
    with twin.worker().connect() as c:                                    # the database computes exactly the same keys
        for name, v in {"base": base, **variants}.items():
            got = c.execute(text("SELECT twin_source_record_key(:a, :b, :c, :d, :e)"),
                            dict(zip("abcde", v))).scalar()
            assert got == keys[name], name
    # a component that could blur the boundary between two hashed values is refused before anything is read
    man = {"sources": {"google": {"source_id": "footprints.google_open_buildings", "source_release": "v3\nx"}}}
    with pytest.raises(I.Refused, match="control character"):
        I.check_key_components(man)
    I.check_key_components({"sources": {"google": {"source_id": "footprints.google_open_buildings", "source_release": "v3"}}})


def test_identical_locators_in_different_files_and_sources_are_different_records(idb):
    sup = idb.superuser()
    shared = rows(sup, """SELECT r.source_locator, count(*), count(DISTINCT r.source_record_key), count(DISTINCT r.file_no)
                            FROM source_record r GROUP BY 1 HAVING count(DISTINCT r.file_no) > 1 ORDER BY 1""")
    assert shared, "the fixture has the same locator (row 1, line 1) in several files"
    assert all(n == keys == files for _loc, n, keys, files in shared)     # one record per (file, locator), never one per locator
    assert {loc.split(":")[0] for loc, *_ in shared} >= {"csv_data_row", "geojsonl_line"}
    # an OSM record is addressed by its typed element; the bare number is never a key and never an identity
    osm = rows(sup, """SELECT r.source_locator, r.source_native_id FROM source_record r JOIN source_file f USING (file_no)
                        WHERE f.locator_kind = 'osm_element'""")
    assert osm and all(loc == "osm_element:" + native and native.split("/")[0] in ("way", "relation") for loc, native in osm)
    assert scalar(sup, "SELECT count(*) FROM source_record") == scalar(sup, "SELECT count(DISTINCT (file_no, source_locator)) FROM source_record")


# ---- a new release with an unchanged file (M5.1a could not import it) ----------------------------------------------
@pytest.fixture(scope="module")
def run_new_release(m4runs, tmp_path_factory):
    """The acquisition of run A again, byte for byte, under a NEW Microsoft release date: the same tile files (the
    same SHA-256), another release. Built by the M4 pipeline — with another matching parameter, because M4's
    processing_run_id does not hash the release label: the same parameters would give run A's id, and the importer
    then (correctly) refuses the run as a non-identical execution of run A."""
    base = tmp_path_factory.mktemp("m5-release")
    raw = base / "raw"
    shutil.copytree(m4runs["raw"], raw)
    shutil.copy(m4runs["base"] / "raw-crosscheck.geojson", base / "raw-crosscheck.geojson")
    man = raw / "m4-acquisition-manifest.json"
    doc = json.loads(man.read_text())
    changed = 0
    for f in doc["files"]:
        if f["source"] == "microsoft":
            assert "/2026-11-12/" in f["source_url"]
            f["source_url"] = f["source_url"].replace("/2026-11-12/", "/2026-12-24/")
            changed += 1
    assert changed >= 2
    man.write_text(json.dumps(doc, indent=2))
    run_dir, _, _ = build_m4_run(base, raw=raw, info={"crosscheck": base / "raw-crosscheck.geojson"},
                                 params=Params(match_centroid_m=1.0))
    return {"run": run_dir, "manifest": json.loads((run_dir / "run-manifest.json").read_text())}


def test_a_new_release_with_unchanged_files_is_imported_under_its_own_keys(idb, m4runs, run_new_release):
    a, c = m4runs["manifest_a"], run_new_release["manifest"]
    assert c["processing_run_id"] != a["processing_run_id"]
    assert a["sources"]["microsoft"]["source_release"] == "2026-11-12" and c["sources"]["microsoft"]["source_release"] == "2026-12-24"
    sup = idb.superuser()
    ms = "footprints.microsoft_global_ml_buildings"
    per_source = dict(rows(sup, """SELECT sr.source_id, count(*) FROM source_record r JOIN source_file f USING (file_no)
                                    JOIN source_release sr USING (release_no) GROUP BY 1"""))
    files_before = rows(sup, "SELECT file_sha256 FROM source_file f JOIN source_release sr USING (release_no) WHERE sr.source_id = :s", s=ms)
    rep = _import(idb, run_new_release["run"])
    assert rep["outcome"] == "completed" and rep["status"] == "PASS"
    assert sum(d["rows_existing"] for d in rep["datasets"]) == 0
    after = dict(rows(sup, """SELECT sr.source_id, count(*) FROM source_record r JOIN source_file f USING (file_no)
                               JOIN source_release sr USING (release_no) GROUP BY 1"""))
    # Microsoft: the same files under another release are other occurrences — stored once more, under other keys
    assert after[ms] == 2 * per_source[ms]
    # Google and OSM: the same release and files — the records are shared, not stored again
    assert {k: v for k, v in after.items() if k != ms} == {k: v for k, v in per_source.items() if k != ms}
    assert rep["reconciliation"]["source_records_first_stored_by_this_run"] == per_source[ms]
    # the unchanged files are registered once per release, with the same SHA-256
    files_after = rows(sup, """SELECT sr.source_release, f.file_sha256 FROM source_file f JOIN source_release sr USING (release_no)
                                WHERE sr.source_id = :s ORDER BY 1, 2""", s=ms)
    assert sorted({r for r, _ in files_after}) == ["2026-11-12", "2026-12-24"]
    assert sorted(s for r, s in files_after if r == "2026-12-24") == sorted(s[0] for s in files_before)
    # every occurrence of the new run is stored exactly once and belongs to the release of ITS manifest
    run_no = scalar(sup, "SELECT run_no FROM m4_run WHERE processing_run_id = :r", r=c["processing_run_id"])
    expected = sum(o["rows"] for o in c["outputs"] if o["dataset"] == "source_occurrences")
    assert scalar(sup, "SELECT count(*) FROM m4_source_occurrence WHERE run_no = :n", n=run_no) == expected
    assert scalar(sup, """SELECT count(*) FROM m4_source_occurrence o JOIN source_record r USING (source_record_key)
                           JOIN source_file f USING (file_no) JOIN source_release sr USING (release_no)
                          WHERE o.run_no = :n AND sr.source_id = :s AND sr.source_release <> '2026-12-24'""", n=run_no, s=ms) == 0
    assert all(v == 0 for v in rep["reconciliation"]["integrity"].values())
    with idb.worker().connect() as conn:
        cont = measure.run_continuity(conn, a["processing_run_id"], c["processing_run_id"])
    frac = cont["source_record_key_stability"]["fraction"]
    assert 0 < frac < 1                                                    # Google and OSM keys are stable, Microsoft's changed
    assert cont["footprint_content_continuity"]["fraction"] == 1.0         # … while the content of every footprint is the same
    assert cont["canonical_wsp_id_stability"]["status"] == "NOT_VERIFIED"  # nothing here measures identity stability
    # and importing the new run again changes nothing
    counts = table_counts(sup)
    assert _import(idb, run_new_release["run"])["outcome"] == "already_complete"
    assert table_counts(sup) == counts


# ---- the importer as a child process, killed -------------------------------------------------------------------------
@pytest.fixture(scope="module")
def bulk_run(tmp_path_factory):
    """An artificial run large enough to be interrupted between batches: ~2 500 candidates, hundreds of batches of 100."""
    run_dir = build_bulk_run(tmp_path_factory.mktemp("m5-bulk"), 2500)
    return {"run": run_dir, "manifest": json.loads((run_dir / "run-manifest.json").read_text())}


def _stored_equals_checkpointed(sup) -> dict:
    """Per dataset: rows the checkpoints account for, and rows in the final table. They must be equal."""
    out = {}
    for name, n in rows(sup, """SELECT d.dataset, coalesce(sum(b.rows_inserted), 0)::bigint FROM m4_import_dataset d
                                  LEFT JOIN m4_import_batch b USING (import_uid, path) WHERE d.disposition = 'load' GROUP BY 1"""):
        if name in TARGET:
            out[name] = (int(n), scalar(sup, f"SELECT count(*) FROM {TARGET[name]}"))
    diag = scalar(sup, """SELECT coalesce(sum(b.rows_inserted), 0) FROM m4_import_dataset d JOIN m4_import_batch b USING (import_uid, path)
                           WHERE d.dataset NOT IN :t""".replace(":t", "(" + ", ".join(f"'{t}'" for t in TARGET) + ")"))
    out["diagnostics"] = (int(diag), scalar(sup, "SELECT count(*) FROM m4_diagnostic_record"))
    return out


def test_importer_process_killed_with_sigkill_resumes_reconciles_and_repeats_without_duplicates(new_twin, bulk_run, tmp_path):
    db = new_twin()
    sup = db.superuser()
    man = bulk_run["manifest"]
    rid = man["processing_run_id"]
    expected = {o["path"]: o["rows"] for o in man["outputs"] if o["dataset"] != "county_boundaries"}
    args = ("--evidence-class", FIXTURE, "--batch-rows", "100", "--chunk-rows", "50")
    assert "PE" not in {p.name for p in Path(__file__).resolve().parents[2].parent.iterdir() if p.is_symlink()}
    with package_alias() as alias:
        assert (alias / "PE" / "twin" / "identity" / "__main__.py").is_file()
        # 1–3. the real importer, as a child process that finds the package through the temporary alias only
        child = ImporterProcess(alias, db.url("twin_worker"), bulk_run["run"], tmp_path, *args, name="killed")
        # 4. wait until a measurable number of batches is committed (an early exit of the child fails HERE, with its output)
        seen = wait_for_checkpoints(child, sup, minimum=8)
        assert child.proc.poll() is None, "the importer must still be running when it is killed"
        # 5. kill it
        rc = child.kill()
        assert rc == -9, child.output()
        waited = wait_for_backends_gone(sup)
        # 6. the import is visibly incomplete …
        status = rows(sup, "SELECT status, rows_checkpointed, rows_expected FROM v_m4_import_status")
        assert len(status) == 1 and status[0][0] == "incomplete" and 0 < status[0][1] < status[0][2] == sum(expected.values())
        assert scalar(sup, "SELECT count(*) FROM m4_import_batch") >= seen
        assert scalar(sup, "SELECT completed_at IS NULL AND reconciliation IS NULL FROM m4_import")
        # 7. … and the transaction that was open was rolled back: stored rows = committed checkpoints, staging empty
        pairs = _stored_equals_checkpointed(sup)
        assert all(a == b for a, b in pairs.values()), pairs
        assert sum(a for a, _ in pairs.values()) == status[0][1]
        assert table_counts(sup, STAGING_TABLES) == {t: 0 for t in STAGING_TABLES}
        assert scalar(sup, "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'") == 0, f"lock still held {waited:.1f} s after the kill"
        assert table_counts(sup, IDENTITY_TABLES) == {t: 0 for t in IDENTITY_TABLES}
        killed_at = {p: int(n) for p, n in rows(sup, "SELECT path, sum(rows_read) FROM m4_import_batch GROUP BY 1")}
        # nothing of an incomplete import can be admitted
        add_policy(db)
        cid = scalar(sup, "SELECT candidate_id FROM m4_candidate ORDER BY 1 LIMIT 1")
        if cid is not None:
            eng = db.worker()
            with pytest.raises(A.AdmissionRefused, match="is not complete"):
                A.admit(eng, processing_run_id=rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                        idempotency_key="killed-import-0001", actor="test", reason="must be refused")
            eng.dispose()
        # 8. a NEW process resumes the same import …
        resumed = ImporterProcess(alias, db.url("twin_worker"), bulk_run["run"], tmp_path, *args, name="resumed")
        assert resumed.wait() == 0, resumed.output()
        rep = json.loads(resumed.out_path.read_text())
        # 9. … and it reconciles
        assert rep["resumed"] is True and rep["outcome"] == "completed" and rep["status"] == "PASS", rep
        assert rep["reconciliation"]["status"] == "PASS" and all(v == 0 for v in rep["reconciliation"]["integrity"].values())
        by_path = {d["path"]: d for d in rep["datasets"]}
        assert {p: d["rows_already_checkpointed"] for p, d in by_path.items() if d["rows_already_checkpointed"]} == killed_at
        assert {p: d["rows_already_checkpointed"] + d["rows_read"] for p, d in by_path.items()} == expected
        assert sum(d["rows_existing"] for d in rep["datasets"]) == 0          # the resume re-stored nothing
        assert rows(sup, "SELECT status, rows_checkpointed, rows_expected FROM v_m4_import_status") == [
            ("complete", sum(expected.values()), sum(expected.values()))]
        pairs = _stored_equals_checkpointed(sup)
        assert all(a == b for a, b in pairs.values()), pairs
        assert [e[0] for e in rows(sup, "SELECT event_type FROM m4_import_event ORDER BY at")] == ["started", "resumed", "completed"]
        counts = table_counts(sup)
        # 10. the same command once more: already complete, nothing written, no duplicate
        again = ImporterProcess(alias, db.url("twin_worker"), bulk_run["run"], tmp_path, *args, name="again")
        assert again.wait() == 0, again.output()
        assert json.loads(again.out_path.read_text())["outcome"] == "already_complete"
        assert table_counts(sup) == counts
        assert scalar(sup, "SELECT count(*) FROM (SELECT 1 FROM m4_candidate GROUP BY run_no, candidate_id HAVING count(*) > 1) x") == 0
        assert scalar(sup, "SELECT count(*) FROM (SELECT 1 FROM source_record GROUP BY file_no, source_locator HAVING count(*) > 1) x") == 0
    assert not alias.exists()                                             # the temporary package alias is gone
    eng = db.worker()
    deep = I.verify(eng, rid, run_dir=bulk_run["run"], deep=True, options=I.Options(log=lambda m: None), tmp_dir=tmp_path)
    eng.dispose()
    assert deep["status"] == "PASS" and all(d["status"] == "PASS" for d in deep["deep"])


def test_an_early_exit_of_the_child_process_is_reported_at_once_with_its_output(new_twin, tmp_path):
    db = new_twin()
    empty = tmp_path / "not-a-run"
    empty.mkdir()
    with package_alias() as alias:
        child = ImporterProcess(alias, db.url("twin_worker"), empty, tmp_path, "--evidence-class", FIXTURE, name="early")
        t0 = time.monotonic()
        with pytest.raises(ChildExitedEarly) as exc:
            wait_for_checkpoints(child, db.superuser(), minimum=3, timeout=120)
        elapsed = time.monotonic() - t0
        child.wait(30)
    msg = str(exc.value)
    assert elapsed < 60, f"the early exit was noticed only after {elapsed:.0f} s"
    assert "exited with status 1" in msg and "has no run-manifest.json" in msg     # the child's own explanation, not a timeout
    assert "ModuleNotFoundError" not in msg                                         # the package WAS importable through the alias
    assert scalar(db.superuser(), "SELECT count(*) FROM m4_import") == 0


def test_the_alias_is_what_makes_the_package_importable_in_the_child(tmp_path):
    """Without the alias a child started outside the checkout cannot import PE — so the SIGKILL test above does not
    pass by accident of an inherited path; with it, it can, whatever the checkout directory is called."""
    import subprocess
    import sys
    code = "import PE.twin.identity as m; print(m.IMPORTER_VERSION)"
    bare = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    no = subprocess.run([sys.executable, "-c", code], env=bare, cwd=str(tmp_path), capture_output=True, text=True)
    assert no.returncode != 0 and "ModuleNotFoundError" in no.stderr
    with package_alias() as alias:
        yes = subprocess.run([sys.executable, "-c", code], env={**bare, "PYTHONPATH": str(alias)}, cwd=str(tmp_path),
                             capture_output=True, text=True)
    assert yes.returncode == 0 and yes.stdout.strip() == IMPORTER_VERSION, yes.stderr


# ---- checkpoints, sealing, accounting ----------------------------------------------------------------------------------
def test_a_checkpoint_cannot_be_forged_repeated_or_written_out_of_sequence(new_twin, idb, m4runs):
    # a COMPLETE import accepts no further checkpoint
    done = rows(idb.superuser(), "SELECT import_uid::text, path FROM m4_import_dataset WHERE disposition = 'load' ORDER BY path LIMIT 1")[0]
    _refused(idb.worker(), "INSERT INTO m4_import_batch (import_uid, path, batch_no, first_row, rows_read, rows_inserted, rows_existing) "
                           "VALUES (CAST(:i AS uuid), :p, 99, 0, 1, 1, 0)", "is complete; no checkpoint", i=done[0], p=done[1])
    # an INCOMPLETE import: stop after the first committed batch of the candidates
    db = new_twin()

    def stop(point, ctx):
        if point == "after_commit" and ctx["path"].endswith("building_candidates/county=nairobi.parquet") and ctx["batch_no"] == 0:
            raise KeyboardInterrupt("simulated stop between batches")
    with pytest.raises(KeyboardInterrupt):
        _import(db, m4runs["a"], batch_rows=10, fault=stop)
    sup, w = db.superuser(), db.worker()
    uid, path, read, expected = rows(sup, """SELECT b.import_uid::text, b.path, sum(b.rows_read), max(d.rows_expected)
                                               FROM m4_import_batch b JOIN m4_import_dataset d USING (import_uid, path)
                                              WHERE b.path LIKE '%building_candidates/county=nairobi.parquet' GROUP BY 1, 2""")[0]
    assert read == 10 and expected > 20
    ins = ("INSERT INTO m4_import_batch (import_uid, path, batch_no, first_row, rows_read, rows_inserted, rows_existing) "
           "VALUES (CAST(:i AS uuid), :p, :b, :f, :n, :n, 0)")
    before = scalar(sup, "SELECT count(*) FROM m4_import_batch")
    _refused(w, ins, "the chain continues with batch 1 at row 10", i=uid, p=path, b=2, f=int(read), n=5)        # a skipped batch number
    _refused(w, ins, "the chain continues with batch 1 at row 10", i=uid, p=path, b=1, f=0, n=5)                # rows counted twice
    _refused(w, ins, "the chain continues with batch 1 at row 10", i=uid, p=path, b=1, f=int(read) + 3, n=5)    # a gap
    _refused(w, ins, "the manifest records", i=uid, p=path, b=1, f=int(read), n=int(expected))                  # beyond the file
    _refused(w, ins, "is not a dataset of import", i=uid, p="inventory/nowhere.parquet", b=0, f=0, n=1)
    reg = scalar(sup, "SELECT path FROM m4_import_dataset WHERE disposition = 'register_only'")
    _refused(w, ins, "is only registered", i=uid, p=reg, b=0, f=0, n=1)
    assert scalar(sup, "SELECT count(*) FROM m4_import_batch") == before
    # A broken chain (possible only for rows written before 0008, simulated here by a superuser): the importer refuses
    # to continue from it instead of trusting a sum.
    with sup.begin() as c:
        c.execute(text("ALTER TABLE m4_import_batch DISABLE TRIGGER trg_m4_import_batch_check"))
        c.execute(text(ins), {"i": uid, "p": path, "b": 5, "f": 500, "n": 2})
        c.execute(text("ALTER TABLE m4_import_batch ENABLE TRIGGER trg_m4_import_batch_check"))
    with pytest.raises(I.ImportFailed, match="do not form one chain"):
        _import(db, m4runs["a"], batch_rows=10)
    assert rows(sup, "SELECT status FROM v_m4_import_status") == [("incomplete",)]
    assert scalar(sup, "SELECT count(*) FROM m4_candidate WHERE county_key = 'nairobi'") == read


def test_evidence_of_a_completed_import_is_sealed_and_a_replay_still_stores_nothing(idb, m4runs):
    sup, w = idb.superuser(), idb.worker()
    run_no = scalar(sup, "SELECT run_no FROM m4_run")
    counts = table_counts(sup)
    cand = scalar(sup, "SELECT candidate_id FROM m4_candidate ORDER BY 1 LIMIT 1")
    forged = "m4cand:" + "0" * 12 + ":" + "f" * 20
    # a candidate copied under a new id, a member, a footprint key (with a footprint made up for it), a pair
    _refused(w, """INSERT INTO m4_candidate SELECT (json_populate_record(c, json_build_object('candidate_id', CAST(:f AS text)))).*
                     FROM m4_candidate c WHERE c.run_no = :r AND c.candidate_id = :c""", "complete and sealed", f=forged, r=run_no, c=cand)
    excluded = scalar(sup, "SELECT footprint_id FROM m4_source_footprint WHERE status = 'excluded' ORDER BY 1 LIMIT 1")
    _refused(w, """INSERT INTO m4_candidate_member (run_no, candidate_id, county_key, footprint_id, source_key, is_representative)
                   SELECT m.run_no, m.candidate_id, m.county_key, :x, m.source_key, false FROM m4_candidate_member m
                    WHERE m.run_no = :r AND m.candidate_id = :c LIMIT 1""", "complete and sealed", x=excluded, r=run_no, c=cand)
    _refused(w, """WITH f AS (INSERT INTO m4_source_footprint
                                SELECT (json_populate_record(x, json_build_object('footprint_id', 'forged:1'))).*
                                  FROM m4_source_footprint x WHERE x.run_no = :r ORDER BY x.footprint_id LIMIT 1 RETURNING footprint_id)
                   INSERT INTO m4_footprint_key (run_no, footprint_id) SELECT :r, footprint_id FROM f""", "complete and sealed", r=run_no)
    _refused(w, """INSERT INTO m4_match_pair SELECT (json_populate_record(p, json_build_object('pair_id', 'forged-pair'))).*
                     FROM m4_match_pair p WHERE p.run_no = :r ORDER BY p.pair_id LIMIT 1""", "complete and sealed", r=run_no)
    assert table_counts(sup) == counts                                     # nothing was added, not even the made-up footprint
    # a replay re-stages every row and stores none: the seal does not stand in its way
    rep = _import(idb, m4runs["a"], replay=True)
    assert rep["outcome"] == "replayed" and rep["replay"]["rows_inserted"] == 0 and rep["replay"]["rows_read"] == 408
    assert {k: v for k, v in table_counts(sup).items() if k != "m4_import_event"} == {k: v for k, v in counts.items() if k != "m4_import_event"}
    # … and the seal binds the owner role as it binds the worker
    with pytest.raises(DBAPIError, match="complete and sealed"):
        with sup.begin() as c:
            c.execute(text(f"SET LOCAL ROLE {idb.model.owner}"))
            c.execute(text("""INSERT INTO m4_match_pair SELECT (json_populate_record(p, json_build_object('pair_id', 'forged-pair'))).*
                                FROM m4_match_pair p WHERE p.run_no = :r ORDER BY p.pair_id LIMIT 1"""), {"r": run_no})


def test_a_row_already_stored_under_the_same_key_fails_its_batch_at_once(new_twin, m4runs):
    db = new_twin()

    def stop(point, ctx):
        if point == "after_commit" and ctx["dataset"] == "source_footprints":
            raise KeyboardInterrupt("simulated stop after the first footprint batch")
    with pytest.raises(KeyboardInterrupt):
        _import(db, m4runs["a"], fault=stop)
    sup = db.superuser()
    con = I.open_duck("512MB", 1)
    key = con.execute(f"SELECT record_key FROM read_parquet('{m4runs['a']}/diagnostics/rejected_records.parquet') ORDER BY 1 LIMIT 1").fetchone()[0]
    con.close()
    with db.worker().begin() as c:        # a row of the file stored OUTSIDE a checkpoint (the import is open, so it is not sealed)
        c.execute(text("INSERT INTO m4_rejected_record (run_no, record_key, source_key, exclusion_reason) "
                       "VALUES ((SELECT run_no FROM m4_run), :k, 'osm', 'made up')"), {"k": key})
    with pytest.raises(I.ImportFailed, match="1 of .* rows were already stored under the same key") as exc:
        _import(db, m4runs["a"])
    assert "rejected_records.parquet batch 0" in str(exc.value) and "was not stored" in str(exc.value)
    assert rows(sup, "SELECT status FROM v_m4_import_status") == [("incomplete",)]
    assert scalar(sup, "SELECT count(*) FROM m4_rejected_record") == 1                # only the foreign row: the batch left nothing
    assert scalar(sup, "SELECT count(*) FROM m4_import_batch b JOIN m4_import_dataset d USING (import_uid, path) "
                       "WHERE d.dataset = 'rejected_records'") == 0
    assert table_counts(sup, STAGING_TABLES) == {t: 0 for t in STAGING_TABLES}


def test_reconciliation_accounts_for_every_row_of_the_manifest_and_every_rejected_record(idb, m4runs):
    sup = idb.superuser()
    rec = scalar(sup, "SELECT reconciliation FROM m4_import")
    man = m4runs["manifest_a"]
    loaded = [o for o in man["outputs"] if o["dataset"] != "county_boundaries"]
    t = rec["totals"]
    n = sum(o["rows"] for o in loaded)
    assert rec["status"] == "PASS" and rec["importer"]["version"] == IMPORTER_VERSION
    assert t["rows_expected"] == t["rows_read"] == t["rows_staged"] == t["rows_checked"] == t["rows_stored"] == t["rows_checkpointed"] \
        == t["rows_reconciled"] == n == 408
    assert t["rows_already_present"] == 0 and t["rows_rejected_by_the_importer"] == 0 and t["rows_outstanding"] == 0
    by_path = {d["path"]: d for d in rec["datasets"]}
    assert set(by_path) == {o["path"] for o in man["outputs"]}                         # no dataset of the manifest is missing
    for o in loaded:
        d = by_path[o["path"]]
        assert d["status"] == "PASS" and d["checkpoint_chain"] == "PASS" and d["rows_outstanding"] == 0
        assert d["rows_expected"] == d["rows_read"] == d["rows_stored"] == o["rows"]
    assert [d["status"] for d in rec["datasets"] if d["dataset"] == "county_boundaries"] == ["REGISTERED"]
    assert all(v == 0 for v in rec["integrity"].values()) and len(rec["integrity"]) == 20
    for name in ("footprints_without_a_footprint_key", "rejected_records_without_their_excluded_occurrence",
                 "footprints_whose_source_differs_from_their_source_record", "members_whose_source_differs_from_their_footprint",
                 "source_files_of_the_run_that_are_not_hashed_inputs_of_its_manifest", "rows_left_in_staging_by_this_import"):
        assert name in rec["integrity"]
    # every record M4 rejected is stored individually with its reason, and is the excluded occurrence it came from
    rejected = rows(sup, "SELECT record_key, exclusion_reason FROM m4_rejected_record ORDER BY 1")
    file_rows = next(o["rows"] for o in man["outputs"] if o["dataset"] == "rejected_records")
    assert len(rejected) == file_rows == t["m4_rejected_records_stored_individually"] > 0
    assert all(reason for _k, reason in rejected)
    assert scalar(sup, """SELECT count(*) FROM m4_rejected_record r JOIN m4_source_occurrence o
                            ON o.run_no = r.run_no AND o.footprint_id = r.record_key
                           AND o.record_disposition = 'excluded:' || r.exclusion_reason""") == len(rejected)
    # the read view says the same, per dataset
    acc = rows(sup, "SELECT path, dataset_status, rows_expected, rows_checkpointed, rows_stored, rows_already_present, rows_outstanding "
                    "FROM v_m4_import_accounting ORDER BY path")
    assert len(acc) == len(man["outputs"])
    for path, status, exp, chk, stored, existing, outstanding in acc:
        if status == "registered_only":
            assert chk == 0 and outstanding == 0
        else:
            assert status == "checkpointed" and exp == chk == stored and existing == 0 and outstanding == 0, path
    with idb.engine("twin_api").connect() as c:                                        # readable by the read-only role
        assert c.execute(text("SELECT count(*) FROM v_m4_import_accounting")).scalar() == len(acc)


def test_the_reader_never_holds_more_than_one_chunk(m4runs):
    path = max((m4runs["a"] / "inventory/source_occurrences").rglob("*.parquet"), key=lambda p: p.stat().st_size)
    con = I.open_duck("256MB", 1)
    try:
        total = con.execute(f"SELECT count(*) FROM read_parquet('{path}')").fetchone()[0]
        assert total > 21
        sizes, first_rows = [], []
        for first, table in I.stream(con, path, "source_locator", 0, 7):
            sizes.append(table.num_rows)
            first_rows.append(first)
        assert sum(sizes) == total and max(sizes) == 7 and all(s == 7 for s in sizes[:-1])
        assert first_rows == [7 * i for i in range(len(sizes))]                       # file order, contiguous, nothing skipped
        resumed = list(I.stream(con, path, "source_locator", 14, 7))
        assert resumed[0][0] == 14 and sum(t.num_rows for _f, t in resumed) == total - 14
    finally:
        con.close()
    opts = I.Options()                                                                 # the documented defaults are unchanged
    assert (opts.batch_rows, opts.chunk_rows, opts.memory_limit, opts.threads, opts.work_mem_mb, opts.statement_timeout_s) == (
        500_000, 50_000, "1GB", 2, 256, 900)


def test_preflight_checks_files_memory_disk_and_the_state_of_the_import(idb, new_twin, m4runs, tmp_path):
    rep = preflight(m4runs["a"], evidence_class=FIXTURE, data_dir=tmp_path)
    by = {c["check"]: c for c in rep["checks"]}
    assert rep["status"] == "NOT_VERIFIED"                                             # no database was asked
    assert by["manifest"]["status"] == "PASS" and by["manifest"]["rows_to_load"] == 408
    assert by["manifest"]["registered_only"] == ["reference/county_boundaries.parquet"]
    assert [by[k]["status"] for k in ("key_components", "files", "columns", "source_files", "disk")] == ["PASS"] * 5
    assert by["disk"]["free_bytes"] >= by["disk"]["required_bytes"] > by["disk"]["estimate"]["database_growth_bytes"] > 0
    assert by["memory"]["status"] in ("PASS", "FAIL") and by["memory"]["required_bytes"] > 1024 ** 3
    assert by["database"]["status"] == "NOT_VERIFIED"
    for db, state in ((idb, "already complete"), (new_twin(), "not imported")):
        eng = db.worker()
        got = {c["check"]: c for c in preflight(m4runs["a"], evidence_class=FIXTURE, data_dir=tmp_path, engine=eng)["checks"]}
        eng.dispose()
        assert got["database"]["status"] == "PASS" and state in got["database"]["state"]
        assert got["database"]["admission_policies_installed"] == 5      # 2026-12-04: the D-1 / D-2 policies of migration 0015 (production scope: they admit no fixture)
    # a run directory that does not match its manifest fails the preflight before anything else is tried
    bad = tmp_path / "tampered"
    shutil.copytree(m4runs["a"], bad)
    victim = bad / "diagnostics/rejected_records.parquet"
    victim.write_bytes(victim.read_bytes() + b"x")
    rep = preflight(bad, evidence_class=FIXTURE)
    assert rep["status"] == "FAIL" and {c["check"]: c["status"] for c in rep["checks"]}["files"] == "FAIL"
    assert preflight(tmp_path / "nowhere")["status"] == "FAIL"
    assert preflight(m4runs["a"])["status"] == "FAIL"                                  # the evidence class must be stated
    # nothing was written anywhere
    assert scalar(idb.superuser(), "SELECT count(*) FROM m4_import_event") == 2


def test_an_untyped_osm_identifier_is_refused_with_its_batch(new_twin, m4runs, tmp_path):
    """An OSM numeric id alone is not an identity: an occurrence whose native id lost its element type is refused."""
    bad = tmp_path / "untyped"
    shutil.copytree(m4runs["a"], bad)
    f = bad / "inventory/source_occurrences/source=osm/occurrences.parquet"
    con = I.open_duck("512MB", 1)
    n = con.execute(f"SELECT count(*) FROM read_parquet('{f}')").fetchone()[0]
    con.execute(f"""COPY (SELECT * REPLACE (split_part(source_native_id, '/', 2) AS source_native_id) FROM read_parquet('{f}'))
                    TO '{f}.new' (FORMAT parquet)""")
    con.close()
    Path(str(f) + ".new").replace(f)
    man = json.loads((bad / "run-manifest.json").read_text())
    for o in man["outputs"]:
        if o["path"] == "inventory/source_occurrences/source=osm/occurrences.parquet":
            o.update(bytes=f.stat().st_size, sha256=I.sha256_file(f))
    (bad / "run-manifest.json").write_text(json.dumps(man))
    db = new_twin()
    with pytest.raises(I.ImportFailed, match=f"{n} OSM occurrence whose native id is not its typed element"):
        _import(db, bad)
    sup = db.superuser()
    assert scalar(sup, "SELECT count(*) FROM source_record r JOIN source_file f USING (file_no) WHERE f.locator_kind = 'osm_element'") == 0
    assert rows(sup, "SELECT status FROM v_m4_import_status") == [("incomplete",)]


# ---- races between different requests --------------------------------------------------------------------------------
def _race(n, fn):
    gate = threading.Barrier(n)
    results, errors = [None] * n, [None] * n

    def attempt(i):
        try:
            gate.wait(timeout=30)
            results[i] = fn(i)
        except Exception as exc:                                           # noqa: BLE001 — collected and asserted by the caller
            errors[i] = exc
    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
    assert not any(t.is_alive() for t in threads)
    return results, errors


def test_25_racing_admit_and_reject_requests_end_in_one_consistent_state(idb, m4runs):
    add_policy(idb)
    rid = m4runs["manifest_a"]["processing_run_id"]
    cid = pick(idb, CLEAN_SINGLE)[0]
    engines = [idb.worker() for _ in range(25)]

    def fn(i):
        if i % 2:
            return A.decide(engines[i], processing_run_id=rid, candidate_id=cid, decision="reject", basis="race", reason="race",
                            actor=f"w{i}")
        return A.admit(engines[i], processing_run_id=rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                       idempotency_key=f"race-{i:04d}", actor=f"w{i}", reason="race")
    results, errors = _race(25, fn)
    for e in engines:
        e.dispose()
    sup = idb.superuser()
    assert all(e is None or isinstance(e, A.AdmissionRefused) for e in errors), [repr(e) for e in errors if e]
    decisions = rows(sup, "SELECT decision FROM identity_decision")
    assert len(decisions) == 1                                              # ONE decision was recorded, whoever won
    admits = [r for i, r in enumerate(results) if i % 2 == 0 and r is not None]
    if decisions[0][0] == "admit":
        assert len(admits) == 13 and len({r.wsp_id for r in admits}) == 1 and sum(r.created for r in admits) == 1
        assert all(isinstance(errors[i], A.AdmissionRefused) and "already admitted" in str(errors[i]) for i in range(1, 25, 2))
        expect = {"asset": 1, "wsp_identity_ledger": 1, "identity_admission": 1, "identity_admission_member": 1, "asset_xref": 1,
                  "asset_geometry_version": 1, "identity_decision": 1}
    else:
        assert decisions[0][0] == "reject" and not admits
        assert sum(1 for i in range(1, 25, 2) if results[i] is not None) == 1          # one reject stored, the others refused
        assert all("is rejected and cannot be admitted" in str(errors[i]) for i in range(0, 25, 2))
        expect = {"asset": 0, "wsp_identity_ledger": 0, "identity_admission": 0, "identity_admission_member": 0, "asset_xref": 0,
                  "asset_geometry_version": 0, "identity_decision": 1}
    assert table_counts(sup, tuple(expect)) == expect
    assert scalar(sup, "SELECT count(*) FROM asset_lineage") == 0


def test_25_concurrent_admissions_of_25_candidates_give_25_identities_and_no_duplicate_record(idb, m4runs):
    add_policy(idb)
    rid = m4runs["manifest_a"]["processing_run_id"]
    available = scalar(idb.superuser(), f"SELECT count(*) FROM m4_candidate c WHERE {CLEAN_SINGLE}")
    k = min(8, available)
    cids = pick(idb, CLEAN_SINGLE, k)
    engines = [idb.worker() for _ in range(25)]
    results, errors = _race(25, lambda i: A.admit(engines[i], processing_run_id=rid, candidate_id=cids[i % k], policy_id=POLICY[0],
                                                  policy_version=POLICY[1], idempotency_key=f"many-{i % k:04d}", actor=f"w{i}",
                                                  reason="race"))
    for e in engines:
        e.dispose()
    assert errors == [None] * 25, [repr(e) for e in errors if e]
    by_cand = {}
    for r in results:
        by_cand.setdefault(r.candidate_id, set()).add(r.wsp_id)
    assert len(by_cand) == k and all(len(v) == 1 for v in by_cand.values())               # one identity per candidate
    assert len({next(iter(v)) for v in by_cand.values()}) == k                            # … and k different identities
    assert sum(r.created for r in results) == k
    sup = idb.superuser()
    assert table_counts(sup, ("asset", "wsp_identity_ledger", "identity_admission", "identity_decision", "asset_xref",
                              "identity_admission_member", "asset_geometry_version")) == {
        "asset": k, "wsp_identity_ledger": k, "identity_admission": k, "identity_decision": k, "asset_xref": k,
        "identity_admission_member": k, "asset_geometry_version": k}
    assert scalar(sup, "SELECT count(*) FROM (SELECT 1 FROM asset_xref WHERE valid_to IS NULL GROUP BY external_id HAVING count(*) > 1) x") == 0
    assert all(K.is_canonical_wsp_id(r.wsp_id) for r in results)


def test_two_importers_of_one_run_at_the_same_moment_load_it_once(new_twin, bulk_run):
    db = new_twin()
    engines = [db.worker(), db.worker()]
    results, errors = _race(2, lambda i: I.import_run(engines[i], bulk_run["run"], evidence_class=FIXTURE,
                                                      options=I.Options(log=lambda m: None, batch_rows=500)))
    for e in engines:
        e.dispose()
    outcomes = sorted((r["outcome"] if r else type(errors[i]).__name__) for i, r in enumerate(results))
    # one importer loads the run; the other is refused while the first holds the run's lock (or, had it started after
    # the first finished, finds the import already complete) — it never loads a second copy
    assert outcomes in (["Refused", "completed"], ["already_complete", "completed"]), (outcomes, errors)
    if "Refused" in outcomes:
        assert "another import of run" in str(next(e for e in errors if e))
    sup = db.superuser()
    man = bulk_run["manifest"]
    assert rows(sup, "SELECT status, rows_checkpointed FROM v_m4_import_status") == [
        ("complete", sum(o["rows"] for o in man["outputs"] if o["dataset"] != "county_boundaries"))]
    assert scalar(sup, "SELECT count(*) FROM m4_run") == 1 and scalar(sup, "SELECT count(*) FROM dataset_generation") == 1
    assert scalar(sup, "SELECT count(*) FROM m4_candidate") == sum(o["rows"] for o in man["outputs"] if o["dataset"] == "building_candidates")


# ---- source cross-references and permissions on the new objects ---------------------------------------------------
def test_a_source_record_cross_reference_exists_only_through_admission_or_duplicate_correction(idb, m4runs):
    add_policy(idb)
    rid = m4runs["manifest_a"]["processing_run_id"]
    a_cid, b_cid = pick(idb, CLEAN_SINGLE, 2)
    eng = idb.worker()
    one = A.admit(eng, processing_run_id=rid, candidate_id=a_cid, policy_id=POLICY[0], policy_version=POLICY[1],
                  idempotency_key="xref-test-a", actor="test", reason="test")
    two = A.admit(eng, processing_run_id=rid, candidate_id=b_cid, policy_id=POLICY[0], policy_version=POLICY[1],
                  idempotency_key="xref-test-b", actor="test", reason="test")
    sup = idb.superuser()
    key_a, src_a = rows(sup, "SELECT external_id, source_id FROM asset_xref WHERE asset_uid = CAST(:u AS uuid)", u=one.asset_uid)[0]
    free = rows(sup, """SELECT r.source_record_key, sr.source_id FROM source_record r JOIN source_file f USING (file_no)
                         JOIN source_release sr USING (release_no)
                        WHERE NOT EXISTS (SELECT 1 FROM asset_xref x WHERE x.external_id = r.source_record_key) ORDER BY 1 LIMIT 1""")[0]
    ins = ("INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, review_state) "
           "VALUES (CAST(:u AS uuid), :s, :k, 'UNKNOWN', 'forged', 'reviewed')")
    # a record of ANOTHER asset, a record of no asset, a key that is no source record: all refused
    _refused(eng, ins, "written only by the admission that rested on it", u=two.asset_uid, s=src_a, k=key_a)
    _refused(eng, ins, "written only by the admission that rested on it", u=two.asset_uid, s=free[1], k=free[0])
    _refused(eng, ins, "written only by the admission that rested on it", u=two.asset_uid, s=src_a, k="srk1:" + "0" * 32)
    # the asset's OWN record a second time: one open reference per source record
    _refused(eng, ins, "ux_asset_xref_open_source_record", u=one.asset_uid, s=src_a, k=key_a)
    # other kinds of reference (what M5.2 will add) are not this rule's business
    with eng.connect() as c:
        tx = c.begin()
        c.execute(text(ins), {"u": two.asset_uid, "s": src_a, "k": "some-other-system:123"})
        tx.rollback()
    assert scalar(sup, "SELECT count(*) FROM asset_xref") == 2
    # a duplicate correction carries the reference to the surviving asset: closed on the duplicate, open on the survivor
    L.correct_duplicate(eng, duplicate_wsp_id=one.wsp_id, surviving_wsp_id=two.wsp_id, actor="test", reason="same structure")
    eng.dispose()
    assert rows(sup, """SELECT s.wsp_id, x.valid_to IS NULL FROM asset_xref x JOIN asset s USING (asset_uid)
                         WHERE x.external_id = :k ORDER BY x.valid_from""", k=key_a) == [(one.wsp_id, False), (two.wsp_id, True)]
    assert scalar(sup, "SELECT count(*) FROM (SELECT 1 FROM asset_xref WHERE valid_to IS NULL GROUP BY external_id HAVING count(*) > 1) x") == 0
    assert scalar(sup, "SELECT count(*) FROM wsp_identity_ledger") == 2                # both identifiers stay issued


def test_runtime_and_backup_roles_on_the_hardening_objects(idb):
    sup = idb.superuser()
    with sup.begin() as c:
        assert P.audit(c, idb.model) == []
    for role in ("twin_worker", "twin_api"):
        with idb.engine(role).connect() as c:
            assert schema_check.ready(c, idb.model) == []
    api, worker, backup = idb.engine("twin_api"), idb.worker(), idb.engine(idb.model.backup)
    uid, path = rows(sup, "SELECT import_uid::text, path FROM m4_import_dataset WHERE disposition = 'load' ORDER BY path LIMIT 1")[0]
    for eng in (api, backup):                                   # read-only roles: they read the new view, they write nothing
        with eng.connect() as c:
            assert c.execute(text("SELECT count(*) FROM v_m4_import_accounting")).scalar() > 0
        _refused(eng, "INSERT INTO m4_import_batch (import_uid, path, batch_no, first_row, rows_read, rows_inserted, rows_existing) "
                      "VALUES (CAST(:i AS uuid), :p, 99, 0, 1, 1, 0)", "permission denied", i=uid, p=path)
        _refused(eng, "INSERT INTO identity_policy (policy_id, policy_version) VALUES ('x', 1)", "permission denied")
        _refused(eng, "UPDATE m4_import SET completed_at = NULL", "permission denied")
    # the worker cannot remove what 0008 added, nor write a policy, nor rewrite a checkpoint
    for sql, why in (("ALTER TABLE m4_import_batch DISABLE TRIGGER trg_m4_import_batch_check", "must be owner"),
                     ("ALTER TABLE m4_candidate DISABLE TRIGGER trg_m4_candidate_sealed", "must be owner"),
                     ("ALTER TABLE asset_xref DISABLE TRIGGER trg_asset_xref_source_record", "must be owner"),
                     ("ALTER TABLE asset DROP CONSTRAINT asset_wsp_id_canonical_ulid", "must be owner"),
                     ("DROP INDEX ux_asset_xref_open_source_record", "must be owner"),
                     ("CREATE OR REPLACE FUNCTION twin_m4_evidence_sealed() RETURNS trigger LANGUAGE plpgsql AS "
                      "'BEGIN RETURN NULL; END'", "must be owner|permission denied"),
                     ("UPDATE m4_import_batch SET rows_read = rows_read + 1", "permission denied"),
                     ("DELETE FROM m4_import_batch", "permission denied"),
                     ("INSERT INTO identity_policy (policy_id, policy_version) VALUES ('x', 1)", "permission denied"),
                     ("UPDATE m4_import SET completed_at = NULL, reconciliation = NULL", "twin")):
        _refused(worker, sql, why)
    # none of the new functions runs with its owner's rights. The SECURITY DEFINER functions of the schema are EXACTLY
    # the two steps of the audited restricted read (twin 0021: the committed request, then the read — 0018's reader,
    # which took the subject as an argument, is gone), callable by twin_reviewer only — test_dwelling_row_security.py,
    # test_verified_reviewer_identity.py. Named by signature: another overload would be another entry point.
    assert rows(sup, """SELECT p.oid::regprocedure::text FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef
                           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
                         ORDER BY 1""") == [("twin_restricted_read(uuid,date,timestamp with time zone)",),
                                            ("twin_restricted_read_request(text,text,text,text)",)]
    with sup.begin() as c:
        assert P.audit(c, idb.model) == []


# ---- upgrading a database that already holds M5.1a evidence -------------------------------------------------------
def test_an_m5_1a_database_with_evidence_an_admission_and_an_interrupted_import_upgrades_and_resumes(new_twin, m4runs, bulk_run):
    from .identity_support import catalog_lines
    db = new_twin(target=7)                                                # the schema exactly as M5.1a left it
    assert _import(db, m4runs["a"])["outcome"] == "completed"              # a complete import, made at version 7 …
    add_policy(db)
    rid = m4runs["manifest_a"]["processing_run_id"]
    cid = pick(db, CLEAN_SINGLE)[0]
    eng = db.worker()
    admitted = A.admit(eng, processing_run_id=rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                       idempotency_key="before-upgrade-1", actor="test", reason="admitted before 0008")
    eng.dispose()

    def stop(point, ctx):                                                  # … and a second import interrupted between batches
        if point == "after_commit" and ctx["dataset"] == "source_footprints":
            raise KeyboardInterrupt("simulated stop")
    with pytest.raises(KeyboardInterrupt):
        _import(db, bulk_run["run"], batch_rows=300, fault=stop)
    sup = db.superuser()
    before = table_counts(sup)
    checkpointed = scalar(sup, "SELECT sum(rows_read) FROM m4_import_batch b JOIN m4_import i USING (import_uid) WHERE i.completed_at IS NULL")
    assert checkpointed > 0
    from PE.twin import migrate as MG_
    # 2026-12-04 (M7): every migration after 0007, whichever of 0015 – 0017 this checkout holds (was the literal list 8 … 14)
    assert db.migrate() == list(range(8, MG_.latest_version() + 1)) and MG_.latest_version() >= 15   # 0009 (M5.2), 0010 (WS1.b), 0011 (rainfall), 0012 (dwelling gate), 0013 (WS2 references), 0015 (D-1 / D-2) … follow 0008
    assert table_counts(sup) == before                                     # the upgrade moved, changed or removed no row
    assert catalog_lines(sup) == catalog_lines(new_twin().superuser())     # and ends in the schema of a fresh install
    with sup.begin() as c:
        assert P.audit(c, db.model) == []
    for role in ("twin_worker", "twin_api"):
        with db.engine(role).connect() as c:
            assert schema_check.ready(c, db.model) == []
    # the admission made before the upgrade is intact and now also protected by the 0008 rules
    with db.worker().connect() as c:
        assert A.admission(c, wsp_id=admitted.wsp_id)["candidate_id"] == cid
    assert scalar(sup, "SELECT count(*) FROM asset_xref WHERE valid_to IS NULL") == 1
    assert K.is_canonical_wsp_id(admitted.wsp_id)
    eng = db.worker()
    again = A.admit(eng, processing_run_id=rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                    idempotency_key="before-upgrade-1", actor="test", reason="admitted before 0008")
    eng.dispose()
    assert again.outcome == "idempotent_replay" and again.wsp_id == admitted.wsp_id
    # the checkpoints written at version 7 form a chain the new importer accepts: the interrupted import resumes
    rep = _import(db, bulk_run["run"], batch_rows=300)
    assert rep["resumed"] and rep["outcome"] == "completed" and rep["status"] == "PASS"
    assert sum(d["rows_already_checkpointed"] for d in rep["datasets"]) == checkpointed
    assert sum(d["rows_existing"] for d in rep["datasets"]) == 0
    # the import completed at version 7 still verifies under the stricter reconciliation of importer 1.1.0
    eng = db.worker()
    ver = I.verify(eng, rid, options=I.Options(log=lambda m: None))
    eng.dispose()
    assert ver["status"] == "PASS" and all(v == 0 for v in ver["reconciliation"]["integrity"].values())


# ---- M5.1c: benchmark source identity (dev/m5/source_identity.py, _child_bootstrap.py) -------------------------------
def _m5_tool(name: str):
    """A module of dev/m5 loaded from THIS checkout by path (dev/ is not a package)."""
    import importlib.util
    import sys
    path = Path(__file__).resolve().parents[2] / "dev" / "m5" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_m5_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _git(repo, *args):
    import subprocess
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_m5_1c_source_digest_is_deterministic_and_sensitive_to_every_file(tmp_path):
    SI = _m5_tool("source_identity")
    a, b = tmp_path / "a", tmp_path / "b"
    for root in (a, b):                                                    # the same files, written in another order
        names = ["twin/x.py", "docs/note.md", "README.md", "ops/y.sql"]
        for rel in (names if root is a else names[::-1]):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(f"content of {rel}\n")
    da, db = SI.tree_digest(a), SI.tree_digest(b)
    assert da["sha256"] == db["sha256"] and da["implementation_sha256"] == db["implementation_sha256"]
    assert da["files"] == 4 and da["implementation_files"] == 2                # docs/ and *.md are documentation
    (b / "docs/note.md").write_text("changed\n")                              # documentation: the full digest moves, the implementation's not
    d = SI.tree_digest(b)
    assert d["sha256"] != da["sha256"] and d["implementation_sha256"] == da["implementation_sha256"]
    (b / "twin/x.py").write_text("content of twin/x.py\n ")                  # one byte of code: both move
    assert SI.tree_digest(b)["implementation_sha256"] != da["implementation_sha256"]
    (a / "twin/x.py").rename(a / "twin/z.py")                                 # the same bytes under another path: both move
    assert SI.tree_digest(a)["implementation_sha256"] != da["implementation_sha256"]


def test_m5_1c_baseline_is_the_exact_commit_and_candidate_is_the_working_tree_as_it_is(tmp_path):
    SI = _m5_tool("source_identity")
    repo = tmp_path / "repo"
    (repo / "twin").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text(".ci-work/\n*.pyc\n")
    (repo / "twin/a.py").write_text("A = 1\n")
    (repo / "twin/gone.py").write_text("G = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "twin/a.py").write_text("A = 2\n")                               # a tracked modification
    (repo / "twin/new.py").write_text("N = 1\n")                             # an untracked implementation file
    (repo / "twin/gone.py").unlink()                                          # a tracked file deleted in the working tree
    (repo / ".ci-work").mkdir()
    (repo / ".ci-work/evidence.json").write_text("{}")                        # ignored: not part of the source
    (repo / "twin/a.pyc").write_text("x")
    b = SI.materialise_baseline(repo, base, tmp_path / "src" / "baseline")
    c = SI.materialise_candidate(repo, tmp_path / "src" / "candidate")
    assert sorted(b["per_file"]) == [".gitignore", "twin/a.py", "twin/gone.py"] and b["commit"] == base
    assert (Path(b["package_dir"]) / "twin/a.py").read_text() == "A = 1\n"   # the commit's content, not the working tree's
    assert sorted(c["per_file"]) == [".gitignore", "twin/a.py", "twin/new.py"]
    assert (Path(c["package_dir"]) / "twin/a.py").read_text() == "A = 2\n"
    assert c["starting_commit"] == base and c["deleted_in_working_tree"] == ["twin/gone.py"]
    assert sorted(c["modified_or_added_files"]) == ["twin/a.py", "twin/gone.py", "twin/new.py"]
    assert not (Path(c["package_dir"]) / ".ci-work").exists() and not Path(c["package_dir"]).is_symlink()
    d = SI.require_distinct(b, c, repo)
    assert d["distinct"] and d["difference"] == {"only_in_baseline": ["twin/gone.py"], "only_in_candidate": ["twin/new.py"],
                                                 "different_content": ["twin/a.py"]}
    # the same digest wherever the files are; a snapshot of an unchanged tree is NOT a second variant
    again = SI.materialise_candidate(repo, tmp_path / "elsewhere" / "candidate")
    assert again["digest"]["sha256"] == c["digest"]["sha256"]
    with pytest.raises(SI.SourceIdentityError, match="same source digest"):
        SI.require_distinct(c, again, repo)
    with pytest.raises(SI.SourceIdentityError, match="same directory or nested"):
        SI.require_distinct(c, c, repo)
    with pytest.raises(SI.SourceIdentityError, match="full commit id"):
        SI.materialise_baseline(repo, "HEAD", tmp_path / "src" / "x")
    with pytest.raises(SI.SourceIdentityError, match="full commit id"):
        SI.materialise_baseline(repo, base[:12], tmp_path / "src" / "x")


def test_m5_1c_a_child_process_proves_which_files_it_imported_and_the_wrong_tree_is_refused(tmp_path):
    """The defect behind an invalid benchmark, reproduced: `python -m PE.x` started in a directory beside ANOTHER tree
    called PE imports that tree, whatever PYTHONPATH says. Started through the bootstrap from a neutral directory, the
    process imports the intended tree, says so, and a report naming any other tree is refused."""
    import subprocess
    import sys
    SI = _m5_tool("source_identity")
    boot = Path(__file__).resolve().parents[2] / "dev" / "m5" / "_child_bootstrap.py"
    for name in ("intended", "other"):
        pkg = tmp_path / name / "PE"
        pkg.mkdir(parents=True)                                               # a namespace package, like the real PE (no __init__.py)
        (pkg / "who.py").write_text(f"import PE.part\nprint('{name}')\n")
        (pkg / "part.py").write_text("")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(tmp_path / "intended")
    # the defect: the current directory wins over PYTHONPATH
    wrong = subprocess.run([sys.executable, "-m", "PE.who"], env=env, cwd=str(tmp_path / "other"), capture_output=True, text=True)
    assert wrong.stdout.strip() == "other"
    # the control: a neutral directory, the bootstrap, and a report of what was loaded
    neutral = tmp_path / "neutral"
    neutral.mkdir()
    (neutral / "_child_bootstrap.py").write_text(boot.read_text())
    out = tmp_path / "origins.json"
    right = subprocess.run([sys.executable, str(neutral / "_child_bootstrap.py"), "PE.who"], cwd=str(neutral), capture_output=True,
                           text=True, env={**env, "PE_IMPORT_ORIGINS_OUT": str(out)})
    assert right.returncode == 0 and right.stdout.strip() == "intended", right.stderr
    origins = json.loads(out.read_text())
    assert set(origins["modules"]) == {"PE", "PE.who", "PE.part"} and origins["cwd"] == str(neutral)
    assert origins["package_path"] == [str(tmp_path / "intended" / "PE")]
    # a namespace package assembled from TWO directories (both trees on the path) is refused, whichever module won
    both = subprocess.run([sys.executable, str(neutral / "_child_bootstrap.py"), "PE.who"], cwd=str(neutral), capture_output=True, text=True,
                          env={**env, "PYTHONPATH": os.pathsep.join([str(tmp_path / "intended"), str(tmp_path / "other")]),
                               "PE_IMPORT_ORIGINS_OUT": str(tmp_path / "both.json")})
    assert both.returncode == 0
    with pytest.raises(SI.SourceIdentityError, match="assembled from"):
        SI.check_origins(json.loads((tmp_path / "both.json").read_text()), tmp_path / "intended", [], "child")
    ok = SI.check_origins(origins, tmp_path / "intended", [tmp_path / "other"], "child")
    assert ok["modules_checked"] == 2 and ok["all_under_expected_root"]      # PE itself is a namespace: its PATH is what is checked
    with pytest.raises(SI.SourceIdentityError, match="assembled from"):
        SI.check_origins(origins, tmp_path / "other", [], "child")                      # measured as the wrong variant
    with pytest.raises(SI.SourceIdentityError, match="inside"):
        SI.check_origins(origins, tmp_path / "intended", [tmp_path / "intended" / "PE"], "child")
    with pytest.raises(SI.SourceIdentityError, match="reported no module"):
        SI.check_origins({"modules": {}}, tmp_path / "intended", [], "child")            # no report is no proof
    # the report is written also when the module exits with an error
    (tmp_path / "intended" / "PE" / "fails.py").write_text("import sys\nsys.exit(3)\n")
    out.unlink()
    failed = subprocess.run([sys.executable, str(neutral / "_child_bootstrap.py"), "PE.fails"], cwd=str(neutral), capture_output=True,
                            text=True, env={**env, "PE_IMPORT_ORIGINS_OUT": str(out)})
    assert failed.returncode == 3 and "PE.fails" in json.loads(out.read_text())["modules"]


def test_m5_1c_benchmark_scripts_measure_their_own_checkout_and_share_one_cluster_configuration(monkeypatch):
    X = _m5_tool("common")
    origin = X.require_own_checkout()                                         # this suite imports the checkout it is part of
    assert origin["package_dir_resolved"] == str(Path(__file__).resolve().parents[2])
    env = X.child_env(TWIN_DATABASE_URL="x")
    assert os.path.isabs(env["PYTHONPATH"]) and (Path(env["PYTHONPATH"]) / "PE").resolve() == Path(__file__).resolve().parents[2]
    assert "DATABASE_URL" not in env
    monkeypatch.setattr(X, "REPO", Path("/some/other/checkout"))              # the script belongs to another checkout: refused
    with pytest.raises(SystemExit, match="source identity"):
        X.require_own_checkout()
    import ast
    src = (Path(__file__).resolve().parents[2] / "dev" / "m5" / "compare_import.py").read_text()
    settings = next(ast.literal_eval(n.value) for n in ast.walk(ast.parse(src))
                    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "BENCH_SETTINGS")
    assert settings == X.BENCH_SETTINGS                                        # the comparison driver uses the same cluster settings
    assert "import PE" not in src and "from PE" not in src                    # … and never imports the code it measures


# ---- M5.1c: several importers at once in ONE database (distinct runs) -----------------------------------------------
def test_m5_1c_three_distinct_runs_imported_concurrently_into_one_database_do_not_contaminate_each_other(new_twin, m4runs,
                                                                                                         bulk_run):
    """Runs A and B share every source record; the bulk run shares Microsoft's and OSM's. Imported at the same
    moment into one database, each must complete and reconcile with exactly its own rows — and the result must equal
    importing them one after another."""
    runs = {"a": m4runs["a"], "b": m4runs["b"], "c": bulk_run["run"]}
    mans = {"a": m4runs["manifest_a"], "b": m4runs["manifest_b"], "c": bulk_run["manifest"]}
    assert len({m["processing_run_id"] for m in mans.values()}) == 3
    seq = new_twin()
    for k in ("a", "b", "c"):
        assert _import(seq, runs[k], batch_rows=50)["outcome"] == "completed"
    db = new_twin()
    engines = [db.worker() for _ in runs]
    results, errors = _race(3, lambda i: I.import_run(engines[i], runs["abc"[i]], evidence_class=FIXTURE,
                                                      options=I.Options(log=lambda m: None, batch_rows=50)))
    for e in engines:
        e.dispose()
    assert errors == [None] * 3, [repr(e) for e in errors if e]
    for rep, k in zip(results, "abc"):
        assert rep["outcome"] == "completed" and rep["status"] == "PASS" and rep["reconciliation"]["status"] == "PASS", k
        assert all(v == 0 for v in rep["reconciliation"]["integrity"].values()), k
        assert sum(d["rows_existing"] for d in rep["datasets"]) == 0, k
        expected = sum(o["rows"] for o in mans[k]["outputs"] if o["dataset"] != "county_boundaries")
        assert sum(d["rows_read"] for d in rep["datasets"]) == expected, k
    sup, sup_seq = db.superuser(), seq.superuser()
    assert rows(sup, "SELECT status FROM v_m4_import_status ORDER BY processing_run_id") == [("complete",)] * 3
    per_run = """SELECT r.processing_run_id, (SELECT count(*) FROM m4_source_occurrence x WHERE x.run_no = r.run_no),
                        (SELECT count(*) FROM m4_source_footprint x WHERE x.run_no = r.run_no),
                        (SELECT count(*) FROM m4_candidate x WHERE x.run_no = r.run_no),
                        (SELECT count(*) FROM m4_candidate_member x WHERE x.run_no = r.run_no),
                        (SELECT count(*) FROM m4_match_pair x WHERE x.run_no = r.run_no)
                   FROM m4_run r ORDER BY 1"""
    assert rows(sup, per_run) == rows(sup_seq, per_run)                       # nothing lost, nothing extra, run by run
    shared = "SELECT count(*), count(DISTINCT (file_no, source_locator)) FROM source_record"
    assert rows(sup, shared) == rows(sup_seq, shared)                         # shared source records stored once, as sequentially
    assert rows(sup, shared)[0][0] == rows(sup, shared)[0][1]
    assert table_counts(sup, STAGING_TABLES) == {t: 0 for t in STAGING_TABLES}
    assert scalar(sup, "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'") == 0
    assert scalar(sup, "SELECT count(*) FROM m4_import_batch") == scalar(sup_seq, "SELECT count(*) FROM m4_import_batch")


# ---- M5.1c closure: source-identity and harness defects found in review (each test failed on 85bfbad) ----------------
def _repo_with_commit(tmp_path):
    repo = tmp_path / "repo"
    (repo / "twin").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text(".ci-work/\n")
    (repo / "twin/a.py").write_text("A = 1\n")
    (repo / "twin/run.sh").write_text("#!/bin/sh\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def test_m5_1c_closure_an_executable_bit_is_part_of_the_source_digest(tmp_path):
    """85bfbad hashed file CONTENT only: `chmod +x` left the digest unchanged, so two trees that execute differently
    could carry one digest."""
    SI = _m5_tool("source_identity")
    root = tmp_path / "t"
    (root / "twin").mkdir(parents=True)
    (root / "twin/run.sh").write_text("#!/bin/sh\n")
    before = SI.tree_digest(root)
    os.chmod(root / "twin/run.sh", 0o755)
    after = SI.tree_digest(root)
    assert after["sha256"] != before["sha256"] and after["implementation_sha256"] != before["implementation_sha256"]
    assert after["per_file"]["twin/run.sh"] != before["per_file"]["twin/run.sh"]
    os.chmod(root / "twin/run.sh", 0o750)                                   # only the executable bit counts (as in Git)
    assert SI.tree_digest(root)["sha256"] == after["sha256"]
    # and a mode change in the working tree is a modification of the candidate, visible against the baseline
    repo, base = _repo_with_commit(tmp_path)
    os.chmod(repo / "twin/run.sh", 0o755)
    b = SI.materialise_baseline(repo, base, tmp_path / "src" / "b")
    c = SI.materialise_candidate(repo, tmp_path / "src" / "c")
    assert SI.changed_between(b, c)["different_content"] == ["twin/run.sh"]
    assert os.access(Path(c["package_dir"]) / "twin/run.sh", os.X_OK) and not os.access(Path(b["package_dir"]) / "twin/run.sh", os.X_OK)


def test_m5_1c_closure_a_symlink_that_leaves_the_source_tree_is_refused(tmp_path):
    SI = _m5_tool("source_identity")
    repo, _ = _repo_with_commit(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("X = 'not part of the source'\n")
    (repo / "twin/inside.py").symlink_to("a.py")                            # inside the tree: kept, as a link
    c = SI.materialise_candidate(repo, tmp_path / "src" / "ok")
    assert Path(c["package_dir"], "twin/inside.py").is_symlink() and "twin/inside.py" in c["per_file"]
    for name, target in (("abs.py", str(outside)), ("rel.py", "../../outside.py"), ("dir", "/etc")):
        link = repo / "twin" / name
        link.symlink_to(target)
        with pytest.raises(SI.SourceIdentityError, match="leaves the source tree"):
            SI.materialise_candidate(repo, tmp_path / "src" / f"bad-{name}")
        link.unlink()
    with pytest.raises(SI.SourceIdentityError, match="leaves the source tree"):     # the digest refuses it as well
        bad = tmp_path / "t2"
        (bad / "twin").mkdir(parents=True)
        (bad / "twin/x.py").symlink_to(str(outside))
        SI.tree_digest(bad)


def test_m5_1c_closure_untracked_generated_artefacts_and_datasets_are_excluded_and_recorded(tmp_path):
    """85bfbad relied on .gitignore alone: an untracked Parquet file, report or cache that is not ignored was copied
    into the candidate and hashed as source."""
    SI = _m5_tool("source_identity")
    repo, _ = _repo_with_commit(tmp_path)
    for rel in ("twin/new_module.py", "twin/data/run.parquet", "twin/out/evidence.pbf", "twin/x/__pycache__/m.cpython-310.pyc",
                "twin/reports/bench.json.gz", "twin/tmp/cache.duckdb", "twin/.pytest_cache/v/x"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x")
    c = SI.materialise_candidate(repo, tmp_path / "src" / "c")
    assert "twin/new_module.py" in c["per_file"]                            # untracked SOURCE is included
    excluded = {e["path"]: e["rule"] for e in c["excluded_untracked"]}
    assert set(excluded) == {"twin/data/run.parquet", "twin/out/evidence.pbf", "twin/x/__pycache__/m.cpython-310.pyc",
                             "twin/reports/bench.json.gz", "twin/tmp/cache.duckdb", "twin/.pytest_cache/v/x"}
    assert all(excluded.values()) and not any(p in c["per_file"] for p in excluded)
    assert not (Path(c["package_dir"]) / "twin/data/run.parquet").exists()
    assert c["exclusion_rules"] and all(r["reason"] for r in c["exclusion_rules"])
    # a TRACKED file is source whatever its suffix: the baseline would contain it too
    (repo / "twin/fixture.csv.gz").write_text("tracked")
    _git(repo, "add", "twin/fixture.csv.gz")
    assert "twin/fixture.csv.gz" in SI.materialise_candidate(repo, tmp_path / "src" / "c2")["per_file"]


def test_m5_1c_closure_a_submodule_cannot_be_snapshotted_silently(tmp_path):
    """A gitlink is listed by `git ls-files` but is a directory: 85bfbad recorded it as 'deleted in the working tree'
    and hashed nothing of it. It is refused instead (the repository has no submodule)."""
    SI = _m5_tool("source_identity")
    repo, _ = _repo_with_commit(tmp_path)
    _git(repo, "update-index", "--add", "--cacheinfo", "160000,0123456789abcdef0123456789abcdef01234567,vendor/sub")
    with pytest.raises(SI.SourceIdentityError, match="submodule"):
        SI.materialise_candidate(repo, tmp_path / "src" / "c")


def test_m5_1c_closure_missing_aliased_or_mutated_roots_are_refused(tmp_path):
    SI = _m5_tool("source_identity")
    repo, base = _repo_with_commit(tmp_path)
    (repo / "twin/a.py").write_text("A = 2\n")
    b = SI.materialise_baseline(repo, base, tmp_path / "src" / "b")
    c = SI.materialise_candidate(repo, tmp_path / "src" / "c")
    SI.verify_snapshot(c)                                                  # unchanged: accepted
    # mutation after the snapshot was taken: detected, file named
    (Path(c["package_dir"]) / "twin/a.py").write_text("A = 3\n")
    with pytest.raises(SI.SourceIdentityError, match="changed since it was taken.*twin/a.py"):
        SI.verify_snapshot(c)
    (Path(c["package_dir"]) / "twin/a.py").write_text("A = 2\n")
    (Path(c["package_dir"]) / "twin/extra.py").write_text("")
    with pytest.raises(SI.SourceIdentityError, match="changed since it was taken.*twin/extra.py"):
        SI.verify_snapshot(c)
    (Path(c["package_dir"]) / "twin/extra.py").unlink()
    # a missing package directory: a SourceIdentityError, never an unrelated crash (85bfbad: FileNotFoundError)
    gone = dict(c, root=str(tmp_path / "nowhere"), package_dir=str(tmp_path / "nowhere" / "PE"))
    with pytest.raises(SI.SourceIdentityError, match="not a real directory"):
        SI.require_distinct(b, gone, repo)
    # the candidate root given as a symlink to the baseline root: the same directory
    alias = tmp_path / "alias"
    alias.symlink_to(b["root"])
    with pytest.raises(SI.SourceIdentityError, match="same directory or nested"):
        SI.require_distinct(b, dict(c, root=str(alias), package_dir=str(alias / "PE")), repo)
    # the checkout itself offered as a variant
    co = tmp_path / "co"
    co.mkdir()
    (co / "PE").symlink_to(repo)
    with pytest.raises(SI.SourceIdentityError, match="not a real directory|is the checkout|same directory as the checkout"):
        SI.require_distinct(b, dict(c, root=str(co), package_dir=str(co / "PE")), repo)


def test_m5_1c_closure_the_child_proves_the_content_it_executed_not_only_the_path(tmp_path):
    """85bfbad compared module PATHS: a file changed inside the snapshot after it was hashed would still pass. The child
    now reports the SHA-256 of every module file it loaded, and each must equal the snapshot's digest of that file."""
    import subprocess
    import sys
    SI = _m5_tool("source_identity")
    boot = Path(__file__).resolve().parents[2] / "dev" / "m5" / "_child_bootstrap.py"
    root = tmp_path / "snap"
    (root / "PE" / "twin").mkdir(parents=True)
    (root / "PE" / "twin" / "run.py").write_text("import PE.twin.helper\nprint('ran')\n")
    (root / "PE" / "twin" / "helper.py").write_text("H = 1\n")
    snap = {"root": str(root), "package_dir": str(root / "PE"), "per_file": SI.tree_digest(root / "PE")["per_file"]}
    neutral = tmp_path / "neutral"
    neutral.mkdir()
    (neutral / "_child_bootstrap.py").write_text(boot.read_text())
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(PYTHONPATH=str(root), PE_IMPORT_ORIGINS_OUT=str(tmp_path / "o.json"))
    r = subprocess.run([sys.executable, str(neutral / "_child_bootstrap.py"), "PE.twin.run"], cwd=str(neutral), env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "ran", r.stderr
    origins = json.loads((tmp_path / "o.json").read_text())
    assert set(origins["module_sha256"]) == {"PE.twin.run", "PE.twin.helper"}
    assert origins["python"]["version"] and origins["python"]["executable"] == sys.executable
    ok = SI.check_origins(origins, root, [], "child", snapshot=snap)
    assert ok["modules_with_matching_content"] == 2
    tampered = dict(snap, per_file=dict(snap["per_file"], **{"twin/helper.py": "0" * 64}))
    with pytest.raises(SI.SourceIdentityError, match="differs from the snapshot.*PE.twin.helper"):
        SI.check_origins(origins, root, [], "child", snapshot=tampered)
    no_digests = {k: v for k, v in origins.items() if k != "module_sha256"}
    with pytest.raises(SI.SourceIdentityError, match="no content digest"):
        SI.check_origins(no_digests, root, [], "child", snapshot=snap)


def test_m5_1c_closure_stale_benchmark_clusters_are_swept_and_a_live_one_is_never_touched(tmp_path):
    """The W1 benchmark was killed with its session: its cluster (2.97 GB) and postmaster.pid stayed behind. The next
    invocation removes such a directory only when its recorded postmaster is gone — and refuses to start while one
    is still running."""
    import subprocess
    import sys
    CI = _m5_tool("compare_import")
    pg = tmp_path / "pg"
    stale = pg / "pgstale" / "data"
    stale.mkdir(parents=True)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    (stale / "postmaster.pid").write_text(f"{dead.pid}\n{stale}\n")
    (pg / "pgnopid" / "data").mkdir(parents=True)                           # initdb never finished: no pid file at all
    swept = CI.sweep_stale_clusters(pg)
    assert sorted(Path(s["dir"]).name for s in swept) == ["pgnopid", "pgstale"] and not (pg / "pgstale").exists()
    live_dir = pg / "pglive" / "data"
    live_dir.mkdir(parents=True)
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(live_dir)])
    try:
        (live_dir / "postmaster.pid").write_text(f"{live.pid}\n{live_dir}\n")
        with pytest.raises(SystemExit, match="still running"):
            CI.sweep_stale_clusters(pg)
        assert live_dir.exists()
    finally:
        live.kill()
        live.wait()
    with pytest.raises(ValueError, match="outside"):
        CI.remove_inside(tmp_path / "elsewhere", pg)


def test_m5_1c_closure_a_unit_verifies_that_every_database_starts_empty(new_twin, m4runs):
    U = _m5_tool("_bench_unit")
    from PE.twin import migrate as M
    db = new_twin()
    con = U.connect(db.cluster.port, db.name, user=db.cluster.superuser)
    try:
        state = U.verify_initial_state(con, M.latest_version())
        assert state["status"] == "PASS" and state["schema_version"] == M.latest_version()
        assert state["rows_in_evidence_identity_and_staging_tables"] == 0 and state["tables_checked"] >= 30
        assert _import(db, m4runs["a"])["outcome"] == "completed"
        dirty = U.verify_initial_state(con, M.latest_version())
        assert dirty["status"] == "FAIL" and dirty["rows_in_evidence_identity_and_staging_tables"] > 0
        assert U.verify_initial_state(con, M.latest_version() + 1)["status"] == "FAIL"     # another schema version
    finally:
        con.close()


def test_m5_1c_closure_an_interrupted_comparison_stops_its_unit_and_cluster_and_removes_its_snapshots(m4runs, tmp_path):
    """SIGTERM (and SIGHUP, SIGINT) to the driver: the running unit's process group is stopped, the cluster is stopped and
    its directory removed, the source snapshots are removed, and the comparison reports nothing as measured."""
    import signal
    import subprocess
    import sys
    import time as _t
    repo = Path(__file__).resolve().parents[2]
    out = tmp_path / "cmp"
    proc = subprocess.Popen([sys.executable, str(repo / "dev/m5/compare_import.py"), "--run-dir", str(m4runs["a"]),
                             "--baseline-rev", "e56e2e9ad9d1c3e47566028e85d9a0845692ee8e", "--out", str(out), "--workers", "1",
                             "--min-free-gb", "1", "--import-arg=--evidence-class", "--import-arg=artificial_test_fixture"],
                            cwd=str(tmp_path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    deadline = _t.monotonic() + 180
    while not list((out / "runs-w1").glob("*.unit.log")) and proc.poll() is None and _t.monotonic() < deadline:
        _t.sleep(0.2)
    assert proc.poll() is None, proc.stdout.read()
    _t.sleep(1.5)                                                           # the unit is provisioning / importing
    proc.send_signal(signal.SIGTERM)
    output, _ = proc.communicate(timeout=120)
    assert proc.returncode not in (0, None), output
    assert "interrupted" in output.lower()
    pg = out / "work" / "pg"
    assert not pg.exists() or not any(pg.iterdir()), list(pg.iterdir())    # the cluster directory is gone
    assert not (out / "work" / "src").exists() or not any((out / "work" / "src").iterdir())
    # A signalled process group is gone when the kernel has reaped it, which is not the instant the driver exits: in
    # a full suite run on a loaded host one process was still listed for a moment (WS1.b: 1 failure in 432 at commit
    # 00525e1, 4 passes of 4 alone). The property is unchanged — NO process survives — and is given 15 s to hold.
    deadline = _t.monotonic() + 15
    while True:
        left = subprocess.run(["pgrep", "-f", str(out)], capture_output=True, text=True).stdout.split()
        if not left or _t.monotonic() > deadline:
            break
        _t.sleep(0.25)
    assert left == [], left                                                 # no process of this comparison survives
    assert not (out / "import-comparison-w1.json").exists()                 # nothing is reported as measured
    report = json.loads((out / "interrupted-w1.json").read_text())
    assert report["status"] == "NOT VERIFIED" and report["signal"] == "SIGTERM" and report["cleanup"]["cluster_removed"]


# ---- the host lock of measured runs (dev/m5/host_lock.py) -------------------------------------------------------------
def _lock_env(tmp_path) -> dict:
    return {**{k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, "PE_HOST_LOCK_DIR": str(tmp_path / "locks")}


HOLDER = """
import sys, time
sys.path.insert(0, sys.argv[1])
import host_lock
held = host_lock.acquire("a measured run of another session (test)", suite_lock=False)
print("held", flush=True)
time.sleep(600)
"""


def test_two_measured_runs_never_share_the_host_and_a_killed_holder_leaves_no_lock(tmp_path):
    """Sessions on this host do not see each other's processes or /tmp (separate PID namespaces): `pgrep` finds no
    other importer although one runs. The host lock is a flock on a path every session sees — held by the kernel for
    exactly as long as the holder lives."""
    import signal
    import subprocess
    import sys
    HL = _m5_tool("host_lock")
    env = _lock_env(tmp_path)
    m5 = str(Path(__file__).resolve().parents[2] / "dev" / "m5")
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, m5], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held", holder.stderr.read()
        note = json.loads((tmp_path / "locks" / "heavy-workload.holder.json").read_text())
        assert note["purpose"] == "a measured run of another session (test)" and "pid" not in note
        # a second run — another process, as another session would be — is refused at once and says who holds the host
        second = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import host_lock; "
                                                       "host_lock.acquire('second', suite_lock=False)", m5],
                                env=env, capture_output=True, text=True, timeout=60)
        assert second.returncode == 75, second.stderr
        assert "REFUSED" in second.stderr and "a measured run of another session (test)" in second.stderr
        with pytest.raises(SystemExit) as refused:
            HL.acquire("third, in this process", suite_lock=False, env=env)
        assert refused.value.code == 75
        assert HL.status(env)["held"] is True and HL.status(env)["stale_note"] is False     # asked of the kernel, not of the note
        # SIGKILL cannot be handled: the kernel releases the lock with the process, and the next run starts
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=30)
        # … its note is still there, and is reported as what it is: stale — the lock itself is free
        st = HL.status(env)
        assert (st["held"], st["stale_note"]) == (False, True) and st["note"]["purpose"] == "a measured run of another session (test)"
        held = HL.acquire("the next run", suite_lock=False, env=env)
        try:
            assert json.loads((tmp_path / "locks" / "heavy-workload.holder.json").read_text())["purpose"] == "the next run"
        finally:
            held.release()
        assert not (tmp_path / "locks" / "heavy-workload.holder.json").exists()        # its own note is removed with it
        assert HL.status(env) == {"held": False, "note": None, "stale_note": False}
        # an orderly exit removes the note without an explicit release (a comparison stopped by a signal exits this way)
        tidy = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import host_lock; "
                                                     "host_lock.acquire('exits normally', suite_lock=False)", m5],
                              env=env, capture_output=True, text=True, timeout=60)
        assert tidy.returncode == 0 and not (tmp_path / "locks" / "heavy-workload.holder.json").exists(), tidy.stderr
        assert (tmp_path / "locks" / "heavy-workload.lock").exists()                    # the lock file itself is never unlinked
    finally:
        if holder.poll() is None:
            holder.kill()


def test_a_measured_comparison_and_a_full_scale_import_are_refused_while_another_measured_run_holds_the_host(m4runs, tmp_path):
    """The acceptance comparison (no --import-arg) and the full-scale import take the lock BEFORE they create a
    directory, a snapshot or a cluster: a refused run leaves nothing behind and reports nothing. There is no option
    that skips the lock."""
    import subprocess
    import sys
    HL = _m5_tool("host_lock")
    env = _lock_env(tmp_path)
    repo = Path(__file__).resolve().parents[2]
    held = HL.acquire("the designated Stage II run (test)", suite_lock=False, env=env)
    try:
        out = tmp_path / "cmp"
        cmp_ = subprocess.run([sys.executable, str(repo / "dev/m5/compare_import.py"), "--run-dir", str(m4runs["a"]), "--baseline-rev",
                               "e56e2e9ad9d1c3e47566028e85d9a0845692ee8e", "--out", str(out), "--workers", "1", "--min-free-gb", "1"],
                              cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
        assert cmp_.returncode == 75, cmp_.stdout + cmp_.stderr
        assert "REFUSED" in cmp_.stderr and "the designated Stage II run (test)" in cmp_.stderr
        assert not out.exists()                                                        # no runs-w1, no snapshot, no cluster, no report
        full_out = tmp_path / "full"
        full = subprocess.run([sys.executable, str(repo / "dev/m5/import_benchmark.py"), "--run-dir", str(m4runs["a"]), "--out",
                               str(full_out), "--full", "--label", "full"], cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
                              env={**env, "PYTHONPATH": os.environ.get("PYTHONPATH", "")})
        assert full.returncode == 75, full.stdout + full.stderr
        assert "REFUSED" in full.stderr and not full_out.exists()
    finally:
        held.release()
    # with the host free, the same comparison is refused by the SUITE lock: this test session holds it (conftest), as
    # a running twin or weespas-postgres suite does — a measured run never starts beside a disk-heavy suite either
    cmp_ = subprocess.run([sys.executable, str(repo / "dev/m5/compare_import.py"), "--run-dir", str(m4runs["a"]), "--baseline-rev",
                           "e56e2e9ad9d1c3e47566028e85d9a0845692ee8e", "--out", str(tmp_path / "cmp2"), "--workers", "1", "--min-free-gb", "1"],
                          cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
    assert cmp_.returncode == 75 and "disk-heavy test suite or benchmark is running in this session" in cmp_.stderr, cmp_.stderr
    assert not (tmp_path / "cmp2").exists()
    assert not (tmp_path / "locks" / "heavy-workload.holder.json").exists()            # the refused run released the host lock it had taken
    for name in ("compare_import.py", "import_benchmark.py", "host_lock.py"):
        src = (repo / "dev" / "m5" / name).read_text()
        assert "--no-lock" not in src and "skip_lock" not in src and "SKIP_LOCK" not in src
