"""Crash-safe publication: the active pointer and its audit record are recoverable as one coherent
operation (scripts/datasets.py `activate` / `recover` / `verify_audit`, docs/DATASETS.md §10).

Failures are injected at every stage through `datasets._checkpoint`, two ways:
  Crash      a BaseException — nothing in-process handles it, exactly like the process dying there
  OSError    an I/O failure (ENOSPC / EIO) the publication must handle itself
After every scenario, and after recovery: the pointer is one complete, valid pointer (old or new,
never anything else), every publication has exactly ONE resolution in the log, the pointer agrees
with the last commit, no intent is left, and recovering again changes nothing (idempotent)."""
from __future__ import annotations

import errno
import json
import os
import threading

import pytest

from scripts import datasets

from ._dataset_helpers import make_generation, template  # noqa: F401 (template is a fixture)


class Crash(BaseException):
    """The process dies here."""


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    return d


@pytest.fixture
def two(data, template):
    """Generation A active (one committed publication), generation B finalized, not active."""
    a = make_generation(data, template, activate=True)
    b = make_generation(data, template)
    return a, b


def inject(monkeypatch, stage, exc, *, nth=1, persistent=False, before=None):
    seen: dict[str, int] = {}

    def checkpoint(name):
        seen[name] = seen.get(name, 0) + 1
        if name == stage and (seen[name] == nth or (persistent and seen[name] >= nth)):
            if before:
                before()
            raise exc
    monkeypatch.setattr(datasets, "_checkpoint", checkpoint)
    return seen


def enospc():
    return OSError(errno.ENOSPC, "No space left on device (injected)")


def log(data):
    return datasets.read_audit_log(data)[0]


def resolutions(data):
    out: dict = {}
    for r in log(data):
        if r.get("event", "commit") in ("commit", "aborted") and r.get("txn"):
            out.setdefault(r["txn"], []).append(r.get("event", "commit"))
    return out


def assert_coherent(data, expect):
    """Recover, then check every invariant; recover again and check nothing changed."""
    datasets.recover(data)
    ptr = datasets.read_pointer(data)
    assert ptr["generation_id"] == expect.name
    datasets.validate_generation(expect)
    assert ptr["manifest_sha256"] == datasets.sha256_file(expect / "manifest.json")
    audit = datasets.verify_audit(data)
    assert audit["consistent"], audit
    assert not audit["pending_intent"] and not (data / datasets.INTENT).exists()
    assert all(len(v) == 1 for v in resolutions(data).values()), resolutions(data)
    commits = [r for r in log(data) if r.get("event", "commit") == "commit"]
    assert commits[-1]["txn"] == ptr["txn"] and commits[-1]["generation_id"] == ptr["generation_id"]
    before = (data / datasets.LOG).read_bytes()
    assert datasets.recover(data) == {"pending": False}                       # idempotent
    assert (data / datasets.LOG).read_bytes() == before


# ---- crash (process death) at every stage --------------------------------------------------------

CRASHES = [
    # stage                      → generation active after recovery, recovered outcome
    ("intent:before", "a", None),            # nothing written
    ("intent:write", "a", "aborted"),        # an empty (torn) intent file
    ("pointer:before-replace", "a", "aborted"),
    ("pointer:after-replace", "b", "committed"),   # replaced, directory not yet fsynced
    ("commit:before", "b", "committed"),
    ("audit:write", "b", "committed"),       # the commit append itself
    ("audit:fsync", "b", None),              # commit line written, fsync not confirmed (found on recovery)
    ("clear:before", "b", None),             # committed; only the intent is left
]


@pytest.mark.parametrize("stage, active, outcome", CRASHES, ids=[c[0] for c in CRASHES])
def test_a_crash_at_any_publication_stage_is_recoverable(data, two, monkeypatch, stage, active, outcome):
    a, b = two
    inject(monkeypatch, stage, Crash(stage))
    with pytest.raises(Crash):
        datasets.activate(data, b)
    monkeypatch.undo()
    ptr = datasets.read_pointer(data)                                   # never torn: old or new
    assert ptr["generation_id"] in (a.name, b.name)
    pending = (data / datasets.INTENT).exists()
    assert pending == (stage != "intent:before")
    r = datasets.recover(data)
    if outcome:
        assert r["outcome"] == outcome
    assert_coherent(data, {"a": a, "b": b}[active])
    if active == "b":
        rec = [x for x in log(data) if x.get("txn") == datasets.read_pointer(data)["txn"]]
        assert len(rec) == 1 and rec[0]["event"] == "commit"


def test_a_torn_audit_append_is_recovered_without_losing_or_duplicating_records(data, two, monkeypatch):
    a, b = two

    def torn():
        with open(data / datasets.LOG, "ab") as f:          # half a record reached the disk
            f.write(b'{"event": "commit", "generation_id": "' + b.name.encode())
    inject(monkeypatch, "audit:write", Crash("torn"), before=torn)
    with pytest.raises(Crash):
        datasets.activate(data, b)
    monkeypatch.undo()
    assert datasets.read_audit_log(data)[1] == 1                       # one torn line, not a record
    assert_coherent(data, b)
    assert datasets.verify_audit(data)["torn_lines"] == 1
    datasets.activate(data, a)                                         # the log keeps working after it
    assert_coherent(data, a)


# ---- handled I/O failures ------------------------------------------------------------------------------

def test_intent_write_failure_publishes_nothing(data, two, monkeypatch):
    a, b = two
    inject(monkeypatch, "intent:write", enospc())
    with pytest.raises(datasets.PublicationFailed, match="intent could not be recorded"):
        datasets.activate(data, b)
    assert not (data / datasets.INTENT).exists()
    monkeypatch.undo()
    assert_coherent(data, a)


def test_pointer_write_failure_keeps_the_previous_generation_and_records_the_abort(data, two, monkeypatch):
    a, b = two
    inject(monkeypatch, "pointer:before-replace", enospc())
    with pytest.raises(datasets.PublicationFailed, match="not published"):
        datasets.activate(data, b)
    assert sum(v == ["aborted"] for v in resolutions(data).values()) == 1
    monkeypatch.undo()
    assert_coherent(data, a)


def test_directory_sync_failure_after_the_replace_restores_the_previous_pointer(data, two, monkeypatch):
    a, b = two
    inject(monkeypatch, "pointer:after-replace", OSError(errno.EIO, "fsync failed (injected)"))
    with pytest.raises(datasets.PublicationFailed):
        datasets.activate(data, b)
    assert datasets.read_pointer(data)["generation_id"] == a.name
    aborted = [r for r in log(data) if r.get("event") == "aborted"]
    assert len(aborted) == 1 and aborted[0]["generation_id"] == b.name
    monkeypatch.undo()
    assert_coherent(data, a)


def test_when_the_previous_pointer_cannot_be_restored_recovery_completes_the_publication(data, two, monkeypatch):
    a, b = two
    seen: dict = {}

    def checkpoint(name):
        seen[name] = seen.get(name, 0) + 1
        if name in ("pointer:after-replace", "restore:before-replace"):
            raise OSError(errno.EIO, f"{name} (injected)")
    monkeypatch.setattr(datasets, "_checkpoint", checkpoint)
    with pytest.raises(datasets.PublicationIncomplete, match="recover"):
        datasets.activate(data, b)
    assert datasets.read_pointer(data)["generation_id"] == b.name and (data / datasets.INTENT).exists()
    assert not datasets.verify_audit(data)["problems"]                 # pending, not contradictory
    monkeypatch.undo()
    assert datasets.recover(data)["outcome"] == "committed"
    assert_coherent(data, b)


def test_audit_log_write_failure_restores_the_previous_generation(data, two, monkeypatch):
    """The issue this milestone fixes: the pointer used to be replaced BEFORE the audit append, so a
    failed append left a new active generation with no audit record."""
    a, b = two
    inject(monkeypatch, "audit:write", enospc())                         # the commit append fails once
    with pytest.raises(datasets.PublicationFailed, match="audit record could not be written"):
        datasets.activate(data, b)
    assert datasets.read_pointer(data)["generation_id"] == a.name
    aborted = [r for r in log(data) if r.get("event") == "aborted"]
    assert len(aborted) == 1 and aborted[0]["generation_id"] == b.name and not (data / datasets.INTENT).exists()
    monkeypatch.undo()
    assert_coherent(data, a)


def test_a_full_disk_during_publication_is_recovered_once_space_returns(data, two, monkeypatch):
    a, b = two
    inject(monkeypatch, "audit:write", enospc(), persistent=True)       # every append fails
    with pytest.raises(datasets.PublicationFailed):
        datasets.activate(data, b)
    assert datasets.read_pointer(data)["generation_id"] == a.name       # restored …
    assert (data / datasets.INTENT).exists()                            # … the abort not yet recorded
    with pytest.raises(OSError):
        datasets.recover(data)                                          # still full: nothing changes
    assert (data / datasets.INTENT).exists()
    monkeypatch.undo()                                                  # space is back
    assert datasets.recover(data)["outcome"] == "aborted"
    assert_coherent(data, a)


def test_an_unconfirmed_audit_fsync_is_never_duplicated(data, two, monkeypatch):
    a, b = two
    inject(monkeypatch, "audit:fsync", OSError(errno.EIO, "fsync failed (injected)"))
    with pytest.raises(datasets.PublicationIncomplete, match="not confirmed durable"):
        datasets.activate(data, b)
    assert datasets.read_pointer(data)["generation_id"] == b.name
    monkeypatch.undo()
    assert_coherent(data, b)
    assert len([r for r in log(data) if r.get("generation_id") == b.name]) == 1


def test_a_crash_during_recovery_is_recovered_without_a_second_record(data, two, monkeypatch):
    a, b = two
    inject(monkeypatch, "commit:before", Crash("publish"))
    with pytest.raises(Crash):
        datasets.activate(data, b)
    inject(monkeypatch, "recover:before-clear", Crash("recover"))
    with pytest.raises(Crash):
        datasets.recover(data)                                          # resolution written, intent left
    monkeypatch.undo()
    assert_coherent(data, b)
    assert len([r for r in log(data) if r.get("generation_id") == b.name]) == 1


def test_an_interrupted_rollback_is_recovered_as_a_rollback(data, two, monkeypatch):
    a, b = two
    datasets.activate(data, b)
    inject(monkeypatch, "pointer:after-replace", Crash("rollback"))
    with pytest.raises(Crash):
        datasets.rollback(data)
    monkeypatch.undo()
    assert datasets.recover(data)["outcome"] == "committed"
    assert_coherent(data, a)
    assert log(data)[-1]["action"] == "rollback" and log(data)[-1]["recovered"] is True


def test_a_rollback_whose_audit_fails_keeps_the_current_generation(data, two, monkeypatch):
    a, b = two
    datasets.activate(data, b)
    inject(monkeypatch, "audit:write", enospc())
    with pytest.raises(datasets.PublicationFailed):
        datasets.rollback(data)
    assert datasets.read_pointer(data)["generation_id"] == b.name
    assert [r for r in log(data) if r.get("event") == "aborted"][-1]["action"] == "rollback"
    monkeypatch.undo()
    assert_coherent(data, b)


def test_a_rejected_activation_is_recorded_and_changes_nothing(data, two):
    a, b = two
    os.chmod(b, 0o755)
    (b / datasets.MARK_FAILED).write_text("x")
    with pytest.raises(datasets.DatasetError, match="marked failed"):
        datasets.activate(data, b)
    rec = log(data)[-1]
    assert rec["event"] == "rejected" and rec["generation_id"] == b.name and rec["errors"]
    assert_coherent(data, a)


def test_the_first_publication_can_be_interrupted_too(data, template, monkeypatch):
    g = make_generation(data, template)
    inject(monkeypatch, "audit:write", enospc())
    with pytest.raises(datasets.PublicationFailed):
        datasets.activate(data, g)
    assert datasets.read_pointer(data) is None                          # "nothing published" restored
    monkeypatch.undo()
    datasets.recover(data)
    assert datasets.verify_audit(data)["consistent"]
    datasets.activate(data, g)
    assert_coherent(data, g)


# ---- concurrency ---------------------------------------------------------------------------------------

def test_concurrent_publishers_and_recoverers_leave_one_coherent_state(data, template, monkeypatch):
    gens = [make_generation(data, template) for _ in range(4)]
    datasets.activate(data, gens[0])
    inject(monkeypatch, "commit:before", Crash("leave an intent"))
    with pytest.raises(Crash):
        datasets.activate(data, gens[1])                                # pending intent for gens[1]
    monkeypatch.undo()
    barrier, results = threading.Barrier(5), []

    def publish(g):
        barrier.wait()
        try:
            datasets.activate(data, g)
            results.append(("ok", g.name))
        except datasets.PublishConflict:
            results.append(("conflict", g.name))

    def recoverer():
        barrier.wait()
        try:
            datasets.recover(data)
            results.append(("recovered", None))
        except datasets.PublishConflict:
            results.append(("conflict", None))
    threads = [threading.Thread(target=publish, args=(g,)) for g in gens[1:]]
    threads += [threading.Thread(target=recoverer) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 5
    ptr = datasets.read_pointer(data)
    assert_coherent(data, datasets.generation_dir(data, ptr["generation_id"]))


# ---- audit verification and backward compatibility ------------------------------------------------------

def test_audit_verification_detects_an_unrecorded_pointer_and_duplicate_records(data, two):
    a, b = two
    ptr = datasets.read_pointer(data)
    hand = dict(ptr, generation_id=b.name, manifest_sha256=datasets.sha256_file(b / "manifest.json"), txn="f" * 16)
    (data / "active.json").write_text(json.dumps(hand))                # edited by hand: never published
    problems = datasets.verify_audit(data)["problems"]
    assert problems and "≠ last publication record" in problems[0]
    (data / "active.json").write_text(json.dumps(ptr))
    with open(data / datasets.LOG, "a") as f:
        f.write(json.dumps({**ptr, "event": "aborted"}) + "\n")         # a contradictory second resolution
    assert any("2 resolutions" in p for p in datasets.verify_audit(data)["problems"])


def test_legacy_pointer_and_log_records_remain_valid(data, two):
    """Pointers and log lines written before this protocol carry no txn / event: they read as committed
    publications, and the next activation proceeds normally."""
    a, b = two
    ptr = datasets.read_pointer(data)
    legacy = {k: v for k, v in ptr.items() if k != "txn"}
    (data / "active.json").write_text(json.dumps(legacy, indent=1, sort_keys=True) + "\n")
    (data / datasets.LOG).write_text(json.dumps({**legacy, "action": "seed_synthetic"}) + "\n")
    assert datasets.verify_audit(data)["consistent"]
    assert datasets.status(data)["valid"]
    datasets.activate(data, b)
    assert_coherent(data, b)
    datasets.rollback(data)
    assert datasets.read_pointer(data)["generation_id"] == a.name


def test_a_caller_that_says_it_validated_still_cannot_activate_an_unfinished_or_failed_candidate(data, two):
    """Regression: `activate(validated=True)` wrote a pointer with an empty manifest hash for a
    candidate without a manifest; `read_pointer` and `rollback` then refused the data directory."""
    g1, _g2 = two
    before = datasets.read_pointer(data)
    unfinished = datasets.Candidate.create(data, base=None)
    with pytest.raises(datasets.DatasetError, match=r"cannot be activated: it is marked candidate \(unfinished\); it has no manifest"):
        datasets.activate(data, unfinished.dir, validated=True)
    failed = datasets.Candidate.create(data, base=None)
    failed.fail("test")
    with pytest.raises(datasets.DatasetError, match="cannot be activated: it is marked failed"):
        datasets.activate(data, failed.dir, validated=True)
    assert datasets.read_pointer(data) == before                           # readable, unchanged
    assert [r["generation_id"] for r in log(data) if r.get("event") == "rejected"][-2:] == [
        unfinished.generation_id, failed.generation_id]
    # a finalized generation whose manifest names another generation is refused as well
    other = g1.parent / "gen-20260101T000000Z-aaaaaaaa"
    import shutil
    shutil.copytree(g1, other)
    with pytest.raises(datasets.DatasetError, match="its manifest names generation"):
        datasets.activate(data, other, validated=True)
    assert datasets.read_pointer(data) == before
