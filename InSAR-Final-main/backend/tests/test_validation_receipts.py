"""Incremental validation through content-verified receipts (scripts/datasets.py, docs/DATASETS.md §13).

What is proven here:
  * reuse happens only for checks whose every input hashes — in this run — to the digest the receipt
    is bound to, from a trusted (pinned, finalized, validated, published) generation, under the same
    validation policy; anything else is scanned in full, with a bounded reason;
  * generation-wide checks run on every validation;
  * full and incremental validation reach the SAME conclusion with the SAME errors and statistics
    (differential tests over valid data and injected corruptions);
  * receipts survive / fail safely across interruption, tampering, policy and toolchain changes;
  * the API serves only after its startup validation passed, reusing receipts only when pinned.
"""
from __future__ import annotations

import json
import os
import shutil

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from scripts import aois, datasets

from ._dataset_helpers import (TEMPLATE_AOIS, copy_parquet, make_generation, synthetic_entries,  # noqa: F401
                               template)


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    monkeypatch.delenv("INSAR_VALIDATION_RECEIPTS", raising=False)
    monkeypatch.delenv("INSAR_VALIDATION_RECEIPT_EPOCH", raising=False)
    datasets._policy.cache_clear()
    yield d
    datasets._policy.cache_clear()


N_CHECKS = len(datasets._CHECKS)           # per AOI
LOCAL = [n for n, (t, _, _) in datasets._CHECKS.items() if len(t) == 1]


def _unlock(path):
    d = path if path.is_dir() else path.parent
    while True:
        os.chmod(d, 0o755)
        if d.name.startswith("gen-"):
            break
        d = d.parent
    if path.is_file():
        os.chmod(path, 0o644)


def _rewrite(path, fn):
    """Rewrite one Parquet file through `fn(table) -> table` (schema metadata kept)."""
    t = pq.read_table(path)
    meta = t.schema.metadata
    t = fn(t)
    pq.write_table(t.replace_schema_metadata(meta) if meta else t, path, compression="zstd")


def _scale(col, f):
    return lambda t: t.set_column(t.schema.get_field_index(col), col,
                                  pc.cast(pc.multiply(t.column(col), f), t.schema.field(col).type))


def _carry(data, change=None, codes=TEMPLATE_AOIS, receipts=None):
    """A candidate carrying `codes` from the active generation; `change(cand)` edits it first."""
    cand = datasets.Candidate.create(data, base="active", carry_aois=codes)
    if change:
        change(cand)
    cand.receipts = receipts
    return cand


def _finalize(cand, entries=None):
    return cand.finalize(producer={"tool": "test"}, aoi_entries=entries)


def _part(cand_or_gen, table, code="huruma"):
    d = cand_or_gen.parquet_dir if hasattr(cand_or_gen, "parquet_dir") else cand_or_gen / "parquet"
    return d / table / f"aoi={code}" / "data.parquet"


def _receipts(gen):
    return json.loads((gen / datasets.RECEIPTS).read_text())


def _report(gen, **kw):
    rep: dict = {}
    datasets.validate_generation(gen, report=rep, **kw)
    return rep["receipts"]


def _repin(data, gen):
    """Re-publish `gen` after a deliberate edit of its manifest (a legitimate operator re-pin)."""
    datasets.activate(data, gen, validated=True, reason="test-repin")


def _edit_receipts_and_manifest(gen, edit):
    """Edit the receipts AND record their new checksum in the manifest (consistent forgery)."""
    _unlock(gen / datasets.RECEIPTS)
    doc = _receipts(gen)
    edit(doc)
    raw = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode()
    (gen / datasets.RECEIPTS).write_bytes(raw)
    _unlock(gen / datasets.MANIFEST)
    m = json.loads((gen / datasets.MANIFEST).read_text())
    for a in m["artifacts"]:
        if a["path"] == datasets.RECEIPTS:
            a["sha256"], a["bytes"] = datasets._sha(raw), len(raw)
    (gen / datasets.MANIFEST).write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")


# ---- A. receipts: reuse, invalidation, trust ---------------------------------------------------------

def test_every_generation_records_bound_receipts(data, template):
    gen = make_generation(data, template, activate=True)
    doc = _receipts(gen)
    m = datasets.load_manifest(gen)
    arts = {a["path"]: a for a in m["artifacts"]}
    assert doc["format"] == datasets.RECEIPT_FORMAT and doc["generation_id"] == gen.name
    assert datasets.RECEIPTS in arts and m["validation"]["receipts"] == datasets.RECEIPTS
    assert len(doc["receipts"]) == N_CHECKS * len(TEMPLATE_AOIS)
    assert doc["policy"]["fingerprint"] == datasets.validation_policy()["fingerprint"]
    for r in doc["receipts"]:
        assert r["origin"]["generation_id"] == gen.name and r["reused_from"] is None
        assert r["check_fingerprint"] == datasets.validation_policy()["checks"][r["check"]]
        for i in r["inputs"]:                         # bound to the exact recorded bytes
            assert arts[i["path"]]["sha256"] == i["sha256"] and arts[i["path"]]["bytes"] == i["bytes"]
            assert i["aoi"] == r["aoi"] and i["path"].startswith(f"parquet/{i['table']}/aoi={r['aoi']}/")


def test_byte_identical_carry_reuses_every_check_but_hashes_everything(data, template):
    base = make_generation(data, template, activate=True)
    cand = _carry(data)
    gen = _finalize(cand)
    acc = cand.validation_report
    assert acc["mode"] == "incremental" and acc["source"]["generation_id"] == base.name
    assert acc["checks"] == {"total": N_CHECKS * 2, "reused": N_CHECKS * 2, "computed": 0,
                             "artifact_local": {"reused": len(LOCAL) * 2, "computed": 0},
                             "cross_artifact": {"reused": (N_CHECKS - len(LOCAL)) * 2, "computed": 0}}
    assert acc["artifacts"]["eligible"] == acc["artifacts"]["reused"] == acc["artifacts"]["total"] == 8
    assert acc["bytes"]["semantically_processed"] == 0
    assert acc["artifacts_hashed"] >= 8 + 2 and acc["bytes"]["hashed"] >= acc["bytes"]["data_artifacts"]
    # The new generation gets ITS OWN receipts: bound to it, origin preserved, source named.
    doc = _receipts(gen)
    assert doc["generation_id"] == gen.name
    assert all(r["origin"]["generation_id"] == base.name and r["reused_from"]["generation_id"] == base.name
               for r in doc["receipts"])
    m = datasets.load_manifest(gen)
    assert m["generation_id"] == gen.name and m["finalized_at"] and "published_at" not in m
    # Stand-alone, before publication: the active generation's receipts; after: its own.
    assert _report(gen)["source"]["relation"] == "active"
    datasets.activate(data, gen, validated=True)
    after = _report(gen)
    assert after["source"]["relation"] == "self-active" and after["checks"]["computed"] == 0


def test_a_changed_artifact_rescans_exactly_the_checks_that_read_it(data, template):
    make_generation(data, template, activate=True)
    cand = _carry(data, change=lambda c: _rewrite(_part(c, "subsidence"), _scale("displacement_mm", 1.001)))
    gen = _finalize(cand)
    scanned = {(r["check"], r["aoi"]) for r in _receipts(gen)["receipts"] if r["reused_from"] is None}
    assert scanned == {("ts", "huruma"), ("ts_values", "huruma")}       # every check reading it, nothing else
    acc = cand.validation_report
    assert acc["rejections"] == {"input-changed": 2} and acc["artifacts"]["fully_validated"] == 1
    assert acc["artifacts"]["eligible"] == acc["artifacts"]["reused"] == 7


def test_digest_mismatch_after_size_match_falls_back_to_a_scan(data, template, monkeypatch):
    """Force the pre-hash filter to pass and the digest to differ: the check must be scanned."""
    make_generation(data, template, activate=True)
    real = datasets._HashMeter.hash

    def lying(self, path):
        d = real(self, path)
        return ("0" * 64) if path.name == "data.parquet" and "coh_series/aoi=mombasa" in str(path) else d
    monkeypatch.setattr(datasets._HashMeter, "hash", lying)
    cand = _carry(data)
    with pytest.raises(datasets.DatasetError, match="verification from disk failed"):
        _finalize(cand)                                   # the recorded digest is wrong → caught later
    acc = cand.validation_report
    assert acc["rejections"] == {"input-changed": 3}      # coh, coh_orphans, packed of mombasa: nothing else
    assert acc["checks"]["computed"] == 3


@pytest.mark.parametrize("how", ["rules_version", "check_sql", "toolchain", "operator_epoch", "schema"])
def test_validator_policy_changes_invalidate_exactly_the_affected_receipts(data, template, monkeypatch, how):
    make_generation(data, template, activate=True)
    if how == "rules_version":
        monkeypatch.setattr(datasets, "VALIDATION_RULES_VERSION", datasets.VALIDATION_RULES_VERSION + 1)
        expect = N_CHECKS * 2
    elif how == "check_sql":
        tables, keys, sql = datasets._CHECKS["env"]
        monkeypatch.setitem(datasets._CHECKS, "env", (tables, keys, sql + "\n"))
        expect = 2                                         # env for each AOI, nothing else
    elif how == "toolchain":
        import duckdb
        monkeypatch.setattr(duckdb, "__version__", duckdb.__version__ + "-upgraded")
        expect = N_CHECKS * 2
    elif how == "operator_epoch":
        monkeypatch.setenv("INSAR_VALIDATION_RECEIPT_EPOCH", "2026-11-incident")
        expect = N_CHECKS * 2
    else:
        from scripts import schemas
        s = schemas.ENV_SCHEMA
        monkeypatch.setattr(schemas, "ENV_SCHEMA", s.with_metadata({**(s.metadata or {}), b"v": b"2"}))
        expect = 2 * sum(1 for t, _, _ in datasets._CHECKS.values() if "env_index" in t)
    datasets._policy.cache_clear()
    cand = _carry(data)
    _finalize(cand)
    acc = cand.validation_report
    assert acc["checks"]["computed"] == expect
    assert acc["rejections"] == {"validation-policy-changed": expect}


def test_a_code_change_invalidates_exactly_that_checks_receipts(data, template, monkeypatch):
    """The fingerprint is of what the code DOES (bytecode, constants, defaults): changing the packed
    coherence decoder invalidates only `packed`; an identical re-definition invalidates nothing."""
    make_generation(data, template, activate=True)
    real = datasets._packed_coherence_stats
    clone = type(real)(real.__code__, real.__globals__, real.__name__, real.__defaults__, real.__closure__)
    monkeypatch.setattr(datasets, "_packed_coherence_stats", clone)
    datasets._policy.cache_clear()
    cand = _carry(data)
    _finalize(cand)
    assert cand.validation_report["checks"]["computed"] == 0             # same code: still reused

    def changed(parquet_file, batch=50_000):                              # a different decoder
        out = real(parquet_file, batch)
        out["packed_samples"] = out["packed_samples"]
        return out
    monkeypatch.setattr(datasets, "_packed_coherence_stats", changed)
    datasets._policy.cache_clear()
    cand = _carry(data)
    _finalize(cand)
    acc = cand.validation_report
    assert acc["rejections"] == {"validation-policy-changed": 2} and acc["checks"]["computed"] == 2


def test_forced_full_validation(data, template, monkeypatch):
    gen = make_generation(data, template, activate=True)
    assert _report(gen, receipts=False)["checks"]["reused"] == 0
    monkeypatch.setenv("INSAR_VALIDATION_RECEIPTS", "off")
    assert _report(gen)["checks"]["reused"] == 0
    cand = _carry(data)
    _finalize(cand)
    assert cand.validation_report["checks"]["reused"] == 0
    assert cand.validation_report["rejections"] == {"full-validation-requested": N_CHECKS * 2}


def test_tampered_receipts_are_detected_and_never_trusted(data, template):
    gen = make_generation(data, template, activate=True)
    f = gen / datasets.RECEIPTS
    _unlock(f)
    doc = json.loads(f.read_text())
    for r in doc["receipts"]:
        if r["check"] == "buildings":
            r["stats"]["building_duplicates"] += 1                        # a different claim
    f.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    with pytest.raises(datasets.DatasetError, match=f"checksum mismatch: {datasets.RECEIPTS}"):
        datasets.validate_generation(gen)
    cand = _carry(data)
    _finalize(cand)                                       # a candidate from it scans everything
    acc = cand.validation_report
    assert acc["source"] == {**acc["source"], "trusted": False, "reason": "source-receipts-checksum-mismatch"}
    assert acc["checks"]["reused"] == 0


def test_rewritten_manifest_is_not_a_source_and_is_not_served(data, template):
    gen = make_generation(data, template, activate=True)
    _unlock(gen / datasets.MANIFEST)
    m = json.loads((gen / datasets.MANIFEST).read_text())
    m["producer"]["note"] = "rewritten"
    (gen / datasets.MANIFEST).write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    src, why = datasets.load_receipt_source(data, gen.name, datasets.read_pointer(data)["manifest_sha256"], "t")
    assert src is None and why == "source-manifest-not-pinned"
    with pytest.raises(datasets.DatasetError, match="pinned SHA-256"):
        datasets.validate_generation(gen, trusted_manifest_sha256=datasets.read_pointer(data)["manifest_sha256"])
    rep: dict = {}
    datasets.validate_generation(gen, report=rep)         # unpinned: full validation, still valid data
    assert rep["receipts"]["source"]["trusted"] is False and rep["receipts"]["checks"]["reused"] == 0


@pytest.mark.parametrize("edit,reason", [
    (lambda d: d["receipts"][0]["stats"].pop(next(iter(d["receipts"][0]["stats"]))), "receipt-incomplete"),
    (lambda d: d["receipts"][0]["inputs"][0].update(sha256="f" * 64), "receipt-contradicts-source-manifest"),
    (lambda d: d["receipts"][0].update(check_fingerprint="0" * 64), "validation-policy-changed"),
    (lambda d: d["receipts"][0]["inputs"].append(dict(d["receipts"][0]["inputs"][0])), "receipt-inputs-differ"),
    (lambda d: d["receipts"][0]["stats"].update({next(iter(d["receipts"][0]["stats"])): True}), "receipt-malformed"),
    (lambda d: d["receipts"].append(dict(d["receipts"][0])), "receipt-duplicated"),
])
def test_individually_bad_receipts_of_a_trusted_source_are_rejected_alone(data, template, edit, reason):
    gen = make_generation(data, template, activate=True)
    first = (_receipts(gen)["receipts"][0]["check"], _receipts(gen)["receipts"][0]["aoi"])
    _edit_receipts_and_manifest(gen, edit)
    _repin(data, gen)                                     # the forgery is published: the source is trusted
    cand = _carry(data)
    out = _finalize(cand)
    acc = cand.validation_report
    assert acc["rejections"] == {reason: 1}
    assert acc["checks"]["computed"] == 1 and acc["checks"]["reused"] == N_CHECKS * 2 - 1
    assert [(r["check"], r["aoi"]) for r in _receipts(out)["receipts"] if not r["reused_from"]] == [first]


@pytest.mark.parametrize("damage,reason", [
    (lambda d: d.update(format_version=99), "receipt-format-unsupported"),
    (lambda d: d.update(generation_id="gen-other"), "source-receipts-inconsistent"),
])
def test_a_receipt_store_of_another_format_or_generation_is_not_a_source(data, template, damage, reason):
    gen = make_generation(data, template, activate=True)
    _edit_receipts_and_manifest(gen, damage)
    _repin(data, gen)
    cand = _carry(data)
    _finalize(cand)
    assert cand.validation_report["source"]["reason"] == reason
    assert cand.validation_report["checks"]["reused"] == 0


def test_generation_without_receipts_is_validated_in_full(data, template):
    """A generation finalized before receipts existed (no receipts artifact) is never a source."""
    gen = make_generation(data, template, activate=True)
    _unlock(gen / datasets.RECEIPTS)
    (gen / datasets.RECEIPTS).unlink()
    _unlock(gen / datasets.MANIFEST)
    m = json.loads((gen / datasets.MANIFEST).read_text())
    m["artifacts"] = [a for a in m["artifacts"] if a["path"] != datasets.RECEIPTS]
    (gen / datasets.MANIFEST).write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    _repin(data, gen)
    assert _report(gen)["source"]["reason"] == "source-has-no-receipts"
    cand = _carry(data)
    _finalize(cand)
    assert cand.validation_report["checks"] == {**cand.validation_report["checks"], "reused": 0}


def test_unpublished_unfinalized_or_unvalidated_generations_are_never_sources(data, template):
    make_generation(data, template, activate=True)
    unpublished = make_generation(data, template)
    sha = datasets.sha256_file(unpublished / datasets.MANIFEST)
    assert datasets.load_receipt_source(data, unpublished.name, sha, "t") == (None, "source-not-published")
    cand = _carry(data)
    cand.base_pin = (unpublished.name, sha)               # even when named as the base
    _finalize(cand)
    assert cand.validation_report["source"]["reason"] == "source-not-published"
    open_cand = datasets.Candidate.create(data, base=None)
    assert datasets.load_receipt_source(data, open_cand.generation_id, "0" * 64, "t")[1] == "source-manifest-unreadable"
    # a validation failure recorded in the manifest
    pub = make_generation(data, template, activate=True)
    _unlock(pub / datasets.MANIFEST)
    m = json.loads((pub / datasets.MANIFEST).read_text())
    m["validation"]["evidence"] = "skipped"
    (pub / datasets.MANIFEST).write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    _repin(data, pub)
    assert datasets.load_receipt_source(data, pub.name, datasets.read_pointer(data)["manifest_sha256"], "t")[1] \
        == "source-not-validated"


def test_identical_bytes_under_another_logical_identity_are_not_reused(data, template):
    """Copied artifacts with identical content: the receipt is bound to the logical path too."""
    make_generation(data, template, activate=True)

    def rename(c):
        p = _part(c, "coh_series", "mombasa")
        p.rename(p.with_name("part-0.parquet"))
    cand = _carry(data, change=rename)
    gen = _finalize(cand)
    acc = cand.validation_report
    assert acc["rejections"] == {"input-identity-differs": 3}            # coh, coh_orphans, packed
    assert all(r["inputs"][0]["path"].endswith("part-0.parquet")
               for r in _receipts(gen)["receipts"] if r["check"] == "coh" and r["aoi"] == "mombasa")


def test_a_new_aoi_is_validated_in_full_and_the_registry_still_checked(data, template, tmp_path):
    make_generation(data, template, codes=("huruma",), entries=synthetic_entries(("huruma",)), activate=True)

    def add(c):
        for table in datasets.TABLES:
            shutil.copytree(template / table / "aoi=mombasa", c.parquet_dir / table / "aoi=mombasa")
            datasets.unseal_copy(c.parquet_dir / table / "aoi=mombasa")
    cand = _carry(data, change=add, codes=("huruma",))
    gen = _finalize(cand, entries=synthetic_entries(("mombasa",)))
    acc = cand.validation_report
    assert acc["checks"]["reused"] == N_CHECKS and acc["checks"]["computed"] == N_CHECKS
    assert acc["rejections"] == {"no-receipt": N_CHECKS}
    reg = pq.read_table(gen / "parquet" / "aoi_registry.parquet").column("aoi_code").to_pylist()
    assert sorted(reg) == ["huruma", "mombasa"]


def test_interrupted_receipt_persistence_never_leaves_a_source_and_retry_publishes_once(data, template, monkeypatch):
    good = make_generation(data, template, activate=True)
    before = (data / "active.json").read_bytes()
    for stage in ("receipts:write", "receipts:written"):
        def crash(name, stage=stage):
            if name == stage:
                raise OSError(f"injected crash at {stage}")
        monkeypatch.setattr(datasets, "_checkpoint", crash)
        cand = _carry(data)
        with pytest.raises(OSError, match="injected"):
            _finalize(cand)
        monkeypatch.undo()
        assert (cand.dir / datasets.MARK_FAILED).exists() and not (cand.dir / datasets.MANIFEST).exists()
        assert datasets.load_receipt_source(data, cand.generation_id, "0" * 64, "t")[0] is None
        assert (data / "active.json").read_bytes() == before
        datasets.validate_generation(good)
    retry = _carry(data)
    gen = _finalize(retry)
    assert retry.validation_report["checks"]["computed"] == 0
    datasets.activate(data, gen)
    commits = [r["generation_id"] for r in datasets.read_audit_log(data)[0] if r.get("event") == "commit"]
    assert commits == [good.name, gen.name] and datasets.verify_audit(data)["consistent"]


def test_receipts_stay_bounded_across_many_generations(data, template):
    make_generation(data, template, activate=True)
    sizes = []
    for _ in range(4):
        cand = _carry(data)
        gen = _finalize(cand)
        datasets.activate(data, gen, validated=True)
        sizes.append((gen / datasets.RECEIPTS).stat().st_size)
        assert all(r["reused_from"]["generation_id"] != gen.name for r in _receipts(gen)["receipts"])
    assert max(sizes) - min(sizes) < 64                    # no lineage chain accumulates


def test_concurrent_finalizes_from_the_same_base_both_reuse_and_both_validate(data, template):
    import threading
    make_generation(data, template, activate=True)
    cands = [_carry(data) for _ in range(2)]
    out, errs = [], []

    def run(c):
        try:
            out.append(_finalize(c))
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=run, args=(c,)) for c in cands]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len(out) == 2
    assert all(c.validation_report["checks"]["computed"] == 0 for c in cands)
    for g in out:
        datasets.validate_generation(g)


# ---- B. differential: full and incremental validation reach identical conclusions -------------------

def _outcome(fn):
    try:
        gen = fn()
        return ("accepted", json.dumps({r["check"] + "/" + r["aoi"]: r["stats"] for r in _receipts(gen)["receipts"]},
                                       sort_keys=True),
                json.dumps(datasets.load_manifest(gen)["aois"], sort_keys=True, default=str).replace(gen.name, "G"))
    except datasets.DatasetError as e:
        return ("rejected", list(e.errors) or [str(e)], None)


def _dup_building(c):
    _rewrite(_part(c, "buildings"), lambda t: pa.concat_tables([t, t.slice(0, 1)]))


def _invalid_geometry(c):
    import shapely
    bow = shapely.to_wkb(shapely.Polygon([(36.0, -1.0), (36.001, -1.001), (36.001, -1.0), (36.0, -1.001)]))

    def f(t):
        col = t.column("geom_wkb").to_pylist()
        col[0] = bow
        return t.set_column(t.schema.get_field_index("geom_wkb"), "geom_wkb", pa.array(col, t.schema.field("geom_wkb").type))
    _rewrite(_part(c, "buildings"), f)


def _env_orphan(c):
    def f(t):
        extra = t.slice(0, 1)
        return pa.concat_tables([t, extra.set_column(extra.schema.get_field_index("building_id"), "building_id",
                                                     pa.array([10 ** 9], pa.int64()))])
    _rewrite(_part(c, "env_index"), f)


def _coh_out_of_range(c):
    _rewrite(_part(c, "subsidence"), _scale("coherence", 3.0))


def _ts_duplicate_date(c):
    def f(t):
        d = t.column("observation_date").to_pylist()
        d[1] = d[0]
        return t.set_column(t.schema.get_field_index("observation_date"), "observation_date",
                            pa.array(d, t.schema.field("observation_date").type))
    _rewrite(_part(c, "subsidence"), f)


def _rows_name_other_aoi(c):
    def f(t):
        return t.set_column(t.schema.get_field_index("aoi_code"), "aoi_code",
                            pa.array(["mombasa"] * t.num_rows, t.schema.field("aoi_code").type))
    _rewrite(_part(c, "env_index"), f)


def _missing_partition(c):
    shutil.rmtree(c.parquet_dir / "coh_series" / "aoi=huruma")


def _claims_external_footprints(c):
    pass                                                  # the corruption is in the entries (below)


CORRUPTIONS = {"valid-unchanged": None, "valid-changed": lambda c: _rewrite(_part(c, "subsidence"),
                                                                             _scale("velocity_mm_yr", 1.002)),
               "duplicate-building": _dup_building, "invalid-geometry": _invalid_geometry,
               "orphan-env-row": _env_orphan, "coherence-out-of-range": _coh_out_of_range,
               "time-series-duplicate-date": _ts_duplicate_date, "rows-name-another-aoi": _rows_name_other_aoi,
               "incomplete-artifact-set": _missing_partition, "provenance-contradiction": _claims_external_footprints}


@pytest.mark.parametrize("case", list(CORRUPTIONS))
def test_differential_full_and_incremental_finalize_agree_exactly(data, template, case):
    make_generation(data, template, activate=True)
    entries = None
    if case == "provenance-contradiction":
        entries = {"huruma": datasets.seeded_entry(aois.by_code("huruma"), "open_buildings")}

    def run(receipts):
        return lambda: _finalize(_carry(data, change=CORRUPTIONS[case], receipts=receipts), entries)
    full, incr = _outcome(run(False)), _outcome(run(None))
    assert full == incr
    if case.startswith("valid"):
        assert full[0] == "accepted"
    else:
        assert full[0] == "rejected" and full[1]


@pytest.mark.parametrize("case", ["artifact-tampered", "receipts-tampered", "database-tampered", "claims-edited",
                                  "registry-tampered", "unfinalized"])
def test_differential_full_and_incremental_standalone_validation_agree_exactly(data, template, case):
    make_generation(data, template, activate=True)
    gen = _finalize(_carry(data))                          # unpublished: incremental vs the active one
    if case == "artifact-tampered":
        p = _part(gen, "buildings", "mombasa")
        _unlock(p)
        _rewrite(p, lambda t: t.slice(0, t.num_rows - 1))
    elif case == "receipts-tampered":
        _unlock(gen / datasets.RECEIPTS)
        (gen / datasets.RECEIPTS).write_text((gen / datasets.RECEIPTS).read_text().replace('"present": true', '"present":true', 1))
    elif case == "database-tampered":
        _unlock(gen / datasets.DB_FILE)
        with open(gen / datasets.DB_FILE, "r+b") as f:
            f.seek(4096)
            f.write(b"\0" * 16)
    elif case == "claims-edited":
        _unlock(gen / datasets.MANIFEST)
        m = json.loads((gen / datasets.MANIFEST).read_text())
        m["aois"]["huruma"]["layers"]["velocity"]["classification"] = "unavailable"
        (gen / datasets.MANIFEST).write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    elif case == "registry-tampered":
        p = gen / "parquet" / "aoi_registry.parquet"
        _unlock(p)
        pq.write_table(pq.read_table(p).slice(0, 1), p)
    else:
        _unlock(gen)
        (gen / datasets.MARK_CANDIDATE).write_text("x\n")

    def outcome(receipts):
        rep: dict = {}
        try:
            datasets.validate_generation(gen, receipts=receipts, report=rep)
            return ("accepted", None)
        except datasets.DatasetError as e:
            return ("rejected", e.errors or [str(e)])
    full, incr = outcome(False), outcome(None)
    assert full == incr and full[0] == "rejected"


def test_receipt_statistics_equal_a_full_scan_under_both_plans(data, template, monkeypatch):
    base = make_generation(data, template, activate=True)
    want = {(r["check"], r["aoi"]): r["stats"] for r in _receipts(base)["receipts"]}
    for rows in ("1", "100000000"):                         # per-AOI and grouped plans
        monkeypatch.setenv("INSAR_VALIDATION_STREAM_ROWS", rows)
        cand = _carry(data, receipts=False)
        got = {(r["check"], r["aoi"]): r["stats"] for r in _receipts(_finalize(cand))["receipts"]}
        assert got == want


def test_same_building_id_in_two_aois_is_not_a_duplicate_but_within_one_is(data, template):
    """The key is (aoi_code, building_id): ids may repeat across AOIs (the representative fixture
    does); a duplicate INSIDE a changed partition is caught whatever the unchanged partitions'
    receipts say."""
    make_generation(data, template, activate=True)
    hur = set(pq.read_table(template / "buildings" / "aoi=huruma" / "data.parquet").column("building_id").to_pylist())

    def collide(c):                                       # mombasa's ids moved onto huruma's
        for table in datasets.TABLES:
            p = _part(c, table, "mombasa")
            _rewrite(p, lambda t: t.set_column(t.schema.get_field_index("building_id"), "building_id",
                                               pc.subtract(t.column("building_id"), 100_000)))
    cand = _carry(data, change=collide)
    gen = _finalize(cand)
    mom = set(pq.read_table(_part(gen, "buildings", "mombasa")).column("building_id").to_pylist())
    assert hur & mom                                       # shared ids, accepted
    assert cand.validation_report["checks"]["computed"] == N_CHECKS          # mombasa rescanned
    datasets.activate(data, gen, validated=True)
    dup = _carry(data, change=_dup_building)
    with pytest.raises(datasets.DatasetError, match="duplicate building_id"):
        _finalize(dup)


# ---- C. API startup ----------------------------------------------------------------------------------

def _client():
    from .test_api_generations import _client as c
    return c()


def test_startup_reuses_its_own_pinned_receipts_and_reports_it(data, template):
    gen = make_generation(data, template, activate=True)
    client, main = _client()
    with client:
        h = client.get("/health/dataset").json()
        assert h["data_ready"] and h["loaded_generation_id"] == gen.name
        sv = h["startup_validation"]["receipts"]
        assert sv["mode"] == "incremental" and sv["source_relation"] == "self-pinned"
        assert sv["checks"]["computed"] == 0 and sv["checks"]["reused"] == N_CHECKS * 2
        assert sv["bytes"]["hashed"] >= sv["bytes"]["data_artifacts"]           # every artifact hashed
        assert set(h["startup_ms"]) >= {"resolve_ms", "validation_ms", "bundles_ms", "lifespan_to_ready_ms"}


def test_startup_after_a_validator_upgrade_revalidates_in_full_and_serves(data, template, monkeypatch):
    make_generation(data, template, activate=True)
    monkeypatch.setattr(datasets, "VALIDATION_RULES_VERSION", datasets.VALIDATION_RULES_VERSION + 1)
    datasets._policy.cache_clear()
    client, main = _client()
    with client:
        sv = client.get("/health/dataset").json()["startup_validation"]["receipts"]
        assert sv["checks"]["reused"] == 0 and sv["rejections"] == {"validation-policy-changed": N_CHECKS * 2}


@pytest.mark.parametrize("what", ["artifact", "receipts", "manifest", "unfinalized", "pointer"])
def test_startup_refuses_a_damaged_generation_even_with_receipts(data, template, what):
    gen = make_generation(data, template, activate=True)
    if what == "artifact":
        p = _part(gen, "subsidence", "mombasa")
        _unlock(p)
        _rewrite(p, _scale("velocity_mm_yr", 1.5))
    elif what == "receipts":
        _unlock(gen / datasets.RECEIPTS)
        (gen / datasets.RECEIPTS).write_text((gen / datasets.RECEIPTS).read_text() + " ")
    elif what == "manifest":
        def forge(d):
            for r in d["receipts"]:
                if r["check"] == "buildings":
                    r["stats"]["building_duplicates"] += 1
        _edit_receipts_and_manifest(gen, forge)                      # a consistent forgery, NOT re-pinned
    elif what == "unfinalized":
        _unlock(gen)
        (gen / datasets.MARK_CANDIDATE).write_text("x\n")
    else:
        (data / "active.json").write_text('{"generation_id": "gen-x", "manifest_sha256": "' + "0" * 64 + '"}')
    client, main = _client()
    with pytest.raises(RuntimeError, match="refusing|unusable|failed validation|does not exist|invalid"):
        with client:
            pass
    assert not main.db.bundles and main.db.con is None


def test_a_publication_during_startup_validation_never_changes_what_is_served(data, template, monkeypatch):
    """The API validates and serves the generation whose manifest it pinned; a publication that
    lands while its validator runs (here: incremental, from that generation's receipts) is served
    only after a restart, and the running process says so."""
    first = make_generation(data, template, activate=True)
    nxt = _finalize(_carry(data, change=lambda c: _rewrite(_part(c, "env_index"), _scale("composite_risk", 1.01))))
    monkeypatch.setenv("INSAR_STARTUP_VALIDATION", "inprocess")
    real = datasets.validate_generation
    seen = {}

    def publish_meanwhile(gen_dir, **kw):
        if "pin" not in seen:                              # once: finalize already validated it
            datasets.activate(data, nxt, validated=True)
        seen["pin"] = kw.get("trusted_manifest_sha256")
        return real(gen_dir, **kw)
    monkeypatch.setattr(datasets, "validate_generation", publish_meanwhile)
    client, main = _client()
    with client:
        h = client.get("/health/dataset").json()
        assert h["loaded_generation_id"] == first.name and h["active_generation_id"] == nxt.name
        assert h["restart_required"] and h["data_ready"]
        assert seen["pin"] == datasets.sha256_file(first / datasets.MANIFEST)
        sv = h["startup_validation"]["receipts"]
        assert sv["source_relation"] == "self-pinned" and sv["checks"]["computed"] == 0
        r = client.get("/aoi/huruma/bundle")
        assert r.headers["x-dataset-generation"] == first.name
    monkeypatch.setattr(datasets, "validate_generation", real)
    client, main = _client()
    with client:                                           # the restart serves the new one
        h = client.get("/health/dataset").json()
        assert h["loaded_generation_id"] == nxt.name and not h["restart_required"]
        assert h["startup_validation"]["receipts"]["checks"]["computed"] == 0
