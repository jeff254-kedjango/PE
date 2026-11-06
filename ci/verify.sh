#!/usr/bin/env bash
# The whole pipeline of one tier, locally, the way GitHub Actions runs it.
#
#   ci/verify.sh <pr|release|extended> [job…]      (default: every job of the tier)
#
# 1. Snapshot: a clean clone of this repository WITH its full history, overlaid with this working
#    tree's tracked and new (non-ignored) files — what CI would check out if the working tree were
#    committed. No .venv, node_modules, dev keys, .env, seeded data or caches come along.
# 2. Each job of the tier — read from .github/workflows/_pipeline.yml itself (ci/scripts/
#    pipeline_jobs.py), never a copy — runs in the snapshot, one after another, with the workflow's
#    env. Status and wall time per job; every job's reports kept.
# 3. The same gate CI requires (ci/scripts/gate.py) decides the result.
#
# What it cannot reproduce: GitHub's runner image (it uses this machine's PostgreSQL/Redis/Node,
# checked by ci/install-system-deps.sh), parallel jobs on separate machines (jobs run serially; the
# CI wall time is the slowest job plus queueing), and branch protection. See ci/README.md.
#
#   PE_VERIFY_DIR   where to put the snapshot (default: a new /tmp/pe-verify.XXXXXX)
#   PE_WORK         shared cache for virtualenvs and tools (default: this checkout's .ci-work)
set -euo pipefail
src="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tier="${1:?usage: ci/verify.sh <pr|release|extended> [job…]}"; shift
only=("$@")
export PE_WORK="${PE_WORK:-$src/.ci-work}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$PE_WORK/verify/$tier-$stamp"; mkdir -p "$out"

"$src/ci/install-system-deps.sh"
log() { printf '\033[1;35m[verify]\033[0m %s\n' "$*" | tee -a "$out/verify.log" >&2; }

# ---- 1. snapshot ---------------------------------------------------------------------------------
base="${PE_VERIFY_DIR:-$(mktemp -d /tmp/pe-verify.XXXXXX)}"
snap="$base/PE"                      # named like GitHub's checkout (…/PE/PE); nothing depends on it
head="$(git -C "$src" rev-parse HEAD)"
git clone --quiet --no-hardlinks "$src" "$snap"
git -C "$snap" checkout --quiet --detach "$head"
( cd "$src" && git ls-files -z -co --exclude-standard ) | ( cd "$src" && tar --null -T - -cf - ) | tar -xf - -C "$snap"
( cd "$src" && git ls-files -z --deleted ) | ( cd "$snap" && xargs -0 -r rm -f -- )
changed="$(git -C "$snap" status --porcelain | wc -l)"
log "snapshot $snap: HEAD $head + $changed changed/new paths from the working tree; history $(git -C "$snap" rev-list --count HEAD) commits"
git -C "$snap" status --porcelain > "$out/snapshot-changes.txt"

# ---- 2. jobs -------------------------------------------------------------------------------------
( cd "$snap" && PE_JOB=verify-tools-lock bash -c 'source ci/lib.sh; pe_setup_venv tools' ) >/dev/null
plan="$("$PE_WORK/venvs/tools/bin/python" "$snap/ci/scripts/pipeline_jobs.py" "$tier")"
echo "$plan" > "$out/plan.json"
eval "$(python3 -c 'import json,sys,shlex; [print(f"export {k}={shlex.quote(str(v))}") for k,v in json.load(sys.stdin)["env"].items()]' <<<"$plan")"

needs="{}"
: > "$out/jobs.tsv"
total_start=$(date +%s)
while IFS=$'\t' read -r job runs cmds; do
  if [ ${#only[@]} -gt 0 ] && [[ ! " ${only[*]} " == *" $job "* ]]; then result=skipped
  elif [ "$runs" != "True" ]; then result=skipped
  else
    log "── job $job: $cmds"
    start=$(date +%s); result=success
    while IFS= read -r cmd; do
      [ -n "$cmd" ] || continue
      ( cd "$snap" && export PE_REPORTS_ROOT="$snap/.ci-work/reports" && bash -c "$cmd" ) >"$out/$job.log" 2>&1 \
        || result=failure
    done < <(python3 -c 'import json,sys; [print(c) for c in json.loads(sys.argv[1])]' "$cmds")
    secs=$(( $(date +%s) - start ))
    log "   $job: $result in ${secs}s (log: $out/$job.log)"
    printf '%s\t%s\t%s\n' "$job" "$result" "$secs" >> "$out/jobs.tsv"
  fi
  needs="$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); d[sys.argv[2]]={"result":sys.argv[3]}; print(json.dumps(d))' "$needs" "$job" "$result")"
done < <(python3 -c '
import json, sys
for j in json.load(sys.stdin)["jobs"]:
    print(j["job"], j["runs"], json.dumps(j["commands"]), sep="\t")' <<<"$plan")

cp -r "$snap/.ci-work/reports" "$out/reports" 2>/dev/null || true
# ---- 3. the gate ---------------------------------------------------------------------------------
set +e
NEEDS="$needs" python3 "$snap/ci/scripts/gate.py" "$tier" | tee "$out/gate.txt"
gate=${PIPESTATUS[0]}
set -e
log "tier $tier: $(column -t -s $'\t' "$out/jobs.tsv" | tr '\n' ';')"
log "serial wall time $(( $(date +%s) - total_start ))s; slowest job $(sort -t$'\t' -k3 -n "$out/jobs.tsv" | tail -1 | cut -f1,3 | tr '\t' ' ')s"
log "gate: $([ "$gate" -eq 0 ] && echo PASSED || echo FAILED); evidence in $out"
[ "${PE_VERIFY_KEEP:-0}" = "1" ] || rm -rf "$base"
exit "$gate"
