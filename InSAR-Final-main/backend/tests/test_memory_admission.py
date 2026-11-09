"""Memory budget, admission and memory-failure safety (scripts/datasets.py `ValidationPlan`,
`memory_budget`, `admitted`; docs/DATASETS.md §12).

Memory exhaustion is INJECTED (MemoryError raised inside a scan, budgets set by
INSAR_MEMORY_BUDGET_MB) — the host is never actually exhausted. After every failure: no failed
candidate becomes active, the previous generation stays valid and served, the audit stays
consistent, no reservation or connection is left behind, and a retry publishes exactly once."""
from __future__ import annotations

import json
import os
import threading
import time

import pytest

from scripts import datasets

from ._dataset_helpers import TEMPLATE_AOIS, copy_parquet, make_generation, synthetic_entries, template  # noqa: F401


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    monkeypatch.setenv("INSAR_ADMISSION_DIR", str(tmp_path / "admission"))   # a private ledger
    for var in ("INSAR_MEMORY_BUDGET_MB", "INSAR_ADMISSION_WAIT_S", "INSAR_ADMISSION", "INSAR_ENV",
                "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    return d


def _open_handles(path) -> list[str]:
    out = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if str(path) in target:
            out.append(target)
    return out


def _no_reservations():
    return datasets.admission_status()["reservations"] == []


# ---- the plan ------------------------------------------------------------------------------------

def test_the_plan_is_bounded_and_streams_large_datasets(monkeypatch):
    for var in ("INSAR_VALIDATION_STREAM_ROWS", "INSAR_VALIDATION_GEOMETRY_BATCH", "INSAR_VALIDATION_THREADS"):
        monkeypatch.delenv(var, raising=False)                          # the defaults are what is tested
    small = {("subsidence", c): 36_000 for c in TEMPLATE_AOIS} | {("env_index", c): 13_500 for c in TEMPLATE_AOIS} \
        | {("buildings", c): 1_500 for c in TEMPLATE_AOIS}
    big = {k: v * 100 for k, v in small.items()}
    p_small, p_big = datasets.plan_validation(small), datasets.plan_validation(big)
    assert not p_small.per_aoi and p_big.per_aoi and p_big.workers == 1
    assert p_big.geometry_batch <= 25_000 and p_big.duckdb_threads <= 4
    # streamed per AOI, the working set follows one AOI, not the dataset
    assert p_big.rows["unit"] == [3_600_000, 1_350_000, 150_000]
    monkeypatch.setenv("INSAR_VALIDATION_STREAM_ROWS", "0")
    assert datasets.plan_validation(small).per_aoi


def test_per_aoi_and_grouped_plans_compute_identical_evidence(data, template):
    """The two plans run the same SQL with or without an AOI filter: same errors, counts and every
    statistic the evidence rules read — on valid rows and on rows breaking several rules."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    def compare(gen):
        pq_counts: dict = {}
        datasets.validate_parquet(gen / "parquet", row_counts=pq_counts)
        out = {}
        for per_aoi in (False, True):
            plan = datasets.plan_validation(pq_counts)
            plan.per_aoi = per_aoi
            with datasets._engine() as eng, datasets._attached(eng, gen / "demo.duckdb", read_only=True) as con:
                errs, counts, st = datasets._row_checks(con, TEMPLATE_AOIS, gen / "parquet", catalog="g", plan=plan)
            out[per_aoi] = (sorted(errs), counts, json.dumps(st, sort_keys=True, default=str))
        assert out[False] == out[True]
        return out[True][0]
    assert compare(make_generation(data, template)) == []
    gen = make_generation(data, template)
    for d in [gen, *[x for x in gen.rglob("*") if x.is_dir()]]:
        d.chmod(0o755)
    f = gen / "parquet" / "env_index" / "aoi=huruma" / "data.parquet"      # a duplicate and an orphan
    f.chmod(0o644)
    t = pq.read_table(f)
    extra = t.slice(0, 1)
    extra = extra.set_column(extra.schema.get_field_index("building_id"), "building_id", pa.array([10**9], pa.int64()))
    pq.write_table(pa.concat_tables([t, t.slice(0, 1), extra]), f)
    errs = compare(gen)
    assert any("not in buildings" in e for e in errs)


# ---- injected memory exhaustion -------------------------------------------------------------------

def _oom(*a, **k):
    raise MemoryError("injected: cannot allocate")


@pytest.mark.parametrize("where", ["_geometry_stats", "_packed_coherence_stats", "_identity_errors"])
def test_memory_exhaustion_while_finalizing_never_publishes_and_leaves_nothing_behind(data, template, monkeypatch, where):
    good = make_generation(data, template, activate=True)
    before = (data / "active.json").read_bytes()
    monkeypatch.setattr(datasets, where, _oom)
    cand = datasets.Candidate.create(data, base=None)
    copy_parquet(template, cand)
    # The rows are byte-identical to the active generation's, so receipts would legitimately skip
    # the scans whose exhaustion this injects: force them to run (full validation).
    cand.receipts = False
    with pytest.raises(MemoryError):
        cand.finalize(producer={"tool": "test"}, aoi_entries=synthetic_entries())
    monkeypatch.undo()
    assert (cand.dir / datasets.MARK_FAILED).exists()                    # never mistaken for finalized
    assert not (cand.dir / "manifest.json").exists()
    with pytest.raises(datasets.DatasetError, match="marked"):
        datasets.activate(data, cand.dir)
    assert (data / "active.json").read_bytes() == before
    datasets.validate_generation(good)                                   # the active one is intact
    assert datasets.verify_audit(data)["consistent"] and _no_reservations()
    assert not _open_handles(cand.dir)                                   # engine and files closed
    retry = make_generation(data, template)                              # a retry publishes once
    datasets.activate(data, retry)
    commits = [r for r in datasets.read_audit_log(data)[0] if r.get("event") == "commit"]
    assert [c["generation_id"] for c in commits] == [good.name, retry.name]
    assert datasets.verify_audit(data)["consistent"]


def test_memory_exhaustion_while_validating_for_activation_changes_nothing(data, template, monkeypatch):
    good = make_generation(data, template, activate=True)
    other = make_generation(data, template)
    before = (data / "active.json").read_bytes()
    monkeypatch.setattr(datasets, "_geometry_stats", _oom)
    monkeypatch.setenv("INSAR_VALIDATION_RECEIPTS", "off")   # identical rows: make the scan run
    with pytest.raises(MemoryError):
        datasets.activate(data, other)
    monkeypatch.undo()
    assert (data / "active.json").read_bytes() == before and not (data / datasets.INTENT).exists()
    assert datasets.verify_audit(data)["consistent"] and _no_reservations()
    datasets.activate(data, other)                                       # retry succeeds, once
    assert datasets.read_pointer(data)["generation_id"] == other.name
    assert sum(1 for r in datasets.read_audit_log(data)[0] if r.get("generation_id") == other.name) == 1
    assert good.name != other.name


# ---- admission: rejection, backpressure, stale reservations ------------------------------------------

def test_a_rejected_finalize_stays_a_retryable_candidate_and_changes_nothing(data, template, monkeypatch):
    good = make_generation(data, template, activate=True)
    before = (data / "active.json").read_bytes()
    cand = datasets.Candidate.create(data, base=None)
    copy_parquet(template, cand)
    monkeypatch.setenv("INSAR_MEMORY_BUDGET_MB", "1")                    # nothing fits
    monkeypatch.setenv("INSAR_ADMISSION_WAIT_S", "0")
    with pytest.raises(datasets.MemoryAdmissionRejected, match="needs .* MiB of working memory"):
        cand.finalize(producer={"tool": "test"}, aoi_entries=synthetic_entries())
    assert (cand.dir / datasets.MARK_CANDIDATE).exists() and not (cand.dir / datasets.MARK_FAILED).exists()
    assert (data / "active.json").read_bytes() == before and _no_reservations()
    with pytest.raises(datasets.MemoryAdmissionRejected):
        datasets.validate_generation(good)                               # validation alike: rejected,
    assert (data / "active.json").read_bytes() == before                  # nothing touched
    monkeypatch.delenv("INSAR_MEMORY_BUDGET_MB")
    gen = cand.finalize(producer={"tool": "test"}, aoi_entries=synthetic_entries())   # the retry
    datasets.activate(data, gen)
    assert datasets.read_pointer(data)["generation_id"] == gen.name and datasets.verify_audit(data)["consistent"]


def test_concurrent_validations_wait_for_room_instead_of_overcommitting(data, template, monkeypatch):
    gen = make_generation(data, template)
    need = datasets.plan_validation({("subsidence", "huruma"): 36_000}).estimate_bytes
    # room for exactly one reservation of this size above the absolute reserve
    budget_mb = (need * 1.5 / 2**20 + 512) / 0.8
    monkeypatch.setenv("INSAR_MEMORY_BUDGET_MB", f"{budget_mb:.0f}")
    monkeypatch.setenv("INSAR_ADMISSION_WAIT_S", "30")
    order, gate = [], threading.Event()

    def first():
        with datasets.admitted(need, "first"):
            order.append("first-in")
            gate.wait(5)
            time.sleep(0.5)
            order.append("first-out")

    def second():
        gate.set()
        with datasets.admitted(need, "second") as adm:
            order.append("second-in")
            assert adm["waited_s"] > 0.3                                # it waited (backpressure)
    t1 = threading.Thread(target=first)
    t1.start()
    while not order:
        time.sleep(0.01)
    assert len(datasets.admission_status()["reservations"]) == 1
    t2 = threading.Thread(target=second)
    t2.start()
    t1.join()
    t2.join()
    assert order == ["first-in", "first-out", "second-in"]
    with datasets.admitted(need, "a"):                                  # and without waiting: rejected
        with pytest.raises(datasets.MemoryAdmissionRejected):
            with datasets.admitted(need, "b", wait_s=0):
                pass
    assert _no_reservations()
    datasets.validate_generation(gen)


def test_reservations_of_dead_processes_are_released(data):
    led = datasets._admission_dir() / "ledger.json"
    led.write_text(json.dumps([{"id": "x", "pid": 999_999_999, "pid_start": "1", "bytes": 2**40, "op": "ghost"}]))
    st = datasets.admission_status()
    assert st["reservations"] == [] and st["reserved_bytes"] == 0
    b = datasets.memory_budget()
    assert b["usable_bytes"] <= b["detected_bytes"] * 0.8 and b["reserve_fraction"] == 0.2


# ---- the API keeps serving while background work fails ---------------------------------------------

def test_serving_continues_while_a_background_finalize_fails_or_is_rejected(data, template, monkeypatch):
    from .test_api_generations import _client
    good = make_generation(data, template, activate=True)
    client, main = _client()
    with client:
        etag = client.get("/aoi/huruma/bundle").headers["etag"]
        results = []

        def background():
            for mode in ("oom", "rejected"):
                cand = datasets.Candidate.create(data, base=None)
                copy_parquet(template, cand)
                try:
                    if mode == "oom":
                        with pytest.MonkeyPatch.context() as mp:
                            mp.setattr(datasets, "_geometry_stats", _oom)
                            cand.receipts = False        # identical rows: make the scan run
                            cand.finalize(producer={"tool": "t"}, aoi_entries=synthetic_entries())
                    else:
                        with pytest.MonkeyPatch.context() as mp:
                            mp.setenv("INSAR_MEMORY_BUDGET_MB", "1")
                            mp.setenv("INSAR_ADMISSION_WAIT_S", "0")
                            cand.finalize(producer={"tool": "t"}, aoi_entries=synthetic_entries())
                except (MemoryError, datasets.MemoryAdmissionRejected) as e:
                    results.append(type(e).__name__)
        t = threading.Thread(target=background)
        t.start()
        served = 0
        while t.is_alive() or served < 20:
            r = client.get("/aoi/mombasa/bundle" if served % 2 else "/aoi/huruma/bundle")
            assert r.status_code == 200 and r.headers["x-dataset-generation"] == good.name
            assert client.get("/health/dataset").json()["data_ready"]
            served += 1
        t.join()
        assert results == ["MemoryError", "MemoryAdmissionRejected"]
        assert client.get("/aoi/huruma/bundle").headers["etag"] == etag
    assert datasets.read_pointer(data)["generation_id"] == good.name and datasets.verify_audit(data)["consistent"]


def test_startup_refuses_when_its_validation_cannot_be_admitted(data, template, monkeypatch):
    from .test_api_generations import _client
    make_generation(data, template, activate=True)
    monkeypatch.setenv("INSAR_MEMORY_BUDGET_MB", "1")
    monkeypatch.setenv("INSAR_ADMISSION_WAIT_S", "0")
    client, main = _client()
    with pytest.raises(RuntimeError, match="refusing to serve it: .*needs .* MiB of working memory"):
        with client:
            pass
    assert main.db.con is None
