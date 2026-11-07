"""Finalized generations: filesystem protection against ACCIDENTAL modification (permission bits on
files and directories), cryptographic detection of DELIBERATE modification (manifest SHA-256 of every
artifact, the pointer's pin of the manifest), and the structural checks on Parquet partitions and
manifests. Permission bits are not immutability: the owner can chmod them back — every tamper case
below does exactly that, and is caught by the checksums, not by the permissions."""
from __future__ import annotations

import json
import os
import shutil

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import datasets

from ._dataset_helpers import TEMPLATE_AOIS, copy_parquet, make_generation, synthetic_entries, template  # noqa: F401

ROOT = os.geteuid() == 0          # root ignores permission bits: those assertions cannot hold


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    return d


def _unlock(path):
    """A DELIBERATE modification: what anyone owning the files can do (chmod them back)."""
    d = path if path.is_dir() else path.parent
    while True:
        os.chmod(d, 0o755)
        if d.name.startswith("gen-"):
            break
        d = d.parent
    if path.is_file():
        os.chmod(path, 0o644)


# ---- permission-based protection against accidental modification ---------------------------------

def test_finalized_files_and_directories_are_read_only(data, template):
    gen = make_generation(data, template)
    files = [p for p in gen.rglob("*") if p.is_file()]
    dirs = [gen, *[p for p in gen.rglob("*") if p.is_dir()]]
    assert files and all(not (p.stat().st_mode & 0o222) for p in files)
    assert all(not (d.stat().st_mode & 0o222) for d in dirs), [str(d) for d in dirs if d.stat().st_mode & 0o222]
    assert datasets.protection_state(gen)["sealed"]
    if not ROOT:
        part = gen / "parquet" / "buildings" / "aoi=huruma"
        with pytest.raises(PermissionError):
            (part / "data.parquet").open("r+b")                    # overwrite an artifact
        with pytest.raises(PermissionError):
            (part / "extra.parquet").write_bytes(b"x")             # add a file to a partition
        with pytest.raises(PermissionError):
            (part / "data.parquet").unlink()                       # delete an artifact
        with pytest.raises(PermissionError):
            (gen / "demo.duckdb").rename(gen / "other.duckdb")     # rename within the generation
        with pytest.raises(PermissionError):
            (gen / "notes.txt").write_text("x")                    # add a file at the top
        with pytest.raises(PermissionError):
            shutil.rmtree(gen / "parquet" / "env_index")           # remove a table
    datasets.validate_generation(gen)


def test_candidates_stay_writable_until_finalized_and_carried_copies_are_writable(data, template):
    active = make_generation(data, template, activate=True)
    cand = datasets.Candidate.create(data, base="active", carry_aois=["mombasa"])
    assert os.access(cand.dir, os.W_OK) and os.access(cand.parquet_dir, os.W_OK)
    carried = cand.parquet_dir / "subsidence" / "aoi=mombasa"
    assert os.access(carried, os.W_OK) and os.access(carried / "data.parquet", os.W_OK)
    copy_parquet(template, cand, ("huruma",))
    cand.write_partition("subsidence", "huruma", pq.read_table(template / "subsidence" / "aoi=huruma"
                                                               / "data.parquet"))
    gen = cand.finalize(producer={"tool": "test"}, aoi_entries=synthetic_entries(("huruma",)))
    assert datasets.protection_state(gen)["sealed"] and datasets.protection_state(active)["sealed"]


def test_ordinary_write_paths_refuse_a_finalized_generation(data, template):
    gen = make_generation(data, template, activate=True)
    sums = {p: datasets.sha256_file(p) for p in gen.rglob("*") if p.is_file()}
    handle = datasets.Candidate(data, gen.name, None)              # a writer pointed at it
    with pytest.raises(datasets.DatasetError, match="not a candidate"):
        handle.write_partition("buildings", "huruma", pa.table({"x": [1]}))
    with pytest.raises(datasets.DatasetError, match="not a candidate"):
        handle.finalize(producer={"tool": "test"}, aoi_entries=synthetic_entries())
    handle.fail("a failing writer must never mark a finalized (here: ACTIVE) generation failed")
    assert not (gen / datasets.MARK_FAILED).exists()
    assert {p: datasets.sha256_file(p) for p in gen.rglob("*") if p.is_file()} == sums
    datasets.validate_generation(gen)
    assert datasets.status(data)["valid"]


# ---- cryptographic detection of deliberate modification --------------------------------------------

def _flip_byte(gen):
    f = gen / "parquet" / "subsidence" / "aoi=huruma" / "data.parquet"
    _unlock(f)
    raw = bytearray(f.read_bytes())
    raw[len(raw) // 2] ^= 0x01                                     # same size, one bit
    f.write_bytes(bytes(raw))


def _append(gen):
    f = gen / "parquet" / "buildings" / "aoi=mombasa" / "data.parquet"
    _unlock(f)
    with open(f, "ab") as fh:
        fh.write(b"\0")


def _swap_database(gen, other):
    _unlock(gen / "demo.duckdb")
    os.unlink(gen / "demo.duckdb")
    shutil.copyfile(other / "demo.duckdb", gen / "demo.duckdb")


def _extra_file(gen):
    _unlock(gen / "parquet" / "env_index" / "aoi=huruma" / "data.parquet")
    (gen / "parquet" / "env_index" / "aoi=huruma" / "notes.txt").write_text("x")


def _hidden_file(gen):
    _unlock(gen / "parquet" / "buildings" / "aoi=huruma" / "data.parquet")
    shutil.copyfile(gen / "parquet" / "buildings" / "aoi=huruma" / "data.parquet",
                    gen / "parquet" / "buildings" / "aoi=huruma" / ".shadow.parquet")


def _wal(gen):
    _unlock(gen / "demo.duckdb")
    (gen / "demo.duckdb.wal").write_bytes(b"\0" * 64)


def _delete(gen):
    _unlock(gen / "parquet" / "coh_series" / "aoi=mombasa" / "data.parquet")
    os.unlink(gen / "parquet" / "coh_series" / "aoi=mombasa" / "data.parquet")


TAMPER = {"flip-one-bit": (_flip_byte, "checksum mismatch: parquet/subsidence/aoi=huruma"),
          "append": (_append, "checksum mismatch: parquet/buildings/aoi=mombasa/data.parquet (size)"),
          "swap-database": (_swap_database, "checksum mismatch: demo.duckdb"),
          "extra-file": (_extra_file, "unlisted ['parquet/env_index/aoi=huruma/notes.txt']"),
          "hidden-file": (_hidden_file, "unlisted ['parquet/buildings/aoi=huruma/.shadow.parquet']"),
          "wal-file": (_wal, "unlisted ['demo.duckdb.wal']"),
          "delete": (_delete, "missing ['parquet/coh_series/aoi=mombasa/data.parquet']")}


@pytest.mark.parametrize("case", sorted(TAMPER))
def test_deliberate_modification_is_detected_and_never_activated_or_served(data, template, case):
    from .test_api_generations import _client
    good = make_generation(data, template, activate=True)
    bad = make_generation(data, template)
    other = make_generation(data, template)
    fn, message = TAMPER[case]
    fn(bad, other) if case == "swap-database" else fn(bad)
    with pytest.raises(datasets.DatasetError) as e:
        datasets.validate_generation(bad)
    assert message in str(e.value), str(e.value)
    before = (data / "active.json").read_bytes()
    with pytest.raises(datasets.DatasetError):
        datasets.activate(data, bad)                                # refused …
    assert (data / "active.json").read_bytes() == before            # … and nothing changed
    log = [json.loads(x) for x in (data / "publications.log").read_text().splitlines()]
    assert log[-1]["event"] == "rejected" and log[-1]["generation_id"] == bad.name
    # Tamper with the ACTIVE generation: the API refuses to start on it.
    fn(good, other) if case == "swap-database" else fn(good)
    client, _ = _client()
    with pytest.raises(RuntimeError, match="refusing to serve it"):
        with client:
            pass


def test_an_edited_manifest_breaks_the_pointer_pin(data, template):
    from .test_api_generations import _client
    gen = make_generation(data, template, activate=True)
    m = datasets.load_manifest(gen)
    m["aois"]["huruma"]["limitations"].append("edited after publication")
    _unlock(gen / "manifest.json")
    (gen / "manifest.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    datasets.validate_generation(gen)                    # self-consistent on its own …
    with pytest.raises(datasets.DatasetError, match="does not match the active pointer"):
        datasets.load_active_manifest(data)              # … but not the manifest that was published
    assert not datasets.status(data)["valid"]
    client, _ = _client()
    with pytest.raises(RuntimeError, match="manifest does not match the active pointer"):
        with client:
            pass


def test_a_generation_finalized_before_sealing_is_valid_and_sealed_on_activation(data, template):
    """Legacy exception: generations finalized by 7d30e6f have read-only files but writable
    directories. They still validate (protection is reported, not a validity condition) and
    activating one seals it."""
    gen = make_generation(data, template)
    for d in [gen, *[p for p in gen.rglob("*") if p.is_dir()]]:
        os.chmod(d, 0o755)
    assert not datasets.protection_state(gen)["sealed"]
    datasets.validate_generation(gen)
    datasets.activate(data, gen)
    assert datasets.protection_state(gen)["sealed"]


# ---- missing / empty / invalid GeoParquet partitions -----------------------------------------------

def _write(c, table, code, fn):
    p = c.parquet_dir / table / f"aoi={code}" / "data.parquet"
    pq.write_table(fn(pq.read_table(p)), p)


PARTITIONS = [
    ("zero-byte-file", lambda c: (c.parquet_dir / "env_index" / "aoi=huruma" / "data.parquet").write_bytes(b""),
     "env_index/aoi=huruma: unreadable"),
    ("truncated-file", lambda c: (c.parquet_dir / "coh_series" / "aoi=mombasa" / "data.parquet").write_bytes(
        (c.parquet_dir / "coh_series" / "aoi=mombasa" / "data.parquet").read_bytes()[:100]),
     "coh_series/aoi=mombasa: unreadable"),
    ("two-data-files", lambda c: shutil.copyfile(c.parquet_dir / "subsidence" / "aoi=huruma" / "data.parquet",
                                                 c.parquet_dir / "subsidence" / "aoi=huruma" / "part-1.parquet"),
     "subsidence/aoi=huruma: expected one data file, found 2"),
    ("stray-file-in-partition", lambda c: (c.parquet_dir / "buildings" / "aoi=huruma" / "README").write_text("x"),
     "buildings/aoi=huruma: expected one data file"),
    ("stray-entry-in-table", lambda c: (c.parquet_dir / "env_index" / "scratch").mkdir(),
     "env_index: unexpected entries outside aoi= partitions"),
    ("unknown-aoi", lambda c: [shutil.copytree(c.parquet_dir / t / "aoi=huruma", c.parquet_dir / t / "aoi=atlantis")
                               for t in datasets.TABLES], "unknown AOI partition(s) ['atlantis']"),
    ("missing-partition", lambda c: shutil.rmtree(c.parquet_dir / "env_index" / "aoi=mombasa"),
     "env_index: partitions ['huruma'] ≠ buildings partitions"),
    ("rows-of-another-aoi", lambda c: shutil.copyfile(c.parquet_dir / "env_index" / "aoi=mombasa" / "data.parquet",
                                                      c.parquet_dir / "env_index" / "aoi=huruma" / "data.parquet"),
     "env_index/aoi=huruma: rows name AOI 'mombasa'"),
    ("wrong-column-type", lambda c: _write(c, "buildings", "huruma", lambda t: t.set_column(
        t.schema.get_field_index("height_m"), "height_m", pa.array([str(x) for x in t.column("height_m").to_pylist()]))),
     "column type(s) differ from the schema: ['height_m']"),
    ("missing-column", lambda c: _write(c, "subsidence", "huruma", lambda t: t.drop(["coherence"])),
     "missing column(s) ['coherence']"),
    ("duplicate-building", lambda c: _write(c, "buildings", "mombasa", lambda t: pa.concat_tables([t, t.slice(3, 1)])),
     "mombasa: 1 duplicate building_id(s)"),
    ("invalid-footprint", lambda c: _write(c, "buildings", "huruma", lambda t: t.set_column(
        t.schema.get_field_index("geom_wkb"), "geom_wkb", pa.array(
            [_bowtie() if i == 0 else v for i, v in enumerate(t.column("geom_wkb").to_pylist())], pa.binary()))),
     "huruma: 1 missing, empty or invalid footprint geometr(y/ies) (0 missing, 0 empty, 1 invalid)"),
    ("empty-footprint", lambda c: _write(c, "buildings", "huruma", lambda t: t.set_column(
        t.schema.get_field_index("geom_wkb"), "geom_wkb", pa.array(
            [_empty() if i == 0 else v for i, v in enumerate(t.column("geom_wkb").to_pylist())], pa.binary()))),
     "(0 missing, 1 empty, 0 invalid)"),
]


def _bowtie() -> bytes:
    import shapely
    return shapely.to_wkb(shapely.Polygon([(36.87, -1.25), (36.871, -1.249), (36.871, -1.25), (36.87, -1.249)]))


def _empty() -> bytes:
    import shapely
    return shapely.to_wkb(shapely.Polygon())


@pytest.mark.parametrize("name, mutate, message", PARTITIONS, ids=[p[0] for p in PARTITIONS])
def test_invalid_partitions_and_duplicate_records_are_rejected(data, template, name, mutate, message):
    with pytest.raises(datasets.DatasetError) as e:
        make_generation(data, template, mutate=mutate)
    assert message in str(e.value), str(e.value)
    assert all(g["state"] == "failed" for g in datasets.list_generations(data))


# ---- manifest contradictions -------------------------------------------------------------------------

def _edit_manifest(gen, fn):
    m = datasets.load_manifest(gen)
    fn(m)
    _unlock(gen / "manifest.json")
    (gen / "manifest.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")


MANIFEST = [
    ("totals", lambda m: m["totals"].update(buildings=m["totals"]["buildings"] + 1), "manifest totals"),
    ("counts", lambda m: [m["aois"]["huruma"]["counts"].update(time_series=1),
                          m["totals"].update(time_series=1 + m["aois"]["mombasa"]["counts"]["time_series"])],
     "huruma: manifest counts"),
    ("unavailable-with-records", lambda m: m["aois"]["huruma"]["layers"]["velocity"].update(
        classification="unavailable"), "unavailable layer velocity claims"),
    ("duplicate-artifact", lambda m: m["artifacts"].append(dict(m["artifacts"][0])), "malformed or duplicate entries"),
    ("generation-id", lambda m: m.update(generation_id="gen-someone-else"), "≠ directory"),
    ("entry-generation-id", lambda m: m["aois"]["huruma"].update(generation_id="gen-someone-else"),
     "entry names generation"),
    ("schema-version", lambda m: m.update(schema_version=99), "schema_version 99 unsupported"),
    ("missing-aoi-entry", lambda m: [m["aois"].pop("mombasa"), m["totals"].update(
        {k: m["aois"]["huruma"]["counts"][k] for k in m["totals"]})], "manifest AOIs ['huruma'] ≠ parquet AOIs"),
    ("status-upgrade", lambda m: m["aois"]["huruma"].update(status="insar"), "contradicts its layers"),
    ("checksum-entry", lambda m: m["artifacts"][0].update(sha256="0" * 64), "checksum mismatch"),
]


@pytest.mark.parametrize("name, fn, message", MANIFEST, ids=[c[0] for c in MANIFEST])
def test_manifest_contradictions_are_rejected(data, template, name, fn, message):
    gen = make_generation(data, template)
    _edit_manifest(gen, fn)
    with pytest.raises(datasets.DatasetError) as e:
        datasets.validate_generation(gen)
    assert message in str(e.value), str(e.value)
    with pytest.raises(datasets.DatasetError):
        datasets.activate(data, gen)
    assert datasets.read_pointer(data) is None


def test_every_template_aoi_is_covered(template):
    assert sorted(p.name.split("=")[1] for p in (template / "buildings").iterdir()) == sorted(TEMPLATE_AOIS)
