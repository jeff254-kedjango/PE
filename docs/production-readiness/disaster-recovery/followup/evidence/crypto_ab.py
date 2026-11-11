"""A/B on the FULL W1 fixture: media encryption / decryption by gpg vs in process, everything else
identical (same tar / gzip / hashing pipeline). Alternating, 3 pairs per operation, each measurement in
its own subprocess (as the benchmark does), native read+SHA-256 measured before each pair."""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path
from PE.ops.backup.benchmarks.dr_bench import make_fixture, native_read_sha, SpaceGuard

work = Path(tempfile.mkdtemp(prefix="ab-", dir=os.environ["TMPDIR"]))
src = work / "uploads"; src.mkdir()
make_fixture("W1", src, SpaceGuard(work))
pf = work / "pf"; pf.write_text(os.urandom(16).hex()); pf.chmod(0o600)
os.sync(); time.sleep(3)
CHILD = r'''
import json, sys, time
from pathlib import Path
from PE.ops.backup import media_archive as MA, pg_backup as PB
op, impl, src, enc, pf = sys.argv[1:6]
bind = {"set_id": "s", "service": "weespas", "database_sha256_plain": "0" * 64}
t = time.monotonic()
if op == "backup":
    gpg = ["gpg", *PB.MEDIA_GPG_ARGS, "--passphrase-file", pf, "--output", enc]
    r = MA.write_encrypted_archive(Path(src), Path(enc), gpg, binding=bind,
                                   passphrase_file=pf if impl == "inprocess" else None)
    meta = {**r["summary"], "sha256": PB.sha256(Path(enc)), "bytes": Path(enc).stat().st_size}
    Path(enc + ".meta").write_text(json.dumps(meta))
else:
    meta = json.loads(Path(enc + ".meta").read_text())
    MA.verify_encrypted(Path(enc), meta, PB._gpg_decrypt_cmd(Path(enc), pf), binding=bind, passphrase_file=pf,
                        decrypt="auto" if impl == "inprocess" else "gpg")
print(json.dumps({"seconds": time.monotonic() - t, "content_bytes": meta["content_bytes"]}))
'''
res = {"backup": {"gpg": [], "inprocess": []}, "verify": {"gpg": [], "inprocess": []}, "native": []}
for i in range(3):
    res["native"].append(native_read_sha(src)["mib_s"])
    order = ("gpg", "inprocess") if i % 2 == 0 else ("inprocess", "gpg")
    for op in ("backup", "verify"):
        for impl in order:
            enc = str(work / f"{impl}.gpg")
            if op == "backup":
                Path(enc).unlink(missing_ok=True)
            os.sync()
            r = subprocess.run([sys.executable, "-c", CHILD, op, impl, str(src), enc, str(pf)],
                               capture_output=True, text=True)
            if r.returncode:
                print(r.stderr[-2000:]); sys.exit(1)
            o = json.loads(r.stdout.splitlines()[-1])
            res[op][impl].append(round(o["content_bytes"] / 2**20 / o["seconds"], 1))
summary = {op: {impl: {"runs": v, "median": statistics.median(v)} for impl, v in d.items()}
           for op, d in res.items() if op != "native"}
summary["native_read_sha256"] = {"runs": res["native"], "median": statistics.median(res["native"])}
print(json.dumps(summary, indent=1))
Path(sys.argv[1]).write_text(json.dumps(summary, indent=1))
import shutil; shutil.rmtree(work)
