"""Disaster-recovery benchmarks: database + uploaded-media backup, verification, restoration and full
recovery drills (docs/production-readiness/DISASTER_RECOVERY_REPORT.md reports the results).

    python -m PE.ops.backup.benchmarks.dr_bench env                       --out env.json
    python -m PE.ops.backup.benchmarks.dr_bench media   --workload W1 --work DIR --out w1-media.json
    python -m PE.ops.backup.benchmarks.dr_bench drills  --workload W1 --work DIR --out w1-drills.json
    python -m PE.ops.backup.benchmarks.dr_bench dbonly  --baseline-root ROOT --work DIR --out dbonly.json

Every run is meant to be started through a disk guard that takes the SHARED host-wide benchmark
lock (/tmp/weespas-disaster-recovery-benchmark.lock, flock -n) and refuses to start without the
workload's peak storage + a 10 GiB reserve (ops/README.md, "Disk safety for recovery drills and
benchmarks"). Inside, every disk-heavy step re-checks free space against the same reserve and stops
(the result is then NOT VERIFIED) rather than eat into it. Everything is created under --work, in
directories this run creates and records; only those are ever removed (identity-checked).

Fixtures are deterministic (WORKLOADS, make_fixture): sizes from a seeded log-normal, contents from
random.Random(f"{seed}/{index}") — incompressible like real JPEG / WebP / MP4 — names spread over the
application's five local media categories with nested directories, zero-byte files, Unicode names and
names with spaces. Timing is time.monotonic(); memory is the peak SUM of VmRSS over the measured
process and all its descendants, sampled from /proc every 20 ms.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess  # nosec B404
import sys
import threading
import time
import uuid
from pathlib import Path

GiB, MiB = 1 << 30, 1 << 20
RESERVE = 10 * GiB
CHUNK = MiB

CATEGORIES = [("images", (".jpg", ".webp"), 0.35), ("videos", (".mp4", ".jpg"), 0.10),
              ("avatars", (".png", ".webp"), 0.25), ("trade/images", (".webp", ".jpg"), 0.25),
              ("trade/videos", (".mp4", ".webm"), 0.05)]
WORKLOADS = {
    "W1": {"files": 10_000, "total": 1 * GiB, "big": [128 * MiB], "zero": 100, "sigma": 1.6, "seed": 101},
    "W2": {"files": 10_000, "total": 5 * GiB, "big": [1 * GiB], "zero": 100, "sigma": 1.6, "seed": 202},
    "W3": {"files": 50_000, "total": 1 * GiB, "big": [], "zero": 500, "sigma": 1.0, "seed": 303},
    # Harness smoke test only (32 MiB): never reported as a workload result.
    "W0": {"files": 300, "total": 32 * MiB, "big": [8 * MiB], "zero": 5, "sigma": 1.2, "seed": 1},
}
# Peak temporary storage per workload (the guard's figure; see ops/README.md for the arithmetic):
# fixture + encrypted archive + retained clear-text archive + restored tree (+ native-copy reference,
# never at the same time as the restored tree) + PostgreSQL clusters / dumps / logs.
PEAK_ESTIMATE = {"W0": 1 * GiB, "W1": 6 * GiB, "W2": 22 * GiB, "W3": 6 * GiB, "dbonly": 2 * GiB}


def free_bytes(p: Path) -> int:
    st = os.statvfs(p)
    return st.f_bavail * st.f_frsize


class SpaceGuard:
    """Re-checks free space before each disk-heavy step and tracks the minimum seen."""

    def __init__(self, path: Path):
        self.path = path
        self.initial = self.min = free_bytes(path)
        self.events: list[dict] = []

    def check(self, step: str, need: int) -> None:
        f = free_bytes(self.path)
        self.min = min(self.min, f)
        self.events.append({"step": step, "free": f, "need": need})
        if f < need + RESERVE:
            raise SpaceExhausted(f"{step}: {f} bytes free, {need} needed + {RESERVE} reserve")

    def sample(self) -> int:
        f = free_bytes(self.path)
        self.min = min(self.min, f)
        return f


class SpaceExhausted(RuntimeError):
    pass


def du(path: Path) -> int:
    """Allocated bytes under path (st_blocks), no symlink followed."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        for n in filenames + dirnames:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_blocks * 512
            except OSError:
                pass
    return total


# ---- owned temporary paths ---------------------------------------------------------------------

class Owned:
    """Directories this run created: removed only if still the same inode, owned by us."""

    def __init__(self, work: Path):
        self.work = work
        self.paths: dict[str, tuple[int, int]] = {}
        self.log: list[dict] = []

    def mkdir(self, name: str) -> Path:
        p = self.work / f"{name}-{uuid.uuid4().hex[:8]}"
        p.mkdir(mode=0o700)
        st = p.lstat()
        self.paths[str(p)] = (st.st_dev, st.st_ino)
        self.log.append({"created": str(p)})
        return p

    def adopt(self, p: Path) -> Path:
        st = p.lstat()
        self.paths[str(p)] = (st.st_dev, st.st_ino)
        self.log.append({"adopted": str(p)})
        return p

    def remove(self, p: Path) -> None:
        from PE.ops.backup.media_archive import remove_tree_at
        ident = self.paths.get(str(p))
        if ident is None:
            raise RuntimeError(f"refusing to remove {p}: not created by this run")
        if not os.path.lexists(p):
            self.log.append({"already_gone": str(p)})
            self.paths.pop(str(p))
            return
        fd = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            remove_tree_at(fd, p.name, ident)
        finally:
            os.close(fd)
        self.paths.pop(str(p))
        self.log.append({"removed": str(p)})

    def remove_all(self) -> list[str]:
        errors = []
        for p in sorted(self.paths, key=len, reverse=True):
            try:
                self.remove(Path(p))
            except Exception as exc:  # noqa: BLE001 - reported
                errors.append(f"{p}: {exc}")
        return errors


# ---- process-tree RSS sampling ---------------------------------------------------------------------

def _children_map() -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                s = f.read()
            ppid = int(s[s.rindex(")") + 2:].split()[1])
            kids.setdefault(ppid, []).append(int(d))
        except (OSError, ValueError):
            continue
    return kids


def _rss(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def run_measured(argv: list[str], *, env=None, cwd=None, interval: float = 0.02, timeout: float = 7200,
                 guard: SpaceGuard | None = None) -> dict:
    """Run argv; return {rc, stdout, stderr, seconds, peak_rss_tree, cpu_seconds, cpu_util, min_free}."""
    t0 = time.monotonic()
    proc = subprocess.Popen(argv, env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # nosec B603
    peak = [0]
    stop = threading.Event()

    def sampler():
        n = 0
        while not stop.is_set():
            kids = _children_map()
            tree, todo = [], [proc.pid]
            while todo:
                p = todo.pop()
                tree.append(p)
                todo.extend(kids.get(p, []))
            peak[0] = max(peak[0], sum(_rss(p) for p in tree))
            n += 1
            if guard is not None and n % 25 == 0:
                guard.sample()
            stop.wait(interval)
    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    out, err = [], []
    to = threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True)
    te = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
    to.start()
    te.start()
    _pid, status, ru = os.wait4(proc.pid, 0)
    proc.returncode = os.waitstatus_to_exitcode(status)
    secs = time.monotonic() - t0
    stop.set()
    th.join()
    to.join()
    te.join()
    cpu = ru.ru_utime + ru.ru_stime
    return {"rc": proc.returncode, "stdout": out[0].decode(errors="replace"), "stderr": err[0].decode(errors="replace"),
            "seconds": round(secs, 3), "peak_rss_tree": peak[0], "cpu_seconds": round(cpu, 3),
            "cpu_util": round(cpu / secs, 3) if secs else None}


def stats(xs: list[float]) -> dict:
    xs = sorted(xs)
    out = {"n": len(xs), "median": round(statistics.median(xs), 3) if xs else None,
           "min": round(xs[0], 3) if xs else None, "max": round(xs[-1], 3) if xs else None}
    if len(xs) >= 20:
        out["p95"] = round(xs[min(len(xs) - 1, int(0.95 * len(xs)))], 3)
    else:
        out["p95"] = "NOT VERIFIED (fewer than 20 observations)"
    return out


# ---- fixtures ------------------------------------------------------------------------------------

def fixture_plan(name: str) -> list[tuple[str, int, int]]:
    """[(relative path, size, content index)] of a workload — deterministic."""
    w = WORKLOADS[name]
    rng = random.Random(w["seed"])
    n_rest = w["files"] - len(w["big"]) - w["zero"] - 1          # -1: the deep-nesting file
    deep = "/".join(f"n{i:02d}" for i in range(40))
    remaining = w["total"] - sum(w["big"]) - 4096
    weights = [rng.lognormvariate(0, w["sigma"]) for _ in range(n_rest)]
    cap = (min(w["big"]) // 2) if w["big"] else 8 * MiB
    s = sum(weights)
    sizes = [min(cap, int(x / s * remaining)) for x in weights]
    deficit = remaining - sum(sizes)
    i = 0
    while deficit > 0:                                               # spread the rounding / capping deficit
        add = min(deficit, cap - sizes[i % n_rest])
        if add > 0:
            sizes[i % n_rest] += add
            deficit -= add
        i += 1
    plan, used = [], set()

    def name_for(i: int, cat: str, exts) -> str:
        depth = rng.choice((0, 1, 1, 2, 3, 4))
        sub = "/".join(f"{rng.getrandbits(8):02x}" for _ in range(depth))
        ext = exts[i % len(exts)]
        if i % 50 == 7:
            base = f"ünïcødé fïlé {i}"
        elif i % 37 == 5:
            base = f"photo {i}"
        else:
            base = f"{rng.getrandbits(64):016x}"
        p = f"{cat}/{sub + '/' if sub else ''}{base}{ext}"
        while p in used:
            p = p.replace(ext, f"-{i}{ext}")
        used.add(p)
        return p

    cats = [c for c, _, _ in CATEGORIES]
    cw = [wt for _, _, wt in CATEGORIES]
    exts = {c: e for c, e, _ in CATEGORIES}
    idx = 0
    for b in w["big"]:
        plan.append((name_for(idx, "videos", (".mp4",)), b, idx))
        idx += 1
    for _ in range(w["zero"]):
        c = rng.choices(cats, cw)[0]
        plan.append((name_for(idx, c, exts[c]), 0, idx))
        idx += 1
    for size in sizes:
        c = rng.choices(cats, cw)[0]
        plan.append((name_for(idx, c, exts[c]), size, idx))
        idx += 1
    plan.append((f"images/{deep}/deep-leaf.webp", 4096, idx))
    return plan


def make_fixture(name: str, root: Path, guard: SpaceGuard) -> dict:
    plan = fixture_plan(name)
    w = WORKLOADS[name]
    guard.check(f"{name}: generate fixture", w["total"])
    t0 = time.monotonic()
    lines = []
    for rel, size, idx in plan:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        rng = random.Random(f"{w['seed']}/{idx}")
        h = hashlib.sha256()
        with open(p, "wb") as f:
            left = size
            while left:
                b = rng.randbytes(min(CHUNK, left))
                h.update(b)
                f.write(b)
                left -= len(b)
        lines.append(f"{rel}\t{size}\t{h.hexdigest()}\n")
    for k in range(3):
        (root / "images" / f"empty-album-{k}").mkdir(parents=True, exist_ok=True)
    lines.sort()
    hist = {"0": 0, "<4KiB": 0, "<64KiB": 0, "<1MiB": 0, "<16MiB": 0, "<128MiB": 0, ">=128MiB": 0}
    for _, size, _ in plan:
        k = ("0" if size == 0 else "<4KiB" if size < 4096 else "<64KiB" if size < 65536 else "<1MiB" if size < MiB
             else "<16MiB" if size < 16 * MiB else "<128MiB" if size < 128 * MiB else ">=128MiB")
        hist[k] += 1
    by_cat: dict[str, int] = {}
    for rel, _, _ in plan:
        c = "trade/" + rel.split("/")[1] if rel.startswith("trade/") else rel.split("/")[0]
        by_cat[c] = by_cat.get(c, 0) + 1
    return {"workload": name, "definition": w, "files": len(plan), "total_bytes": sum(s for _, s, _ in plan),
            "largest_file": max(s for _, s, _ in plan), "zero_byte_files": sum(1 for _, s, _ in plan if s == 0),
            "unicode_names": sum(1 for r, _, _ in plan if any(ord(c) > 127 for c in r)),
            "names_with_spaces": sum(1 for r, _, _ in plan if " " in r),
            "max_depth": max(r.count("/") for r, _, _ in plan), "empty_dirs": 3, "histogram": hist,
            "by_category": by_cat, "inventory_sha256": hashlib.sha256("".join(lines).encode()).hexdigest(),
            "generation_seconds": round(time.monotonic() - t0, 3),
            "algorithm": "fixture_plan(): log-normal sizes (seeded), contents random.Random(f'{seed}/{index}')"}


def native_read_sha(root: Path) -> dict:
    t0 = time.monotonic()
    n = b = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            h = hashlib.sha256()
            with open(os.path.join(dirpath, fn), "rb") as f:
                while True:
                    c = f.read(CHUNK)
                    if not c:
                        break
                    h.update(c)
                    b += len(c)
            n += 1
    s = time.monotonic() - t0
    return {"seconds": round(s, 3), "files": n, "bytes": b, "mib_s": round(b / MiB / s, 1), "files_s": round(n / s, 1)}


def native_copy_sha(root: Path, dest: Path) -> dict:
    t0 = time.monotonic()
    n = b = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = os.path.relpath(dirpath, root)
        out_dir = dest if rel == "." else dest / rel
        out_dir.mkdir(exist_ok=True)
        for fn in sorted(filenames):
            h = hashlib.sha256()
            with open(os.path.join(dirpath, fn), "rb") as f, open(out_dir / fn, "xb") as g:
                while True:
                    c = f.read(CHUNK)
                    if not c:
                        break
                    h.update(c)
                    g.write(c)
                    b += len(c)
            n += 1
    s = time.monotonic() - t0
    return {"seconds": round(s, 3), "files": n, "bytes": b, "mib_s": round(b / MiB / s, 1), "files_s": round(n / s, 1)}


# ---- environment ---------------------------------------------------------------------------------

def environment(work: Path) -> dict:
    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout.strip()  # nosec B603
        except OSError:
            return None
    cpu = next((ln.split(":", 1)[1].strip() for ln in sh(["lscpu"]).splitlines() if ln.startswith("Model name")), None)
    mem = {ln.split(":")[0]: int(ln.split()[1]) * 1024 for ln in open("/proc/meminfo") if ln.split(":")[0] in
           ("MemTotal", "MemAvailable", "SwapTotal")}
    rel = platform.release()
    fs = sh(["findmnt", "-T", str(work), "-o", "TARGET,SOURCE,FSTYPE,OPTIONS", "-n"])
    pg = sh([os.path.join(os.environ.get("PG_BIN", "/usr/lib/postgresql/14/bin"), "postgres"), "--version"])
    gpg = (sh(["gpg", "--version"]) or "").splitlines()[:2]
    st = os.statvfs(work)
    # Sequential throughput on the benchmark filesystem (1 GiB, fsync'd write; read back — page cache
    # may serve it: reported as warm/mixed, never as cold).
    probe = work / f"seq-probe-{uuid.uuid4().hex[:8]}"
    blk = os.urandom(CHUNK)
    t0 = time.monotonic()
    with open(probe, "xb") as f:
        for _ in range(1024):
            f.write(blk)
        f.flush()
        os.fsync(f.fileno())
    wr = 1024 / (time.monotonic() - t0)
    t0 = time.monotonic()
    with open(probe, "rb") as f:
        while f.read(CHUNK):
            pass
    rd = 1024 / (time.monotonic() - t0)
    probe.unlink()
    h = hashlib.sha256()
    t0 = time.monotonic()
    for _ in range(512):
        h.update(blk)
    sha = 512 / (time.monotonic() - t0)
    return {"cpu_model": cpu, "logical_cpus": os.cpu_count(), "memory": mem, "kernel": rel,
            "os": sh(["sh", "-c", ". /etc/os-release; echo $PRETTY_NAME"]),
            "wsl": "microsoft" in rel.lower(), "container": os.path.exists("/.dockerenv"),
            "filesystem": fs, "fs_total_bytes": st.f_blocks * st.f_frsize, "fs_free_bytes": st.f_bavail * st.f_frsize,
            "python": sys.version.split()[0], "postgresql": pg, "gpg": gpg,
            "sequential_write_fsync_mib_s": round(wr, 1), "sequential_read_mib_s_warm_or_mixed": round(rd, 1),
            "sha256_in_memory_mib_s": round(sha, 1),
            "cache_state": "warm/mixed: page cache cannot be dropped without root on this host; no run is cold-cache",
            "compression": "gzip (zlib) level 0 = stored deflate blocks, for already-compressed media (default)",
            "encryption": "gpg symmetric AES256, S2K mode 3 SHA512 65011712 iterations, MDC; media: gpg compression off"}


# ---- media-only benchmarks -------------------------------------------------------------------------

def _py_env(extra=None) -> dict:
    e = dict(os.environ)
    e.update(extra or {})
    return e


def _backup_child(src: Path, out_dir: Path, pf: str, stem: str) -> None:
    """Child process of the backup benchmark: the media-artifact half of pg_backup (same code), then
    the manifest. Prints the media summary."""
    from PE.ops.backup import media_archive as MA
    from PE.ops.backup import pg_backup as PB
    enc = out_dir / f"{stem}{PB.MEDIA_SUFFIX}"
    db_sha = hashlib.sha256(stem.encode()).hexdigest()
    res = MA.write_encrypted_archive(src, enc, ["gpg", *PB.MEDIA_GPG_ARGS, "--passphrase-file", pf, "--output",
                                                str(enc)], binding={"set_id": stem, "service": "weespas",
                                                                    "database_sha256_plain": db_sha})
    media = {"file": enc.name, **res["summary"], "sha256": PB.sha256(enc), "bytes": enc.stat().st_size}
    manifest = {"set_id": stem, "service": "weespas", "file": f"{stem}.dump.gpg", "sha256": "0" * 64,
                "sha256_plain": db_sha, "bytes": 0, "media": media,
                "note": "benchmark set: media artifact only (the database artifact is not part of this measurement)"}
    tmp = out_dir / f".{stem}.manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2))
    tmp.replace(out_dir / f"{stem}.manifest.json")
    print(json.dumps(media))


def bench_media(name: str, work: Path, iters: dict, pf: str, guard: SpaceGuard, owned: Owned) -> dict:
    w = WORKLOADS[name]
    out: dict = {"workload": name, "iterations": iters}
    fx = owned.mkdir(f"{name}-fixture")
    root = fx / "uploads"
    root.mkdir()
    out["fixture"] = make_fixture(name, root, guard)
    out["fixture_allocated_bytes"] = du(fx)
    # Native references on the same filesystem.
    reads, copies = [], []
    for i in range(3):
        reads.append(native_read_sha(root))
    for i in range(3):
        guard.check(f"{name}: native copy {i}", w["total"] + 4096 * w["files"])
        d = owned.mkdir(f"{name}-native-copy")
        copies.append(native_copy_sha(root, d / "uploads"))
        owned.remove(d)
    out["native_read_sha256"] = {"runs": reads, "median_mib_s": statistics.median(r["mib_s"] for r in reads),
                                 "median_files_s": statistics.median(r["files_s"] for r in reads)}
    out["native_copy_sha256"] = {"runs": copies, "median_mib_s": statistics.median(r["mib_s"] for r in copies),
                                 "median_files_s": statistics.median(r["files_s"] for r in copies)}
    me = [sys.executable, "-m", "PE.ops.backup.benchmarks.dr_bench"]
    # Backup creation: a fresh set directory each time; the first set is kept for verify / restore.
    keep_dir, backups = None, []
    for i in range(iters["backup"]):
        guard.check(f"{name}: backup {i}", w["total"])
        d = owned.mkdir(f"{name}-set")
        stem = f"weespas-bench-{name.lower()}-{i}"
        r = run_measured(me + ["_backup_child", str(root), str(d), pf, stem], env=_py_env(), guard=guard)
        if r["rc"] != 0:
            raise RuntimeError(f"backup child failed: {r['stderr'][-2000:]}")
        med = json.loads(r["stdout"].strip().splitlines()[-1])
        backups.append({"seconds": r["seconds"], "peak_rss_tree": r["peak_rss_tree"], "cpu_util": r["cpu_util"],
                        "mib_s": round(med["content_bytes"] / MiB / r["seconds"], 1),
                        "files_s": round(med["files"] / r["seconds"], 1), "encrypted_bytes": med["bytes"],
                        "content_bytes": med["content_bytes"], "compression_ratio": round(med["bytes"] / med["content_bytes"], 4),
                        "source_change_check": med["source_change_check"], "inventory_bytes": med["inventory_bytes"]})
        if keep_dir is None:
            keep_dir, keep_stem = d, stem
            out["set_allocated_bytes"] = du(d)
        else:
            owned.remove(d)
    out["backup"] = {"runs": backups, "seconds": stats([b["seconds"] for b in backups]),
                     "median_mib_s": statistics.median(b["mib_s"] for b in backups),
                     "median_files_s": statistics.median(b["files_s"] for b in backups),
                     "peak_rss_tree_max": max(b["peak_rss_tree"] for b in backups)}
    manifest = keep_dir / f"{keep_stem}.manifest.json"
    env = _py_env({"BACKUP_PASSPHRASE_FILE": pf})
    verifies = []
    for i in range(iters["verify"]):
        guard.check(f"{name}: verify {i}", 0)
        r = run_measured(me[:2] + ["PE.ops.backup.media_archive", "verify", "--manifest", str(manifest)],
                         env=env, guard=guard)
        res = json.loads(r["stdout"])
        if r["rc"] != 0 or not res["ok"]:
            raise RuntimeError(f"verify failed: {r['stdout'][-2000:]} {r['stderr'][-1000:]}")
        v = res["verify"]
        verifies.append({"seconds": r["seconds"], "verify_seconds": v["seconds"], "peak_rss_tree": r["peak_rss_tree"],
                         "cpu_util": r["cpu_util"], "mib_s": round(v["content_bytes"] / MiB / v["seconds"], 1),
                         "files_s": round(v["files"] / v["seconds"], 1), "sha256_verified": v["sha256_verified"],
                         "state": v["state"]})
    out["verify"] = {"runs": verifies, "seconds": stats([v["verify_seconds"] for v in verifies]),
                     "median_mib_s": statistics.median(v["mib_s"] for v in verifies),
                     "peak_rss_tree_max": max(v["peak_rss_tree"] for v in verifies)}
    restores = []
    for i in range(iters["restore"]):
        # retained clear-text archive + restored tree, on this filesystem
        guard.check(f"{name}: restore {i}", w["total"] * 2 + 4096 * w["files"])
        parent = owned.mkdir(f"{name}-restore")
        dest = parent / "uploads"
        r = run_measured(me[:2] + ["PE.ops.backup.media_archive", "restore", "--manifest", str(manifest),
                                   "--dest", str(dest), "--work-dir", str(parent), "--reserve-gib", "10"],
                         env=env, guard=guard)
        res = json.loads(r["stdout"])
        if r["rc"] != 0 or not res["ok"]:
            raise RuntimeError(f"restore failed: {r['stdout'][-3000:]} {r['stderr'][-1000:]}")
        rs = res["restore"]
        ok = (rs["sha256_verified"] == rs["expected_files"] == out["fixture"]["files"] and rs["missing"] == 0
              and rs["unexpected"] == 0 and rs["mismatched"] == 0 and rs["bytes"] == out["fixture"]["total_bytes"])
        restores.append({"total_seconds": r["seconds"], "verify_seconds": res["verify"]["seconds"],
                         "restore_seconds": rs["seconds"], "extract_and_hash_seconds": rs["extract_and_hash_seconds"],
                         "tree_check_seconds": rs["tree_check_seconds"], "sync_seconds": rs["sync_seconds"],
                         "mib_s": round(rs["bytes"] / MiB / rs["seconds"], 1),
                         "files_s": round(rs["files"] / rs["seconds"], 1), "peak_rss_tree": r["peak_rss_tree"],
                         "cpu_util": r["cpu_util"], "verified_ok": ok, "restored_allocated_bytes": du(dest),
                         "archive_matches_verified_artifact": rs["archive_matches_verified_artifact"]})
        if not ok:
            raise RuntimeError(f"restored tree does not match: {rs}")
        owned.remove(parent)
        guard.sample()
    out["restore"] = {"runs": restores, "seconds": stats([r["restore_seconds"] for r in restores]),
                      "median_mib_s": statistics.median(r["mib_s"] for r in restores),
                      "median_files_s": statistics.median(r["files_s"] for r in restores),
                      "peak_rss_tree_max": max(r["peak_rss_tree"] for r in restores)}
    owned.remove(keep_dir)
    owned.remove(fx)
    return out


# ---- full end-to-end drills ---------------------------------------------------------------------------

def _infra(work: Path):
    """Source cluster + separated, seeded Weespas database; isolated target cluster; private redis."""
    from PE.weespas.tests.postgres.conftest import PgCluster, PrivateRedis
    src = PgCluster()
    src.start()
    tgt = PgCluster()
    tgt.start()
    redis = PrivateRedis().start()
    return src, tgt, redis


def _model_import_env(owned: Owned) -> None:
    """Importing the ORM models in THIS process needs the settings a test run provides (tests/
    conftest.py): a throwaway SQLite URL and key, and an UPLOAD_DIR inside this run (main.py creates
    it on import). None of these reach a measured child: the drill and app check set their own."""
    import secrets as _s
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{owned.work}/models-only.sqlite3")
    os.environ.setdefault("SECRET_KEY", _s.token_urlsafe(32))
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("LEGACY_STORE_FENCE_ON_STARTUP", "false")
    if "UPLOAD_DIR" not in os.environ:
        os.environ["UPLOAD_DIR"] = str(owned.mkdir("import-uploads"))


def bench_drills(name: str, work: Path, runs: dict, pf: str, guard: SpaceGuard, owned: Owned) -> dict:
    _model_import_env(owned)
    from PE.weespas.tests.media_fixture import seed_media_rows
    from PE.weespas.tests.postgres.test_privilege_separation import _drop, _new_separated, _seed
    import PE.weespas.main  # noqa: F401  (models)
    w = WORKLOADS[name]
    out: dict = {"workload": name}
    src, tgt, redis = _infra(work)
    sep = None
    try:
        import secrets as _s
        sep = _new_separated(src)
        sep.seed = _seed(sep)
        fx = owned.mkdir(f"{name}-drill-fixture")
        root = fx / "uploads"
        root.mkdir()
        out["fixture"] = make_fixture(name, root, guard)
        plan = {rel: size for rel, size, _ in fixture_plan(name)}
        t0 = time.monotonic()
        out["reference_rows"] = seed_media_rows(sep.url(sep.model.migrator), sep.model.owner, plan,
                                                user_id=sep.seed["uid"])
        out["reference_seed_seconds"] = round(time.monotonic() - t0, 3)
        bdir = owned.mkdir(f"{name}-backups")
        guard.check(f"{name}: full backup", w["total"])
        env = _py_env({"BACKUP_DATABASE_URL": sep.url(sep.model.backup), "BACKUP_PASSPHRASE_FILE": pf,
                       "PG_BIN": os.environ.get("PG_BIN", "")})
        r = run_measured([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest", str(bdir),
                          "--media", str(root)], env=env, guard=guard)
        st = json.loads((bdir / "latest.json").read_text())
        if r["rc"] != 0:
            raise RuntimeError(f"backup failed: {st}")
        man = bdir / st["manifest"]
        m = json.loads(man.read_text())
        out["backup"] = {"seconds": r["seconds"], "peak_rss_tree": r["peak_rss_tree"], "cpu_util": r["cpu_util"],
                         "status": {k: st.get(k) for k in ("status", "dump_seconds", "encrypt_seconds", "verify_seconds",
                                                           "media_seconds", "media_files", "media_content_bytes")},
                         "reference_check": {k: m["media"]["reference_check"].get(k) for k in (
                             "state", "references", "local_files_referenced", "missing", "size_mismatch", "external",
                             "unreferenced_archive_files")},
                         "set_allocated_bytes": du(bdir)}
        prefix = sep.model.owner[: -len("weespas_owner")]
        denv = _py_env({"RESTORE_ADMIN_URL": tgt.url(), "BACKUP_PASSPHRASE_FILE": pf, "APP_ENV": "production",
                        "SECRET_KEY": _s.token_urlsafe(48), "REDIS_URL": redis.url(),
                        "LEGACY_STORE_FENCE_ON_STARTUP": "false", "COOKIE_SECURE": "false"})
        denv.pop("UPLOAD_DIR", None)
        drills = []
        total = runs["functional"] + runs["performance"]
        for i in range(total):
            guard.check(f"{name}: drill {i}", 2 * w["total"] + 4096 * w["files"])
            parent = owned.mkdir(f"{name}-drill")
            dest = parent / "uploads"
            tdb = f"dr_{name.lower()}_{i}_{uuid.uuid4().hex[:6]}"
            rep_path = parent / "report.json"
            r = run_measured([sys.executable, "-m", "PE.ops.backup.pg_restore_drill", "--manifest", str(man),
                              "--service", "weespas", "--target-db", tdb, "--prefix", prefix,
                              "--media-dest", str(dest), "--media-reserve-gib", "10", "--drop-after",
                              "--report", str(rep_path)], env=denv, guard=guard, cwd=str(parent))
            rep = json.loads(rep_path.read_text()) if rep_path.exists() else {"ok": False, "failed": r["stderr"][-2000:]}
            ph = rep.get("phases", {})
            refs = rep.get("media_references") or {}
            entry = {"run": i, "kind": "functional" if i < runs["functional"] else "performance", "ok": rep.get("ok"),
                     "full_recovery": rep.get("full_recovery"), "rto_seconds": rep.get("rto_seconds"),
                     "wall_seconds": r["seconds"], "peak_rss_tree": r["peak_rss_tree"],
                     "phases": {k: v.get("seconds") for k, v in ph.items()},
                     "artifacts_media_state": (rep.get("media_artifact") or {}).get("state"),
                     "media_restore": {k: (rep.get("media_restore") or {}).get(k) for k in (
                         "files", "expected_files", "bytes", "sha256_verified", "missing", "unexpected", "mismatched",
                         "archive_matches_verified_artifact")},
                     "media_references": {k: refs.get(k) for k in (
                         "references", "local_files_referenced", "resolved", "missing", "path_escapes", "sha256_checked",
                         "sha256_mismatch", "served_files_checked", "missing_file_status", "mount_is_restored_root")},
                     "ready_status": ph.get("app", {}).get("ready_status"),
                     "integrity": ph.get("app", {}).get("integrity"),
                     "dest_removed": rep.get("media_destination_removed"), "failed": rep.get("failed")}
            drills.append(entry)
            if not rep.get("ok"):
                out["drills"] = drills
                raise RuntimeError(f"drill {i} failed: {json.dumps(rep)[-3000:]}")
            owned.remove(parent)
            guard.sample()
        out["drills"] = drills
        out["rto"] = stats([d["rto_seconds"] for d in drills])
        out["rto_performance_only"] = stats([d["rto_seconds"] for d in drills if d["kind"] == "performance"])
        for k in ("artifacts", "provision", "restore", "model", "data", "media", "app"):
            out.setdefault("phase_medians", {})[k] = statistics.median(d["phases"][k] for d in drills)
        owned.remove(bdir)
        owned.remove(fx)
    finally:
        if sep is not None:
            _drop(src, sep)
        redis.close()
        tgt.stop()
        src.stop()
    return out


# ---- database-only regression: baseline vs candidate ---------------------------------------------------

def bench_dbonly(baseline_root: str, candidate_root: str, work: Path, n: int, pf: str, guard: SpaceGuard,
                 owned: Owned, bulk_rows: int) -> dict:
    _model_import_env(owned)
    from sqlalchemy import create_engine, text

    from PE.weespas.tests.postgres.test_privilege_separation import _drop, _new_separated, _seed
    import secrets as _s
    out: dict = {"iterations": n, "baseline_root": baseline_root, "candidate_root": candidate_root}
    src, tgt, redis = _infra(work)
    sep = None
    try:
        sep = _new_separated(src)
        sep.seed = _seed(sep)
        eng = create_engine(sep.url(sep.model.migrator))
        with eng.begin() as c:
            c.execute(text(f"SET ROLE {sep.model.owner}"))
            c.execute(text("INSERT INTO contact_submissions (id, inquiry_purpose, description, full_name, message) "
                           "SELECT 'bulk-' || g, 'general', repeat('d', 80), 'name ' || g, md5(g::text) || repeat('m', 120) "
                           "FROM generate_series(1, :n) g"), {"n": bulk_rows})
        eng.dispose()
        out["database_fixture"] = {"bulk_rows": bulk_rows, "table": "contact_submissions + the _seed rows"}
        roots = {"baseline": baseline_root, "candidate": candidate_root}
        dests = {k: owned.mkdir(f"dbonly-{k}-sets") for k in roots}

        def env_for(k, extra):
            e = _py_env({"PYTHONPATH": roots[k], "PG_BIN": os.environ.get("PG_BIN", ""), **extra})
            e.pop("UPLOAD_DIR", None)
            return e
        benv = {"BACKUP_DATABASE_URL": sep.url(sep.model.backup), "BACKUP_PASSPHRASE_FILE": pf}
        # One fixed set (written by the BASELINE) is the input of every verify and restore measurement.
        r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest",
                            str(dests["baseline"])], env=env_for("baseline", benv), capture_output=True, text=True)
        st = json.loads((dests["baseline"] / "latest.json").read_text())
        assert r.returncode == 0, st
        fixed = dests["baseline"] / st["manifest"]
        out["fixed_set"] = {"manifest": fixed.name, "dump_bytes": json.loads(fixed.read_text())["bytes"]}
        time.sleep(1.1)
        prefix = sep.model.owner[: -len("weespas_owner")]
        denv = {"RESTORE_ADMIN_URL": tgt.url(), "BACKUP_PASSPHRASE_FILE": pf, "APP_ENV": "production",
                "SECRET_KEY": _s.token_urlsafe(48), "REDIS_URL": redis.url(), "LEGACY_STORE_FENCE_ON_STARTUP": "false",
                "COOKIE_SECURE": "false"}
        obs = {op: {"baseline": [], "candidate": []} for op in ("backup", "verify", "restore")}
        order_log = []
        for i in range(n):
            order = ("baseline", "candidate") if i % 2 == 0 else ("candidate", "baseline")
            order_log.append(order[0])
            for k in order:
                guard.check(f"dbonly backup {i} {k}", 256 * MiB)
                t0 = time.monotonic()
                r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--service", "weespas", "--dest",
                                    str(dests[k])], env=env_for(k, benv), capture_output=True, text=True)
                obs["backup"][k].append(round(time.monotonic() - t0, 4))
                if r.returncode != 0:
                    raise RuntimeError(f"{k} backup failed: {r.stdout[-1500:]}")
                st = json.loads((dests[k] / "latest.json").read_text())
                for f in (st["file"], st["manifest"]):                # keep only the fixed set
                    if dests[k] / f != fixed:
                        (dests[k] / f).unlink()
                time.sleep(1.05)                                    # set names have 1-second resolution
            for k in order:
                t0 = time.monotonic()
                r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_backup", "--verify-manifest", str(fixed)],
                                   env=env_for(k, {"BACKUP_PASSPHRASE_FILE": pf}), capture_output=True, text=True)
                obs["verify"][k].append(round(time.monotonic() - t0, 4))
                if r.returncode != 0:
                    raise RuntimeError(f"{k} verify failed: {r.stdout[-1500:]}")
            for k in order:
                tdb = f"reg_{k[0]}_{i}_{uuid.uuid4().hex[:6]}"
                t0 = time.monotonic()
                r = subprocess.run([sys.executable, "-m", "PE.ops.backup.pg_restore_drill", "--manifest", str(fixed),
                                    "--service", "weespas", "--target-db", tdb, "--prefix", prefix, "--drop-after"],
                                   env=env_for(k, denv), capture_output=True, text=True, cwd=str(work))
                obs["restore"][k].append(round(time.monotonic() - t0, 4))
                rep = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
                if r.returncode != 0 or not rep.get("ok"):
                    raise RuntimeError(f"{k} restore drill failed: {r.stdout[-2000:]} {r.stderr[-1000:]}")
        out["first_in_pair"] = order_log
        out["observations"] = obs
        res = {}
        for op, d in obs.items():
            b, c = statistics.median(d["baseline"]), statistics.median(d["candidate"])
            res[op] = {"baseline": stats(d["baseline"]), "candidate": stats(d["candidate"]),
                       "median_delta_seconds": round(c - b, 4), "median_delta_percent": round((c - b) / b * 100, 2),
                       "max_baseline": max(d["baseline"]), "max_candidate": max(d["candidate"]),
                       "p95_comparison": "NOT VERIFIED (fewer than 100 observations per side)",
                       "status": "PASS" if (c - b) / b * 100 <= 5 else "FAIL"}
        out["results"] = res
    finally:
        if sep is not None:
            _drop(src, sep)
        redis.close()
        tgt.stop()
        src.stop()
    return out


# ---- CLI ----------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "_backup_child":
        _backup_child(Path(argv[1]), Path(argv[2]), argv[3], argv[4])
        return 0
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("env", "media", "drills", "dbonly", "plan"))
    ap.add_argument("--workload", choices=sorted(WORKLOADS))
    ap.add_argument("--work", type=Path, help="parent directory for this run's (owned) temporary data")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--passphrase-file", help="0600 passphrase file (default: a fresh one in the run directory)")
    ap.add_argument("--backup-iters", type=int, default=5)
    ap.add_argument("--verify-iters", type=int, default=5)
    ap.add_argument("--restore-iters", type=int, default=5)
    ap.add_argument("--functional-drills", type=int, default=3)
    ap.add_argument("--performance-drills", type=int, default=10)
    ap.add_argument("--baseline-root")
    ap.add_argument("--iterations", type=int, default=30)
    ap.add_argument("--bulk-rows", type=int, default=200_000)
    a = ap.parse_args(argv)
    if a.command == "plan":
        a.out.write_text(json.dumps({w: {k: v for k, v in make_plan_summary(w).items()} for w in WORKLOADS}, indent=2))
        return 0
    work = a.work or Path(os.environ.get("TMPDIR", "/tmp"))
    run_dir = work / f"drbench-{a.command}-{(a.workload or '').lower()}-{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(mode=0o700)
    guard = SpaceGuard(run_dir)
    owned = Owned(run_dir)
    result: dict = {"command": a.command, "workload": a.workload, "run_dir": str(run_dir),
                    "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "initial_free_bytes": guard.initial,
                    "peak_estimate_bytes": PEAK_ESTIMATE.get(a.workload or a.command), "reserve_bytes": RESERVE}
    pf = a.passphrase_file
    if not pf:
        p = run_dir / "passphrase"
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, os.urandom(24).hex().encode())
        os.close(fd)
        pf = str(p)
    status = "PASS"
    try:
        if a.command == "env":
            result["environment"] = environment(run_dir)
        elif a.command == "media":
            result["media"] = bench_media(a.workload, run_dir, {"backup": a.backup_iters, "verify": a.verify_iters,
                                                                 "restore": a.restore_iters}, pf, guard, owned)
        elif a.command == "drills":
            result["drills"] = bench_drills(a.workload, run_dir, {"functional": a.functional_drills,
                                                                   "performance": a.performance_drills}, pf, guard, owned)
        else:
            result["dbonly"] = bench_dbonly(a.baseline_root, os.environ["PYTHONPATH"].split(":")[0], run_dir,
                                            a.iterations, pf, guard, owned, a.bulk_rows)
    except SpaceExhausted as exc:
        status = "NOT VERIFIED"
        result["error"] = f"stopped to preserve the {RESERVE}-byte reserve: {exc}"
    except Exception as exc:  # noqa: BLE001 - recorded, run marked failed
        status = "FAILED"
        import traceback
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()[-4000:]
    finally:
        result["cleanup_errors"] = owned.remove_all()
        (run_dir / "models-only.sqlite3").unlink(missing_ok=True)
        try:
            Path(pf).unlink() if not a.passphrase_file else None
            run_dir.rmdir()
            result["run_dir_removed"] = True
        except OSError as exc:
            result["run_dir_removed"] = f"no: {exc} (left: {os.listdir(run_dir) if run_dir.exists() else []})"
        result["min_free_bytes"] = guard.min
        result["reserve_maintained"] = guard.min >= RESERVE
        result["space_checks"] = guard.events
        result["owned_paths_log"] = owned.log
        result["status"] = status
        result["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        a.out.write_text(json.dumps(result, indent=2, default=str))
    print(json.dumps({"status": status, "out": str(a.out), "error": result.get("error")}))
    return 0 if status == "PASS" else 1


def make_plan_summary(name: str) -> dict:
    plan = fixture_plan(name)
    return {"files": len(plan), "total_bytes": sum(s for _, s, _ in plan), "largest": max(s for _, s, _ in plan)}


if __name__ == "__main__":
    sys.exit(main())
