"""Provenance, publication, rollback and seeding of dataset generations (scripts/datasets.py,
scripts/provenance.py, scripts/seed_synthetic.py, scripts/join_insar.py). Every test uses a
private temporary data directory; nothing touches backend/data.

Failure-injection points exercised (each preserves the previous active generation):
  F1 Parquet validation (empty / missing partition)      F5 artifact checksum (tampered file)
  F2 DuckDB build raises                                 F6 pointer replace interrupted (crash)
  F3 database validation (duplicate building ids)        F7 publication lock held (concurrency)
  F4 manifest / provenance validation (contradiction)    F8 join without --rebuild-db / seed failure
"""
from __future__ import annotations

import json
import os
import threading

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import datasets, provenance, seed_synthetic
from scripts import join_insar

from ._dataset_helpers import (TEMPLATE_AOIS, make_generation, make_measured_generation, measured_entry,
                               synthetic_entries, template)  # noqa: F401 (template is a fixture)


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    return d


def _ptr_bytes(d):
    return (d / "active.json").read_bytes()


# ---- provenance ----------------------------------------------------------------------------

def test_1_synthetic_data_can_never_be_reported_as_insar(data, template):
    entry = datasets.seeded_entry(datasets.aoi_registry.by_code("huruma"), "synthetic")
    assert provenance.derive_status(entry["layers"]) == "synthetic"
    forged = json.loads(json.dumps(entry))
    forged["status"] = "insar"
    assert any("contradicts its layers" in e for e in provenance.validate_aoi_entry("huruma", forged))
    forged["layers"]["velocity"]["classification"] = "measured"         # relabel without lineage
    errs = provenance.validate_aoi_entry("huruma", forged)
    assert any("no hashed input lineage" in e for e in errs)
    gen = make_generation(data, template, activate=True)
    assert {c: provenance.get_provenance(c) for c in TEMPLATE_AOIS} == {"huruma": "synthetic", "mombasa": "synthetic"}
    assert datasets.validate_generation(gen)["aois"]["huruma"]["status"] == "synthetic"


def test_2_a_partial_dataset_stays_distinguishable_and_needs_row_evidence(data, template, tmp_path):
    from ._dataset_helpers import make_rows_external
    e = datasets.seeded_entry(datasets.aoi_registry.by_code("huruma"), "open_buildings")
    assert e["status"] == "partial" and provenance.validate_aoi_entry("huruma", e) == []
    entries = synthetic_entries()
    entries["huruma"] = e
    gen = make_generation(data, template, entries=entries, mutate=lambda c: make_rows_external(c, "huruma"))
    m = datasets.validate_generation(gen)
    assert (m["aois"]["huruma"]["status"], m["aois"]["mombasa"]["status"]) == ("partial", "synthetic")
    # The same "partial" claim over rows that are still synthetic footprints is refused.
    with pytest.raises(datasets.DatasetError, match="footprints declared 'open_buildings' but rows say"):
        make_generation(data, template, entries=entries)


def test_3_missing_or_unreadable_provenance_fails_conservatively(data, template):
    assert provenance.get_provenance("huruma") == "synthetic"                 # nothing published
    (data / "active.json").write_text("{not json")
    assert provenance.get_provenance("huruma") == "synthetic"
    (data / "active.json").unlink()
    with pytest.raises(datasets.DatasetError, match="no provenance entry for mombasa"):
        make_generation(data, template, entries={"huruma": synthetic_entries()["huruma"]})


@pytest.mark.parametrize("mutation, message", [
    (lambda e: e["layers"]["velocity"].update(classification="real"), "unknown classification"),
    (lambda e: e["layers"]["footprints"].update(classification="measured"), "cannot be 'measured'"),
    (lambda e: e["layers"].pop("coherence"), "layer coherence missing"),
    (lambda e: e.update(status="partial"), "contradicts its layers"),
    (lambda e: e.update(status="real"), "unknown status"),
])
def test_4_invalid_or_contradictory_provenance_is_rejected(mutation, message):
    e = datasets.seeded_entry(datasets.aoi_registry.by_code("mombasa"), "synthetic")
    mutation(e)
    assert any(message in x for x in provenance.validate_aoi_entry("mombasa", e)), provenance.validate_aoi_entry("mombasa", e)


def test_5_single_look_never_carries_east_west_drift(data, template, tmp_path):
    e = measured_entry("huruma", tmp_path)                      # the real join's entry builder
    assert e["processing_mode"]["processed"] == "single_look"
    assert e["layers"]["horizontal_drift"]["classification"] == "unavailable"
    forged = json.loads(json.dumps(e))
    forged["layers"]["horizontal_drift"] = dict(forged["layers"]["velocity"])   # "measured" drift
    assert any("requires a validated ASC+DESC decomposition" in x
               for x in provenance.validate_aoi_entry("huruma", forged))
    # Rows that DO carry drift values under a single-look "unavailable" declaration are refused.
    from ._dataset_helpers import make_rows_external
    entries = synthetic_entries()
    entries["huruma"] = e
    with pytest.raises(datasets.DatasetError, match="east-west drift declared unavailable but"):
        make_generation(data, template, entries=entries,
                        mutate=lambda c: make_rows_external(c, "huruma", drop_ew=False))
    # Two looks: drift is measured only with both directions recorded.
    d = measured_entry("kileleshwa", tmp_path / "k", mode="decomposition")
    assert d["layers"]["horizontal_drift"]["classification"] == "measured"
    assert d["flight_directions"] == ["ASCENDING", "DESCENDING"]
    assert provenance.validate_aoi_entry("kileleshwa", d) == []


def test_6_layers_and_dataset_status_cannot_contradict(tmp_path):
    e = measured_entry("huruma", tmp_path)
    assert e["status"] == "insar" and provenance.validate_aoi_entry("huruma", e) == []
    half = json.loads(json.dumps(e))
    half["layers"]["coherence"] = datasets.seeded_entry(datasets.aoi_registry.by_code("huruma"),
                                                        "synthetic")["layers"]["coherence"]
    errs = provenance.validate_aoi_entry("huruma", half)
    assert any("must be measured together" in x for x in errs)
    assert any("contradicts its layers" in x for x in errs)


# ---- publication ---------------------------------------------------------------------------

def test_7_and_14_a_valid_candidate_is_published_as_one_complete_generation(data, template):
    gen = make_generation(data, template)
    assert datasets.read_pointer(data) is None                    # finalized ≠ published
    datasets.activate(data, gen)
    ptr = datasets.read_pointer(data)
    assert ptr["generation_id"] == gen.name
    assert ptr["manifest_sha256"] == datasets.sha256_file(gen / "manifest.json")
    assert datasets.active_db_path(data) == gen / "demo.duckdb"
    import duckdb
    con = duckdb.connect(str(datasets.active_db_path(data)), read_only=True)
    assert con.execute("SELECT generation_id FROM dataset_generation").fetchone()[0] == gen.name
    # every view reads THIS generation's parquet, not another one's
    assert str(gen / "parquet") in con.execute("SELECT sql FROM duckdb_views() WHERE view_name = 'buildings'").fetchone()[0]
    con.close()
    assert datasets.load_active_manifest(data)["generation_id"] == gen.name


def test_8_join_without_rebuild_db_cannot_activate_real_data(data, template, tmp_path, monkeypatch):
    base = make_generation(data, template, activate=True)
    before = _ptr_bytes(data)

    def fake_run_join(aoi, track):                            # what a successful join writes
        from ._dataset_helpers import copy_parquet, make_rows_external
        cand_dir = join_insar.PARQUET_ROOT.parent
        cand = datasets.Candidate(data, cand_dir.name, None)
        for t in datasets.TABLES:
            import shutil
            shutil.rmtree(cand.parquet_dir / t / f"aoi={aoi.code}", ignore_errors=True)
        copy_parquet(template, cand, (aoi.code,))
        make_rows_external(cand, aoi.code)
        return measured_entry(aoi.code, tmp_path)
    monkeypatch.setattr(join_insar, "run_join", fake_run_join)
    assert join_insar.main(["--aoi", "huruma"]) == 0
    assert _ptr_bytes(data) == before and provenance.get_provenance("huruma") == "synthetic"
    unfinished = [g for g in datasets.list_generations(data) if g["state"] == "candidate"]
    assert len(unfinished) == 1
    with pytest.raises(datasets.DatasetError, match="marked candidate"):
        datasets.activate(data, unfinished[0]["generation_id"])
    assert join_insar.main(["--aoi", "huruma", "--publish"]) == 2        # publish needs a rebuild
    assert _ptr_bytes(data) == before
    # With --rebuild-db the candidate is finalized and validated — still NOT active.
    assert join_insar.main(["--aoi", "huruma", "--rebuild-db"]) == 0
    assert _ptr_bytes(data) == before and provenance.get_provenance("huruma") == "synthetic"
    # Only --publish activates, and the claim then rests on the validated generation.
    assert join_insar.main(["--aoi", "huruma", "--rebuild-db", "--publish"]) == 0
    assert provenance.get_provenance("huruma") == "insar" and provenance.get_provenance("mombasa") == "synthetic"
    assert datasets.read_pointer(data)["previous_generation_id"] == base.name


@pytest.mark.parametrize("run", range(3))
@pytest.mark.parametrize("point", ["F1-parquet-empty", "F1-parquet-missing", "F2-db-build", "F3-db-duplicates",
                                   "F4-manifest-contradiction", "F5-checksum", "F6-interrupted-replace",
                                   "F7-lock-held"])
def test_9_to_13_and_17_every_failure_preserves_the_active_generation(data, template, tmp_path, monkeypatch, point, run):
    good = make_generation(data, template, activate=True)
    before = _ptr_bytes(data)
    good_sums = {p: datasets.sha256_file(p) for p in good.rglob("*") if p.is_file()}

    def empty(c):
        p = c.parquet_dir / "env_index" / "aoi=mombasa" / "data.parquet"
        pq.write_table(pq.read_table(p).slice(0, 0), p)

    def dup(c):
        p = c.parquet_dir / "buildings" / "aoi=huruma" / "data.parquet"
        t = pq.read_table(p)
        pq.write_table(pa.concat_tables([t, t.slice(0, 1)]), p)

    with pytest.raises(datasets.DatasetError):
        if point == "F1-parquet-empty":
            make_generation(data, template, mutate=empty)
        elif point == "F1-parquet-missing":
            import shutil
            make_generation(data, template, mutate=lambda c: shutil.rmtree(c.parquet_dir / "coh_series" / "aoi=huruma"))
        elif point == "F2-db-build":
            def boom(*a, **k):
                raise datasets.DatasetError("injected: DuckDB build failed")
            monkeypatch.setattr(datasets, "build_database", boom)
            make_generation(data, template)
        elif point == "F3-db-duplicates":
            make_generation(data, template, mutate=dup)
        elif point == "F4-manifest-contradiction":
            entries = synthetic_entries()
            entries["huruma"]["layers"]["horizontal_drift"]["classification"] = "measured"
            make_generation(data, template, entries=entries)
        elif point == "F5-checksum":
            bad = make_generation(data, template)
            f = bad / "parquet" / "subsidence" / "aoi=huruma" / "data.parquet"
            f.chmod(0o644)
            raw = bytearray(f.read_bytes())
            raw[len(raw) // 2] ^= 0xFF
            f.write_bytes(bytes(raw))
            datasets.activate(data, bad)
        elif point == "F6-interrupted-replace":
            other = make_generation(data, template)

            def crash(*a, **k):
                raise OSError("injected: power loss before rename")
            monkeypatch.setattr(datasets.os, "replace", crash)
            try:
                datasets.activate(data, other)
            except OSError as e:
                raise datasets.DatasetError(str(e)) from e
        elif point == "F7-lock-held":
            other = make_generation(data, template)
            with datasets.publication_lock(data):
                datasets.activate(data, other)
    assert _ptr_bytes(data) == before                                   # pointer untouched
    assert datasets.validate_generation(good)["generation_id"] == good.name
    assert {p: datasets.sha256_file(p) for p in good.rglob("*") if p.is_file()} == good_sums
    monkeypatch.undo()
    if point == "F6-interrupted-replace":                               # a leftover tmp pointer is harmless
        assert list(data.glob("active.json.tmp-*"))
        nxt = make_generation(data, template)
        datasets.activate(data, nxt)
        assert not list(data.glob("active.json.tmp-*")) and datasets.read_pointer(data)["generation_id"] == nxt.name


def test_15_rollback_restores_the_previous_generation_without_rebuilding(data, template, tmp_path):
    a = make_generation(data, template, activate=True)
    b = make_measured_generation(data, template, tmp_path, activate=True)
    assert provenance.get_provenance("huruma") == "insar"
    sums = {p: datasets.sha256_file(p) for p in a.rglob("*") if p.is_file()}
    datasets.rollback(data)
    ptr = datasets.read_pointer(data)
    assert ptr["generation_id"] == a.name and ptr["previous_generation_id"] == b.name
    assert provenance.get_provenance("huruma") == "synthetic"
    assert {p: datasets.sha256_file(p) for p in a.rglob("*") if p.is_file()} == sums     # not rebuilt
    datasets.validate_generation(b)                                      # and B is intact for a redo
    log = [json.loads(x) for x in (data / "publications.log").read_text().splitlines()]
    assert [x["action"] for x in log][-1] == "rollback"


def test_16_republishing_the_same_generation_changes_nothing(data, template):
    gen = make_generation(data, template, activate=True)
    before, log = _ptr_bytes(data), (data / "publications.log").read_text()
    sums = {p: datasets.sha256_file(p) for p in gen.rglob("*") if p.is_file()}
    for _ in range(3):
        datasets.activate(data, gen)
    assert _ptr_bytes(data) == before and (data / "publications.log").read_text() == log
    assert {p: datasets.sha256_file(p) for p in gen.rglob("*") if p.is_file()} == sums
    assert len(list((data / "generations").iterdir())) == 1


def test_17_concurrent_publishers_leave_one_consistent_pointer(data, template):
    gens = [make_generation(data, template) for _ in range(4)]
    results, barrier = [], threading.Barrier(len(gens))

    def publish(g):
        barrier.wait()
        try:
            datasets.activate(data, g)
            results.append(("ok", g.name))
        except datasets.PublishConflict:
            results.append(("conflict", g.name))
    threads = [threading.Thread(target=publish, args=(g,)) for g in gens]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ptr = datasets.read_pointer(data)
    winners = [n for r, n in results if r == "ok"]
    assert len(results) == 4 and winners and ptr["generation_id"] in winners
    datasets.validate_generation(datasets.generation_dir(data, ptr["generation_id"]))
    assert ptr["manifest_sha256"] == datasets.sha256_file(datasets.generation_dir(data, ptr["generation_id"]) / "manifest.json")
    assert len((data / "publications.log").read_text().splitlines()) == len(winners)


# ---- seeding -------------------------------------------------------------------------------

def test_18_seeding_never_replaces_measured_data(data, template, tmp_path):
    real = make_measured_generation(data, template, tmp_path, activate=True)
    new = seed_synthetic.seed(list(TEMPLATE_AOIS), publish=True, data_dir=data)
    assert provenance.get_provenance("huruma") == "insar"
    for t in datasets.TABLES:                                    # carried over byte for byte
        assert datasets.sha256_file(next((new / "parquet" / t / "aoi=huruma").glob("*.parquet"))) == \
            datasets.sha256_file(next((real / "parquet" / t / "aoi=huruma").glob("*.parquet")))
    assert datasets.load_manifest(new)["aois"]["huruma"]["carried_from"] == real.name
    assert seed_synthetic.reseed_aoi("huruma", rebuild_db=True) is False


def test_19_explicit_override_is_logged_and_reversible(data, template, tmp_path, capsys):
    real = make_measured_generation(data, template, tmp_path, activate=True)
    seed_synthetic.seed(["huruma"], publish=True, replace_measured=True, data_dir=data)
    out = capsys.readouterr().out
    assert "--replace-measured" in out and "huruma" in out and real.name in out
    assert provenance.get_provenance("huruma") == "synthetic"
    m = datasets.load_active_manifest(data)
    assert any(real.name in x for x in m["aois"]["huruma"]["limitations"])
    datasets.rollback(data)
    assert provenance.get_provenance("huruma") == "insar"


def test_20_a_failed_seed_leaves_the_active_generation_unchanged(data, template, monkeypatch):
    make_generation(data, template, activate=True)
    before = _ptr_bytes(data)

    def boom(*a, **k):
        raise RuntimeError("injected: DuckDB build failed during seeding")
    monkeypatch.setattr(datasets, "build_database", boom)
    with pytest.raises(RuntimeError, match="injected"):
        seed_synthetic.seed(["mombasa"], publish=True, data_dir=data)
    assert _ptr_bytes(data) == before
    assert any(g["state"] == "failed" for g in datasets.list_generations(data))


def test_seeding_is_deterministic(data, template):
    again = seed_synthetic.seed(["mombasa"], publish=False, data_dir=data)
    for t in datasets.TABLES:
        a = pq.read_table(next((template / t / "aoi=mombasa").glob("*.parquet")))
        b = pq.read_table(next((again / "parquet" / t / "aoi=mombasa").glob("*.parquet")))
        assert a.equals(b), t
    assert datasets.read_pointer(data) is None                     # not published without --publish


def test_finalized_generation_files_are_read_only(data, template):
    gen = make_generation(data, template)
    files = [p for p in gen.rglob("*") if p.is_file()]
    assert files and all(not (p.stat().st_mode & 0o222) for p in files)
    assert not os.access(gen / "demo.duckdb", os.W_OK) or os.geteuid() == 0
