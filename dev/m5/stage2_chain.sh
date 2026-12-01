#!/usr/bin/env bash
# M5.1c Stage II — the serial importer comparison at 1, 2 and 4 importers (docs/insar-city-digital-twin/m5-1/
# m5-1c-verification.md §6). The tracked form of the documented loop: the earlier chain script lived only in the
# ignored .ci-work/ directory of one checkout and is not available to another checkout or session.
#
#   dev/m5/stage2_chain.sh --preflight        checks only: nothing is started, nothing is written but the report
#   dev/m5/stage2_chain.sh                    preflight, then the three levels, DETACHED from this terminal and session
#   dev/m5/stage2_chain.sh --foreground       the same in the foreground (what the detached process runs)
#
# Rules it carries (it adds none and relaxes none):
#   * the levels run one after another, never together; LEVELS (default "1 2 4") only re-runs a level, it adds none;
#   * one designated session runs it — dev/m5/compare_import.py takes the host lock (dev/m5/host_lock.py), so a
#     second comparison, a full-scale import or a disk-heavy suite is refused for as long as a level runs;
#   * it outlives the session that starts it (setsid + nohup): the W1 run of 2026-11-28 died with its agent session;
#   * the 15 % relative-range limit and the ratio budgets are constants of compare_import.py — nothing here touches them;
#   * the workload provenance (dev/m5/workload_provenance.py) must verify first, or nothing starts;
#   * every exit status is recorded as it is: 0 PASS, 1 FAIL, 3 NOT VERIFIED, 75 refused (lock), 130 interrupted.
#     A level that is not PASS is NOT repeated automatically: a repeat is a decision, not a retry loop.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${M5_PY:-$REPO/.ci-work/venvs/twin/bin/python}"      # M5_PY: the locked twin interpreter of another checkout (a clean clone has no .ci-work)
BASELINE="e56e2e9ad9d1c3e47566028e85d9a0845692ee8e"
SAMPLE="${M5_SAMPLE:-$HOME/.local/share/pe-m5-identity/b12d2391/sample-120k}"
ACQUISITION="${M5_ACQUISITION:-$HOME/.local/share/pe-m4-building-inventory}"
M4_RUN="${M5_M4_RUN:-$HOME/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/runs/m4run-315a9a014dfc261d-20261127T110745Z}"
# Evidence goes OUTSIDE the checkout by default: `.ci-work/` is ignored by Git and does not survive a fresh checkout —
# the Stage I evidence, the acceptance contract and the first chain script were lost that way (2026-12-01).
OUT="${M5_STAGE2_OUT:-$HOME/.local/share/pe-evidence/m5-1c-stage2/$(git -C "$REPO" rev-parse --short=12 HEAD)}"
LEVELS="${LEVELS:-1 2 4}"
MIN_FREE_GB=25                      # m5-1c-verification.md §6: "allow at least 25 GB for 4 concurrent databases"
mode="${1:-detach}"

say() { printf '%s\n' "$*"; }
die() { printf 'stage2: %s\n' "$*" >&2; exit 2; }

for n in $LEVELS; do case "$n" in 1|2|4) ;; *) die "LEVELS may name only 1, 2 and 4 (got '$n')";; esac; done
[ -x "$PY" ] || die "the twin virtualenv is missing ($PY): source ci/lib.sh && pe_setup_venv twin"
[ -f "$SAMPLE/run-manifest.json" ] || die "the representative sample is missing ($SAMPLE)"
git -C "$REPO" cat-file -e "$BASELINE^{commit}" 2>/dev/null || die "the baseline commit $BASELINE is not in this repository"

preflight() {
  mkdir -p "$OUT"
  local report="$OUT/stage2-preflight.txt" free_gb avail_mb dirty
  free_gb=$(df -BG --output=avail "$OUT" | tail -1 | tr -dc '0-9')
  avail_mb=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
  dirty=$(git -C "$REPO" status --porcelain | wc -l)
  {
    say "M5.1c Stage II preflight — $(date -u +%FT%TZ)"
    say "checkout            $REPO"
    say "candidate HEAD      $(git -C "$REPO" rev-parse HEAD)  (+ $dirty uncommitted path(s); the candidate is the working tree, digested by the harness)"
    [ "$dirty" = 0 ] || say "WARNING             the working tree is not clean: the measured candidate is NOT exactly a commit. Run from a clean clone of the commit to be accepted."
    say "baseline            $BASELINE"
    say "sample              $SAMPLE"
    say "sample manifest     $(sha256sum "$SAMPLE/run-manifest.json" | cut -d' ' -f1)"
    say "levels              $LEVELS (serial)"
    say "free disk at OUT    ${free_gb} GB (required: ${MIN_FREE_GB})"
    say "memory available    ${avail_mb} MB"
    say "load average        $(cut -d' ' -f1-3 /proc/loadavg)   (host-wide; another session's processes are NOT visible to pgrep here)"
    say "logical CPUs        $(nproc)"
    say "host lock           $("$PY" -c "import sys; sys.path.insert(0, '$REPO/dev/m5'); import host_lock; print(host_lock.host_lock_path())")"
    # asked of the kernel, not of the holder note: a note left by a killed run is reported as stale, not as a holder
    say "host lock state     $("$PY" -c "import sys, json; sys.path.insert(0, '$REPO/dev/m5'); import host_lock; s = host_lock.status(); print('HELD by ' + json.dumps(s['note']) if s['held'] else ('free (a stale note of an ended run is present)' if s['stale_note'] else 'free'))")"
  } | tee "$report"
  [ "$free_gb" -ge "$MIN_FREE_GB" ] || die "free disk ${free_gb} GB is below ${MIN_FREE_GB} GB — not started"
  say "provenance          verifying (hashes the acquisition, the M4 run and the sample; read-only) …"
  "$PY" "$REPO/dev/m5/workload_provenance.py" --acquisition "$ACQUISITION" --m4-run "$M4_RUN" --sample "$SAMPLE" \
        --out "$OUT/../workload" > "$OUT/stage2-provenance.json" || die "workload provenance did not verify — not started (see $OUT/stage2-provenance.json)"
  say "provenance          PASS" | tee -a "$report"
}

run_levels() {
  local tsv="$OUT/stage2-chain.tsv" rc
  for n in $LEVELS; do
    say "== level $n: started $(date -u +%FT%TZ)"
    rc=0
    ( cd / && env -u PYTHONPATH "$PY" "$REPO/dev/m5/compare_import.py" --run-dir "$SAMPLE" --baseline-rev "$BASELINE" \
        --out "$OUT" --workers "$n" ) || rc=$?
    printf '%s\t%s\t%s\n' "$n" "$rc" "$(date -u +%FT%TZ)" >> "$tsv"
    say "== level $n: exit $rc  (0 PASS · 1 FAIL · 3 NOT VERIFIED · 75 refused: another measured run or a disk-heavy suite holds the lock · 130 interrupted)"
    if [ "$rc" = 75 ] || [ "$rc" = 69 ]; then say "the lock was not available: the remaining levels are not started"; return "$rc"; fi
  done
}

case "$mode" in
  --preflight) preflight ;;
  --foreground) preflight; run_levels ;;
  --levels-only) run_levels ;;          # internal: what the detached process runs after the caller's preflight
  detach)
    preflight
    log="$OUT/stage2-chain.log"
    setsid nohup "$0" --levels-only >> "$log" 2>&1 < /dev/null &     # the preflight above has just passed: it is not repeated
    say "started detached (pid $!, its own session): it continues after this terminal or agent session ends"
    say "follow:  tail -f $log        result:  $OUT/stage2-chain.tsv and $OUT/import-comparison-w{1,2,4}.{json,md}"
    ;;
  *) die "usage: dev/m5/stage2_chain.sh [--preflight|--foreground]" ;;
esac
