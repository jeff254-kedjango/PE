"""Stage decomposition of the media pipelines on a W1-shaped 512 MiB subset (profiling only)."""
import hashlib, io, json, os, random, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from PE.ops.backup import media_archive as MA, pg_backup as PB
from PE.ops.backup.benchmarks.dr_bench import fixture_plan, native_read_sha, native_copy_sha

MiB = 1 << 20
work = Path(tempfile.mkdtemp(prefix="stages-", dir=os.environ["TMPDIR"]))
src = work / "src"
plan, total = [], 0
for rel, size, idx in fixture_plan("W1"):
    if total + size > 512 * MiB:
        continue
    plan.append((rel, size, idx)); total += size
for rel, size, idx in plan:
    p = src / rel; p.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(f"101/{idx}")
    with open(p, "wb") as f:
        left = size
        while left:
            b = rng.randbytes(min(MiB, left)); f.write(b); left -= len(b)
mb, nf = total / MiB, len(plan)
out = {"files": nf, "MiB": round(mb)}
pf = work / "pf"; pf.write_text("bench-pass"); pf.chmod(0o600)
bind = {"set_id": "s", "service": "weespas", "database_sha256_plain": "0" * 64}

def t(fn):
    s = time.monotonic(); r = fn(); return time.monotonic() - s, r

class Null:
    def write(self, b): return len(b)
    def flush(self): pass

out["native_read_sha"] = native_read_sha(src)["mib_s"]
d, _ = t(lambda: MA.create_archive(src, Null(), binding=bind)); out["create_archive_to_null"] = round(mb / d, 1)
tarp = work / "a.tgz"
with open(tarp, "wb") as f:
    d, r = t(lambda: MA.create_archive(src, f, binding=bind))
out["create_archive_to_file"] = round(mb / d, 1)
meta = {**r["summary"], "sha256_plain": PB.sha256(tarp), "bytes_plain": tarp.stat().st_size}
enc = work / "a.gpg"
d, _ = t(lambda: subprocess.run(["gpg", *PB.MEDIA_GPG_ARGS, "--passphrase-file", str(pf), "--output", str(enc), str(tarp)], check=True))
out["gpg_encrypt_file_alone"] = round(mb / d, 1)
enc.unlink()
d, r2 = t(lambda: MA.write_encrypted_archive(src, enc, None, binding=bind, passphrase_file=str(pf)))
out["full_backup_pipeline"] = round(mb / d, 1)
meta2 = {**r2["summary"], "sha256": PB.sha256(enc), "bytes": enc.stat().st_size}
d, _ = t(lambda: subprocess.run(PB._gpg_decrypt_cmd(enc, str(pf)), stdout=subprocess.DEVNULL, check=True))
out["gpg_decrypt_alone_to_null"] = round(mb / d, 1)
fd = os.open(tarp, os.O_RDONLY)
d, _ = t(lambda: MA.verify_stream(lambda n: os.read(fd, n), meta, binding=bind)); os.close(fd)
out["verify_stream_from_cleartext_file"] = round(mb / d, 1)
d, _ = t(lambda: MA.verify_encrypted(enc, meta2, PB._gpg_decrypt_cmd(enc, str(pf)), binding=bind, passphrase_file=str(pf)))
out["full_verify_pipeline"] = round(mb / d, 1)
cp = work / "copy"; out["native_copy_sha"] = native_copy_sha(src, cp)["mib_s"]; shutil.rmtree(cp)
d, rr = t(lambda: MA.restore_archive(tarp, work / "restored", meta, binding=bind))
out["restore_archive"] = round(mb / d, 1)
out["restore_breakdown"] = {k: rr[k] for k in ("extract_and_hash_seconds", "tree_check_seconds", "sync_seconds")}
print(json.dumps(out))
shutil.rmtree(work)
