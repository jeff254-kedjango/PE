"""Performance of the connection-audit / backup-verification corrections (report §10.5), old vs new.

Disposable PostgreSQL only (throwaway clusters from db_readiness_bench.Cluster; synthetic 657-row
legacy fixture adopted to head, as in db_readiness_bench). Each workload alternates the two trees in
ABBA order over --rounds rounds (default 10), each round in a fresh process with its own warm-up.

    PYTHONPATH=<root containing PE> python dev/bench/db_verification_bench.py \\
        --old-root <git archive of the baseline> --new-root <root of this tree> \\
        --pg-bin /usr/lib/postgresql/14/bin --out results.json

  readiness  core/schema_check.verify_database as weespas_app — the production start-up / readiness
             verification (UNCHANGED code path; the regression guard). 30 warm-up + 200 per round.
  settings   production Settings() construction with a REMOTE verify-full DATABASE_URL and a real CA
             file — where the new CA check (open + read + TLS-library load) runs. 30 + 200 per round.
  verify     pg_backup.verify_set on one real backup set (database dump + media), with the passphrase:
             old = checksums + decryption only; new = complete (also pg_restore --list of the decrypted
             dump, the media tar walk). Plus new without a passphrase (checksum only). 1 warm-up + 10
             measured per round … per tree. Verification performance — NOT a recovery-time objective.
  backup     the whole pg_backup run (dump, encrypt, verify, manifest), old vs new, --backup-reps each.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import secrets
import shutil
import statistics
import subprocess  # nosec B404  # runs this interpreter and pg_restore --version of --pg-bin with argv lists, never a shell
import sys
import tempfile
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("db_readiness_bench", _HERE / "db_readiness_bench.py")
RB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(RB)

_WORKER = r'''
import json, os, statistics, sys, time
kind, warm, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
samples = []
def run(fn):
    for _ in range(warm): fn()
    for _ in range(n):
        t = time.perf_counter(); fn(); samples.append((time.perf_counter() - t) * 1000)
if kind == "readiness":
    from PE.weespas.core import database
    from PE.weespas.core.schema_check import verify_database
    eng = database.make_request_engine(os.environ["DATABASE_URL"])
    run(lambda: verify_database(eng))
    eng.dispose()
elif kind == "settings":
    from PE.weespas.core.config import Settings
    kw = dict(_env_file=None, database_url=os.environ["BENCH_REMOTE_URL"], secret_key=os.environ["SECRET_KEY"],
              app_env="production", database_sslmode="verify-full", database_sslrootcert=os.environ["BENCH_CA"])
    run(lambda: Settings(**kw))
elif kind in ("verify", "verify-checksum-only"):
    from pathlib import Path
    from PE.ops.backup.pg_backup import verify_set
    man, pf = Path(os.environ["BENCH_MANIFEST"]), os.environ["BENCH_PF"]
    def one():
        v = verify_set(man, pf if kind == "verify" else None)
        state = v.get("state", "verified" if v["ok"] else "failed")       # the baseline has no "state"
        assert v["ok"], v
        samples_state.add(state)
    samples_state = set()
    run(one)
    print("STATE " + json.dumps(sorted(samples_state)))
print("SAMPLES " + json.dumps(samples))
'''


def _run_worker(root: str, kind: str, warm: int, n: int, **env) -> tuple[list[float], list[str]]:
    r = subprocess.run([sys.executable, "-c", _WORKER, kind, str(warm), str(n)],  # nosec B603  # this interpreter runs the _WORKER literal above; kind is one of the literals passed by main, warm / n are int literals
                       env=RB._env(root, DATABASE_SCHEMA_STARTUP="verify", **env), capture_output=True, text=True,
                       timeout=3600, cwd=tempfile.gettempdir())
    lines = {ln.split(" ", 1)[0]: ln.split(" ", 1)[1] for ln in r.stdout.splitlines() if " " in ln}
    if "SAMPLES" not in lines:
        raise RuntimeError(f"{kind} worker failed: {r.stdout[-1000:]} {r.stderr[-3000:]}")
    return json.loads(lines["SAMPLES"]), json.loads(lines.get("STATE", "[]"))


def _summary(xs: list[float]) -> dict:
    return {"n": len(xs), "p50_ms": round(statistics.median(xs), 4), "p95_ms": round(RB._pct(xs, 95), 4),
            "mean_ms": round(statistics.fmean(xs), 4), "max_ms": round(max(xs), 4)}


def _abba(old: str, new: str, rounds: int, fn) -> dict:
    pooled = {"old": [], "new": []}
    per_round = {"old": [], "new": []}
    order = [("old", old), ("new", new)]
    for i in range(rounds):
        for which, root in (order if i % 2 == 0 else order[::-1]):
            xs = fn(which, root)
            pooled[which] += xs
            per_round[which].append(round(RB._pct(xs, 95), 4))
    out = {w: _summary(pooled[w]) for w in pooled}
    out["per_round_p95_ms"] = per_round
    out["p50_change_pct"] = round(100 * (out["new"]["p50_ms"] / out["old"]["p50_ms"] - 1), 2)
    out["p95_change_pct"] = round(100 * (out["new"]["p95_ms"] / out["old"]["p95_ms"] - 1), 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--old-root", required=True)
    ap.add_argument("--new-root", required=True)
    ap.add_argument("--pg-bin", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--backup-reps", type=int, default=10)
    a = ap.parse_args(argv)
    pg_bin = Path(a.pg_bin)
    os.environ["PG_BIN"] = str(pg_bin)
    sys.path.insert(0, a.new_root)
    out: dict = {"protocol": {"rounds": a.rounds, "order": "ABBA", "fresh_process_per_round": True}}
    cl = RB.Cluster(pg_bin).start()
    work = Path(tempfile.mkdtemp(prefix="pevb"))
    try:
        out["server"] = cl.settings()
        out["client"] = {"pg_bin": str(pg_bin), "pg_restore": subprocess.run(  # nosec B603  # pg_restore --version from the operator's required --pg-bin directory, argv list
            [str(pg_bin / "pg_restore"), "--version"], capture_output=True, text=True).stdout.strip(),
            "python": sys.version.split()[0]}
        name, mig, app = RB._build_db(cl, a.new_root)
        RB._adopt(cl, a.new_root, name, mig)
        out["dataset"] = {"rows": 657, "tables": 30, "shape": "synthetic legacy fixture adopted to e8f9a0b1c2d3"}

        out["readiness"] = _abba(a.old_root, a.new_root, a.rounds,
                                 lambda w, root: _run_worker(root, "readiness", 30, 200, DATABASE_URL=app)[0])
        # A real CA file (throwaway) for the production settings workload.
        from PE.weespas.tests.tls_certs import TestCA
        ca = TestCA(work / "pki")
        remote = "postgresql+psycopg2://weespas_app@pe-db.test:5432/weespas"
        out["settings"] = _abba(a.old_root, a.new_root, a.rounds, lambda w, root: _run_worker(
            root, "settings", 30, 200, BENCH_REMOTE_URL=remote, BENCH_CA=str(ca.cert_path), DATABASE_URL=app)[0])

        # One real backup set (new tree's pg_backup, as the backup role), with media.
        pf = work / "pass"
        pf.write_text(secrets.token_urlsafe(32))
        pf.chmod(0o600)
        media = work / "uploads"
        (media / "a").mkdir(parents=True)
        for i in range(20):
            (media / "a" / f"{i}.jpg").write_bytes(secrets.token_bytes(20_000))
        bk_env = dict(PG_BIN=str(pg_bin), BACKUP_DATABASE_URL=cl.url(name, "weespas_backup"),
                      BACKUP_PASSPHRASE_FILE=str(pf))

        def backup_once(root, dest):
            t = time.perf_counter()
            r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas",  # nosec B603  # this interpreter, fixed module; --dest / --media are under this run's mkdtemp directory
                                "--dest", str(dest), "--media", str(media)], env=RB._env(root, **bk_env),
                               capture_output=True, text=True, timeout=900)
            el = (time.perf_counter() - t) * 1000
            st = json.loads((dest / "latest.json").read_text())
            if r.returncode != 0 or st["status"] != "ok":
                raise RuntimeError(json.dumps(st)[:2000])
            return el, st
        _el, st = backup_once(a.new_root, work / "set")
        manifest = work / "set" / st["manifest"]
        m = json.loads(manifest.read_text())
        out["backup_set"] = {"dump_plain_bytes": m["bytes_plain"], "dump_encrypted_bytes": m["bytes"],
                             "media_encrypted_bytes": m["media"]["bytes"], "media_files": m["media"]["files"],
                             "toc_entries": m["toc_entries"]}
        venv = dict(BENCH_MANIFEST=str(manifest), BENCH_PF=str(pf), DATABASE_URL=app)
        states = {}

        def verify_fn(kind):
            def f(which, root):
                xs, s = _run_worker(root, kind, 1, 10, **venv)
                states.setdefault(f"{which}:{kind}", set()).update(s)
                return xs
            return f
        out["verify_with_passphrase"] = _abba(a.old_root, a.new_root, a.rounds, verify_fn("verify"))
        ck = []
        for _ in range(a.rounds):
            xs, s = _run_worker(a.new_root, "verify-checksum-only", 1, 10, **venv)
            ck += xs
            states.setdefault("new:verify-checksum-only", set()).update(s)
        out["verify_checksum_only_new"] = _summary(ck)
        out["verify_states"] = {k: sorted(v) for k, v in states.items()}

        runs = {"old": [], "new": []}
        for i in range(a.backup_reps):
            for which, root in ((("old", a.old_root), ("new", a.new_root)) if i % 2 == 0
                                else (("new", a.new_root), ("old", a.old_root))):
                el, _ = backup_once(root, work / f"b-{which}-{i}")
                runs[which].append(round(el, 1))
        out["backup_run"] = {w: {"runs_ms": runs[w], "median_ms": round(statistics.median(runs[w]), 1),
                                 "max_ms": round(max(runs[w]), 1)} for w in runs}
    finally:
        cl.stop()
        shutil.rmtree(work, ignore_errors=True)
    a.out.write_text(json.dumps(out, indent=2))
    print(json.dumps({k: v for k, v in out.items()}, indent=2)[:6000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
