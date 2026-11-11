# Weespas disaster recovery: database + uploaded media — implementation and acceptance report

> **Follow-up (2026-11-11):** benchmark lock enforcement, resource-safety fixes, Commerce reference boundary,
> bounded archive inflation and re-measured performance (with interleaved native references) are in
> [DISASTER_RECOVERY_FOLLOWUP_REPORT.md](DISASTER_RECOVERY_FOLLOWUP_REPORT.md). The throughput targets remain FAILED.

Baseline: `541f829` (Harden database backup verification and connection security). Working tree on
branch `hfi/af7fc6a6-…/elm`, uncommitted (as instructed). Every number below is a measurement on the
host described in §5.1 unless it is explicitly labelled **PROJECTION** or **PROPOSED**. Machine-readable
results: [`disaster-recovery/`](disaster-recovery/) (`acceptance-summary.json` is computed from the
others by `python -m PE.ops.backup.benchmarks.summarize docs/production-readiness/disaster-recovery`).

## 1. What was missing at the baseline (verified in the code, not assumed)

* The restore drill verified the media archive (checksum, gzip-tar structure, file count) and then
  restored **only PostgreSQL**: nothing was extracted, nothing proved the application could read a
  recovered file. A "passing" drill was a database-only recovery.
* The media archive had no per-file content record: the archive SHA-256 proved the archive's bytes,
  not any file's. `archive_dir()` silently skipped symlinks and read each file without any
  source-change detection; the clear-text archive was written to the backup directory before encryption.
* The manifest was written (non-atomically) BEFORE the set was verified, under its final name — a crash
  in between left an apparently complete, unverified set that retention counted as valid.
* `main.py` mounted `/uploads` from `Path("uploads")` relative to the process directory, while the
  upload endpoints write to `UPLOAD_DIR`: a deployment pointed at a restored `UPLOAD_DIR` would have
  served a different directory, without any error.
* No database → file reference check existed anywhere; no write-quiescence mechanism exists in the
  application (uploads write the file then commit the row; deletions unlink then delete the row).

## 2. Architecture

```
pg_backup --service weespas --media UPLOAD_DIR
  ├─ snapshot transaction: counts, LOs, sequences, AND every /uploads/… reference (media_refs.COLUMNS)
  ├─ pg_dump --snapshot → encrypt → .dump.gpg                      (unchanged)
  ├─ media_archive.write_encrypted_archive: stat tree → read each file once (O_NOFOLLOW, fstat
  │    before/after) → tar(pax) → gzip(level 0) → SHA-256 → gpg stdin → .media.tar.gz.gpg
  │    → stat tree again (start = read = end, else SourceChanged) → INVENTORY.json last member
  │    {set_id, service, database_sha256_plain, dirs, files[path,size,sha256]}
  ├─ reference check: every snapshot reference ∈ inventory, recorded size equal, else FAIL
  ├─ .<set>.manifest.json.pending → verify_set (complete, incl. media member-by-member) → fsync →
  └─ rename → <set>.manifest.json                                  (published only when verified)

pg_restore_drill --media-dest NEW_DIR
  preflight: modes, destination (must not exist / not overlap source_dir or UPLOAD_DIR), space plan,
             drill lock (.<name>.drill.lock)
  artifacts: verify_set(keep_dump_as, keep_media_as) — media decrypted ONCE, teed to a 0600 file in the
             0700 work dir while verified, kept only if everything verified
  provision → restore → model → data                               (unchanged)
  media:     restore_archive(retained archive): lock, space, staging dir beside dest (same fs),
             fd-relative O_NOFOLLOW/O_EXCL extraction, verifier thread re-reads + SHA-256 from disk,
             inventory + archive SHA must equal the manifest (exactly the verified artifact), stat walk,
             early writeback + syncfs, renameat2(RENAME_NOREPLACE)
  app:       UPLOAD_DIR=dest; /uploads mount == dest; every DB reference resolves beneath dest
             (component-wise O_NOFOLLOW) with DB size + inventory SHA-256; files served via GET /uploads
  report:    recovery_scope, full_recovery(+reason), database_artifact, media_artifact, media_restore,
             media_references, phase durations, rto_seconds, cleanup_errors
```

New modules: `ops/backup/media_archive.py` (format, writer, streaming verifier, restorer, CLI
`verify` / `restore`), `ops/backup/media_refs.py` (reference columns, classification, backup-time and
recovery-time checks). Extended: `pg_backup.py`, `pg_restore_drill.py`, `app_check.py`; one line in
`weespas/main.py`.

## 3. Design decisions

| Decision | Why | Alternatives rejected |
|---|---|---|
| Inventory inside the encrypted archive, last member, bound to set_id + dump SHA-256; its SHA-256 also in the manifest | authenticated by the encryption (a change needs a new ciphertext, i.e. the passphrase); a genuine media artifact of another set fails the binding; keeps file names (user ids in avatar names) out of the clear-text manifest; single-pass backup | inventory in the manifest (clear text, unauthenticated, large); inventory first (needs two reads of every file) |
| Verify streams; `keep_media_as` tees the decrypted bytes to a private file while verifying, kept only on complete success | the restore reads exactly the verified bytes, never decrypts again; no extra decryption pass | decrypt to disk, then verify, then restore (2× I/O); decrypt again at restore (bytes not proven identical) |
| Extract into a staging dir beside the destination, publish with `renameat2(RENAME_NOREPLACE)` | atomic, same filesystem, never replaces even an empty directory (plain `rename(2)` would) | check-then-rename (racy); copy into place (partially visible) |
| fd-relative creation, `O_NOFOLLOW`, `O_EXCL`; modes from the operator | symlink planting / races cannot redirect a write; archive owners and mode bits are never trusted | `tarfile.extract*` (applies archive metadata; even with filters, not fd-relative) |
| Post-extraction verification re-reads every file from disk in a verifier thread | proves the filesystem has the bytes, overlapped with extraction | hashing only the bytes handed to `write()` |
| Source-change detection = start stat-scan = per-file fstat before/after = end stat-scan | catches adds, removes, replaces, truncation, growth, in-place rewrites (ctime) anywhere in the window | per-file checks only (misses changes to not-yet-read files); mtime only |
| Backup-time reference check in the dump's snapshot | turns the observable cross-resource inconsistency (a referenced file deleted after the snapshot) into a FAILED backup | claiming consistency from two checksums; a backup-only lock the app does not honour |
| gzip level 0, gpg compression off for media | measured: deflate of incompressible data 22 MiB/s at 0.03 % gain; still a gzip/tar | level 9 (tarfile default) |
| 1 MiB pipes to gpg, early writeback (`sync_file_range`) | measured bottlenecks (§5) | — |
| Files modified within 2 s of the backup start are re-hashed at the end | ext4 timestamps advance per tick: a same-size rewrite in the same tick is invisible to stat ("racy clean"); found by an intermittently failing test | trusting mtime/ctime alone |
| `pg_backup` imports the media code only when a set has media | measured 10–15 ms per invocation on database-only runs (part of the first regression run, §5.6) | module-level import |
| `MANIFEST_VERSION` stays 2 | additions are additive; the media entry carries its own `format`; nothing reads the version | bumping it (broke an existing assertion for no reader) |
| Legacy (format-1) media: `incomplete` (`legacy-media`), never restored by the drill | per-file content cannot be established from the archive itself | generating an inventory from the archive (proves nothing) |
| Database-only drills keep their phases and `ok`, but report `full_recovery: false` for weespas | backward compatible, and never mistaken for a full recovery | failing every database-only drill; silently calling it full |

<!-- RESULTS -->
