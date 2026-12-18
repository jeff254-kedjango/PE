"""`run` and `record`: execute a criterion's check, keep its evidence, write the result.

Every test / build / browser command runs under the shared host lock (flock) — the lock wait is never timed out.
Evidence files are new files only: <evidence dir>/<milestone>/<criterion>-<time>.{log,junit.xml,meta}.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess  # nosec B404 — argv lists built from the milestone files of this checkout
import time
import xml.etree.ElementTree as ET  # nosec B405 — JUnit files written by this run's own test process
from pathlib import Path

from . import model, results, sync

_SESSION_LOCK = "/tmp/claude-1003/-home-valencen-src-PE/b35084b7-cd42-4dc4-8744-16841d7f9cd5/scratchpad/test.lock"  # nosec B108
DEFAULT_LOCK = "/tmp/pe-test.lock"  # nosec B108 — an flock file, no content
PROFILE_CWD = {"twin": "twin", "commerce-sqlite": "commerce", "commerce-postgres": "commerce", "weespas": "weespas",
               "weespas-postgres": "weespas", "seed": "", "plain": ""}
SETUP_MARK = "# audit-runner: setup complete"


def lock_path() -> str:
    """The host's shared test lock: PE_TEST_LOCK, else /tmp/pe-test.lock (CLAUDE.md §4). Every session on the host
    must use the same file. (While the scratch directory of the 2026-12-17 session that introduced the tool still
    exists, its lock is used when PE_TEST_LOCK is unset — the agents of that session hold that file.)"""
    env = os.environ.get("PE_TEST_LOCK", "").strip()
    if env:
        return env
    return _SESSION_LOCK if Path(_SESSION_LOCK).parent.is_dir() else DEFAULT_LOCK


HELD_ENV = "PE_TEST_LOCK_HELD"


class LockError(RuntimeError):
    """The shared lock cannot be taken safely (it would deadlock, or a self-test reached for the host's lock)."""


def _outer_flock(lock: str) -> int | None:
    """pid of an ancestor `flock <this lock file> …` process, if any: it already holds the lock we would wait for."""
    want = os.path.realpath(lock)
    pid = os.getppid()
    for _ in range(64):
        if pid <= 1:
            return None
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return None
        args = [a.decode(errors="replace") for a in argv if a]
        if args and os.path.basename(args[0]) == "flock" and any(os.path.realpath(a) == want for a in args[1:]):
            return pid
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    return None


def acquire_lock(out=print):
    """Take the shared host lock for this process and its children; returns a release function.
    Nested use is safe: a pe-audit started by a pe-audit that already holds the same lock (PE_TEST_LOCK_HELD) does
    not lock again. Wrapping pe-audit in `flock <the same file>` would wait on itself for ever: it is refused."""
    lock = lock_path()
    real = os.path.realpath(lock)
    if os.environ.get(HELD_ENV) == real:
        return lambda: None
    if os.environ.get("PE_AUDIT_SELFTEST") == "1" and real in {os.path.realpath(p) for p in (_SESSION_LOCK, DEFAULT_LOCK)}:
        raise LockError(f"a self-test reached for the host's shared lock {lock}: tests must set PE_TEST_LOCK to a "
                        "file of their own")
    outer = _outer_flock(lock)
    if outer:
        raise LockError(f"do not wrap pe-audit in flock: it takes the shared lock {lock} itself, and process {outer} "
                        "(flock on the same file) already holds it — this would wait on itself for ever")
    Path(lock).touch(exist_ok=True)
    fh = open(lock, "r")  # noqa: SIM115 — held until release
    out(f"  waiting for the shared lock {lock} …")
    fcntl.flock(fh, fcntl.LOCK_EX)
    os.environ[HELD_ENV] = real

    def release() -> None:
        os.environ.pop(HELD_ENV, None)
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()
    return release


def evidence_root(now: dt.datetime) -> Path:
    env = os.environ.get("PE_AUDIT_EVIDENCE_DIR", "").strip()
    if env:
        return Path(os.path.expanduser(env))
    return Path.home() / ".local/share/pe-evidence" / f"{now:%Y-%m-%d}-audit"


def tilde(path: Path) -> str:
    try:
        return "~/" + path.resolve().relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        return str(path)


def git_tree(repo: Path) -> tuple[str, int]:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout  # nosec B603 B607
    head = git("rev-parse", "HEAD").strip() or "unknown"
    return head, len([ln for ln in git("status", "--porcelain").splitlines() if ln.strip()])


def junit_counts(path: Path, started: float) -> dict | None:
    """collected / passed / failed (failures + errors) / skipped of a JUnit file written by THIS run."""
    if not path.is_file() or path.stat().st_mtime < started - 1:
        return None
    try:
        root = ET.parse(path).getroot()  # nosec B314
    except ET.ParseError:
        return None
    t = f = e = s = 0
    suites = [root] if root.tag == "testsuite" else [ts for ts in root if ts.tag == "testsuite"]
    for ts in suites:
        t += int(ts.get("tests", 0)); f += int(ts.get("failures", 0))
        e += int(ts.get("errors", 0)); s += int(ts.get("skipped", 0))
    return {"collected": t, "passed": t - f - e - s, "failed": f + e, "skipped": s}


def _rel_targets(targets: list[str], cwd_rel: str) -> list[str]:
    out = []
    for t in targets:
        out.append(t[len(cwd_rel) + 1:] if cwd_rel and t.startswith(cwd_rel + "/") else t)
    return out


EVIDENCE_CLASS = {
    "pytest": "backend test (disposable database / services; fixtures)",
    "vitest": "COMPONENT (mocked) — never browser or integration evidence",
    "tsc": "static type check",
    "browser": "BROWSER — real browser against real services on a disposable stack",
    "command": "command",
    "doc": "document inspection",
}
_WORST = ["FAIL", "BLOCKED", "NOT RUN", "NOT VERIFIED", model.NEEDS_OWNER, "PASS WITH LIMITATIONS", "PASS"]


def playwright_counts(path: Path, started: float) -> dict | None:
    """Counts of a Playwright JSON report written by THIS run. A flaky test (passed only on a retry) is a failure."""
    if not path.is_file() or path.stat().st_mtime < started - 1:
        return None
    try:
        st = json.loads(path.read_text(encoding="utf-8")).get("stats", {})
    except (ValueError, OSError):
        return None
    ok, bad, skip = int(st.get("expected", 0)), int(st.get("unexpected", 0)) + int(st.get("flaky", 0)), int(st.get("skipped", 0))
    return {"collected": ok + bad + skip, "passed": ok, "failed": bad, "skipped": skip}


def build(repo: Path, chk: dict, log: Path, junit: Path) -> tuple[list[str] | None, Path, str]:
    """(argv or None, cwd, reason-when-None) of ONE check."""
    kind = chk.get("type")
    targets = list(chk.get("targets", []))
    planned = ", ".join(chk.get("planned", []))
    missing = [t.split("::", 1)[0] for t in targets if not (repo / t.split("::", 1)[0]).exists()]
    if missing:
        return None, repo, f"check target(s) do not exist: {', '.join(missing)}"
    if kind == "pytest":
        if not targets:
            return None, repo, f"no check target exists yet (planned: {planned})"
        cwd_rel = PROFILE_CWD[chk["profile"]]
        args = _rel_targets(targets, cwd_rel) + list(chk.get("args", []))
        return (["bash", str(repo / "dev/audit/runner.sh"), chk["profile"], str(log), str(junit), *args], repo, "")
    if kind == "vitest":            # as ci/test-frontend.sh runs it, on the named files
        app = repo / chk["app"]
        if not (app / "node_modules").is_dir():
            return None, app, f"{chk['app']}/node_modules is absent (npm ci there first)"
        if not targets:
            return None, app, f"no check target exists yet (planned: {planned})"
        return (["npx", "--no-install", "vitest", "run", *_rel_targets(targets, chk["app"]), "--reporter=default",
                 "--reporter=junit", f"--outputFile.junit={junit}"], app, "")
    if kind == "tsc":
        app = repo / chk["app"]
        if not (app / "node_modules").is_dir():
            return None, app, f"{chk['app']}/node_modules is absent (npm ci there first)"
        return (list(chk.get("argv") or ["npx", "--no-install", "tsc", "--noEmit"]), app, "")
    if kind == "browser" and chk.get("profile"):
        if not targets:
            return None, repo, f"no browser spec exists yet (planned: {planned})"
        specs = [Path(t).name for t in targets]
        return (["bash", str(repo / "dev/audit/browser.sh"), chk["profile"], str(log), str(junit),
                 str(chk.get("tier", "pr") if chk["profile"] == "weespas-e2e" else "-"), *specs,
                 *chk.get("args", [])], repo, "")
    if kind in ("command", "browser"):
        if not chk.get("argv"):
            return None, repo, f"no command exists yet (planned: {planned})"
        return (list(chk["argv"]), repo / chk.get("cwd", ""), "")
    if kind == "evidence":
        return None, repo, ("verified by evidence from outside this tool (an external run, real data or a decision): "
                            "record it with `pe-audit record`")
    if kind == "unspecified":
        return None, repo, "no check is specified yet for this criterion"
    return None, repo, f"check type {kind!r} is not executable"


def _doc_check(repo: Path, chk: dict, log: Path) -> int:
    path = repo / chk["path"]
    lines = [f"# doc check: {chk['path']}"]
    rc = 0
    if not path.is_file():
        lines.append("MISSING: the document does not exist")
        rc = 1
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
        for needle in chk.get("must_contain", []):
            ok = needle in text
            lines.append(f"{'found  ' if ok else 'MISSING'}: {needle!r}")
            rc = rc or (0 if ok else 1)
        for needle in chk.get("must_not_contain", []):
            ok = needle not in text
            lines.append(f"{'absent ' if ok else 'PRESENT'}: {needle!r}")
            rc = rc or (0 if ok else 1)
    lines.append(f"# exit={rc}")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rc


def classify(crit: model.Criterion, rc: int, counts: dict | None, setup_ok: bool, chk: dict | None = None) -> tuple[str, str]:
    """(status, note) of ONE executed check — the only place a PASS is ever decided."""
    chk = chk if chk is not None else crit.check
    kind = chk.get("type")
    counted = kind in ("pytest", "vitest") or (kind == "browser" and chk.get("profile"))
    if not setup_ok:
        return "NOT RUN", "the runner could not set up its environment (see the log); no test ran"
    if counted:
        if counts is None:
            return "FAIL", f"exit {rc} and no test report was written by the run"
        floor = max(1, int(chk.get("min_tests", 1)))
        if rc != 0 or counts["failed"]:
            return "FAIL", f"exit {rc}; {counts['failed']} failed"
        if counts["skipped"]:
            return "FAIL", f"{counts['skipped']} skipped — a skip is not a pass"
        if counts["passed"] < floor:
            return "FAIL", f"only {counts['passed']} test(s) ran; the criterion requires at least {floor}"
    elif rc != 0:
        return "FAIL", f"exit {rc}"
    if crit.limitations:
        return "PASS WITH LIMITATIONS", crit.limitations
    return "PASS", ""


def worst(statuses: list[str]) -> str:
    return min(statuses, key=lambda st: _WORST.index(st) if st in _WORST else 0)


def write_result(repo: Path, ms_id: str, cid: str, entry: dict) -> None:
    data = results.load(repo, ms_id)
    entry = {k: v for k, v in entry.items() if v not in (None, "", [], {})}
    entry["seal"] = sync.seal(entry)
    data["criteria"][cid] = entry
    results.save(repo, ms_id, data)


def _run_check(repo: Path, ms: model.Milestone, crit: model.Criterion, chk: dict, stem: str, evdir: Path,
               head: str, changed: int, digest: str, nfiles: int, now: dt.datetime, out) -> dict:
    """Execute ONE check; its evidence is its own files. Returns its entry (status NOT RUN when nothing could run)."""
    kind = chk.get("type")
    label = crit.id if len(crit.checks) == 1 else f"{crit.id} [{chk['id']}: {kind} {chk.get('profile') or chk.get('app') or ''}]".replace(" ]", "]")
    ext = ".playwright.json" if kind == "browser" and chk.get("profile") else ".junit.xml"
    log, report, meta = evdir / f"{stem}.log", evdir / f"{stem}{ext}", evdir / f"{stem}.meta"
    for f in (log, report, meta):
        if f.exists():
            raise RuntimeError(f"refused: {f} exists (evidence is never overwritten)")
    entry = {"id": chk["id"], "type": kind, "evidence_class": EVIDENCE_CLASS.get(kind, kind)}
    started = time.time()
    setup_ok, counts, cwd = True, None, repo
    if kind == "doc":
        rc = _doc_check(repo, chk, log)
        cmd_text = f"doc check of {chk['path']} (must_contain / must_not_contain of the milestone file)"
    else:
        argv, cwd, reason = build(repo, chk, log, report)
        if argv is None:
            out(f"  {label}: NOT RUN — {reason}")
            return {**entry, "status": "NOT RUN", "note": reason}
        env = dict(os.environ)
        env.pop("PE_ALLOW_DEV_KEYGEN", None)          # the audit never lets a run write keys into dev/keys
        env.update({str(k): str(v) for k, v in (chk.get("env") or {}).items() if k != "PE_ALLOW_DEV_KEYGEN"})
        env["PE_AUDIT_JUNIT"] = str(report)
        cmd_text = " ".join(argv)
        out(f"  {label}: running (shared lock held) …")
        own_log = kind == "pytest" or (kind == "browser" and chk.get("profile"))   # these runners write the log
        if own_log:
            proc = subprocess.run(argv, cwd=cwd, env=env)  # nosec B603
        else:
            with log.open("w", encoding="utf-8") as fh:
                fh.write(f"# command: {cmd_text}\n# cwd: {cwd}\n# evidence class: {entry['evidence_class']}\n"
                         f"# started {now.isoformat(timespec='seconds')}\n")
                fh.flush()
                proc = subprocess.run(argv, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT)  # nosec B603
        rc = proc.returncode
        if own_log:
            setup_ok = log.is_file() and SETUP_MARK in log.read_text(encoding="utf-8", errors="replace")
        counts = playwright_counts(report, started) if ext == ".playwright.json" else junit_counts(report, started)
    duration = round(time.time() - started, 1)
    status, note = classify(crit, rc, counts, setup_ok, chk)
    evidence = [tilde(p) for p in (log, report) if p.exists()] + [tilde(meta)]
    meta.write_text("\n".join([
        f"milestone: {ms.id}", f"criterion: {crit.id}", f"check: {chk['id']} of {len(crit.checks)}",
        f"statement: {crit.statement}", f"definition: {json.dumps(chk, sort_keys=True)}",
        f"threshold: {chk.get('threshold', '')}", f"evidence class: {entry['evidence_class']}",
        f"command: {cmd_text}", f"cwd: {cwd}", f"lock: {lock_path() if kind != 'doc' else 'none (file inspection)'}",
        f"tree: {head[:7]} + {changed} changed paths; content sha256 over {nfiles} file(s) of the criterion's paths = {digest}",
        f"environment: host {os.uname().sysname} {os.uname().release}; PE_CI_GUARD=1 for pytest; extra env {json.dumps(chk.get('env') or {})}",
        f"database: {'see the first lines of the log (profile ' + str(chk.get('profile')) + ': DISPOSABLE only)' if kind in ('pytest', 'browser') else 'none'}",
        f"start: {now.isoformat(timespec='seconds')}", f"duration_s: {duration} (the wait for the shared lock is not included)",
        f"exit_code: {rc}", f"counts: {json.dumps(counts) if counts else 'n/a'}", f"status: {status}", f"note: {note}",
        f"evidence: {' '.join(evidence)}", ""]), encoding="utf-8")
    tail = f" {counts['collected']} collected / {counts['passed']} passed / {counts['failed']} failed / {counts['skipped']} skipped" if counts else ""
    out(f"  {label}: {status}{tail} in {duration}s — {tilde(log)}")
    entry.update({"status": status, "note": note, "counts": counts, "duration_s": duration, "exit_code": rc,
                  "evidence": evidence, "command": cmd_text})
    return {k: v for k, v in entry.items() if v not in (None, "", [], {})}


def run_criterion(repo: Path, ms: model.Milestone, crit: model.Criterion, out=print) -> str:
    """Execute every check of one criterion. The criterion's status is its WORST check (a check that could not run
    is NOT RUN). Returns the status recorded, or "" when no check could be executed (no result written)."""
    release = None
    if any(chk.get("type") not in ("doc", *model.NOT_EXECUTABLE) for chk in crit.checks):
        # Held for the whole criterion and waited for without a timeout. The tree is hashed AFTER the lock is held,
        # so a long wait cannot make the result stale before it starts.
        release = acquire_lock(out)
    try:
        now = dt.datetime.now().astimezone()
        evdir = evidence_root(now) / ms.id
        evdir.mkdir(parents=True, exist_ok=True)
        base = re.sub(r"[^A-Za-z0-9_.-]", "_", crit.id) + f"-{now:%H%M%S}"
        head, changed = git_tree(repo)
        before, nfiles = model.content_hash(repo, crit)
        entries = []
        for chk in crit.checks:
            stem = base if len(crit.checks) == 1 else f"{base}-{re.sub(r'[^A-Za-z0-9_.-]', '_', str(chk['id']))}"
            entries.append(_run_check(repo, ms, crit, chk, stem, evdir, head, changed, before, nfiles, now, out))
    finally:
        if release is not None:
            release()
    executed = [e for e in entries if e.get("evidence")]
    if not executed:
        return ""
    status = worst([e["status"] for e in entries])
    moved = model.content_hash(repo, crit)[0] != before
    counts = None
    counted = [e["counts"] for e in executed if e.get("counts")]
    if counted:
        counts = {k: sum(c[k] for c in counted) for k in ("collected", "passed", "failed", "skipped")}
    notes = []
    for e in entries:
        if e["status"] != "PASS" and e.get("note"):
            notes.append(e["note"] if len(entries) == 1 else f"[{e['id']}] {e['status']}: {e['note']}")
    limitations = "; ".join(dict.fromkeys(notes)) if status != "PASS" else ""
    write_result(repo, ms.id, crit.id, {
        "status": status, "source": "run", "date": now.isoformat(timespec="seconds"), "head": head,
        "changed_paths": changed, "paths_sha256": before, "files": nfiles, "counts": counts,
        "duration_s": round(sum(e.get("duration_s", 0) for e in executed), 1),
        "exit_code": max(e.get("exit_code", 0) for e in executed),
        "evidence": [p for e in executed for p in e["evidence"]],
        "command": executed[0]["command"] if len(entries) == 1 else "",
        "checks": entries if len(entries) > 1 else None, "limitations": limitations,
    })
    if len(entries) > 1 or moved:
        out(f"  {crit.id}: {status} (worst of {len(entries)} check(s))"
            + ("  [tree changed during the run: the result is already STALE]" if moved else ""))
    return status


def record(repo: Path, ms: model.Milestone, crit: model.Criterion, status: str, evidence: list[str],
           limitations: str, counts: dict | None) -> None:
    """A result produced outside `run` (a long external run, real data, a recorded decision). Evidence is mandatory."""
    if status not in model.STATUSES:
        raise ValueError(f"status must be one of {model.STATUSES}")
    if not evidence:
        raise ValueError("--evidence is required: a result without an evidence file is not recorded")
    for e in evidence:
        p = results.evidence_path(e)
        if not (p.is_file() or (repo / p).is_file()):
            raise ValueError(f"evidence file {e} does not exist")
    if status == "PASS WITH LIMITATIONS" and not (limitations or crit.limitations):
        raise ValueError("PASS WITH LIMITATIONS needs --limitations")
    if status == "PASS" and crit.limitations:
        status, limitations = "PASS WITH LIMITATIONS", limitations or crit.limitations
    now = dt.datetime.now().astimezone()
    head, changed = git_tree(repo)
    digest, nfiles = model.content_hash(repo, crit)
    stored = []
    for e in evidence:
        p = results.evidence_path(e)
        inside = (repo / p).is_file() and not p.is_absolute()
        stored.append(e if inside else tilde(p) + ("#" + e.split("#", 1)[1] if "#" in e else ""))
    write_result(repo, ms.id, crit.id, {
        "status": status, "source": "record", "date": now.isoformat(timespec="seconds"), "head": head,
        "changed_paths": changed, "paths_sha256": digest, "files": nfiles, "counts": counts,
        "evidence": stored, "limitations": limitations,
    })


def import_history(repo: Path, ms: model.Milestone) -> tuple[int, int]:
    """Transcribe `[criteria.historical]` blocks as source="historical-record" results. Never replaces a result of
    `run` / `record`; a historical result is never current. Returns (written, kept)."""
    data = results.load(repo, ms.id)
    written = kept = 0
    for c in ms.criteria:
        h = c.historical
        if not h:
            continue
        have = data["criteria"].get(c.id)
        if have and have.get("source") != "historical-record":
            kept += 1
            continue
        entry = {"status": h["status"], "source": "historical-record", "date": str(h["date"]),
                 "record": h["record"], "tree": str(h.get("tree", "")),
                 "evidence": [h["evidence"]] if h.get("evidence") else [],
                 "limitations": str(h.get("note", ""))}
        entry = {k: v for k, v in entry.items() if v not in ("", [], None)}
        entry["seal"] = sync.seal(entry)
        if have != entry:
            data["criteria"][c.id] = entry
            written += 1
    if written:
        results.save(repo, ms.id, data)
    return written, kept
