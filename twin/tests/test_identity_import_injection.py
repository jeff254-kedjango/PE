"""M5.2 WS1 final security closure — names and keys that come FROM AN IMPORTED RUN never become SQL.

Found while closing the inherited Bandit B608 findings in twin/identity (three of them were not false positives):

  * the importer rendered every column NAME of a diagnostics file (`json_row` datasets) into a DuckDB SELECT, and the
    sampler did the same for every dataset — a Parquet file whose column is named like an expression was executed;
  * `verify --deep` builds a CASE from the manifest's source keys and passes the text through psycopg2's `mogrify`:
    a `%(name)s` inside a key was expanded as a placeholder, which closes the quoted literal around it.

A run directory is input: its files and its manifest are written by whoever produced it.
"""
from __future__ import annotations

import copy
import hashlib
import json
import shutil

import duckdb
import pytest

from PE.twin.identity import datasets as D
from PE.twin.identity import importer as I
from PE.twin.identity.sample import build_sample

from .identity_support import idb, m4runs, scalar, template  # noqa: F401

QUIET = I.Options(log=lambda m: None)
HOSTILE = ["x) FROM read_csv('/etc/hostname') --", 'a"b', "a b", "1a", "a;b", "a-b", "a.b", "", "x'y", "naïve"]


def test_only_plain_identifiers_are_accepted_as_file_column_names():
    assert D.unsafe_file_columns(["county_key", "h3_r9", "_private", "Mixed_Case9"]) == []
    assert D.unsafe_file_columns(HOSTILE) == HOSTILE
    assert D.unsafe_file_columns(["ok", None, 7]) == [None, 7]                       # not even a string
    assert D.unsafe_file_columns(["ok\n"]) == ["ok\n"]                               # fullmatch: nothing after the name
    json_row = [ds for ds in D.DATASETS.values() if ds.json_row]
    assert {ds.name for ds in json_row} == {"osm_relations", "osm_relation_members", "h3_r9_frame"}
    for ds in json_row:
        assert "'h3_r9': h3_r9" in D.load_select(ds, ["county_key", "h3_r9"])        # a real file's columns still render
        for name in HOSTILE:
            with pytest.raises(ValueError, match="not plain identifiers"):
                D.load_select(ds, ["county_key", name])


def _tampered_run(m4runs, tmp_path, dataset: str, column: str):                      # noqa: F811
    """A copy of fixture run A in which one file of `dataset` has an extra column with a hostile NAME — and a
    manifest that describes the tampered file correctly (size, checksum), as its author would write it."""
    run = tmp_path / "run"
    shutil.copytree(m4runs["a"], run)
    manifest = json.loads((run / "run-manifest.json").read_text())
    entry = next(o for o in manifest["outputs"] if o["dataset"] == dataset)
    path = run / entry["path"]
    tmp = path.with_suffix(".tmp.parquet")
    con = duckdb.connect()
    con.execute("COPY (SELECT *, 1 AS \"" + column.replace('"', '""') + "\" FROM read_parquet('" + str(path).replace("'", "''")
                + "')) TO '" + str(tmp).replace("'", "''") + "' (FORMAT parquet)")
    con.close()
    tmp.replace(path)
    entry["bytes"], entry["sha256"] = path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()
    (run / "run-manifest.json").write_text(json.dumps(manifest))
    return run, entry


def test_the_importer_refuses_a_diagnostics_file_whose_column_name_is_an_expression(m4runs, tmp_path):   # noqa: F811
    marker = tmp_path / "must-not-be-read.txt"
    marker.write_text("SECRET-MARKER-7f3a")
    column = f"x), read_text('{marker}') AS (y"
    run, entry = _tampered_run(m4runs, tmp_path, "h3_r9_frame", column)
    con = duckdb.connect()
    try:
        entries = [{"disposition": "load", "dataset": "h3_r9_frame", "path": entry["path"]}]
        with pytest.raises(I.Refused, match="not plain identifiers"):
            I.check_columns(con, run, entries)
        # the untouched file of the fixture passes the same check
        I.check_columns(con, m4runs["a"], entries)
        # the renderer itself refuses too (the backstop for a run imported before this check existed)
        with pytest.raises(ValueError, match="not plain identifiers"):
            D.load_select(D.DATASETS["h3_r9_frame"], I.file_columns(con, run / entry["path"]))
    finally:
        con.close()


def test_the_sampler_refuses_a_file_whose_column_name_is_an_expression(m4runs, tmp_path):               # noqa: F811
    run, entry = _tampered_run(m4runs, tmp_path, "building_candidates", "x, (SELECT 1) AS y")
    out = tmp_path / "sample"
    with pytest.raises(I.Refused, match="not plain identifiers"):
        build_sample(run, out, candidates=8, min_per_stratum=1, excluded_per_source=1, outside_per_source=1,
                     memory_limit="512MB", threads=1, log=lambda m: None)
    assert not (out / "run-manifest.json").exists()                                 # no sample was produced from it


def test_a_percent_sign_in_a_manifest_source_key_is_text_not_a_placeholder(idb, m4runs, tmp_path):      # noqa: F811
    """`verify --deep` with a manifest whose `sources` carries keys shaped like psycopg2 placeholders. Before the
    fix `mogrify` expanded `%(county_key)s` inside the quoted key (pasting a quoted value into the literal, which
    ends it) and failed outright on a bare `%`."""
    manifest = copy.deepcopy(m4runs["manifest_a"])
    manifest["sources"]["x%(county_key)s"] = {"source_id": "evil%(run_no)s"}
    manifest["sources"]["100%"] = {"source_id": "50% off"}
    manifest["sources"]["it's"] = {"source_id": "o'neil"}
    eng = idb.worker()
    try:
        run_no = scalar(eng, "SELECT run_no FROM m4_run WHERE processing_run_id = :r", r=manifest["processing_run_id"])
        entries = I.plan(m4runs["manifest_a"])
        out = I.deep_verify(eng, m4runs["a"], manifest, run_no, entries, QUIET, tmp_path)
    finally:
        eng.dispose()
    # the three extra branches match nothing; every dataset still reads back identical to its file
    assert len(out) == 27 and all(d["status"] == "PASS" and d["rows_file"] == d["rows_database"] for d in out)
    assert sum(d["rows_file"] for d in out) == 408
