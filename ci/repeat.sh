#!/usr/bin/env bash
# Repeatability: run suites N consecutive times, each run fresh (own services, own reports).
#
#   ci/repeat.sh <N> <suite>…        e.g. ci/repeat.sh 3 weespas weespas-postgres commerce insar mobility
#
# A suite is a backend suite (ci/test-backend.sh), a frontend (weespas-frontend, insar-frontend —
# ci/test-frontend.sh) or e2e-pr / e2e-release (ci/test-e2e.sh).
#
# No retries, ever: a failure in ANY run fails this command, and every run's result is kept
# ($PE_WORK/reports/repeat-<suite>-run<i>/, summary in $PE_WORK/reports/repeat-summary.tsv).
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
n="${1:?usage: ci/repeat.sh <N> <suite>…}"; shift
[ $# -gt 0 ] || { echo "name at least one suite" >&2; exit 2; }
work="${PE_WORK:-$here/../.ci-work}"; mkdir -p "$work/reports"
summary="$work/reports/repeat-summary.tsv"; : > "$summary"
failed=0
for i in $(seq 1 "$n"); do
  for suite in "$@"; do
    start=$(date +%s)
    case "$suite" in
      weespas-frontend|insar-frontend) cmd=("$here/test-frontend.sh" "$suite"); junit="$suite-unit.junit.xml" ;;
      e2e-pr|e2e-release) cmd=("$here/test-e2e.sh" "${suite#e2e-}"); junit="$suite.playwright.json" ;;
      *) cmd=("$here/test-backend.sh" "$suite"); junit="$suite.junit.xml" ;;
    esac
    PE_JOB="repeat-$suite-run$i" "${cmd[@]}"
    rc=$?
    junit="$work/reports/repeat-$suite-run$i/$junit"
    counts="$(python3 - "$junit" <<'PY'
import sys, xml.etree.ElementTree as ET
import json
try:
    if sys.argv[1].endswith(".json"):
        st = json.load(open(sys.argv[1]))["stats"]
        print(f"tests={st['expected'] + st['unexpected'] + st['flaky'] + st['skipped']} passed={st['expected']} "
              f"failed={st['unexpected']} flaky={st['flaky']} skipped={st['skipped']}")
    else:
        r = ET.parse(sys.argv[1]).getroot()
        t = f = e = k = 0
        for s in ([r] if r.tag == "testsuite" else r.iter("testsuite")):
            t, f, e, k = t + int(s.get("tests", 0)), f + int(s.get("failures", 0)), e + int(s.get("errors", 0)), k + int(s.get("skipped", 0))
        print(f"tests={t} passed={t-f-e-k} failed={f} errors={e} skipped={k}")
except Exception as exc:
    print(f"no junit report ({exc.__class__.__name__})")
PY
)"
    printf '%s\trun %s\t%s\t%ss\t%s\n' "$suite" "$i" "$([ $rc -eq 0 ] && echo pass || echo "FAIL($rc)")" "$(( $(date +%s) - start ))" "$counts" | tee -a "$summary"
    [ $rc -eq 0 ] || failed=1
  done
done
echo "repeatability summary ($summary):"; column -t -s $'\t' "$summary"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  { echo "### repeatability ($n runs, no retries)"; echo; echo '| suite | run | result | time | counts |'; echo '|---|---|---|---|---|'
    sed 's/\t/ | /g; s/^/| /; s/$/ |/' "$summary"; } >> "$GITHUB_STEP_SUMMARY"
fi
exit $failed
