import os, sys, time, json, random, shutil, tempfile, threading, functools
from pathlib import Path
from PE.ops.backup import media_archive as MA, pg_backup as PB
from PE.ops.backup.benchmarks.dr_bench import fixture_plan
MiB = 1 << 20
work = Path(tempfile.mkdtemp(prefix="th-", dir=os.environ["TMPDIR"])); src = work / "src"; total = 0
for rel, size, idx in fixture_plan("W1"):
    if total + size > 384 * MiB: continue
    total += size; p = src / rel; p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(random.Random(f"101/{idx}").randbytes(size))
pf = work / "pf"; pf.write_text("pw"); pf.chmod(0o600); os.sync(); time.sleep(3)  # past the 2 s racy window
bind = {"set_id": "s", "service": "weespas", "database_sha256_plain": "0" * 64}
cpu = {}
def timed(name, fn):
    @functools.wraps(fn)
    def w(*a, **k):
        t = time.thread_time()
        try: return fn(*a, **k)
        finally: cpu[name] = cpu.get(name, 0) + time.thread_time() - t
    return w
for cls, names in ((MA._Prefetch, ("_read_loop", "_hash_loop", "_inflate_loop")), (MA._StageWriter, ("_run",)), (MA._FileHasher, ("_run",))):
    for n in names:
        setattr(cls, n, timed(f"{cls.__name__}.{n}", getattr(cls, n)))
mb = total / MiB
for label in ("backup", "verify", "backup", "verify"):
    cpu.clear(); enc = work / "m.gpg"
    t0 = time.monotonic(); c0 = time.thread_time()
    if label == "backup":
        enc.unlink(missing_ok=True); r = MA.write_encrypted_archive(src, enc, None, binding=bind, passphrase_file=str(pf))
        meta = {**r["summary"], "sha256": PB.sha256(enc), "bytes": enc.stat().st_size}
    else:
        MA.verify_encrypted(enc, meta, [], binding=bind, passphrase_file=str(pf))
    wall = time.monotonic() - t0; cpu["main"] = time.thread_time() - c0
    print(label, "%.0f MiB/s wall %.2fs" % (mb / wall, wall), {k: round(v, 2) for k, v in cpu.items()})
shutil.rmtree(work)
